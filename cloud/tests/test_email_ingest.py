"""Cloud email ingestion — the _CloudDB adapter must mirror database.py's semantics."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base, get_db
from cloud.email_ingest import _CloudDB
from cloud.main import app
from cloud.models import Order, ParseFailure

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


def _order(**kw):
    base = {"merchant": "Kmart", "order_number": "620-1", "status": "confirmed",
            "amount": 79.0, "order_date": "2026-07-01", "email_uid": "Kmart:100"}
    base.update(kw)
    return base


# ── save_order_record ────────────────────────────────────────────────────────

def test_save_dedupes_by_email_uid(session):
    db = _CloudDB(session)
    assert db.save_order_record(_order(), []) is not None
    assert db.save_order_record(_order(), []) is None          # same email again


def test_save_upgrades_status_and_backfills(session):
    db = _CloudDB(session)
    db.save_order_record(_order(item_description=None), [{"name": "Booster Bundle", "sku": "437", "quantity": 2}])
    # shipping email: new uid, same order number, better status, adds tracking
    db.save_order_record(_order(email_uid="Kmart:101", status="shipped",
                                tracking_number="GP123", carrier="GoPeople",
                                item_description="Booster Bundle x2"), [])
    rows = session.query(Order).all()
    assert len(rows) == 1
    o = rows[0]
    assert o.status == "shipped" and o.tracking_number == "GP123"
    assert o.item_description == "Booster Bundle x2"           # backfilled
    assert len(o.items) == 1                                   # items not wiped by itemless email


def test_save_never_downgrades_status(session):
    db = _CloudDB(session)
    db.save_order_record(_order(status="delivered"), [])
    db.save_order_record(_order(email_uid="Kmart:102", status="confirmed"), [])
    assert session.query(Order).one().status == "delivered"


# ── upsert_order_by_uid (legacy parsers) ─────────────────────────────────────

def test_upsert_by_uid(session):
    db = _CloudDB(session)
    assert db.upsert_order_by_uid(_order()) is True
    assert db.upsert_order_by_uid(_order()) is False           # duplicate uid
    assert db.upsert_order_by_uid(_order(email_uid="Kmart:103", status="shipped",
                                         tracking_number="T1")) is True
    assert session.query(Order).one().status == "shipped"


# ── backfills + review queue + product cache ─────────────────────────────────

def test_fills_and_failures_and_cache(session):
    db = _CloudDB(session)
    db.save_order_record(_order(item_description=None, order_date=None), [])
    assert db.fill_missing_items("Kmart:100", item_description="Mega Bundle", order_date="2026-07-02")
    o = session.query(Order).one()
    assert o.item_description == "Mega Bundle" and o.order_date == "2026-07-02"

    assert db.fill_missing_tracking("Kmart:100", "AP99", "AusPost", "https://t/AP99")
    assert session.query(Order).one().carrier == "AusPost"

    db.record_parse_failure("BigW:7", "BigW", "Your order", "noreply@bigw.com.au",
                            "2026-07-01", ["no order number"])
    db.record_parse_failure("BigW:7", "BigW", "Your order", "noreply@bigw.com.au",
                            "2026-07-01", ["no order number"])   # idempotent
    assert session.query(ParseFailure).count() == 1

    db.cache_product("kmart", "43756032", "Pokemon Booster Bundle")
    assert db.get_cached_product("kmart", "43756032") == "Pokemon Booster Bundle"


# ── endpoints ────────────────────────────────────────────────────────────────

def test_job_requires_imap_config(client, monkeypatch):
    for k in ("IMAP_USERNAME", "IMAP_PASSWORD", "IMAP_ACCOUNTS"):
        monkeypatch.delenv(k, raising=False)
    r = client.post("/jobs/email", headers=H)
    assert r.status_code == 400
    assert "inbox" in r.json()["detail"].lower()


def test_job_runs_checker(client, monkeypatch):
    import cloud.email_ingest as ei

    def fake_run(session, days=None, uid=None, allow_env_fallback=False):
        return {"processed": 7}

    monkeypatch.setattr(ei, "run_email_check", fake_run)
    r = client.post("/jobs/email?days=3", headers=H)
    assert r.status_code == 200 and r.json() == {"processed": 7}


def test_review_endpoints(client, session):
    db = _CloudDB(session)
    db.record_parse_failure("Amz:9", "Amazon", "Order?", "x@amazon.com", "2026-07-01", ["weird"])
    lst = client.get("/review", headers=H).json()
    assert lst[0]["merchant_guess"] == "Amazon"
    fid = lst[0]["id"]
    assert client.post(f"/review/{fid}/resolve", headers=H).json()["resolved"] is True
    assert client.get("/review", headers=H).json() == []
