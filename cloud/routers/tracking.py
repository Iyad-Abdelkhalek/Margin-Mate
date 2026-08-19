"""Tracking API — the unified 'all orders + latest status' timeline, plus the
write endpoint the server-side tracking job uses to push snapshots."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..auth import current_user_id
from ..db import get_db
from ..models import Order, TrackingSnapshot
from ..schemas import OrderOut, TrackingIn, TrackingOut
from ..scoping import get_owned, owned

router = APIRouter(tags=["tracking"])


@router.get("/tracking", response_model=list[OrderOut])
def tracking_timeline(db: Session = Depends(get_db),
                      uid: Optional[int] = Depends(current_user_id)):
    """Every order with its latest courier snapshot attached, newest first."""
    stmt = (owned(select(Order), Order, uid)
            .options(selectinload(Order.items), selectinload(Order.tracking))
            .order_by(Order.order_date.desc().nullslast(), Order.id.desc()))
    return db.execute(stmt).scalars().all()


@router.put("/orders/{order_id}/tracking", response_model=TrackingOut)
def upsert_tracking(order_id: int, payload: TrackingIn, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    """Server-side tracking job pushes a normalized snapshot here; delivered
    status also advances the order."""
    order = get_owned(db, Order, order_id, uid)
    if not order:
        raise HTTPException(404, "Order not found")
    snap = db.get(TrackingSnapshot, order_id) or TrackingSnapshot(order_id=order_id)
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(snap, k, v)
    db.add(snap)
    if payload.status == "delivered" and order.status != "delivered":
        order.status = "delivered"
    db.commit()
    db.refresh(snap)
    return snap
