"""Server-job trigger endpoints (also callable from a scheduler)."""
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import jobs
from ..auth import require_api_key
from ..db import get_db

router = APIRouter(prefix="/jobs", tags=["jobs"], dependencies=[Depends(require_api_key)])


@router.post("/tracking")
def run_tracking(db: Session = Depends(get_db)):
    """Poll couriers for open shipped orders and update tracking."""
    return jobs.poll_tracking(db, verify=os.environ.get("MM_TRACKING_VERIFY"))


@router.post("/catalog-sync")
def run_catalog_sync(db: Session = Depends(get_db)):
    """Targeted Kmart sitemap sync into the shared product cache."""
    return jobs.sync_catalog(db)


@router.post("/email")
def run_email_check(db: Session = Depends(get_db),
                    days: Optional[int] = Query(None, ge=1, le=365)):
    """Poll the configured IMAP inbox(es) and ingest new order emails."""
    from ..email_ingest import run_email_check as _run
    try:
        return _run(db, days=days)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, str(e))
