"""eBay listings API — records plus the server-side publish/end flow (tokens live
Fernet-encrypted in the settings table; see cloud/ebay_publish.py)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_api_key
from ..db import get_db
from ..models import EbayListing
from ..schemas import EbayListingIn, EbayListingOut

router = APIRouter(prefix="/listings", tags=["listings"], dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[EbayListingOut])
def list_listings(db: Session = Depends(get_db), status: Optional[str] = None,
                  sku: Optional[str] = None, limit: int = Query(200, le=1000)):
    stmt = select(EbayListing)
    if status:
        stmt = stmt.where(EbayListing.status == status)
    if sku:
        stmt = stmt.where(EbayListing.sku == sku)
    stmt = stmt.order_by(EbayListing.updated_at.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.get("/{listing_id}", response_model=EbayListingOut)
def get_listing(listing_id: int, db: Session = Depends(get_db)):
    row = db.get(EbayListing, listing_id)
    if not row:
        raise HTTPException(404, "Listing not found")
    return row


@router.post("", response_model=EbayListingOut, status_code=201)
def create_listing(payload: EbayListingIn, db: Session = Depends(get_db)):
    row = EbayListing(**payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.patch("/{listing_id}", response_model=EbayListingOut)
def update_listing(listing_id: int, payload: EbayListingIn, db: Session = Depends(get_db)):
    row = db.get(EbayListing, listing_id)
    if not row:
        raise HTTPException(404, "Listing not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    db.commit()
    db.refresh(row)
    return row


@router.delete("/{listing_id}")
def delete_listing(listing_id: int, db: Session = Depends(get_db)):
    row = db.get(EbayListing, listing_id)
    if not row:
        raise HTTPException(404, "Listing not found")
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": listing_id}


@router.post("/{listing_id}/publish", response_model=EbayListingOut)
def publish_listing(listing_id: int, db: Session = Depends(get_db)):
    """Publish this record to eBay (inventory item -> offer -> publish)."""
    import ebay_listing as _el

    from .. import ebay_publish
    row = db.get(EbayListing, listing_id)
    if not row:
        raise HTTPException(404, "Listing not found")
    try:
        ebay_publish.publish(db, row)
    except _el.EbayListingError as e:
        raise HTTPException(502, str(e))
    db.refresh(row)
    return row


@router.post("/{listing_id}/end", response_model=EbayListingOut)
def end_listing(listing_id: int, db: Session = Depends(get_db)):
    """Withdraw the live eBay offer behind this record."""
    import ebay_listing as _el

    from .. import ebay_publish
    row = db.get(EbayListing, listing_id)
    if not row:
        raise HTTPException(404, "Listing not found")
    try:
        ebay_publish.end(db, row)
    except _el.EbayListingError as e:
        raise HTTPException(502, str(e))
    db.refresh(row)
    return row
