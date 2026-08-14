"""Health endpoints — including the one the free-tier keep-alive relies on."""
from fastapi.testclient import TestClient

from cloud.main import app

client = TestClient(app)


def test_plain_health_is_cheap():
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_db_health_actually_opens_a_connection():
    """Supabase pauses a free project after 7 days without DATABASE activity.
    Pinging /health would keep the API warm while the database slept, so the
    keep-alive has to hit something that runs a real query."""
    r = client.get("/health/db")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "reachable"}


def test_db_health_reports_a_failure_rather_than_crashing(monkeypatch):
    """A 503 tells the keep-alive something is wrong; a stack trace wouldn't."""
    import cloud.db as cloud_db

    class _Boom:
        def execute(self, *a, **k):
            raise RuntimeError("connection refused")

        def close(self):
            pass

    monkeypatch.setattr(cloud_db, "SessionLocal", lambda: _Boom())
    r = client.get("/health/db")
    assert r.status_code == 503
    assert r.json()["status"] == "error"
    assert "connection refused" in r.json()["database"]


def test_the_keepalive_pings_the_db_endpoint_not_the_plain_one():
    import pathlib
    wf = (pathlib.Path(__file__).resolve().parents[2]
          / ".github" / "workflows" / "keepalive.yml").read_text(encoding="utf-8")
    assert "/health/db" in wf
    assert "cron:" in wf
