"""Utilities API — live retail helpers reused from the local modules."""
from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import require_api_key

router = APIRouter(prefix="/utilities", tags=["utilities"], dependencies=[Depends(require_api_key)])


@router.get("/kmart-stock")
def kmart_stock_check(
    sku: str = Query(..., min_length=5, description="Kmart keycode"),
    region: str = Query("National"),
):
    import kmart_stock
    try:
        return kmart_stock.check_stock(sku.strip(), region.strip() or "National")
    except Exception as e:
        raise HTTPException(502, str(e))
