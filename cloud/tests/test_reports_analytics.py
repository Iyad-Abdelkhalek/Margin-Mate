"""Tax report + analytics endpoints — numbers must match the app's semantics."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base, get_db
from cloud.main import app

H = {"X-API-Key": "dev-key"}


@pytest.fixture
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}",
                           connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, future=True)

    def _override():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed(client):
    """2 sales inside FY2025/26 (one via inventory, one manual) + 1 expense."""
    iid = client.post("/inventory", json={"product_name": "ETB", "quantity": 3,
                                          "cost_price": 60, "sale_price": 110},
                      headers=H).json()["id"]
    client.post(f"/inventory/{iid}/sell",
                json={"quantity_sold": 1, "sale_price": 110, "shipping_cost": 10,
                      "sale_date": "2025-08-15", "platform": "eBay"}, headers=H)
    client.post("/sales", json={"product_name": "Promo card", "quantity_sold": 2,
                                "sale_price": 60, "cost_price": 5,
                                "sale_date": "2026-02-01", "platform": "Facebook"}, headers=H)
    client.post("/expenses", json={"description": "Mailers", "amount": 22,
                                   "category": "Packaging", "expense_date": "2025-09-01"},
                headers=H)
    return iid


# ── Tax report ───────────────────────────────────────────────────────────────

def test_tax_report_numbers(client):
    _seed(client)
    r = client.get("/reports/tax?fy=2025", headers=H)
    assert r.status_code == 200
    rep = r.json()
    # revenue = 110 + 60; cogs = 60 + 2*5; shipping 10; expenses 22
    assert rep["revenue"] == 170.0
    assert rep["cogs"] == 70.0
    assert rep["gross_profit"] == 100.0
    assert rep["net_profit"] == 100.0 - 10 - 22
    assert rep["sales_count"] == 2 and rep["units_sold"] == 3
    assert rep["expenses_by_cat"][0] == {"category": "Packaging", "total": 22.0}
    assert {p["platform"] for p in rep["revenue_by_platform"]} == {"eBay", "Facebook"}
    # GST at 10% inclusive
    assert rep["gst"]["gst_on_sales"] == round(170 / 11, 2)


def test_tax_report_excludes_out_of_range(client):
    _seed(client)
    rep = client.get("/reports/tax?start=2026-01-01&end=2026-06-30", headers=H).json()
    assert rep["revenue"] == 60.0 and rep["sales_count"] == 1


def test_financial_years_and_csv(client):
    _seed(client)
    fys = client.get("/reports/financial-years", headers=H).json()
    assert any(y["fy_start_year"] == 2025 for y in fys)

    r = client.get("/reports/tax.csv?fy=2025", headers=H)
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "Net profit" in r.text and "170.0" in r.text


# ── Analytics ────────────────────────────────────────────────────────────────

def test_profit_analytics_shape_and_totals(client):
    _seed(client)
    a = client.get("/analytics/profit?today=2026-02-10", headers=H).json()
    # ETB profit: (110-60)*1 - 10 = 40; Promo: (30-5)*2 - 0 = 50
    assert a["totals"]["profit"] == 90.0
    assert a["totals"]["units_sold"] == 3
    assert a["best"][0]["name"] == "Promo card"
    assert len(a["trend"]) == 6
    assert a["trend"][-1]["month"] == "2026-02"
    assert a["trend"][-1]["profit"] == 50.0


def test_inventory_intelligence(client):
    _seed(client)   # leaves 2 ETB in stock @60 cost / 110 retail
    inv = client.get("/analytics/inventory?low_stock_threshold=3", headers=H).json()
    assert inv["valuation"]["units"] == 2
    assert inv["valuation"]["cost_value"] == 120.0
    assert inv["valuation"]["potential_profit"] == 100.0
    assert inv["low_stock"][0]["name"] == "ETB"
    assert sum(b["value"] for b in inv["age_buckets"]) == 120.0
