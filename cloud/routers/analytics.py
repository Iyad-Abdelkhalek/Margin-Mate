"""Analytics API — profit analytics + inventory intelligence, ported from the app.

Same output shapes as the app's database.get_profit_analytics /
get_inventory_intelligence, aggregated in Python for DB portability.
"""
import datetime
from collections import defaultdict
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user_id
from ..db import get_db
from ..models import InventoryItem, Sale
from ..scoping import owned

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _today(today: Optional[str] = None):
    return today or datetime.datetime.now(datetime.timezone.utc).date().isoformat()


@router.get("/profit")
def profit_analytics(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    top_n: int = Query(5, le=25),
    trend_months: int = Query(6, le=24),
    today: Optional[str] = None,
):
    today_d = datetime.date.fromisoformat(_today(today))
    sales = db.execute(owned(select(Sale), Sale, uid).where(Sale.status == "completed")).scalars().all()

    # per-product rollup
    agg = defaultdict(lambda: {"units": 0, "revenue": 0.0, "cogs": 0.0, "profit": 0.0})
    for s in sales:
        name = s.product_name or "(unnamed)"
        q = s.quantity_sold or 0
        agg[name]["units"] += q
        agg[name]["revenue"] += (s.sale_price or 0) * q
        agg[name]["cogs"] += (s.cost_price or 0) * q
        agg[name]["profit"] += ((s.sale_price or 0) - (s.cost_price or 0)) * q - (s.shipping_cost or 0)

    products = []
    for name, a in agg.items():
        products.append({
            "name": name, "units": a["units"],
            "revenue": round(a["revenue"], 2), "profit": round(a["profit"], 2),
            "roi_pct": round(a["profit"] / a["cogs"] * 100, 1) if a["cogs"] else None,
            "margin_pct": round(a["profit"] / a["revenue"] * 100, 1) if a["revenue"] else None,
        })
    products.sort(key=lambda p: p["profit"], reverse=True)
    best = products[:top_n]
    worst = [p for p in reversed(products) if p["profit"] < 0][:top_n]

    tot_rev = sum(p["revenue"] for p in products)
    tot_profit = sum(p["profit"] for p in products)
    tot_units = sum(p["units"] for p in products)
    tot_cogs = sum(a["cogs"] for a in agg.values())
    on_hand = sum(q or 0 for (q,) in db.execute(
        owned(select(InventoryItem.quantity), InventoryItem, uid).where(InventoryItem.quantity > 0)))
    sell_through = (tot_units / (tot_units + on_hand) * 100) if (tot_units + on_hand) else 0

    # average days-to-sell for inventory-linked sales
    items_by_id = {i.id: i for i in db.execute(owned(select(InventoryItem), InventoryItem, uid)).scalars().all()}
    diffs = []
    for s in sales:
        item = items_by_id.get(s.inventory_id)
        if not (item and item.created_at and s.sale_date):
            continue
        try:
            sold = datetime.date.fromisoformat(s.sale_date[:10])
            added = item.created_at.date()
        except (ValueError, AttributeError):
            continue
        if sold >= added:
            diffs.append((sold - added).days)
    dts = sum(diffs) / len(diffs) if diffs else None

    # continuous monthly trend, gaps filled with 0
    raw = defaultdict(lambda: {"profit": 0.0, "revenue": 0.0})
    for s in sales:
        if not s.sale_date:
            continue
        m = s.sale_date[:7]
        q = s.quantity_sold or 0
        raw[m]["profit"] += ((s.sale_price or 0) - (s.cost_price or 0)) * q - (s.shipping_cost or 0)
        raw[m]["revenue"] += (s.sale_price or 0) * q
    y, m = today_d.year, today_d.month
    months = []
    for _ in range(trend_months):
        months.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    trend = [{"month": k,
              "profit": round(raw[k]["profit"], 2) if k in raw else 0.0,
              "revenue": round(raw[k]["revenue"], 2) if k in raw else 0.0}
             for k in reversed(months)]

    return {
        "totals": {
            "revenue": round(tot_rev, 2), "profit": round(tot_profit, 2),
            "units_sold": tot_units,
            "roi_pct": round(tot_profit / tot_cogs * 100, 1) if tot_cogs else None,
            "margin_pct": round(tot_profit / tot_rev * 100, 1) if tot_rev else None,
            "sell_through_pct": round(sell_through, 1),
            "avg_days_to_sell": round(dts, 1) if dts is not None else None,
        },
        "best": best,
        "worst": worst,
        "trend": trend,
    }


@router.get("/inventory")
def inventory_intelligence(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    aging_days: int = Query(60, le=365),
    low_stock_threshold: int = Query(3, le=100),
    today: Optional[str] = None,
):
    today_d = datetime.date.fromisoformat(_today(today))
    items = db.execute(owned(select(InventoryItem), InventoryItem, uid).where(InventoryItem.quantity > 0)).scalars().all()

    units = sum(i.quantity or 0 for i in items)
    cost_value = sum((i.quantity or 0) * (i.cost_price or 0) for i in items)
    retail_value = sum((i.quantity or 0) * (i.sale_price or 0) for i in items)

    low_stock = [{"id": i.id, "name": i.product_name, "sku": i.sku, "quantity": i.quantity}
                 for i in sorted(items, key=lambda x: (x.quantity or 0, x.product_name or ""))
                 if (i.quantity or 0) <= low_stock_threshold]

    buckets = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
    aging = []
    for i in items:
        val = (i.quantity or 0) * (i.cost_price or 0)
        days = (today_d - i.created_at.date()).days if i.created_at else None
        d = days if days is not None else 0
        b = "0-30" if d <= 30 else "31-60" if d <= 60 else "61-90" if d <= 90 else "90+"
        buckets[b] += val
        if days is not None and days >= aging_days:
            aging.append({"id": i.id, "name": i.product_name, "sku": i.sku,
                          "quantity": i.quantity, "days_in_stock": days,
                          "cost_value": round(val, 2)})
    aging.sort(key=lambda x: x["days_in_stock"], reverse=True)

    return {
        "valuation": {
            "units": units,
            "cost_value": round(cost_value, 2),
            "retail_value": round(retail_value, 2),
            "potential_profit": round(retail_value - cost_value, 2),
        },
        "low_stock": low_stock,
        "low_stock_threshold": low_stock_threshold,
        "aging_days": aging_days,
        "dead_stock": aging,
        "dead_stock_value": round(sum(x["cost_value"] for x in aging), 2),
        "age_buckets": [{"bucket": k, "value": round(v, 2)} for k, v in buckets.items()],
    }
