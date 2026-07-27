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


# ── one row per order, not per email ─────────────────────────────────────────

def _kmart_candidates(db):
    checker = ep.EmailChecker({"merchants": {}})
    names = ["received.eml", "confirmed.eml", "invoice.eml", "shipped.eml"]
    out = []
    for i, n in enumerate(names):
        c = checker._build_candidate(load(f"kmart/{n}"), str(100 + i), "Kmart")
        if c:
            out.append(c)
    return out


def test_multiple_emails_for_one_order_collapse_to_a_single_row(db):
    """Kmart sends received/confirmed/invoice/shipped for ONE order — showing
    four rows looked like four orders, each missing different fields."""
    cands = _kmart_candidates(db)
    assert len(cands) == 4
    assert len({c["order_number"] for c in cands}) == 1

    merged = ep.EmailChecker._collapse_by_order(cands)
    assert len(merged) == 1
    assert merged[0]["email_count"] == 4


def test_merged_row_takes_the_best_value_from_each_email(db):
    merged = ep.EmailChecker._collapse_by_order(_kmart_candidates(db))[0]
    assert merged["status"] == "shipped"          # furthest status reached
    assert merged["amount"] == 76.50              # from the confirmation/invoice
    assert merged["quantity"] == 10               # from the invoice
    assert len(merged["items"]) == 1              # items only exist on the invoice
    assert merged["item_description"].startswith("Pokemon Trading Card Game")
    # the committed payload carries the merged values, not the first email's
    assert merged["order"]["status"] == "shipped"
    assert merged["order"]["amount"] == 76.50


def test_different_orders_are_not_merged(db):
    checker = ep.EmailChecker({"merchants": {}})
    a = checker._build_candidate(load("kmart/invoice.eml"), "1", "Kmart")
    b = checker._build_candidate(load("kmart/cancelled.eml"), "2", "Kmart")
    assert a["order_number"] != b["order_number"]
    assert len(ep.EmailChecker._collapse_by_order([a, b])) == 2


def test_candidates_without_an_order_number_are_kept_separate(db):
    """Two unidentifiable emails must not be silently fused into one row."""
    rows = [{"merchant": "Kmart", "order_number": None, "email_uid": "a"},
            {"merchant": "Kmart", "order_number": None, "email_uid": "b"}]
    assert len(ep.EmailChecker._collapse_by_order(rows)) == 2


def test_fetch_rejects_a_bad_date(db, client):
    r = client.post("/api/fetcher/fetch", json={"since": "07-2026"})
    assert r.status_code == 400
    assert "since" in r.get_json()["error"]


def test_merchants_endpoint_lists_retailers(db, client):
    r = client.get("/api/fetcher/merchants")
    assert r.status_code == 200
    assert "Amazon" in r.get_json()
