"""Per-user settings — encrypted IMAP/Kmart storage, masked reads, isolation, and
that a connected inbox feeds email ingestion (while an unconnected user can't be
fed anyone else's mailbox)."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ.setdefault("MM_SECRET_KEY", "test-secret-key-for-settings-store")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base, get_db
from cloud.email_ingest import _config_for_user
from cloud.main import app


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


def test_email_settings_roundtrip_never_returns_password(env):
    client, _ = env
    r = client.put("/settings", json={"email": {
        "host": "imap.gmail.com", "username": "me@gmail.com",
        "password": "app-specific-pw", "scan_days_back": 14}}, headers=_hdr(1))
    assert r.status_code == 200
    d = r.json()["email"]
    assert d["configured"] is True
    assert d["username"] == "me@gmail.com"
    assert d["scan_days_back"] == 14
    assert d["has_password"] is True
    assert "password" not in d          # the secret is never sent to the client


def test_masked_password_keeps_stored_value(env):
    client, TestSession = env
    client.put("/settings", json={"email": {
        "username": "me@gmail.com", "password": "secret-pw"}}, headers=_hdr(1))
    # change only the username, sending the mask placeholder for the password
    client.put("/settings", json={"email": {
        "username": "me2@gmail.com", "password": "••••••••"}}, headers=_hdr(1))

    s = TestSession()
    try:
        cfg = _config_for_user(s, 1)
    finally:
        s.close()
    acct = cfg["imap"]["accounts"][0]
    assert acct["username"] == "me2@gmail.com"
    assert acct["password"] == "secret-pw"      # preserved, not clobbered by the mask


def test_settings_are_per_user(env):
    client, _ = env
    client.put("/settings", json={"email": {"username": "a@gmail.com", "password": "x"}},
               headers=_hdr(1))
    other = client.get("/settings", headers=_hdr(2)).json()
    assert other["email"]["configured"] is False
    assert other["email"]["username"] == ""


def test_kmart_settings_roundtrip(env):
    client, _ = env
    r = client.put("/settings", json={"kmart": {"email": "shop@me.com", "password": "pw"}},
                   headers=_hdr(3)).json()
    assert r["kmart"]["configured"] is True
    assert r["kmart"]["email"] == "shop@me.com"
    assert r["kmart"]["has_password"] is True
    assert "password" not in r["kmart"]


def test_unconnected_user_gets_no_inbox(env):
    client, TestSession = env
    s = TestSession()
    try:
        assert _config_for_user(s, 99) is None      # never falls back to another mailbox
    finally:
        s.close()


def test_email_job_without_connection_is_clear(env):
    client, _ = env
    r = client.post("/jobs/email", headers=_hdr(42))
    assert r.status_code == 400
    assert "inbox" in r.json()["detail"].lower()
