"""Server-job trigger endpoints (also callable from a scheduler)."""
import os

from fastapi import APIRouter, Depends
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
