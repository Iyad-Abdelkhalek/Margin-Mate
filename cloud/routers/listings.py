"""eBay listings API — records plus the server-side publish/end flow (tokens live
Fernet-encrypted per user in the settings table; see cloud/ebay_publish.py)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user_id
from ..db import get_db
from ..models import EbayListing
from ..schemas import EbayListingIn, EbayListingOut
from ..scoping import get_owned, owned

router = APIRouter(prefix="/listings", tags=["listings"])


@router.get("", response_model=list[EbayListingOut])
def list_listings(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id),
                  status: Optional[str] = None, sku: Optional[str] = None,
                  limit: int = Query(200, le=1000)):
    stmt = owned(select(EbayListing), EbayListing, uid)
    if status:
        stmt = stmt.where(EbayListing.status == status)
    if sku:
        stmt = stmt.where(EbayListing.sku == sku)
    stmt = stmt.order_by(EbayListing.updated_at.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.get("/{listing_id}", response_model=EbayListingOut)
def get_listing(listing_id: int, db: Session = Depends(get_db),
                uid: Optional[int] = Depends(current_user_id)):
    row = get_owned(db, EbayListing, listing_id, uid)
    if not row:
        raise HTTPException(404, "Listing not found")
    return row


@router.post("", response_model=EbayListingOut, status_code=201)
def create_listing(payload: EbayListingIn, db: Session = Depends(get_db),
                   uid: Optional[int] = Depends(current_user_id)):
    row = EbayListing(user_id=uid, **payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.patch("/{listing_id}", response_model=EbayListingOut)
def update_listing(listing_id: int, payload: EbayListingIn, db: Session = Depends(get_db),
                   uid: Optional[int] = Depends(current_user_id)):
    row = get_owned(db, EbayListing, listing_id, uid)
    if not row:
        raise HTTPException(404, "Listing not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    db.commit()
    db.refresh(row)
    return row


@router.delete("/{listing_id}")
def delete_listing(listing_id: int, db: Session = Depends(get_db),
                   uid: Optional[int] = Depends(current_user_id)):
    row = get_owned(db, EbayListing, listing_id, uid)
    if not row:
        raise HTTPException(404, "Listing not found")
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": listing_id}


@router.post("/{listing_id}/generate-description", response_model=EbayListingOut)
def generate_description(listing_id: int, db: Session = Depends(get_db),
                        uid: Optional[int] = Depends(current_user_id)):
    """Write an eBay description for this record with the shared AI key + the
    listing's own photos, and save it. Subject to a per-user daily quota."""
    import listing_ai

    from .. import ai_desc
    row = get_owned(db, EbayListing, listing_id, uid)
    if not row:
        raise HTTPException(404, "Listing not found")
    if not (row.title or "").strip():
        raise HTTPException(400, "Add a title first so the description has something to describe.")
    try:
        row.description = ai_desc.generate_for_listing(db, uid, row)
    except listing_ai.ListingAiError as e:
        raise HTTPException(502, str(e))
    db.commit()
    db.refresh(row)
    return row


@router.post("/{listing_id}/publish", response_model=EbayListingOut)
def publish_listing(listing_id: int, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    """Publish this record to eBay (inventory item -> offer -> publish)."""
    import ebay_listing as _el

    from .. import ebay_publish
    row = get_owned(db, EbayListing, listing_id, uid)
    if not row:
        raise HTTPException(404, "Listing not found")
    try:
        ebay_publish.publish(db, row, uid)
    except _el.EbayListingError as e:
        raise HTTPException(502, str(e))
    db.refresh(row)
    return row


@router.post("/{listing_id}/end", response_model=EbayListingOut)
def end_listing(listing_id: int, db: Session = Depends(get_db),
                uid: Optional[int] = Depends(current_user_id)):
    """Withdraw the live eBay offer behind this record."""
    import ebay_listing as _el

    from .. import ebay_publish
    row = get_owned(db, EbayListing, listing_id, uid)
    if not row:
        raise HTTPException(404, "Listing not found")
    try:
        ebay_publish.end(db, row, uid)
    except _el.EbayListingError as e:
        raise HTTPException(502, str(e))
    db.refresh(row)
    return row
