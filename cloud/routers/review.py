"""Review queue — emails the parsers couldn't handle."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user_id
from ..db import get_db
from ..models import ParseFailure
from ..scoping import get_owned, owned

router = APIRouter(prefix="/review", tags=["review"])


@router.get("")
def list_failures(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id),
                  status: str = "open"):
    stmt = owned(select(ParseFailure), ParseFailure, uid).order_by(ParseFailure.id.desc())
    if status != "all":
        stmt = stmt.where(ParseFailure.status == status)
    return [{
        "id": f.id, "email_uid": f.email_uid, "merchant_guess": f.merchant_guess,
        "email_subject": f.email_subject, "email_from": f.email_from,
        "email_received_date": f.email_received_date, "reasons": f.reasons,
        "status": f.status,
    } for f in db.execute(stmt).scalars().all()]


@router.post("/{failure_id}/resolve")
def resolve_failure(failure_id: int, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    f = get_owned(db, ParseFailure, failure_id, uid)
    if not f:
        raise HTTPException(404, "Parse failure not found")
    f.status = "resolved"
    db.commit()
    return {"resolved": True, "id": failure_id}
