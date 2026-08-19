"""Shared product-name (SKU) cache API — the cloud home of the 'SKU → name for
everyone' idea. Clients resolve a SKU here first, and write back new resolutions
so the cache grows organically from all usage."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_api_key
from ..db import get_db
from ..models import ProductCache
from ..schemas import ProductCacheIn, ProductCacheOut

router = APIRouter(prefix="/product-cache", tags=["product-cache"],
                   dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[ProductCacheOut])
def list_products(db: Session = Depends(get_db), retailer: Optional[str] = None,
                  search: Optional[str] = None, limit: int = Query(500, le=5000)):
    stmt = select(ProductCache)
    if retailer:
        stmt = stmt.where(ProductCache.retailer == retailer)
    if search:
        like = f"%{search}%"
        stmt = stmt.where((ProductCache.sku.like(like)) | (ProductCache.product_name.like(like)))
    stmt = stmt.order_by(ProductCache.updated_at.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.get("/{retailer}/{sku}", response_model=ProductCacheOut)
def resolve(retailer: str, sku: str, db: Session = Depends(get_db)):
    row = db.get(ProductCache, {"retailer": retailer, "sku": sku})
    if not row:
        raise HTTPException(404, "Not cached")
    return row


@router.post("", response_model=ProductCacheOut)
def upsert(payload: ProductCacheIn, db: Session = Depends(get_db)):
    row = db.get(ProductCache, {"retailer": payload.retailer, "sku": payload.sku})
    if row:
        row.product_name = payload.product_name
    else:
        row = ProductCache(**payload.model_dump())
        db.add(row)
    db.commit()
    db.refresh(row)
    return row
