"""One-way importer: existing Flask/SQLite data → the cloud DB.

Migrates orders (+ line items), courier tracking snapshots, and the product-name
cache into the cloud source of truth. Idempotent — orders match by
(merchant, order_number) and cache by (retailer, sku) — so it is safe to re-run
(e.g. as a periodic push while the local app is still in use during cutover).

    python -m cloud.importer path/to/orders.db
"""
import datetime
import json
import sqlite3

from .models import (EbayListing, Expense, InventoryBatch, InventoryItem, Order,
                     OrderItem, Preorder, ProductCache, Sale, TrackingSnapshot)

_ORDER_FIELDS = (
    "merchant", "order_number", "status", "item_description", "amount", "currency",
    "order_date", "shipped_date", "tracking_number", "tracking_url", "carrier",
    "delivery_method", "estimated_delivery", "pickup_location", "quantity",
    # carried so cloud-side email ingestion dedupes against locally-ingested emails
    "email_uid", "email_subject", "email_from", "email_received_date", "notes",
)
_EBAY_FIELDS = (
    "sku", "inventory_id", "title", "description", "condition", "category_id", "price",
    "quantity", "currency", "marketplace", "image_urls", "aspects", "offer_id",
    "ebay_listing_id", "status", "error",
)


def _parse_dt(value):
    """Flask stores timestamps as strings; coerce to datetime (or None)."""
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(str(value).replace(" ", "T")[:26])
    except ValueError:
        return None


def _not_demo(row):
    return not row.get("is_demo")


def _has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _rows(conn, table):
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]


def import_from_sqlite(sqlite_path, session, user_id=None):
    """Import a Flask orders.db into the cloud DB via an active SQLAlchemy session.
    Returns a report {orders, items, tracking, products, listings, inventory, sales, expenses}."""
    report = {"orders": 0, "items": 0, "tracking": 0, "products": 0, "listings": 0,
              "inventory": 0, "sales": 0, "expenses": 0, "preorders": 0, "batches": 0}
    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    try:
        id_map = {}                                     # old sqlite order id -> cloud Order
        for row in _rows(conn, "orders"):
            data = {k: row.get(k) for k in _ORDER_FIELDS}
            data["order_number"] = data["order_number"] or None   # "" -> None
            ref = f"local:{row['id']}"
            # source_ref pins each sqlite row to one cloud row (identical repeat
            # purchases stay separate); the order_number match covers rows that
            # were imported before source_ref existed.
            existing = session.query(Order).filter_by(source_ref=ref).first()
            if not existing and data["order_number"]:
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
            order.source_ref = ref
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

        inv_map = {}                                    # old sqlite inventory id -> cloud item
        if _has_table(conn, "inventory"):
            for row in _rows(conn, "inventory"):
                if not _not_demo(row):
                    continue
                ref = f"local:{row['id']}"
                existing = session.query(InventoryItem).filter_by(source_ref=ref).first()
                if existing:
                    item = existing
                else:
                    item = InventoryItem(user_id=user_id, source_ref=ref)
                    session.add(item)
                    report["inventory"] += 1
                for k in ("product_name", "sku", "category", "retailer", "order_number",
                          "quantity", "cost_price", "sale_price", "notes"):
                    setattr(item, k, row.get(k))
                if _parse_dt(row.get("created_at")):
                    item.created_at = _parse_dt(row["created_at"])
                session.flush()
                inv_map[row["id"]] = item

        if _has_table(conn, "inventory_batches"):
            for row in _rows(conn, "inventory_batches"):
                if not _not_demo(row):
                    continue
                ref = f"local:{row['id']}"
                if session.query(InventoryBatch).filter_by(source_ref=ref).first():
                    continue
                item = inv_map.get(row.get("inventory_id"))
                if not item:
                    continue
                session.add(InventoryBatch(
                    source_ref=ref, inventory_id=item.id,
                    quantity_remaining=row.get("quantity_remaining") or 0,
                    cost_per_unit=row.get("cost_per_unit") or 0,
                    received_at=_parse_dt(row.get("received_at")) or None,
                ))
                report["batches"] += 1

        pre_map = {}                                    # old sqlite preorder id -> cloud preorder
        if _has_table(conn, "preorders"):
            for row in _rows(conn, "preorders"):
                if not _not_demo(row):
                    continue
                ref = f"local:{row['id']}"
                pre = session.query(Preorder).filter_by(source_ref=ref).first()
                if not pre:
                    pre = Preorder(user_id=user_id, source_ref=ref)
                    session.add(pre)
                    report["preorders"] += 1
                for k in ("product_name", "supplier", "order_number", "quantity",
                          "unit_cost", "amount_paid", "expected_date", "status", "notes"):
                    setattr(pre, k, row.get(k))
                if _parse_dt(row.get("arrived_at")):
                    pre.arrived_at = _parse_dt(row["arrived_at"])
                session.flush()
                pre_map[row["id"]] = pre

        if _has_table(conn, "sales"):
            for row in _rows(conn, "sales"):
                if not _not_demo(row):
                    continue
                ref = f"local:{row['id']}"
                if session.query(Sale).filter_by(source_ref=ref).first():
                    continue                            # sales are immutable facts — skip
                item = inv_map.get(row.get("inventory_id"))
                pre = pre_map.get(row.get("preorder_id"))
                session.add(Sale(
                    user_id=user_id,
                    source_ref=ref,
                    inventory_id=item.id if item else None,
                    preorder_id=pre.id if pre else None,
                    product_name=row.get("product_name"),
                    quantity_sold=row.get("quantity_sold"),
                    sale_price=row.get("sale_price"),
                    cost_price=row.get("cost_price"),
                    shipping_cost=row.get("shipping_cost") or 0,
                    sale_date=row.get("sale_date"),
                    order_ref=row.get("order_ref"),
                    platform=row.get("platform"),
                    status=row.get("status") or "completed",
                    notes=row.get("notes"),
                ))
                report["sales"] += 1

        if _has_table(conn, "expenses"):
            for row in _rows(conn, "expenses"):
                if not _not_demo(row):
                    continue
                ref = f"local:{row['id']}"
                if session.query(Expense).filter_by(source_ref=ref).first():
                    continue
                session.add(Expense(
                    user_id=user_id,
                    source_ref=ref,
                    description=row.get("description"),
                    amount=row.get("amount"),
                    category=row.get("category") or "Other",
                    expense_date=row.get("expense_date"),
                    notes=row.get("notes"),
                ))
                report["expenses"] += 1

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
