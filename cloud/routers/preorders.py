"""Preorders API — stock you've paid for that hasn't landed yet.

Marking a preorder arrived folds it into inventory: an existing line with the
same product name gains the units at a weighted-average cost (plus a FIFO batch);
otherwise a new line is created — all scoped to the owning user.
"""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user_id
from ..db import get_db
from ..models import Preorder
from ..schemas import PreorderIn, PreorderOut, PreorderUpdate
from ..scoping import get_owned, owned
from ..stock import merge_stock_in

router = APIRouter(prefix="/preorders", tags=["preorders"])


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


@router.get("", response_model=list[PreorderOut])
def list_preorders(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    status: Optional[str] = None,
    limit: int = Query(500, le=2000),
):
    stmt = owned(select(Preorder), Preorder, uid)
    if status:
        stmt = stmt.where(Preorder.status == status)
    stmt = stmt.order_by(Preorder.expected_date.asc().nullslast(), Preorder.id.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.post("", response_model=PreorderOut, status_code=201)
def create_preorder(payload: PreorderIn, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    pre = Preorder(user_id=uid, **payload.model_dump())
    db.add(pre)
    db.commit()
    db.refresh(pre)
    return pre


@router.patch("/{preorder_id}", response_model=PreorderOut)
def update_preorder(preorder_id: int, payload: PreorderUpdate, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    pre = get_owned(db, Preorder, preorder_id, uid)
    if not pre:
        raise HTTPException(404, "Preorder not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(pre, k, v)
    db.commit()
    db.refresh(pre)
    return pre


@router.delete("/{preorder_id}")
def delete_preorder(preorder_id: int, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    pre = get_owned(db, Preorder, preorder_id, uid)
    if not pre:
        raise HTTPException(404, "Preorder not found")
    db.delete(pre)
    db.commit()
    return {"deleted": True, "id": preorder_id}


def arrive(db: Session, pre: Preorder):
    """Fold an arrived preorder into inventory (weighted-avg cost + a FIFO batch),
    into the same user's stock."""
    qty = int(pre.quantity or 1)
    unit_cost = float(pre.unit_cost or 0)
    name = (pre.product_name or "").strip()
    if name:
        merge_stock_in(db, name, qty, unit_cost, retailer=pre.supplier,
                       order_number=pre.order_number, uid=pre.user_id)
    pre.status = "arrived"
    pre.arrived_at = _now()
    pre.amount_paid = round(qty * unit_cost, 2)


@router.post("/{preorder_id}/arrive", response_model=PreorderOut)
def arrive_preorder(preorder_id: int, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    pre = get_owned(db, Preorder, preorder_id, uid)
    if not pre:
        raise HTTPException(404, "Preorder not found")
    if pre.status == "arrived":
        raise HTTPException(409, "Preorder already arrived")
    arrive(db, pre)
    db.commit()
    db.refresh(pre)
    return pre
