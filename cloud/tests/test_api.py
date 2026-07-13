"""Cloud API contract tests — auth, orders CRUD/query, tracking, product cache.
Runs against a per-test SQLite via a get_db dependency override."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"   # keep import-time engine ephemeral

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


def _new_order(client, **kw):
    body = {"merchant": "Target", "order_number": "T1", "status": "confirmed",
            "amount": 30, "items": [{"name": "Booster Bundle", "sku": "43756032", "quantity": 10}]}
    body.update(kw)
    return client.post("/orders", json=body, headers=H)


# ── Auth ─────────────────────────────────────────────────────────────────────

def test_requires_api_key(client):
    assert client.get("/orders").status_code == 401
    assert client.get("/orders", headers=H).status_code == 200


def test_health_is_open(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


# ── Orders CRUD + query ──────────────────────────────────────────────────────

def test_create_and_get_order_with_items(client):
    r = _new_order(client)
    assert r.status_code == 201
    oid = r.json()["id"]
    got = client.get(f"/orders/{oid}", headers=H).json()
    assert got["merchant"] == "Target"
    assert got["items"][0]["sku"] == "43756032" and got["items"][0]["quantity"] == 10


def test_list_filters(client):
    _new_order(client, merchant="Target", status="shipped", tracking_number=None)
    _new_order(client, merchant="Kmart", status="delivered", order_number="K1")
    assert len(client.get("/orders", headers=H).json()) == 2
    assert len(client.get("/orders?merchant=Kmart", headers=H).json()) == 1
    # needs_attention = shipped with no tracking
    na = client.get("/orders?needs_attention=true", headers=H).json()
    assert len(na) == 1 and na[0]["merchant"] == "Target"


def test_patch_and_delete(client):
    oid = _new_order(client).json()["id"]
    up = client.patch(f"/orders/{oid}", json={"status": "shipped", "tracking_number": "GPS01"}, headers=H)
    assert up.json()["status"] == "shipped" and up.json()["tracking_number"] == "GPS01"
    assert client.delete(f"/orders/{oid}", headers=H).json()["deleted"] is True
    assert client.get(f"/orders/{oid}", headers=H).status_code == 404


# ── Tracking ─────────────────────────────────────────────────────────────────

def test_upsert_tracking_advances_delivered(client):
    oid = _new_order(client, status="shipped").json()["id"]
    r = client.put(f"/orders/{oid}/tracking",
                   json={"tracking_number": "GPS00000001", "carrier": "GoPeople",
                         "status": "delivered", "events": [{"d": "x"}]}, headers=H)
    assert r.status_code == 200 and r.json()["carrier"] == "GoPeople"
    # delivered status propagated to the order
    assert client.get(f"/orders/{oid}", headers=H).json()["status"] == "delivered"
    # timeline attaches the snapshot
    tl = client.get("/tracking", headers=H).json()
    assert tl[0]["tracking"]["tracking_number"] == "GPS00000001"


# ── Shared product cache ─────────────────────────────────────────────────────

def test_product_cache_upsert_resolve_list(client):
    client.post("/product-cache", json={"retailer": "Kmart", "sku": "43756032",
                                        "product_name": "Pokemon TCG Mega Evolution"}, headers=H)
    got = client.get("/product-cache/Kmart/43756032", headers=H)
    assert got.status_code == 200 and got.json()["product_name"].startswith("Pokemon")
    assert client.get("/product-cache/Kmart/nope", headers=H).status_code == 404
    assert any(i["sku"] == "43756032" for i in client.get("/product-cache?search=Mega", headers=H).json())


# ── eBay listings ────────────────────────────────────────────────────────────

def test_ebay_listings_crud(client):
    r = client.post("/listings", json={"sku": "43756032", "title": "Pokemon Booster",
                                       "price": 89.95, "status": "published", "offer_id": "OF1"}, headers=H)
    assert r.status_code == 201
    lid = r.json()["id"]
    assert client.get(f"/listings/{lid}", headers=H).json()["sku"] == "43756032"
    assert len(client.get("/listings?status=published", headers=H).json()) == 1
    assert len(client.get("/listings?status=draft", headers=H).json()) == 0
    assert client.patch(f"/listings/{lid}", json={"status": "ended"}, headers=H).json()["status"] == "ended"
    assert client.delete(f"/listings/{lid}", headers=H).json()["deleted"] is True
    assert client.get(f"/listings/{lid}", headers=H).status_code == 404
