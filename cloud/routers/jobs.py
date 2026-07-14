"""Server-job trigger endpoints (also callable from a scheduler)."""
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import jobs
from ..auth import current_user_id, is_admin
from ..db import get_db

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.post("/tracking")
def run_tracking(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id)):
    """Poll couriers for the acting user's open shipped orders and update tracking."""
    return jobs.poll_tracking(db, verify=os.environ.get("MM_TRACKING_VERIFY"), uid=uid)


@router.post("/catalog-sync")
def run_catalog_sync(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id)):
    """Targeted Kmart sitemap sync into the shared product cache (owner only)."""
    if not is_admin(db, uid):
        raise HTTPException(403, "Catalog sync is managed by the Margin Mate team")
    return jobs.sync_catalog(db)


@router.post("/email")
def run_email_check(db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id),
                    days: Optional[int] = Query(None, ge=1, le=365)):
    """Poll the configured IMAP inbox(es) and ingest new order emails.

    v1: the server's IMAP_ACCOUNTS is the owner's inbox, so ingestion is limited
    to the owner. Per-customer email (unique forwarding address) is a follow-up.
    """
    if not is_admin(db, uid):
        raise HTTPException(403, "Email ingestion isn't enabled for your account yet")
    from ..email_ingest import run_email_check as _run
    try:
        return _run(db, days=days, uid=uid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, str(e))
