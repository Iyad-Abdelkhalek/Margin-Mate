"""Inventory CRUD + sell flow, sales ledger, expenses — cloud API contract tests."""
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


def _new_item(client, **kw):
    body = {"product_name": "Booster Bundle", "sku": "43756032", "retailer": "Kmart",
            "quantity": 5, "cost_price": 40.0, "sale_price": 75.0}
    body.update(kw)
    return client.post("/inventory", json=body, headers=H)


# ── Inventory CRUD ───────────────────────────────────────────────────────────

def test_inventory_crud(client):
    r = _new_item(client)
    assert r.status_code == 201
    iid = r.json()["id"]

    assert client.get("/inventory", headers=H).json()[0]["product_name"] == "Booster Bundle"

    r = client.patch(f"/inventory/{iid}", json={"quantity": 8, "notes": "restocked"}, headers=H)
    assert r.json()["quantity"] == 8 and r.json()["notes"] == "restocked"

    assert client.delete(f"/inventory/{iid}", headers=H).json()["deleted"] is True
    assert client.get(f"/inventory/{iid}", headers=H).status_code == 404


def test_inventory_filters(client):
    _new_item(client)
    _new_item(client, product_name="Empty Line", quantity=0, sku="X")
    assert len(client.get("/inventory", headers=H).json()) == 2
    assert len(client.get("/inventory?in_stock=true", headers=H).json()) == 1
    assert len(client.get("/inventory?q=booster", headers=H).json()) == 1


def test_inventory_requires_key(client):
    assert client.get("/inventory").status_code == 401


# ── Sell flow ────────────────────────────────────────────────────────────────

def test_sell_decrements_stock_and_records_unit_price(client):
    iid = _new_item(client).json()["id"]
    r = client.post(f"/inventory/{iid}/sell",
                    json={"quantity_sold": 2, "sale_price": 160.0, "platform": "eBay",
                          "shipping_cost": 10.0, "sale_date": "2026-07-01"}, headers=H)
    assert r.status_code == 201
    sale = r.json()
    assert sale["sale_price"] == 80.0            # total / qty
    assert sale["cost_price"] == 40.0            # from the item
    assert sale["status"] == "completed"

    assert client.get(f"/inventory/{iid}", headers=H).json()["quantity"] == 3
    assert len(client.get("/sales", headers=H).json()) == 1


def test_sell_rejects_overselling(client):
    iid = _new_item(client, quantity=1).json()["id"]
    r = client.post(f"/inventory/{iid}/sell",
                    json={"quantity_sold": 2, "sale_price": 100}, headers=H)
    assert r.status_code == 409
    assert "in stock" in r.json()["detail"]


# ── Sales ledger ─────────────────────────────────────────────────────────────

def test_manual_sale_and_delete_restocks(client):
    r = client.post("/sales", json={"product_name": "Loose card", "quantity_sold": 1,
                                    "sale_price": 25, "cost_price": 5}, headers=H)
    assert r.status_code == 201 and r.json()["inventory_id"] is None

    iid = _new_item(client, quantity=4).json()["id"]
    sid = client.post(f"/inventory/{iid}/sell",
                      json={"quantity_sold": 3, "sale_price": 210}, headers=H).json()["id"]
    assert client.get(f"/inventory/{iid}", headers=H).json()["quantity"] == 1

    client.delete(f"/sales/{sid}", headers=H)     # restock=True default
    assert client.get(f"/inventory/{iid}", headers=H).json()["quantity"] == 4


# ── Expenses ─────────────────────────────────────────────────────────────────

def test_expenses_crud(client):
    r = client.post("/expenses", json={"description": "Bubble wrap", "amount": 12.5,
                                       "category": "Packaging", "expense_date": "2026-07-02"},
                    headers=H)
    assert r.status_code == 201
    eid = r.json()["id"]

    r = client.patch(f"/expenses/{eid}", json={"amount": 14.0}, headers=H)
    assert r.json()["amount"] == 14.0

    assert len(client.get("/expenses?category=Packaging", headers=H).json()) == 1
    assert client.delete(f"/expenses/{eid}", headers=H).json()["deleted"] is True
