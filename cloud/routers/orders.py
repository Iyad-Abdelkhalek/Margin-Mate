"""Orders API — the source-of-truth CRUD + query surface for web/mobile clients."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..auth import current_user_id
from ..db import get_db
from ..models import Order, OrderItem
from ..schemas import OrderIn, OrderOut, OrderUpdate
from ..scoping import get_owned, owned

router = APIRouter(prefix="/orders", tags=["orders"])

_OPEN = ("confirmed", "shipped")


@router.get("", response_model=list[OrderOut])
def list_orders(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    merchant: Optional[str] = None,
    status: Optional[str] = None,
    needs_attention: bool = Query(False, description="Open + shipped orders with no tracking number yet"),
    limit: int = Query(200, le=1000),
):
    stmt = owned(select(Order), Order, uid).options(
        selectinload(Order.items), selectinload(Order.tracking))
    if merchant:
        stmt = stmt.where(Order.merchant == merchant)
    if status:
        stmt = stmt.where(Order.status == status)
    if needs_attention:
        stmt = stmt.where(Order.status == "shipped").where(
            (Order.tracking_number.is_(None)) | (Order.tracking_number == ""))
    stmt = stmt.order_by(Order.order_date.desc().nullslast(), Order.id.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.get("/{order_id}", response_model=OrderOut)
def get_order(order_id: int, db: Session = Depends(get_db),
              uid: Optional[int] = Depends(current_user_id)):
    order = get_owned(db, Order, order_id, uid)
    if not order:
        raise HTTPException(404, "Order not found")
    return order


@router.post("", response_model=OrderOut, status_code=201)
def create_order(payload: OrderIn, db: Session = Depends(get_db),
                 uid: Optional[int] = Depends(current_user_id)):
    data = payload.model_dump(exclude={"items"})
    order = Order(user_id=uid, **data)
    order.items = [OrderItem(**it.model_dump()) for it in payload.items]
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


@router.patch("/{order_id}", response_model=OrderOut)
def update_order(order_id: int, payload: OrderUpdate, db: Session = Depends(get_db),
                 uid: Optional[int] = Depends(current_user_id)):
    order = get_owned(db, Order, order_id, uid)
    if not order:
        raise HTTPException(404, "Order not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(order, k, v)
    db.commit()
    db.refresh(order)
    return order


@router.delete("/{order_id}")
def delete_order(order_id: int, db: Session = Depends(get_db),
                 uid: Optional[int] = Depends(current_user_id)):
    order = get_owned(db, Order, order_id, uid)
    if not order:
        raise HTTPException(404, "Order not found")
    db.delete(order)
    db.commit()
    return {"deleted": True, "id": order_id}
