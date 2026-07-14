"""Inventory API — stock on hand, plus the sell flow that turns stock into sales."""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user_id
from ..db import get_db
from ..models import InventoryItem, Sale
from ..schemas import InventoryIn, InventoryOut, InventoryUpdate, SaleOut, SellIn
from ..scoping import get_owned, owned
from ..stock import consume_fifo, insert_batch

router = APIRouter(prefix="/inventory", tags=["inventory"])


def _today():
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


@router.get("", response_model=list[InventoryOut])
def list_inventory(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    in_stock: bool = Query(False, description="Only items with quantity > 0"),
    q: Optional[str] = Query(None, description="Substring match on product name or SKU"),
    limit: int = Query(500, le=2000),
):
    stmt = owned(select(InventoryItem), InventoryItem, uid)
    if in_stock:
        stmt = stmt.where(InventoryItem.quantity > 0)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(InventoryItem.product_name.ilike(like) | InventoryItem.sku.ilike(like))
    stmt = stmt.order_by(InventoryItem.id.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.get("/{item_id}", response_model=InventoryOut)
def get_item(item_id: int, db: Session = Depends(get_db),
             uid: Optional[int] = Depends(current_user_id)):
    item = get_owned(db, InventoryItem, item_id, uid)
    if not item:
        raise HTTPException(404, "Inventory item not found")
    return item


@router.post("", response_model=InventoryOut, status_code=201)
def create_item(payload: InventoryIn, db: Session = Depends(get_db),
                uid: Optional[int] = Depends(current_user_id)):
    item = InventoryItem(user_id=uid, **payload.model_dump())
    db.add(item)
    db.flush()
    insert_batch(db, item.id, item.quantity, item.cost_price)   # opening cost lot
    db.commit()
    db.refresh(item)
    return item


@router.patch("/{item_id}", response_model=InventoryOut)
def update_item(item_id: int, payload: InventoryUpdate, db: Session = Depends(get_db),
                uid: Optional[int] = Depends(current_user_id)):
    item = get_owned(db, InventoryItem, item_id, uid)
    if not item:
        raise HTTPException(404, "Inventory item not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(item, k, v)
    db.commit()
    db.refresh(item)
    return item


@router.delete("/{item_id}")
def delete_item(item_id: int, db: Session = Depends(get_db),
                uid: Optional[int] = Depends(current_user_id)):
    item = get_owned(db, InventoryItem, item_id, uid)
    if not item:
        raise HTTPException(404, "Inventory item not found")
    db.delete(item)
    db.commit()
    return {"deleted": True, "id": item_id}


@router.post("/{item_id}/sell", response_model=SaleOut, status_code=201)
def sell_item(item_id: int, payload: SellIn, db: Session = Depends(get_db),
              uid: Optional[int] = Depends(current_user_id)):
    item = get_owned(db, InventoryItem, item_id, uid)
    if not item:
        raise HTTPException(404, "Inventory item not found")
    qty = payload.quantity_sold
    if qty < 1:
        raise HTTPException(422, "quantity_sold must be at least 1")

    if payload.presale:
        # Sold before the stock lands: no decrement, no FIFO — fulfil later.
        cost_each = float(item.cost_price or 0)
    else:
        if (item.quantity or 0) < qty:
            raise HTTPException(409, f"Only {item.quantity or 0} in stock")
        cost_each = round(consume_fifo(db, item.id, qty) / qty, 4)
        item.quantity = (item.quantity or 0) - qty

    sale = Sale(
        user_id=uid,
        inventory_id=item.id,
        product_name=item.product_name,
        quantity_sold=qty,
        sale_price=round(payload.sale_price / qty, 4),
        cost_price=cost_each,
        shipping_cost=float(payload.shipping_cost or 0),
        sale_date=payload.sale_date or _today(),
        order_ref=payload.order_ref,
        platform=payload.platform,
        status="presale" if payload.presale else "completed",
        notes=payload.notes,
    )
    db.add(sale)
    db.commit()
    db.refresh(sale)
    return sale
