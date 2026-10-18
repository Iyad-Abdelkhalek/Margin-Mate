"""Courier polling orchestration.

Polls the free public tracking endpoints (via tracking_providers) for every
open shipped order that carries a tracking number, stores a snapshot per order,
and advances the order to `delivered` when the courier confirms delivery. This
is what takes Target and BIG W orders from shipped → delivered, since those
retailers don't email a delivered notification.
"""
import logging
from dataclasses import asdict
from datetime import datetime, timezone

import tracking_providers

logger = logging.getLogger("margin_mate.courier_tracker")


# Carriers polled live. Australia Post (and StarTrack, its business arm) turn
# automated lookups away at the door, but email every parcel's progress, and
# the importer applies those emails -- so they are tracked, just not here.
_EMAIL_ONLY = ("australia post", "startrack")


def get_trackable_orders(db):
    """Open orders with a tracking number -- the ones worth polling.

    Shipped, and confirmed too: a store can attach the courier's number while
    it still calls the order "being processed" (Select Cards does). Delivered,
    cancelled and refunded orders are done.
    """
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, order_number, merchant, tracking_number, carrier, contact_email, status FROM orders "
        "WHERE status IN ('shipped', 'confirmed', 'preorder') "
        "AND tracking_number IS NOT NULL AND tracking_number != '' "
        "ORDER BY id"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _status_to_snapshot(status):
    events = [asdict(e) for e in (status.events or [])]
    return {
        "tracking_number": status.tracking_number,
        "carrier": status.carrier,
        "status": status.status,
        "last_location": status.last_location,
        "estimated_delivery": status.estimated_delivery,
        "events": events,
    }


_KMART_SHIPPED = ("fully shipped", "partially shipped", "shipped", "ready to collect")
_KMART_DONE = ("collected", "delivered")


def refresh_kmart(db, fetch=None):
    """Ask Kmart about every open Kmart order it gave us a handle for.

    Kmart's emails never name the parcel; its guest-tracking record does --
    status, and the Shippit code the courier and Shippit's own page use. Once
    an order has that code, the Shippit poll below takes it to delivered.
    """
    import kmart_order
    fetch = fetch or kmart_order.fetch_order_by_hash
    conn = db.get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, order_number, status, tracking_number, track_ref FROM orders "
        "WHERE merchant = 'Kmart' AND status IN ('confirmed', 'preorder', 'shipped') "
        "AND track_ref IS NOT NULL AND track_ref != ''").fetchall()]
    conn.close()
    report = {"checked": 0, "shipped": [], "delivered": []}
    for o in rows:
        info = fetch(o["track_ref"])
        if not info:
            continue
        report["checked"] += 1
        raw = (info.get("raw_status") or "").strip().lower()
        updates = {}
        if info.get("tracking"):
            t = info["tracking"][0]
            number = t.get("tracking_number")
            if number and number != o["tracking_number"]:
                carrier = t.get("carrier") or "Shippit"
                updates.update(tracking_number=number, carrier=carrier,
                               tracking_url=t.get("tracking_link") or
                               (f"https://app.shippit.com/tracking/{number}" if carrier == "Shippit" else None))
        if raw in _KMART_DONE:
            updates["status"] = "delivered"
            report["delivered"].append(o["order_number"])
        elif raw in _KMART_SHIPPED and o["status"] != "shipped":
            updates["status"] = "shipped"
            updates["shipped_date"] = datetime.now(timezone.utc).isoformat()
            report["shipped"].append(o["order_number"])
        if updates:
            db.update_order(o["id"], updates)
    return report


_EVENT_FORMATS = ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S",
                  "%d %b %Y %I:%M %p", "%d %B %Y %I:%M %p", "%d/%m/%Y %H:%M", "%d/%m/%Y %I:%M %p",
                  "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y", "%Y-%m-%d")


def event_time(text):
    """A courier's event stamp as ISO, or None. Every courier writes its own:
    Shippit ISO with an offset, Global-e "22 Sep 2026 01:22 PM", GoPeople and
    Couriers Please a date and a time."""
    from datetime import datetime, timedelta
    raw = " ".join((text or "").split())
    for fmt in _EVENT_FORMATS:
        try:
            return datetime.strptime(raw, fmt).isoformat()
        except ValueError:
            continue
    # GoPeople leaves the year off ("03/10 10:51 AM"): this year, unless that
    # lands in the future, in which case the parcel moved last year.
    for fmt in ("%d/%m %I:%M %p", "%d/%m %H:%M"):
        try:
            got = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        now = datetime.now()
        got = got.replace(year=now.year)
        if got > now + timedelta(days=1):
            got = got.replace(year=now.year - 1)
        return got.isoformat()
    return None


def _delivered_at(status):
    """When the courier says it delivered: the delivered event, else the last."""
    events = list(status.events or [])
    hit = next((e for e in reversed(events) if "deliver" in (e.description or "").lower()
                and "out for" not in (e.description or "").lower()), events[-1] if events else None)
    return event_time(hit.date) if hit else None


_MOVING = ("on the way", "on its way", "in transit", "with driver", "out for delivery", "onboard",
           "picked up", "collected from", "depot", "sorting", "facility", "departed", "arrived",
           "dropped off", "linehaul", "shipped")


def _first_moving(events):
    """When the parcel first moved: its first event that says so. A courier's
    first event is often the booking -- Shippit logs a Kmart preorder the day
    it is placed ("order placed"), months before anything ships."""
    for e in events or []:
        desc = (getattr(e, "description", None) if not isinstance(e, dict) else e.get("description")) or ""
        if any(k in desc.lower() for k in _MOVING):
            return event_time(getattr(e, "date", None) if not isinstance(e, dict) else e.get("date"))
    return None


def poll_open_trackings(db, verify=None, kmart=True):
    """Bring every open order up to date with its courier.

    Kmart first, so an order that only now has a parcel code is polled in the
    same pass. Then every trackable order through its carrier's live tracking;
    "delivered" lands the stock. Returns {checked, updated, delivered, errors,
    skipped}. `verify` is the recipient proof GoPeople Metro requires
    (delivery email or mobile last-4); the other carriers ignore it.
    """
    report = {"checked": 0, "updated": [], "delivered": [], "errors": [], "skipped": 0}
    if kmart:
        try:
            report["kmart"] = refresh_kmart(db)
        except Exception as e:                     # one retailer down != no tracking
            report["errors"].append({"order_number": "Kmart", "error": str(e)})
    for order in get_trackable_orders(db):
        if (order.get("carrier") or "").strip().lower() in _EMAIL_ONLY:
            report["skipped"] += 1
            continue
        number = order["tracking_number"]
        try:
            # The order's own address is the proof GoPeople asks for; the
            # configured value is only a fallback for orders without one.
            status = tracking_providers.track(number, carrier_hint=order.get("carrier"),
                                              verify=order.get("contact_email") or verify)
        except Exception as e:                     # track() shouldn't raise, but be safe
            report["errors"].append({"order_number": order["order_number"], "error": str(e)})
            continue

        if status.error:
            report["errors"].append({"order_number": order["order_number"], "error": status.error})
            continue

        report["checked"] += 1
        prev = db.get_tracking_snapshot(order["id"])
        db.upsert_tracking_snapshot(order["id"], _status_to_snapshot(status))

        if prev is None or prev.get("status") != status.status:
            report["updated"].append({"order_number": order["order_number"], "status": status.status})

        if status.delivered:
            db.update_order(order["id"], {"status": "delivered", "delivered_at": _delivered_at(status)})
            report["delivered"].append({"order_number": order["order_number"]})
            logger.info("courier confirms delivered: %s (%s)", order["order_number"], status.carrier)
        elif status.status in ("in_transit", "out_for_delivery") and order.get("status") == "confirmed":
            first = _first_moving(status.events)
            db.update_order(order["id"], {"status": "shipped",
                                          "shipped_date": first or datetime.now(timezone.utc).isoformat()})

    return report


def get_order_timeline(db):
    """Unified 'all orders + latest status' view: every order with its courier
    snapshot (if any) attached, newest first."""
    conn = db.get_conn()
    orders = conn.execute("SELECT * FROM orders ORDER BY COALESCE(order_date, created_at) DESC").fetchall()
    snaps = {r["order_id"]: r for r in conn.execute("SELECT * FROM tracking_snapshots").fetchall()}
    conn.close()
    out = []
    for o in orders:
        row = dict(o)
        snap = snaps.get(o["id"])
        row["tracking"] = db._snapshot_row_to_dict(snap) if snap else None
        out.append(row)
    return out
