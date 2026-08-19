"""User identity — the web server calls POST /auth/sync after verifying a Whop
login, to resolve (or create) the cloud user and learn if they're the owner.

The first time the owner signs in, their previously single-user data (rows with
user_id NULL) is adopted so it becomes theirs rather than visible to everyone.
"""
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..auth import admin_whop_id, require_api_key
from ..db import get_db
from ..models import (EbayListing, Expense, InventoryItem, Order, ParseFailure,
                      Preorder, Sale, User)

router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(require_api_key)])

# Tables whose NULL-owner rows the owner adopts on first login.
_OWNED = (Order, InventoryItem, Sale, Expense, EbayListing, Preorder, ParseFailure)


class SyncIn(BaseModel):
    whop_user_id: str
    whop_username: Optional[str] = None
    email: Optional[str] = None
    membership_status: Optional[str] = None
    plan_id: Optional[str] = None


class SyncOut(BaseModel):
    user_id: int
    is_admin: bool
    adopted: int = 0


@router.post("/sync", response_model=SyncOut)
def sync_user(payload: SyncIn, db: Session = Depends(get_db)):
    user = db.execute(
        select(User).where(User.whop_user_id == payload.whop_user_id)
    ).scalars().first()
    if not user:
        user = User(whop_user_id=payload.whop_user_id)
        db.add(user)
    user.whop_username = payload.whop_username
    if payload.email:
        user.email = payload.email
    user.membership_status = payload.membership_status
    user.plan_id = payload.plan_id
    db.flush()

    admin_id = admin_whop_id()
    admin = bool(admin_id and payload.whop_user_id == admin_id)
    adopted = 0
    if admin:
        for model in _OWNED:
            res = db.execute(
                update(model).where(model.user_id.is_(None)).values(user_id=user.id))
            adopted += res.rowcount or 0

    db.commit()
    return SyncOut(user_id=user.id, is_admin=admin, adopted=adopted)
