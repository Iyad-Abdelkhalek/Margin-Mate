"""Review queue — emails the parsers couldn't handle."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_api_key
from ..db import get_db
from ..models import ParseFailure

router = APIRouter(prefix="/review", tags=["review"], dependencies=[Depends(require_api_key)])


@router.get("")
def list_failures(db: Session = Depends(get_db), status: str = "open"):
    stmt = select(ParseFailure).order_by(ParseFailure.id.desc())
    if status != "all":
        stmt = stmt.where(ParseFailure.status == status)
    return [{
        "id": f.id, "email_uid": f.email_uid, "merchant_guess": f.merchant_guess,
        "email_subject": f.email_subject, "email_from": f.email_from,
        "email_received_date": f.email_received_date, "reasons": f.reasons,
        "status": f.status,
    } for f in db.execute(stmt).scalars().all()]


@router.post("/{failure_id}/resolve")
def resolve_failure(failure_id: int, db: Session = Depends(get_db)):
    f = db.get(ParseFailure, failure_id)
    if not f:
        raise HTTPException(404, "Parse failure not found")
    f.status = "resolved"
    db.commit()
    return {"resolved": True, "id": failure_id}
