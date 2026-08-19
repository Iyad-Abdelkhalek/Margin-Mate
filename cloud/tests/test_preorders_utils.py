"""Preorders (incl. arrive→inventory), monthly summary, and utilities endpoints."""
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


# ── Preorders ────────────────────────────────────────────────────────────────

def test_preorder_crud(client):
    r = client.post("/preorders", json={"product_name": "Phantasmal Flames Booster Box",
                                        "supplier": "EB Games", "quantity": 2,
                                        "unit_cost": 240, "expected_date": "2026-08-01"}, headers=H)
    assert r.status_code == 201
    pid = r.json()["id"]

    r = client.patch(f"/preorders/{pid}", json={"quantity": 3}, headers=H)
    assert r.json()["quantity"] == 3

    assert len(client.get("/preorders?status=pending", headers=H).json()) == 1
    assert client.delete(f"/preorders/{pid}", headers=H).json()["deleted"] is True


def test_arrive_creates_inventory(client):
    pid = client.post("/preorders", json={"product_name": "New Line ETB", "quantity": 4,
                                          "unit_cost": 55}, headers=H).json()["id"]
    r = client.post(f"/preorders/{pid}/arrive", headers=H)
    assert r.status_code == 200
    assert r.json()["status"] == "arrived" and r.json()["amount_paid"] == 220.0

    inv = client.get("/inventory", headers=H).json()
    assert inv[0]["product_name"] == "New Line ETB"
    assert inv[0]["quantity"] == 4 and inv[0]["cost_price"] == 55.0

    # double-arrive is rejected
    assert client.post(f"/preorders/{pid}/arrive", headers=H).status_code == 409


def test_arrive_merges_with_weighted_average_cost(client):
    client.post("/inventory", json={"product_name": "Merge ETB", "quantity": 2,
                                    "cost_price": 100}, headers=H)
    pid = client.post("/preorders", json={"product_name": "Merge ETB", "quantity": 2,
                                          "unit_cost": 50}, headers=H).json()["id"]
    client.post(f"/preorders/{pid}/arrive", headers=H)

    item = client.get("/inventory", headers=H).json()[0]
    assert item["quantity"] == 4
    assert item["cost_price"] == 75.0     # (100*2 + 50*2) / 4


# ── Monthly summary ──────────────────────────────────────────────────────────

def test_monthly_summary(client):
    client.post("/sales", json={"product_name": "A", "quantity_sold": 2, "sale_price": 100,
                                "cost_price": 20, "sale_date": "2026-05-10",
                                "shipping_cost": 8}, headers=H)
    client.post("/expenses", json={"description": "Tape", "amount": 12,
                                   "category": "Packaging", "expense_date": "2026-05-20"}, headers=H)
    client.post("/orders", json={"merchant": "Kmart", "order_number": "K9", "status": "delivered",
                                 "amount": 79, "order_date": "2026-05-05", "quantity": 1}, headers=H)

    s = client.get("/reports/summary?month=2026-05", headers=H).json()
    assert s["revenue"] == 100.0 and s["cogs"] == 40.0
    assert s["profit"] == 100 - 40 - 8 - 12
    assert s["inventory_in"] == 79.0 and s["inventory_in_units"] == 1
    assert s["expenses_by_cat"][0]["category"] == "Packaging"

    empty = client.get("/reports/summary?month=2026-01", headers=H).json()
    assert empty["revenue"] == 0 and empty["sales_count"] == 0


# ── Utilities ────────────────────────────────────────────────────────────────

def test_kmart_stock_passthrough(client, monkeypatch):
    import kmart_stock

    def fake_check(sku, region):
        return {"ok": True, "sku": sku, "region": region, "home_delivery": 42,
                "pool": "National", "states": []}

    monkeypatch.setattr(kmart_stock, "check_stock", fake_check)
    r = client.get("/utilities/kmart-stock?sku=43756032&region=VIC", headers=H)
    assert r.status_code == 200
    assert r.json()["home_delivery"] == 42 and r.json()["region"] == "VIC"


def test_kmart_stock_error_becomes_502(client, monkeypatch):
    import kmart_stock

    def boom(sku, region):
        raise RuntimeError("Kmart returned HTTP 403")

    monkeypatch.setattr(kmart_stock, "check_stock", boom)
    r = client.get("/utilities/kmart-stock?sku=43756032", headers=H)
    assert r.status_code == 502
