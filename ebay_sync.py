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
# Spellings verified against a real reversed order (15-14989-75318, cancelled by
# the buyer then fully refunded): eBay writes cancelState "CANCELED" with one L,
# and orderPaymentStatus "FULLY_REFUNDED". Neither was in these lists, so that
# order read as a live sale awaiting postage and was queued to be matched.
# "COMPLETED" used to sit in the cancel list, but that is a cancelRequestState
# value and never appears as a cancelState -- it matched nothing.
_CANCELLED = ("CANCEL_REQUESTED", "CANCEL_CLOSED_FOR_COMMITMENT", "CANCELED", "CANCELLED")
_REFUNDED = ("REFUNDED", "FULLY_REFUNDED", "PARTIALLY_REFUNDED")


def _money(node, *path):
    """A float out of eBay's nested {"value": "1.23"} shape, or None."""
    for key in path:
        node = (node or {}).get(key) or {}
    try:
        return float(node.get("value"))
    except (TypeError, ValueError):
        return None


def buyer_postage(item):
    """Postage the BUYER paid on a queued line, from its stored payload.

    Revenue, not the cost of posting. eBay reports it per line as
    deliveryCost.shippingCost, and it is far from noise: 30 of the 49 lines in
    the user's first sync carried one, and on a $1.50 card the $1.20 postage is
    most of the takings.
    """
    return _money(_payload_of(item), "deliveryCost", "shippingCost") or 0.0


def buyer_name(order_or_line):
    """The buyer's eBay username, or None.

    Worth carrying: "eBay buyer" on every presale row makes eleven commitments
    to eleven different people look like one repeat customer, and the username
    is what the eBay order page shows, so the two can actually be reconciled.

    Reads from either an order (buyer.username) or a queued line's stored
    _order block, which is where a review item keeps it.
    """
    node = order_or_line or {}
    name = ((node.get("buyer") or {}).get("username")
            or ((node.get("_order") or {}).get("buyer") or {}).get("username"))
    name = (name or "").strip()
    return name or None


_TZ = "Australia/Melbourne"


def local_date(stamp, tz=None):
    """eBay's UTC timestamp as the seller's own calendar date.

    eBay stamps orders in UTC, and cutting that at 10 characters dated every
    sale made between midnight and 10 or 11am Melbourne time to the day before
    -- which, at a month's end, files it in the wrong month's profit.
    """
    if not stamp:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return stamp[:10] or None
    if when.tzinfo is None:
        return when.date().isoformat()
    return when.astimezone(ZoneInfo(tz or _TZ)).date().isoformat()


def sold_on(item):
    """The date the BUYER bought it, from the queued line's stored order block.

    Not the same as when the match was made: a line can sit in the queue for
    weeks, so created_at would order a list of waiting customers by when someone
    got round to them rather than by when they paid.
    """
    when = ((_payload_of(item).get("_order") or {}).get("creationDate") or "")
    return local_date(when)


def _payload_of(item):
    payload = item.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            payload = {}
    return payload or {}


def ad_rate(cfg):
    """The seller's Promoted Listings rate as a fraction, from settings.

    Stored as a PERCENT under cfg["ebay"]["ad_rate_pct"] — the number eBay shows
    and the user types — which is also where the Settings screen and the JS fee
    engine read it from. Reading it from anywhere else silently yields zero and
    understates every fee.
    """
    try:
        pct = float(((cfg or {}).get("ebay") or {}).get("ad_rate_pct") or 0)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, pct / 100.0))


def was_promoted(line):
    """Did eBay attribute this sale to a Promoted Listings ad?

    eBay says so per line as properties.soldViaAdCampaign, so this is known
    rather than assumed: an unpromoted sale pays no ad fee, and charging one
    would understate its profit just as surely as omitting it overstates a
    promoted one. Absent the flag we assume promoted, because the ad rate is
    set store-wide and the cost of guessing low is a profit that never arrives.
    """
    props = (line or {}).get("properties") or {}
    return bool(props.get("soldViaAdCampaign", True))


def _estimated_fees(item, cfg=None):
    """eBay's selling fee for one queued line, from the AU fee model.

    getOrder does not report fees per line — eBay bills them separately — so
    there is nothing real to read here and the model is the fallback the design
    already calls for elsewhere. Leaving it at zero was worse than an estimate:
    presales carry `fees` straight into sales.fees when the goods land, so a
    zero would have understated the cost of every one of these sales for good,
    and fees are never negative, so it could only ever flatter the profit.

    The base is what the BUYER paid — eBay charges its cut on the postage they
    were charged too, which is why shipping is read off the line.
    """
    line = _payload_of(item)
    line_total = float(item.get("sale_price") or 0)
    shipping = buyer_postage(item)
    basis = line_total + shipping

    # What eBay actually charged, if the line was queued with its order's
    # figures; otherwise our model. Either way Promoted Listings is added on
    # top, because eBay bills it separately and reports it in neither.
    fee = order_transaction_fee(line.get("_order") or {}, line_total=basis)
    if fee is None:
        fee = ebay_fees.calculate(line_total, shipping=shipping)
    if was_promoted(line):
        fee += basis * ad_rate(cfg) * (1 + ebay_fees.AD_GST)
    return round(fee, 2)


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
    """eBay's own per-line fee figures, or None when it reports none.

    getOrder does not populate this in practice -- the real number lives at
    order level as totalMarketplaceFee (see order_transaction_fee). Kept because
    when eBay does report per line it is the most precise source there is.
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


def order_transaction_fee(order, line_total=None, order_basis=None):
    """eBay's ACTUAL transaction fee for an order, or a line's share of it.

    Present on 151 of the user's 152 orders as totalMarketplaceFee, and it is
    what eBay really charged: order 03-15012-73229 reports 37.82 against a
    279.98 basis, and 279.98 - 37.82 is exactly the 242.16 it paid out.

    Worth preferring over the model because the model is not always right. On
    order 03-14960-39307 eBay charged 49.01 on a 335.94 basis where the model
    says 45.32 -- the rate differs by category, and no amount of tuning our
    constants will track that.

    NOTE this is the transaction fee only. Promoted Listings is billed
    SEPARATELY and is absent from both totalMarketplaceFee and the payout: that
    same order shows "Ad Fee General 11.09" on eBay's own summary while
    reporting 49.01 here. The ad fee still has to be added on top.

    A multi-line order gets its fee apportioned by each line's share of the fee
    basis, since eBay reports one figure for the whole order.
    """
    fee = _money(order or {}, "totalMarketplaceFee")
    if fee is None:
        return None
    if line_total is None:
        return round(fee, 2)
    basis = order_basis if order_basis is not None else _money(order, "totalFeeBasisAmount")
    if not basis:
        return round(fee, 2)
    return round(fee * (float(line_total) / float(basis)), 2)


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
    """Cancelled or refunded — either way the sale must be undone.

    Three independent signals, because relying on one status string is what let
    a cancelled-and-refunded order through: eBay spelled both of its states
    differently from the constants above. A recorded refund is the most direct
    evidence of all and needs no vocabulary to match.
    """
    if (order.get("cancelStatus") or {}).get("cancelState") in _CANCELLED:
        return True
    if (order.get("orderPaymentStatus") or "") in _REFUNDED:
        return True
    # eBay lists what it actually paid back. Present on the order and again per
    # line, and a partial refund shows here too -- treated the same as a full
    # one, matching the long-standing choice to reverse on PARTIALLY_REFUNDED.
    if (order.get("paymentSummary") or {}).get("refunds"):
        return True
    return any(li.get("refunds") for li in (order.get("lineItems") or []))


def is_cancelled(order):
    """The whole order is off: cancelled, or every cent paid back.

    Narrower than is_reversed on purpose. A partial refund (a postage
    difference, a goodwill discount) still leaves a sale behind it, and must
    not cancel the presale or close the queue line it came from.
    """
    return ((order.get("cancelStatus") or {}).get("cancelState") in _CANCELLED
            or (order.get("orderPaymentStatus") or "") == "FULLY_REFUNDED")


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


def _is_single(db, line, cfg):
    import ebay_singles
    ebay = (cfg or {}).get("ebay") or {}
    path = ebay_singles.category_of(db, line.get("legacyItemId"), ebay) if ebay.get("client_id") else None
    return ebay_singles.is_single(line.get("title"), path, cfg)


def apply_order(db, order, cfg=None):
    """Record or update every line of one eBay order.

    `cfg` carries the seller's settings so the fee fallback can apply their
    Promoted Listings rate. Without it the estimate silently omits the ad fee,
    which on a 3% rate is ~3.3% of every promoted sale never charged to profit.

    Returns counts: recorded / updated / review / reversed.
    """
    order_id = order.get("orderId")
    state, postcode = buyer_address(order)
    track_no, carrier = tracking(order)
    sale_date = local_date(order.get("creationDate"),
                           ((cfg or {}).get("preferences") or {}).get("timezone")) or ""
    global _TZ
    _TZ = ((cfg or {}).get("preferences") or {}).get("timezone") or _TZ
    report = {"recorded": 0, "updated": 0, "review": 0, "reversed": 0}
    dismissed = db.dismissed_refs()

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

        # A line the user dismissed is settled: "not mine", or already entered
        # by hand. Without this the next sync would record the sale anyway if
        # inventory ever came to match the title -- silently doubling something
        # already in the ledger, and renaming a product is enough to cause it.
        #
        # Keyed on the LINE, not the listing. The old listing-wide ignore meant
        # turning down one buyer's order blocked every later order of the same
        # listing, which lost five real unshipped sales.
        if ref in dismissed:
            continue

        if is_reversed(order):
            if db.reverse_ebay_sale(order_id, line_id):
                report["reversed"] += 1
            if is_cancelled(order):
                # Not yet a sale: waiting in the queue, or matched to a presale.
                undone = db.cancel_ebay_line(order_id, line_id)
                report["reversed"] += undone["review"] + undone["presales"]
            continue

        start = ((cfg or {}).get("ebay") or {}).get("ledger_start")
        if start and sale_date and sale_date < start:
            # Sold before the ledger begins: its stock was never recorded, so
            # there is nothing for it to settle against. Remembered as skipped.
            db.dismiss_review_line("ebay", ref, f"sold before {start} — not tracked",
                                   title=line.get("title"), listing_id=line.get("legacyItemId"),
                                   quantity=qty, sale_price=gross)
            report["before_start"] = report.get("before_start", 0) + 1
            continue

        if ((cfg or {}).get("ebay") or {}).get("skip_singles", True) and _is_single(db, line, cfg):
            # A single card came from no order the ledger knows, so it would
            # only ever sit in the queue. Skipped -- and remembered as
            # dismissed, so the next sync never asks about it again.
            db.dismiss_review_line("ebay", ref, "single card — not tracked",
                                   title=line.get("title"), listing_id=line.get("legacyItemId"),
                                   quantity=qty, sale_price=gross)
            report["singles"] = report.get("singles", 0) + 1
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
                sale_price=gross,
                # The real fee lives at ORDER level, but a review item only
                # keeps the line -- so carry the order's figures with it. A
                # match resolved days later then costs no extra eBay call and
                # still uses what eBay actually charged.
                payload=json.dumps({**line, "_order": {
                    "totalMarketplaceFee": order.get("totalMarketplaceFee"),
                    "totalFeeBasisAmount": order.get("totalFeeBasisAmount"),
                    "buyer": {"username": buyer_name(order)},
                    "creationDate": order.get("creationDate"),
                }}))
            report["review"] += 1
            continue

        # What the buyer paid for this line, postage included -- eBay's fee
        # basis, and the base our own model would use.
        line_postage = _money(line, "deliveryCost", "shippingCost") or 0.0
        line_basis = gross + line_postage

        # Prefer what eBay actually charged over what we would predict. Per line
        # first, then the order's real total apportioned, and only then the model.
        fees = reported_fees(line)
        estimated = 0
        if fees is None:
            fees = order_transaction_fee(order, line_total=line_basis)
        if fees is None:
            fees = ebay_fees.calculate(gross, shipping=line_postage)
            estimated = 1

        # Promoted Listings is billed separately and appears in neither the
        # per-line fees nor totalMarketplaceFee, so it is always added on top and
        # always from the configured rate.
        if was_promoted(line):
            fees = round(fees + line_basis * ad_rate(cfg) * (1 + ebay_fees.AD_GST), 2)

        shipped = is_shipped(order, line)
        created = db.upsert_ebay_sale({
            "ebay_order_id": order_id,
            "ebay_line_item_id": line_id,
            "ebay_listing_id": line.get("legacyItemId"),
            "inventory_id": inv_id,
            "product_name": line.get("title"),
            "quantity_sold": qty,
            # The LINE TOTAL, deliberately. record_sale divides by quantity_sold
            # to get the per-unit figure it stores, so dividing here as well
            # would halve a two-unit sale and fifth a 5-pack. The presale branch
            # of apply_review_item is the opposite: add_presale takes the price
            # per unit already, so that one has to divide.
            "sale_price": gross,
            # Postage the buyer paid: revenue, and stored apart from
            # shipping_cost (what posting it costs us) so neither hides the other.
            "shipping_charged": _money(line, "deliveryCost", "shippingCost") or 0.0,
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


def _apply_bundle(db, cfg, item, key, targets):
    """One eBay line sold several different products. Record it as a bundle.

    The listing has ONE price for the lot, so it is split across the products by
    what each costs to supply -- the same rule the manual bundle screen uses.
    Splitting evenly would flatter the cheap half and punish the expensive one.
    """
    line_total = float(item.get("sale_price") or 0)
    postage = buyer_postage(item)

    # Two different counts multiply here, and conflating them is how a bundle
    # consumes the wrong stock. eBay's quantity is how many times the LISTING
    # sold; each target's units_per_sale is how many of THAT product sit inside
    # one listing -- and they differ per product, because a bundle is routinely
    # "two of this, one of that". A listing of 2xA + 1xB sold twice is 4 of A
    # and 2 of B.
    sold = max(1, int(item.get("quantity") or 1))
    lines, units = [], 0
    for t in targets:
        per_listing = max(1, int(t.get("units_per_sale") or 1))
        qty = int(t["quantity"]) if t.get("quantity") else sold * per_listing
        qty = max(1, qty)
        units += qty
        lines.append({"order_id": t.get("order_id") or None,
                      "inventory_id": t.get("inventory_id") or None,
                      "quantity": qty})
    try:
        result = db.add_presale_bundle({
            "customer": buyer_name(_payload_of(item)) or "eBay buyer",
            "platform": "eBay",
            "sold_date": sold_on(item),
            "payment_type": "full",
            "notes": f"eBay {(item.get('ref') or '').split(':')[0]}",
            "lines": lines,
            "sale_price": line_total,
            "shipping_charged": postage,
            "deposit_amount": round(line_total + postage, 2),
            "fees": _estimated_fees(item, cfg),
            # Not posted yet, so unknown -- never 0, which reads as free postage.
            "shipping_cost": None,
        })
    except Exception as e:                    # noqa: BLE001 - reported, not raised
        logger.warning("could not record bundle for %s: %s", item.get("ref"), e)
        return {"error": f"could not record the bundle: {e}"}

    db.remember_ebay_match(key, order_id=lines[0]["order_id"],
                           units_per_sale=1, note="sold as a bundle")
    db.resolve_review_item(item["id"], "resolved")
    return {"presold": units, "bundle": len(lines), "bundle_id": result.get("bundle_id")}


def apply_review_item(db, cfg, item_id, inventory_id=None, order_id=None, ignore=False,
                      fetch_order=None, units_per_sale=1, targets=None,
                      shipping_cost=None):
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

    # One listing, several different products: a bundle. Recorded as one presale
    # per product sharing a bundle_id, with the listing's takings, fees and
    # postage split across them by cost -- so each product keeps a coherent
    # cost basis and profit of its own, and arrival still works per product.
    targets = [t for t in (targets or []) if t and (t.get("order_id") or t.get("inventory_id"))]
    if len(targets) > 1:
        return _apply_bundle(db, cfg, item, key, targets)

    if len(targets) == 1 and not (inventory_id or order_id):
        one = targets[0]
        order_id = one.get("order_id") or None
        inventory_id = one.get("inventory_id") or None
        units_per_sale = one.get("units_per_sale") or units_per_sale

    if ignore or not (inventory_id or order_id):
        # Just this line. Nothing is remembered about the listing, so another
        # buyer's order for the same item still comes up to be matched.
        db.resolve_review_item(item_id, "dismissed")
        return {"dismissed": 1}

    if order_id:
        # Sold, but the goods are still on their way -- that is a presale, and
        # the presales machinery already handles the rest: it shows the committed
        # quantity against the order and turns into a real sale, with cost basis,
        # when the order is marked delivered.
        qty = int(item.get("quantity") or 1) * max(1, int(units_per_sale or 1))
        # eBay's lineItemCost is the total for the whole line, but presales
        # store sale_price PER UNIT and multiply by quantity everywhere -- the
        # card, the amount owed, and sales.sale_price once the goods land.
        # Passing the line total through therefore multiplied the revenue by the
        # quantity: two units of a $279.98 line read as $559.96.
        line_total = float(item.get("sale_price") or 0)
        unit_price = round(line_total / qty, 2) if qty else line_total
        # Postage the buyer paid is theirs to us, so it is part of what they
        # settled and part of the revenue -- kept separate from the unit price
        # so that still matches the listing.
        postage = buyer_postage(item)

        # An eBay buyer has already paid, in full, at the moment of purchase.
        # add_presale defaults to a deposit, which left the card showing the
        # whole sale still owed on money that was already in the account.
        ref = (item.get("ref") or "").split(":")[0]
        note = f"eBay {ref}"
        try:
            db.add_presale({
                "order_id": int(order_id),
                "product_name": item.get("title"),
                "customer": buyer_name(_payload_of(item)) or "eBay buyer",
                "sold_date": sold_on(item),
                "quantity": qty,
                "sale_price": unit_price,
                "payment_type": "full",
                "deposit_amount": round(line_total + postage, 2),
                "shipping_charged": postage,
                "fees": _estimated_fees(item, cfg),
                # Usually still unknown here -- the goods have not arrived, so
                # they cannot have been posted. 0 would read as free postage and
                # overstate the profit by the whole amount, so it stays NULL
                # unless the seller has actually said what it cost.
                "shipping_cost": shipping_cost,
                "platform": "eBay",
                "status": "presold",
                "notes": note,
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

    # This line's share of its order's eBay label, worked out while the line is
    # still waiting: once apply_order records it, it would count twice.
    from_label = db.label_postage_share(item.get("ref"))
    report = apply_order(db, order, cfg)
    # apply_order walks every line on the order, so the postage for THIS one
    # cannot travel inside it. Set afterwards, against the line's own id --
    # and only this line, because two items in one parcel are one postage
    # charge, and writing it against both would bill it twice.
    if shipping_cost is not None:
        line_id = (item.get("ref") or "").split(":")[-1]
        db.set_ebay_sale_shipping_cost(order_id, line_id, shipping_cost)
        # Kept as the label's figure when it was left as offered, so a label
        # voided later can still correct it; anything typed over it is the
        # seller's own and stays.
        if from_label is not None and abs(from_label - float(shipping_cost)) < 0.005:
            db.mark_label_postage(order_id, line_id)
    db.resolve_review_item(item_id, "resolved")
    return report


def label_postage(transactions):
    """What postage labels bought through eBay cost, per order.

    Each SHIPPING_LABEL transaction is a charge (DEBIT) for a label bought for
    an order, or a credit back for one that was voided; netting them gives what
    posting that order really cost. The order is on the transaction itself, or
    failing that among its references.
    """
    out = {}
    for t in transactions or []:
        if (t.get("transactionType") or "") != "SHIPPING_LABEL":
            continue
        if (t.get("transactionStatus") or "").upper() == "FAILED":
            continue
        oid = t.get("orderId") or next(
            (r.get("referenceId") for r in t.get("references") or []
             if r.get("referenceType") == "ORDER_ID"), None)
        if not oid:
            continue
        try:
            value = abs(float((t.get("amount") or {}).get("value") or 0))
        except (TypeError, ValueError):
            continue
        sign = -1 if (t.get("bookingEntry") or "DEBIT").upper() == "CREDIT" else 1
        out[oid] = out.get(oid, 0.0) + sign * value
    return {k: round(v, 2) for k, v in out.items()}


def sync_label_postage(db, cfg, fetch_labels=None, now=None):
    """Fill in postage from labels bought through eBay. Never raises.

    Reads back to the oldest sale still missing its postage (and always the
    last five weeks, where a label may yet be voided). Needs the finances scope,
    which a connection made before this existed lacks; that is reported as
    needing a reconnect rather than tried and failed.
    """
    import ebay_api
    from datetime import datetime, timedelta, timezone
    ebay = cfg.get("ebay", {})
    if not ebay_api.has_scope(ebay.get("granted_scope"), ebay_api.FINANCES_SCOPE):
        return {"skipped": "reconnect eBay to read postage labels"}
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=35)
    oldest = db.earliest_unknown_postage_sale()
    if oldest:
        since = min(since, datetime.fromisoformat(oldest).replace(tzinfo=timezone.utc)
                    - timedelta(days=3))
    since = max(since, now - timedelta(days=365))
    try:
        txns = (fetch_labels or _default_fetch_labels)(ebay, since, now)
        by_order = label_postage(txns)
        db.save_label_postage(by_order)
        # A label is what moves a landed presale into sales, so those go first
        # and pick up their postage in the same pass.
        moved = db.arrive_presales_with_labels()
        result = db.apply_label_postage(by_order)
        result["presales_moved"] = len(moved)
    except Exception as e:                # noqa: BLE001 - reported, not raised
        logger.warning("eBay postage labels failed: %s", e)
        db.set_ebay_sync_state(labels_error=str(e))
        return {"error": str(e)}
    db.set_ebay_sync_state(labels_checked_at=now.isoformat(), labels_error="")
    result["labels"] = len(txns)
    return result


# Tracking numbers on labels bought through eBay in Australia start with this
# (EBA00000000101000000001, EBA00000000201000000002...); one typed in from a
# label bought elsewhere does not.
_EBAY_LABEL_TRACKING = "EBA"


def sync_presale_shipments(db, cfg, fetch_fulfillments=None):
    """Move landed presales the moment they're sent on an eBay label.

    eBay posts a label's charge the morning after it's bought, so waiting for
    the charge left a sale sitting as a presale for a day after it shipped.
    The shipment itself shows straight away, and an eBay label's tracking
    number says it was paid for through eBay; the cost follows when the
    charge posts. Never raises.
    """
    ebay = cfg.get("ebay", {})
    fetch = fetch_fulfillments or _default_fetch_fulfillments
    shipped, errors = set(), []
    orders = db.landed_ebay_presale_orders()
    for oid in orders:
        try:
            for f in fetch(ebay, oid):
                if (f.get("shipmentTrackingNumber") or "").upper().startswith(_EBAY_LABEL_TRACKING):
                    shipped.add(oid)
        except Exception as e:              # noqa: BLE001 - one order, not the sync
            errors.append(f"{oid}: {e}")
    moved = db.arrive_presales_with_labels(shipped=shipped) if shipped else []
    if errors:
        logger.warning("presale shipment checks failed: %s", "; ".join(errors))
    return {"checked": len(orders), "moved": len(moved), "errors": errors}


def _default_fetch_fulfillments(ebay, order_id):
    import ebay_api
    return ebay_api.get_shipping_fulfillments(ebay["access_token"],
                                              ebay.get("environment", "sandbox"), order_id)


def _default_fetch_labels(ebay, since, until):
    import ebay_api
    return ebay_api.get_transactions(ebay["access_token"], ebay.get("environment", "sandbox"),
                                     "SHIPPING_LABEL", since, until,
                                     ebay.get("marketplace", "EBAY_AU"))


def _default_fetch_order(ebay, order_id):
    import ebay_api
    return ebay_api.get_order(ebay["access_token"],
                              ebay.get("environment", "sandbox"),
                              order_id=order_id)


def run_sync(db, cfg, fetch=None, fetch_labels=None, fetch_fulfillments=None):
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

    totals = {"recorded": 0, "updated": 0, "review": 0, "reversed": 0, "singles": 0}
    high = None
    for o in orders:
        for k, v in apply_order(db, o, cfg).items():
            totals[k] = totals.get(k, 0) + v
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
    # After the orders, so a sale recorded on this pass gets its postage too.
    totals["postage"] = sync_label_postage(db, cfg, fetch_labels)
    # After the labels: a presale whose charge has posted has moved already.
    totals["presales"] = sync_presale_shipments(db, cfg, fetch_fulfillments)
    return totals


def _default_fetch(ebay, since):
    import ebay_api
    return ebay_api.get_orders(ebay["access_token"],
                               ebay.get("environment", "sandbox"),
                               modified_since=since)
