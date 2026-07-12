"""Courier polling orchestration.

Polls the free public tracking endpoints (via tracking_providers) for every
open shipped order that carries a tracking number, stores a snapshot per order,
and advances the order to `delivered` when the courier confirms delivery. This
is what takes Target and BIG W orders from shipped → delivered, since those
retailers don't email a delivered notification.
"""
import logging
from dataclasses import asdict

import tracking_providers

logger = logging.getLogger("margin_mate.courier_tracker")


def get_trackable_orders(db):
    """Open shipped orders that have a tracking number — the ones worth polling.
    Delivered/cancelled orders and those without a tracking number are excluded."""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, order_number, merchant, tracking_number, carrier FROM orders "
        "WHERE status = 'shipped' AND tracking_number IS NOT NULL AND tracking_number != '' "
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


def poll_open_trackings(db, verify=None):
    """Poll every trackable order; store snapshots; advance delivered orders.
    Returns {checked, updated, delivered, errors}. `verify` is the recipient
    proof GoPeople Metro requires (delivery email or mobile last-4); it is safe
    to leave None for the other carriers."""
    report = {"checked": 0, "updated": [], "delivered": [], "errors": []}
    for order in get_trackable_orders(db):
        number = order["tracking_number"]
        try:
            status = tracking_providers.track(number, carrier_hint=order.get("carrier"),
                                              verify=verify)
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
            db.update_order(order["id"], {"status": "delivered"})
            report["delivered"].append({"order_number": order["order_number"]})
            logger.info("courier confirms delivered: %s (%s)", order["order_number"], status.carrier)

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
