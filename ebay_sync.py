"""Turn eBay sold orders into Margin Mate sales.

One sale per LINE ITEM, so a multi-line order gets a cost basis per item rather
than one blended number.

Matching is deliberately strict — SKU, then the listing this app published,
then an exact title, then the review queue. A wrong match consumes the wrong
FIFO lot, which corrupts the sale's profit and the remaining stock's cost basis
at the same time. Asking is cheap; unpicking that is not.
"""
import json
import re
import logging

import ebay_fees

logger = logging.getLogger("margin_mate.ebay_sync")

# eBay reports several cancel states; any of these means the money is going back.
_CANCELLED = ("CANCEL_REQUESTED", "CANCEL_CLOSED_FOR_COMMITMENT", "COMPLETED")
_REFUNDED = ("REFUNDED", "PARTIALLY_REFUNDED")


def _money(node, *path):
    """A float out of eBay's nested {"value": "1.23"} shape, or None."""
    for key in path:
        node = (node or {}).get(key) or {}
    try:
        return float(node.get("value"))
    except (TypeError, ValueError):
        return None


def _shipping_step(order):
    for f in order.get("fulfillmentStartInstructions") or []:
        step = f.get("shippingStep") or {}
        if step:
            return step
    return {}


def buyer_address(order):
    addr = (_shipping_step(order).get("shipTo") or {}).get("contactAddress") or {}
    return addr.get("stateOrProvince"), addr.get("postalCode")


def tracking(order):
    step = _shipping_step(order)
    return step.get("trackingNumber"), step.get("shippingCarrierCode")


def reported_fees(line):
    """eBay's own fee figures for a line, or None when it reports none.

    Preferred over our model whenever present: these are what eBay actually
    billed, including promo rates and anything our model does not know about.
    """
    fees = line.get("marketplaceFees")
    if not fees:
        return None
    total = 0.0
    for f in fees:
        v = _money(f, "amount")
        if v:
            total += v
    return round(total, 2) if total else None


def is_shipped(order, line):
    """Has this line actually gone out?

    Line status first: a partially-shipped order is IN_PROGRESS overall while
    one of its lines is already FULFILLED, and that line is genuinely shipped.
    """
    if line.get("lineItemFulfillmentStatus") == "FULFILLED":
        return True
    if line.get("lineItemFulfillmentStatus") == "NOT_STARTED":
        return False
    return (order.get("orderFulfillmentStatus") == "FULFILLED"
            or bool(order.get("fulfillmentHrefs")))


def is_reversed(order):
    """Cancelled or refunded — either way the sale must be undone."""
    if (order.get("cancelStatus") or {}).get("cancelState") in _CANCELLED:
        return True
    return (order.get("orderPaymentStatus") or "") in _REFUNDED


# Titles routinely open with decoration -- a fire emoji, a tick, an asterisk
# -- so the count is not at position 0. Strip that first, then look.
_LEAD_JUNK_RE = re.compile(r"^[^0-9A-Za-z]+")
_PACK_RE = re.compile(r"^(\d{1,3})\s*[xX]", re.IGNORECASE)


def pack_size_hint(title):
    """A "5x ..." style bundle count from the title, or None.

    Only ever a SUGGESTION for the review screen. eBay reports a bundle
    listing as quantity 1, and guessing the real figure from marketing text
    would consume the wrong number of FIFO units without anyone noticing.
    """
    m = _PACK_RE.match(_LEAD_JUNK_RE.sub("", title or ""))
    if not m:
        return None
    n = int(m.group(1))
    return n if 1 < n <= 100 else None


def apply_order(db, order):
    """Record or update every line of one eBay order.

    Returns counts: recorded / updated / review / reversed.
    """
    order_id = order.get("orderId")
    state, postcode = buyer_address(order)
    track_no, carrier = tracking(order)
    sale_date = (order.get("creationDate") or "")[:10]
    report = {"recorded": 0, "updated": 0, "review": 0, "reversed": 0}

    for line in order.get("lineItems") or []:
        line_id = line.get("lineItemId")
        ref = f"{order_id}:{line_id}"
        qty = int(line.get("quantity") or 1)
        gross = _money(line, "lineItemCost") or 0.0

        # A bundle listing sells one eBay unit that is several of ours. The
        # multiplier is only ever what the user confirmed in review -- never
        # inferred here.
        remembered = db.get_ebay_match(
            db.ebay_match_key(line.get("sku"), line.get("legacyItemId"), line.get("title")))
        per_unit = int((remembered or {}).get("units_per_sale") or 1)
        qty *= max(1, per_unit)

        if is_reversed(order):
            if db.reverse_ebay_sale(order_id, line_id):
                report["reversed"] += 1
            continue

        inv_id = db.find_inventory_for_ebay(
            sku=line.get("sku"),
            listing_id=line.get("legacyItemId"),
            title=line.get("title"),
        )
        if inv_id is None:
            db.add_review_item(
                "ebay", ref, "no confident inventory match",
                title=line.get("title"), sku=line.get("sku"),
                listing_id=line.get("legacyItemId"), quantity=qty,
                sale_price=gross, payload=json.dumps(line))
            report["review"] += 1
            continue

        fees = reported_fees(line)
        estimated = 0
        if fees is None:
            fees = ebay_fees.calculate(gross)
            estimated = 1

        shipped = is_shipped(order, line)
        created = db.upsert_ebay_sale({
            "ebay_order_id": order_id,
            "ebay_line_item_id": line_id,
            "ebay_listing_id": line.get("legacyItemId"),
            "inventory_id": inv_id,
            "product_name": line.get("title"),
            "quantity_sold": qty,
            "sale_price": gross,
            "sale_date": sale_date,
            "source": "ebay",
            "fees": fees,
            "fees_estimated": estimated,
            "buyer_state": state,
            "buyer_postcode": postcode,
            "tracking_number": track_no if shipped else None,
            "carrier": carrier if shipped else None,
            "status": "completed" if shipped else "presale",
            "provisional": 0 if shipped else 1,
            "order_ref": order_id,
        })
        report["recorded" if created else "updated"] += 1
    return report


def apply_review_item(db, cfg, item_id, inventory_id=None, order_id=None, ignore=False,
                      fetch_order=None, units_per_sale=1):
    """Act on one queued line: map it to inventory, or drop it for good.

    Mapping re-fetches the order so the sale gets its real date, buyer and
    fulfilment state -- review_items only kept the line. The decision is
    remembered either way, so the next sync never asks again.

    Anything neither matched to inventory nor arriving later is simply not
    added. A sale with no cost basis is worse than a missing sale: it shows as
    pure profit and quietly inflates every total above it.
    """
    item = next((r for r in db.get_review_items() if r["id"] == item_id), None)
    if item is None:
        return {"error": "review item not found"}

    key = db.ebay_match_key(item.get("sku"), item.get("listing_id"), item.get("title"))

    if ignore or not (inventory_id or order_id):
        db.remember_ebay_match(key, ignored=1, note="dismissed from review")
        db.resolve_review_item(item_id, "dismissed")
        return {"dismissed": 1}

    if order_id:
        # Sold, but the goods are still on their way -- that is a presale, and
        # the presales machinery already handles the rest: it shows the committed
        # quantity against the order and turns into a real sale, with cost basis,
        # when the order is marked delivered.
        qty = int(item.get("quantity") or 1) * max(1, int(units_per_sale or 1))
        try:
            db.add_presale({
                "order_id": int(order_id),
                "product_name": item.get("title"),
                "customer": "eBay buyer",
                "quantity": qty,
                "sale_price": float(item.get("sale_price") or 0),
                "platform": "eBay",
                "status": "presold",
                "notes": f"eBay {(item.get('ref') or '').split(':')[0]}",
            })
        except Exception as e:                # noqa: BLE001 - reported, not raised
            logger.warning("could not create presale for %s: %s", item.get("ref"), e)
            return {"error": f"could not record the presale: {e}"}
        db.remember_ebay_match(key, order_id=int(order_id), units_per_sale=units_per_sale,
                               note="sold against an incoming order")
        db.resolve_review_item(item_id, "resolved")
        return {"presold": qty}

    db.remember_ebay_match(key, inventory_id=inventory_id, note="matched from review",
                           units_per_sale=units_per_sale)

    order_id = (item.get("ref") or "").split(":")[0]
    try:
        order = (fetch_order or _default_fetch_order)(cfg.get("ebay", {}), order_id)
    except Exception as e:                # noqa: BLE001 - reported to the caller
        logger.warning("could not re-fetch eBay order %s: %s", order_id, e)
        return {"error": f"could not fetch order {order_id}: {e}"}
    if not order:
        return {"error": f"eBay returned nothing for order {order_id}"}

    report = apply_order(db, order)
    db.resolve_review_item(item_id, "resolved")
    return report


def _default_fetch_order(ebay, order_id):
    import ebay_api
    return ebay_api.get_order(ebay["access_token"],
                              ebay.get("environment", "sandbox"),
                              order_id=order_id)


def run_sync(db, cfg, fetch=None):
    """One sync pass. `fetch` is injectable so tests never touch the network.

    The cursor advances only on a clean pass. Moving it after a partial failure
    would skip the unread window forever, and nothing would ever notice.
    """
    from datetime import datetime, timedelta, timezone

    ebay = cfg.get("ebay", {})
    state = db.get_ebay_sync_state()
    db.set_ebay_sync_state(last_run_at=datetime.now(timezone.utc).isoformat())

    since = state.get("cursor_modified_at")
    try:
        orders = (fetch or _default_fetch)(ebay, since)
    except Exception as e:                # noqa: BLE001 - reported, not raised
        logger.warning("eBay sync failed: %s", e)
        db.set_ebay_sync_state(last_error=str(e))
        return {"error": str(e)}

    totals = {"recorded": 0, "updated": 0, "review": 0, "reversed": 0}
    high = None
    for o in orders:
        for k, v in apply_order(db, o).items():
            totals[k] += v
        mod = o.get("lastModifiedDate")
        if mod and (high is None or mod > high):
            high = mod

    if high:
        # Rewound: eBay's timestamps are not strictly ordered across writes, and
        # re-reading a couple of minutes is free where missing one is not.
        cursor = (datetime.fromisoformat(high.replace("Z", "+00:00"))
                  - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        db.set_ebay_sync_state(cursor_modified_at=cursor)
    db.set_ebay_sync_state(last_success_at=datetime.now(timezone.utc).isoformat(),
                           last_error="")
    totals["orders"] = len(orders)
    return totals


def _default_fetch(ebay, since):
    import ebay_api
    return ebay_api.get_orders(ebay["access_token"],
                               ebay.get("environment", "sandbox"),
                               modified_since=since)
