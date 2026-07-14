"""FIFO cost lots, presale fulfilment, encrypted secrets, and eBay publish flow."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["MM_SECRET_KEY"] = "test-secret-key"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base, get_db
from cloud.main import app
from cloud.models import Setting
from cloud.secrets import get_secret, set_secret

H = {"X-API-Key": "dev-key"}


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}",
                           connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, future=True)
    s = TestSession()
    yield s
    s.close()


@pytest.fixture
def client(session):
    def _override():
        yield session

    app.dependency_overrides[get_db] = _override
    yield TestClient(app)
    app.dependency_overrides.clear()


# ── FIFO cost lots ───────────────────────────────────────────────────────────

def test_fifo_consumes_oldest_batch_first(client):
    # opening lot: 2 @ $100
    iid = client.post("/inventory", json={"product_name": "FIFO ETB", "quantity": 2,
                                          "cost_price": 100}, headers=H).json()["id"]
    # second lot lands via preorder: 2 @ $50
    pid = client.post("/preorders", json={"product_name": "FIFO ETB", "quantity": 2,
                                          "unit_cost": 50}, headers=H).json()["id"]
    client.post(f"/preorders/{pid}/arrive", headers=H)

    # selling 3 must cost 2×100 + 1×50 = $250 → $83.3333/unit, NOT the blended avg
    sale = client.post(f"/inventory/{iid}/sell",
                       json={"quantity_sold": 3, "sale_price": 300}, headers=H).json()
    assert sale["cost_price"] == round(250 / 3, 4)

    # the last unit comes from the $50 lot
    sale2 = client.post(f"/inventory/{iid}/sell",
                        json={"quantity_sold": 1, "sale_price": 100}, headers=H).json()
    assert sale2["cost_price"] == 50.0


def test_fifo_falls_back_to_item_cost_when_lots_run_dry(client):
    iid = client.post("/inventory", json={"product_name": "No-lot line", "quantity": 0,
                                          "cost_price": 30}, headers=H).json()["id"]
    # raise quantity via PATCH (no batch recorded — legacy/manual edit)
    client.patch(f"/inventory/{iid}", json={"quantity": 2}, headers=H)
    sale = client.post(f"/inventory/{iid}/sell",
                       json={"quantity_sold": 2, "sale_price": 100}, headers=H).json()
    assert sale["cost_price"] == 30.0


# ── Presale + fulfil ─────────────────────────────────────────────────────────

def test_presale_does_not_touch_stock_until_fulfilled(client):
    iid = client.post("/inventory", json={"product_name": "Presale ETB", "quantity": 1,
                                          "cost_price": 80}, headers=H).json()["id"]
    sale = client.post(f"/inventory/{iid}/sell",
                       json={"quantity_sold": 1, "sale_price": 150, "presale": True},
                       headers=H).json()
    assert sale["status"] == "presale"
    assert client.get(f"/inventory/{iid}", headers=H).json()["quantity"] == 1  # untouched

    done = client.post(f"/sales/{sale['id']}/fulfill?shipping_cost=9", headers=H).json()
    assert done["status"] == "completed" and done["shipping_cost"] == 9.0
    assert client.get(f"/inventory/{iid}", headers=H).json()["quantity"] == 0

    # can't fulfil twice
    assert client.post(f"/sales/{sale['id']}/fulfill", headers=H).status_code == 404


def test_fulfil_auto_arrives_linked_preorder(client):
    pid = client.post("/preorders", json={"product_name": "Presold Box", "quantity": 2,
                                          "unit_cost": 200}, headers=H).json()["id"]
    sale = client.post("/sales", json={"product_name": "Presold Box", "quantity_sold": 1,
                                       "sale_price": 350, "presale": True,
                                       "preorder_id": pid}, headers=H).json()
    assert sale["status"] == "presale" and sale["cost_price"] == 200.0  # from preorder

    client.post(f"/sales/{sale['id']}/fulfill", headers=H)
    # preorder arrived, inventory created with 2, then 1 consumed
    assert client.get("/preorders?status=arrived", headers=H).json()[0]["id"] == pid
    inv = client.get("/inventory?q=Presold", headers=H).json()[0]
    assert inv["quantity"] == 1


def test_presale_oversell_blocked_at_fulfil_not_sale(client):
    iid = client.post("/inventory", json={"product_name": "Tight stock", "quantity": 1,
                                          "cost_price": 10}, headers=H).json()["id"]
    sale = client.post(f"/inventory/{iid}/sell",
                       json={"quantity_sold": 3, "sale_price": 90, "presale": True},
                       headers=H).json()
    assert sale["status"] == "presale"                       # allowed pre-stock
    r = client.post(f"/sales/{sale['id']}/fulfill", headers=H)
    assert r.status_code == 409 and "in stock" in r.json()["detail"]


# ── Encrypted secrets ────────────────────────────────────────────────────────

def test_secrets_encrypted_at_rest(session):
    set_secret(session, "ebay", {"client_id": "abc", "refresh_token": "tok-123"})
    raw = session.get(Setting, "ebay").value
    assert "tok-123" not in raw and "abc" not in raw          # ciphertext only
    assert get_secret(session, "ebay")["refresh_token"] == "tok-123"


def test_secrets_require_key(session, monkeypatch):
    monkeypatch.delenv("MM_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="MM_SECRET_KEY"):
        set_secret(session, "x", {"a": 1})


# ── eBay publish/end (eBay API mocked) ───────────────────────────────────────

@pytest.fixture
def ebay_ready(session, monkeypatch):
    import ebay_listing

    set_secret(session, "ebay", {
        "client_id": "cid", "client_secret": "cs", "access_token": "at",
        "refresh_token": "rt", "environment": "sandbox", "location_postcode": "3000",
    })
    monkeypatch.setattr(ebay_listing, "ensure_location", lambda t, e, p, **kw: "LOC1")
    monkeypatch.setattr(ebay_listing, "publish_listing",
                        lambda t, e, listing, loc: {"offer_id": "OF1", "listing_id": "L99"})
    monkeypatch.setattr(ebay_listing, "end_listing", lambda t, e, offer_id: None)
    return ebay_listing


def test_publish_updates_row(client, ebay_ready):
    lid = client.post("/listings", json={"sku": "SKU1", "title": "ETB", "price": 89.0,
                                         "quantity": 1}, headers=H).json()["id"]
    r = client.post(f"/listings/{lid}/publish", headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "published"
    assert body["offer_id"] == "OF1" and body["ebay_listing_id"] == "L99"

    r = client.post(f"/listings/{lid}/end", headers=H)
    assert r.json()["status"] == "ended"


def test_publish_error_marks_listing(client, ebay_ready, monkeypatch):
    import ebay_listing

    def boom(t, e, listing, loc):
        raise ebay_listing.EbayListingError(None, "Category required")

    monkeypatch.setattr(ebay_listing, "publish_listing", boom)
    lid = client.post("/listings", json={"sku": "SKU2", "title": "X", "price": 5,
                                         "quantity": 1}, headers=H).json()["id"]
    r = client.post(f"/listings/{lid}/publish", headers=H)
    assert r.status_code == 502
    got = client.get(f"/listings/{lid}", headers=H).json()
    assert got["status"] == "error" and "Category required" in got["error"]


def test_publish_without_config_fails_cleanly(client, monkeypatch):
    monkeypatch.delenv("EBAY_CONFIG", raising=False)
    lid = client.post("/listings", json={"sku": "SKU3", "title": "Y", "price": 5,
                                         "quantity": 1}, headers=H).json()["id"]
    r = client.post(f"/listings/{lid}/publish", headers=H)
    assert r.status_code == 502 and "not connected" in r.json()["detail"]
