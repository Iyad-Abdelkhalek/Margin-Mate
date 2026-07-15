"""Shared-key AI listing descriptions — the endpoint saves generated HTML, is
gated on a title, and fails cleanly when no server key is configured."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ.setdefault("MM_SECRET_KEY", "test-secret-key-for-ai-quota")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base, get_db
from cloud.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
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


def _hdr(uid):
    return {"X-API-Key": "dev-key", "X-User-Id": str(uid)}


def _make_listing(client, uid, **kw):
    body = {"title": "Prismatic Evolutions ETB Sealed", "condition": "NEW", "price": 79.0}
    body.update(kw)
    return client.post("/listings", json=body, headers=_hdr(uid)).json()


def test_generate_saves_description(client, monkeypatch):
    import listing_ai

    captured = {}

    def fake(product, image_paths, cfg):
        captured["product"] = product
        captured["images"] = image_paths
        return "<p>Sealed Prismatic Evolutions Elite Trainer Box.</p>"

    monkeypatch.setattr(listing_ai, "generate_description", fake)
    row = _make_listing(client, 1, image_urls=["https://img/front.jpg"])
    r = client.post(f"/listings/{row['id']}/generate-description", headers=_hdr(1))
    assert r.status_code == 200
    assert "Elite Trainer Box" in r.json()["description"]
    assert captured["images"] == ["https://img/front.jpg"]
    assert captured["product"]["title"] == "Prismatic Evolutions ETB Sealed"


def test_generate_requires_title(client, monkeypatch):
    import listing_ai
    monkeypatch.setattr(listing_ai, "generate_description", lambda *a: "<p>x</p>")
    row = _make_listing(client, 1, title="")
    r = client.post(f"/listings/{row['id']}/generate-description", headers=_hdr(1))
    assert r.status_code == 400


def test_generate_without_server_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MM_ANTHROPIC_KEY", raising=False)
    row = _make_listing(client, 1)
    r = client.post(f"/listings/{row['id']}/generate-description", headers=_hdr(1))
    assert r.status_code == 502


def test_generate_isolated_by_user(client):
    row = _make_listing(client, 1)
    r = client.post(f"/listings/{row['id']}/generate-description", headers=_hdr(2))
    assert r.status_code == 404          # user 2 can't touch user 1's listing
