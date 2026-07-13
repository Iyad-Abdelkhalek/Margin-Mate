"""Market research — eBay sold-price comps for the web dashboard.

Reuses the repo-root `ebay_api.scrape_sold` (the same scraper the desktop app uses,
with the warm-session retry fix). The scrape path needs no eBay OAuth, so this
works without any seller credentials configured.
"""
import statistics

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import require_api_key

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(require_api_key)])


def _summary(items):
    prices = [it["price"] for it in items if it.get("price")]
    if not prices:
        return {"count": 0, "avg": None, "median": None, "min": None, "max": None}
    return {
        "count": len(prices),
        "avg": round(statistics.mean(prices), 2),
        "median": round(statistics.median(prices), 2),
        "min": round(min(prices), 2),
        "max": round(max(prices), 2),
    }


@router.get("/sold")
def sold(q: str = Query(..., min_length=2), marketplace: str = "EBAY_AU",
         limit: int = Query(10, ge=1, le=50)):
    """eBay sold/completed comps for a query."""
    import ebay_api
    try:
        items = ebay_api.scrape_sold(q, marketplace, limit)
    except Exception as e:
        raise HTTPException(502, f"eBay sold lookup failed: {e}")
    return {"query": q, "marketplace": marketplace, "summary": _summary(items), "items": items}
