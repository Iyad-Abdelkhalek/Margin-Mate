"""Market research — eBay sold-price comps for the web dashboard.

Reuses the repo-root `ebay_api.scrape_sold` (the same scraper the desktop app uses,
with the warm-session retry fix). The scrape path needs no eBay OAuth, so this
works without any seller credentials configured.
"""
from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import require_api_key

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(require_api_key)])


@router.get("/sold")
def sold(q: str = Query(..., min_length=2), marketplace: str = "EBAY_AU",
         limit: int = Query(10, ge=1, le=50)):
    """eBay sold/completed comps for a query. The summary excludes multi-pack /
    case / far-from-median outliers so the average isn't inflated; flagged items
    still appear in `items` with outlier=True."""
    import ebay_api
    try:
        items = ebay_api.scrape_sold(q, marketplace, limit)
    except Exception as e:
        raise HTTPException(502, f"eBay sold lookup failed: {e}")
    summary = ebay_api.summarise_sold(items)   # tags item["outlier"] in place
    return {"query": q, "marketplace": marketplace, "summary": summary, "items": items}
