"""Fetcher: parse candidates without writing, review, then import only the chosen.

The IMAP fetch itself can't run in tests, so these drive the pieces around it —
_build_candidate (the dry-run parse), order_exists (the "already imported" flag),
and the /api/fetcher/commit route (import only what was selected).
"""
import email
import pathlib

import pytest
from flask.testing import FlaskClient

import app as flask_app
import email_parser as ep

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails"


def load(name):
    return email.message_from_bytes((FIXTURES / name).read_bytes())


@pytest.fixture
def client(db) -> FlaskClient:
    return flask_app.app.test_client()


# ── dry-run parse ────────────────────────────────────────────────────────────

def test_build_candidate_parses_without_writing(db):
    checker = ep.EmailChecker({"merchants": {}})
    cand = checker._build_candidate(load("target/confirmed.eml"), "101", "Target")

    assert cand["merchant"] == "Target"
    assert cand["order_number"] == "582131072"
    assert cand["email_uid"] == "Target:101"
    assert cand["already_imported"] is False
    assert cand["order"]["email_uid"] == "Target:101"     # full payload for commit
    assert cand["items"]                                  # line items carried through

    # nothing was persisted by building a candidate
    conn = db.get_conn()
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    conn.close()


def test_already_imported_flag_reflects_the_db(db):
    checker = ep.EmailChecker({"merchants": {}})
    cand = checker._build_candidate(load("target/confirmed.eml"), "101", "Target")
    assert cand["already_imported"] is False

    db.save_order_record(cand["order"], cand["items"])

    again = checker._build_candidate(load("target/confirmed.eml"), "101", "Target")
    assert again["already_imported"] is True


# ── commit only the selected ────────────────────────────────────────────────

def test_commit_imports_only_selected_candidates(db, client):
    checker = ep.EmailChecker({"merchants": {}})
    keep = checker._build_candidate(load("target/confirmed.eml"), "101", "Target")
    drop = checker._build_candidate(load("amazon/confirmed.eml"), "202", "Amazon")

    # user ticks only the Target one
    r = client.post("/api/fetcher/commit", json={"orders": [keep]})
    assert r.status_code == 200
    assert r.get_json()["added"] == 1

    orders = db.get_orders()
    assert len(orders) == 1
    assert orders[0]["merchant"] == "Target"
    assert all(o["order_number"] != drop["order_number"] for o in orders)


def test_commit_skips_duplicates(db, client):
    checker = ep.EmailChecker({"merchants": {}})
    cand = checker._build_candidate(load("target/confirmed.eml"), "101", "Target")

    first = client.post("/api/fetcher/commit", json={"orders": [cand]}).get_json()
    second = client.post("/api/fetcher/commit", json={"orders": [cand]}).get_json()
    assert first["added"] == 1
    assert second["added"] == 0 and second["skipped"] == 1
    assert len(db.get_orders()) == 1


def test_commit_ignores_entries_without_an_email_uid(db, client):
    r = client.post("/api/fetcher/commit", json={"orders": [{"order": {"merchant": "X"}}]})
    assert r.get_json() == {"success": True, "added": 0, "skipped": 1}


def test_fetch_rejects_a_bad_date(db, client):
    r = client.post("/api/fetcher/fetch", json={"since": "07-2026"})
    assert r.status_code == 400
    assert "since" in r.get_json()["error"]


def test_merchants_endpoint_lists_retailers(db, client):
    r = client.get("/api/fetcher/merchants")
    assert r.status_code == 200
    assert "Amazon" in r.get_json()
