"""Multi-tenant isolation — the core guarantee that one user can never see or
touch another's data, plus owner orphan-adoption on first login."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["MM_ADMIN_WHOP_USER_ID"] = "whop_owner"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base, get_db
from cloud.main import app
from cloud.models import Order

KEY = {"X-API-Key": "dev-key"}


@pytest.fixture
def env(tmp_path):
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
    yield TestClient(app), TestSession
    app.dependency_overrides.clear()


def _hdr(uid):
    return {"X-API-Key": "dev-key", "X-User-Id": str(uid)}


# ── Isolation ────────────────────────────────────────────────────────────────

def test_users_cannot_see_each_others_data(env):
    client, _ = env
    a = client.post("/orders", json={"merchant": "Kmart", "order_number": "A1", "amount": 50},
                    headers=_hdr(1)).json()
    client.post("/orders", json={"merchant": "Target", "order_number": "B1", "amount": 90},
                headers=_hdr(2))

    a_list = client.get("/orders", headers=_hdr(1)).json()
    b_list = client.get("/orders", headers=_hdr(2)).json()
    assert [o["order_number"] for o in a_list] == ["A1"]
    assert [o["order_number"] for o in b_list] == ["B1"]

    # user 2 cannot read, edit or delete user 1's order — 404, not another's row
    assert client.get(f"/orders/{a['id']}", headers=_hdr(2)).status_code == 404
    assert client.patch(f"/orders/{a['id']}", json={"status": "cancelled"}, headers=_hdr(2)).status_code == 404
    assert client.delete(f"/orders/{a['id']}", headers=_hdr(2)).status_code == 404
    # owner still intact
    assert client.get(f"/orders/{a['id']}", headers=_hdr(1)).json()["status"] != "cancelled"


def test_scoping_spans_every_surface(env):
    client, _ = env
    # user 1 seeds one of everything
    client.post("/inventory", json={"product_name": "A widget", "quantity": 2, "cost_price": 10}, headers=_hdr(1))
    client.post("/sales", json={"product_name": "A sale", "quantity_sold": 1, "sale_price": 40}, headers=_hdr(1))
    client.post("/expenses", json={"description": "A cost", "amount": 5}, headers=_hdr(1))
    client.post("/preorders", json={"product_name": "A pre", "quantity": 1, "unit_cost": 3}, headers=_hdr(1))
    client.post("/listings", json={"sku": "A-SKU", "title": "A", "price": 9}, headers=_hdr(1))

    for path in ("/inventory", "/sales", "/expenses", "/preorders", "/listings"):
        assert len(client.get(path, headers=_hdr(1)).json()) == 1, path
        assert client.get(path, headers=_hdr(2)).json() == [], path

    # analytics + reports only count the owner's data
    assert client.get("/analytics/inventory", headers=_hdr(2)).json()["valuation"]["units"] == 0
    assert client.get("/reports/tax", headers=_hdr(2)).json()["revenue"] == 0
    assert client.get("/reports/tax", headers=_hdr(1)).json()["revenue"] == 40.0


def test_sell_is_scoped(env):
    client, _ = env
    iid = client.post("/inventory", json={"product_name": "Owned", "quantity": 3, "cost_price": 10},
                      headers=_hdr(1)).json()["id"]
    # a different user can't sell someone else's stock
    assert client.post(f"/inventory/{iid}/sell", json={"quantity_sold": 1, "sale_price": 20},
                       headers=_hdr(2)).status_code == 404
    assert client.post(f"/inventory/{iid}/sell", json={"quantity_sold": 1, "sale_price": 20},
                       headers=_hdr(1)).status_code == 201


# ── Owner adoption via /auth/sync ────────────────────────────────────────────

def test_owner_adopts_legacy_null_data(env):
    client, TestSession = env
    # simulate pre-existing single-user data (user_id NULL)
    s = TestSession()
    s.add_all([Order(merchant="Kmart", order_number="OLD1", amount=10),
               Order(merchant="Target", order_number="OLD2", amount=20)])
    s.commit(); s.close()

    # a normal customer signs in — sees none of it
    cust = client.post("/auth/sync", json={"whop_user_id": "whop_cust"}, headers=KEY).json()
    assert cust["is_admin"] is False and cust["adopted"] == 0
    assert client.get("/orders", headers=_hdr(cust["user_id"])).json() == []

    # the owner signs in — adopts the 2 orphan orders
    owner = client.post("/auth/sync",
                        json={"whop_user_id": "whop_owner", "whop_username": "iyad"},
                        headers=KEY).json()
    assert owner["is_admin"] is True and owner["adopted"] == 2
    owned = client.get("/orders", headers=_hdr(owner["user_id"])).json()
    assert {o["order_number"] for o in owned} == {"OLD1", "OLD2"}

    # re-sync is idempotent (nothing left to adopt)
    again = client.post("/auth/sync", json={"whop_user_id": "whop_owner"}, headers=KEY).json()
    assert again["adopted"] == 0 and again["user_id"] == owner["user_id"]


def test_email_ebay_and_catalog_scope_per_owner(env, monkeypatch):
    client, _ = env
    cust = client.post("/auth/sync", json={"whop_user_id": "whop_cust"}, headers=KEY).json()
    # a customer runs email ingestion on their OWN inbox — with none connected they
    # get a clear 400 (never a 403, and never the owner's mailbox)
    r = client.post("/jobs/email", headers=_hdr(cust["user_id"]))
    assert r.status_code == 400 and "inbox" in r.json()["detail"].lower()
    # catalog sync stays owner-only (shared cache the team manages)
    assert client.post("/jobs/catalog-sync", headers=_hdr(cust["user_id"])).status_code == 403
    # customer publishing a listing hits "not connected", never the owner's eBay
    lid = client.post("/listings", json={"sku": "X", "title": "X", "price": 5},
                      headers=_hdr(cust["user_id"])).json()["id"]
    r = client.post(f"/listings/{lid}/publish", headers=_hdr(cust["user_id"]))
    assert r.status_code == 502 and "not connected" in r.json()["detail"]
