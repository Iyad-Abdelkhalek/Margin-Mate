"""One-way importer: existing Flask/SQLite data → the cloud DB.

Migrates orders (+ line items), courier tracking snapshots, and the product-name
cache into the cloud source of truth. Idempotent — orders match by
(merchant, order_number) and cache by (retailer, sku) — so it is safe to re-run
(e.g. as a periodic push while the local app is still in use during cutover).

    python -m cloud.importer path/to/orders.db
"""
import json
import sqlite3

from .models import EbayListing, Order, OrderItem, ProductCache, TrackingSnapshot

_ORDER_FIELDS = (
    "merchant", "order_number", "status", "item_description", "amount", "currency",
    "order_date", "shipped_date", "tracking_number", "tracking_url", "carrier",
    "delivery_method", "estimated_delivery", "pickup_location", "quantity",
)
_EBAY_FIELDS = (
    "sku", "inventory_id", "title", "description", "condition", "category_id", "price",
    "quantity", "currency", "marketplace", "image_urls", "aspects", "offer_id",
    "ebay_listing_id", "status", "error",
)


def _has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _rows(conn, table):
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]


def import_from_sqlite(sqlite_path, session, user_id=None):
    """Import a Flask orders.db into the cloud DB via an active SQLAlchemy session.
    Returns a report {orders, items, tracking, products}."""
    report = {"orders": 0, "items": 0, "tracking": 0, "products": 0, "listings": 0}
    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    try:
        id_map = {}                                     # old sqlite order id -> cloud Order
        for row in _rows(conn, "orders"):
            data = {k: row.get(k) for k in _ORDER_FIELDS}
            existing = None
            if data["order_number"]:
                existing = (session.query(Order)
                            .filter_by(merchant=data["merchant"], order_number=data["order_number"])
                            .first())
            if existing:
                for k, v in data.items():
                    setattr(existing, k, v)
                order = existing
            else:
                order = Order(user_id=user_id, **data)
                session.add(order)
                report["orders"] += 1
            session.flush()
            id_map[row["id"]] = order

        if _has_table(conn, "order_items"):
            by_order = {}
            for it in _rows(conn, "order_items"):
                by_order.setdefault(it["order_id"], []).append(it)
            for old_id, order in id_map.items():
                its = by_order.get(old_id)
                if its is None:
                    continue
                order.items.clear()                     # replace on re-import
                for it in its:
                    order.items.append(OrderItem(
                        name=it.get("name"), sku=it.get("sku"),
                        quantity=it.get("quantity"), unit_price=it.get("unit_price")))
                    report["items"] += 1

        if _has_table(conn, "tracking_snapshots"):
            for snap in _rows(conn, "tracking_snapshots"):
                order = id_map.get(snap["order_id"])
                if not order:
                    continue
                events = snap.get("events")
                if isinstance(events, str):
                    try:
                        events = json.loads(events)
                    except Exception:
                        events = None
                ts = order.tracking or TrackingSnapshot(order_id=order.id)
                ts.tracking_number = snap.get("tracking_number")
                ts.carrier = snap.get("carrier")
                ts.status = snap.get("status")
                ts.last_location = snap.get("last_location")
                ts.estimated_delivery = snap.get("estimated_delivery")
                ts.events = events
                order.tracking = ts
                report["tracking"] += 1

        if _has_table(conn, "product_cache"):
            for pc in _rows(conn, "product_cache"):
                existing = session.get(ProductCache, {"retailer": pc["retailer"], "sku": pc["sku"]})
                if existing:
                    existing.product_name = pc.get("product_name")
                else:
                    session.add(ProductCache(retailer=pc["retailer"], sku=pc["sku"],
                                             product_name=pc.get("product_name")))
                report["products"] += 1

        if _has_table(conn, "ebay_listings"):
            for row in _rows(conn, "ebay_listings"):
                data = {k: row.get(k) for k in _EBAY_FIELDS}
                for jf in ("image_urls", "aspects"):
                    if isinstance(data.get(jf), str):
                        try:
                            data[jf] = json.loads(data[jf])
                        except Exception:
                            data[jf] = None
                existing = None
                if data.get("offer_id"):
                    existing = session.query(EbayListing).filter_by(offer_id=data["offer_id"]).first()
                if existing:
                    for k, v in data.items():
                        setattr(existing, k, v)
                else:
                    session.add(EbayListing(user_id=user_id, **data))
                report["listings"] += 1

        session.commit()
    finally:
        conn.close()
    return report


if __name__ == "__main__":
    import sys

    from .db import Base, SessionLocal, engine
    Base.metadata.create_all(engine)
    path = sys.argv[1] if len(sys.argv) > 1 else "orders.db"
    session = SessionLocal()
    try:
        print(import_from_sqlite(path, session))
    finally:
        session.close()
