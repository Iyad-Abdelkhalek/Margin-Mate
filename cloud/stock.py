"""FIFO cost-lot helpers — the app's inventory_batches semantics on the cloud DB.

Every stock-in event records a batch (qty @ cost). Selling consumes the oldest
batches first so per-sale profit reflects what those exact units cost; when
batches run dry the item's headline cost_price covers the remainder (mirrors
database.py's _consume_fifo_batches fallback).
"""
import datetime

from sqlalchemy import select

from .models import InventoryBatch, InventoryItem


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def insert_batch(session, inventory_id, qty, cost_per_unit):
    if qty and qty > 0:
        session.add(InventoryBatch(inventory_id=inventory_id, quantity_remaining=qty,
                                   cost_per_unit=cost_per_unit or 0.0, received_at=_now()))


def _open_batches(session, inventory_id):
    return session.execute(
        select(InventoryBatch)
        .where(InventoryBatch.inventory_id == inventory_id,
               InventoryBatch.quantity_remaining > 0)
        .order_by(InventoryBatch.received_at.asc(), InventoryBatch.id.asc())
    ).scalars().all()


def fifo_cost(session, inventory_id, qty):
    """Read-only: total cost for qty units in FIFO order."""
    remaining, total = qty, 0.0
    for b in _open_batches(session, inventory_id):
        take = min(remaining, b.quantity_remaining)
        total += take * (b.cost_per_unit or 0)
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        item = session.get(InventoryItem, inventory_id)
        total += remaining * float(item.cost_price or 0)
    return round(total, 4)


def consume_fifo(session, inventory_id, qty):
    """Consume qty units oldest-first; return the total cost consumed."""
    remaining, total = qty, 0.0
    for b in _open_batches(session, inventory_id):
        take = min(remaining, b.quantity_remaining)
        total += take * (b.cost_per_unit or 0)
        b.quantity_remaining -= take
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        item = session.get(InventoryItem, inventory_id)
        total += remaining * float(item.cost_price or 0)
    return round(total, 4)


def merge_stock_in(session, product_name, qty, cost_per_unit, retailer=None,
                   order_number=None, uid=None):
    """Add units to inventory (weighted-average headline cost + a FIFO batch),
    creating the line if needed. Scoped to `uid` so it matches only that user's
    stock. Returns the InventoryItem."""
    stmt = select(InventoryItem).where(InventoryItem.product_name == product_name)
    if uid is not None:
        stmt = stmt.where(InventoryItem.user_id == uid)
    item = session.execute(stmt).scalars().first()
    if item:
        old_qty = int(item.quantity or 0)
        old_cost = float(item.cost_price or 0)
        new_qty = old_qty + qty
        item.quantity = new_qty
        item.cost_price = round((old_cost * old_qty + cost_per_unit * qty) / new_qty, 4) if new_qty else 0
    else:
        item = InventoryItem(user_id=uid, product_name=product_name, retailer=retailer,
                             order_number=order_number, quantity=qty,
                             cost_price=cost_per_unit)
        session.add(item)
    session.flush()
    insert_batch(session, item.id, qty, cost_per_unit)
    return item
