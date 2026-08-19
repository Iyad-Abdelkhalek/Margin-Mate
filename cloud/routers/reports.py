"""Tax reports API — accrual P&L + GST/BAS estimate, ported from the app.

Aggregation happens in Python over ORM rows (datasets are small), which keeps the
numbers identical to the app and the SQL portable across SQLite and Postgres.
"""
import csv
import datetime
import io
from collections import defaultdict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user_id
from ..db import get_db
from ..models import Expense, Order, Sale
from ..scoping import owned

router = APIRouter(prefix="/reports", tags=["reports"])


# ── AU financial-year helpers (Jul–Jun) ──────────────────────────────────────

def fy_bounds(fy_start_year: int):
    return f"{fy_start_year:04d}-07-01", f"{fy_start_year + 1:04d}-06-30"


def current_fy_start_year(today: Optional[str] = None):
    d = datetime.date.fromisoformat(today) if today else datetime.datetime.now(
        datetime.timezone.utc).date()
    return d.year if d.month >= 7 else d.year - 1


@router.get("/financial-years")
def financial_years(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id)):
    dates = [r for (r,) in db.execute(owned(select(Sale.sale_date), Sale, uid).where(Sale.sale_date.is_not(None)))]
    dates += [r for (r,) in db.execute(owned(select(Expense.expense_date), Expense, uid).where(Expense.expense_date.is_not(None)))]
    years = set()
    for d in dates:
        d = (d or "")[:10]
        try:
            years.add(current_fy_start_year(d))
        except ValueError:
            continue
    years.add(current_fy_start_year())
    return [{"fy_start_year": y, "label": f"FY{y}/{str(y + 1)[-2:]}"}
            for y in sorted(years, reverse=True)]


# ── The report itself ────────────────────────────────────────────────────────

def _resolve_range(fy: Optional[int], start: Optional[str], end: Optional[str]):
    if fy is not None:
        return fy_bounds(fy)
    if start and end:
        return start, end
    return fy_bounds(current_fy_start_year())


def _tax_report(db: Session, start_date: str, end_date: str, gst_rate: float = 0.10, uid=None):
    sales = db.execute(
        owned(select(Sale), Sale, uid).where(Sale.status == "completed",
                           Sale.sale_date >= start_date, Sale.sale_date <= end_date)
    ).scalars().all()
    expenses = db.execute(
        owned(select(Expense), Expense, uid).where(Expense.expense_date >= start_date,
                              Expense.expense_date <= end_date)
    ).scalars().all()

    revenue = sum((s.sale_price or 0) * (s.quantity_sold or 0) for s in sales)
    cogs = sum((s.cost_price or 0) * (s.quantity_sold or 0) for s in sales)
    shipping_out = sum(s.shipping_cost or 0 for s in sales)
    units_sold = sum(s.quantity_sold or 0 for s in sales)

    by_platform = defaultdict(float)
    for s in sales:
        by_platform[s.platform or "Other"] += (s.sale_price or 0) * (s.quantity_sold or 0)

    expenses_total = sum(e.amount or 0 for e in expenses)
    by_cat = defaultdict(float)
    for e in expenses:
        by_cat[e.category or "Uncategorised"] += e.amount or 0

    gross_profit = revenue - cogs
    total_deductions = shipping_out + expenses_total
    net_profit = gross_profit - total_deductions

    frac = gst_rate / (1 + gst_rate) if gst_rate else 0
    gst_on_sales = revenue * frac
    gst_credits = (cogs + shipping_out + expenses_total) * frac

    return {
        "start": start_date, "end": end_date,
        "revenue": round(revenue, 2),
        "cogs": round(cogs, 2),
        "gross_profit": round(gross_profit, 2),
        "shipping_out": round(shipping_out, 2),
        "expenses_total": round(expenses_total, 2),
        "expenses_by_cat": [{"category": k, "total": round(v, 2)}
                            for k, v in sorted(by_cat.items(), key=lambda x: -x[1])],
        "total_deductions": round(total_deductions, 2),
        "net_profit": round(net_profit, 2),
        "sales_count": len(sales),
        "units_sold": units_sold,
        "revenue_by_platform": [{"platform": k, "total": round(v, 2)}
                                for k, v in sorted(by_platform.items(), key=lambda x: -x[1])],
        "gst": {
            "rate": gst_rate,
            "gst_on_sales": round(gst_on_sales, 2),
            "gst_credits": round(gst_credits, 2),
            "net_gst": round(gst_on_sales - gst_credits, 2),
        },
    }


@router.get("/tax")
def tax_report(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    fy: Optional[int] = Query(None, description="AU financial-year start year, e.g. 2025 = FY2025/26"),
    start: Optional[str] = None,
    end: Optional[str] = None,
):
    s, e = _resolve_range(fy, start, end)
    return _tax_report(db, s, e, uid=uid)


@router.get("/summary")
def monthly_summary(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$", description="YYYY-MM; defaults to the current month"),
):
    """One month at a glance — sales, profit, expenses, and stock that came in."""
    ym = month or datetime.datetime.now(datetime.timezone.utc).date().isoformat()[:7]
    start, end = f"{ym}-01", f"{ym}-31"

    sales = db.execute(
        owned(select(Sale), Sale, uid).where(Sale.status == "completed",
                           Sale.sale_date >= start, Sale.sale_date <= end)
    ).scalars().all()
    expenses = db.execute(
        owned(select(Expense), Expense, uid).where(Expense.expense_date >= start, Expense.expense_date <= end)
    ).scalars().all()
    orders_in = db.execute(
        owned(select(Order), Order, uid).where(Order.status == "delivered",
                            Order.order_date >= start, Order.order_date <= end)
    ).scalars().all()

    revenue = sum((s.sale_price or 0) * (s.quantity_sold or 0) for s in sales)
    cogs = sum((s.cost_price or 0) * (s.quantity_sold or 0) for s in sales)
    shipping = sum(s.shipping_cost or 0 for s in sales)
    expenses_total = sum(e.amount or 0 for e in expenses)
    by_cat = defaultdict(float)
    for e in expenses:
        by_cat[e.category or "Uncategorised"] += e.amount or 0

    return {
        "month": ym,
        "revenue": round(revenue, 2),
        "cogs": round(cogs, 2),
        "shipping_out": round(shipping, 2),
        "profit": round(revenue - cogs - shipping - expenses_total, 2),
        "gross_profit": round(revenue - cogs, 2),
        "expenses_total": round(expenses_total, 2),
        "expenses_by_cat": [{"category": k, "total": round(v, 2)}
                            for k, v in sorted(by_cat.items(), key=lambda x: -x[1])],
        "sales_count": len(sales),
        "units_sold": sum(s.quantity_sold or 0 for s in sales),
        "inventory_in": round(sum(o.amount or 0 for o in orders_in), 2),
        "inventory_in_units": sum(o.quantity or 0 for o in orders_in),
    }


@router.get("/tax.csv")
def tax_report_csv(
    db: Session = Depends(get_db),
    uid: Optional[int] = Depends(current_user_id),
    fy: Optional[int] = Query(None),
    start: Optional[str] = None,
    end: Optional[str] = None,
):
    s, e = _resolve_range(fy, start, end)
    r = _tax_report(db, s, e, uid=uid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Margin Mate — Tax Report", f"{r['start']} to {r['end']}"])
    w.writerow([])
    w.writerow(["Profit & Loss", "AUD"])
    w.writerow(["Revenue", r["revenue"]])
    w.writerow(["Cost of goods sold", r["cogs"]])
    w.writerow(["Gross profit", r["gross_profit"]])
    w.writerow(["Postage & shipping", r["shipping_out"]])
    w.writerow(["Operating expenses", r["expenses_total"]])
    w.writerow(["Net profit", r["net_profit"]])
    w.writerow([])
    w.writerow(["Sales count", r["sales_count"]])
    w.writerow(["Units sold", r["units_sold"]])
    w.writerow([])
    w.writerow(["Expenses by category"])
    for row in r["expenses_by_cat"]:
        w.writerow([row["category"], row["total"]])
    w.writerow([])
    w.writerow(["Revenue by platform"])
    for row in r["revenue_by_platform"]:
        w.writerow([row["platform"], row["total"]])
    w.writerow([])
    w.writerow(["GST estimate (10% inclusive — confirm with your accountant)"])
    w.writerow(["GST on sales", r["gst"]["gst_on_sales"]])
    w.writerow(["GST credits", r["gst"]["gst_credits"]])
    w.writerow(["Net GST", r["gst"]["net_gst"]])
    buf.seek(0)
    fname = f"margin-mate-tax-{r['start']}-to-{r['end']}.csv"
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})
