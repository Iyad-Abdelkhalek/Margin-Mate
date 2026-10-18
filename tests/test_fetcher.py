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
    msg = load("target/confirmed.eml")
    cand = checker._build_candidate(msg, "101", "Target")

    # named by the email's own Message-ID, not its position in the inbox
    uid = f"Target:{ep.email_key(msg)}"
    assert cand["merchant"] == "Target"
    assert cand["order_number"] == "582131072"
    assert cand["email_uid"] == uid
    assert cand["already_imported"] is False
    assert cand["order"]["email_uid"] == uid              # full payload for commit
    assert cand["action"] == "save" and cand["selectable"] is True
    assert cand["note"] == "New order"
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


# ── choosing which mailbox to scan ───────────────────────────────────────────

TWO_ACCOUNTS = {"imap": {"accounts": [
    {"host": "imap.gmail.com", "port": 993, "username": "a@example.com", "password": "x"},
    {"host": "imap.gmail.com", "port": 993, "username": "b@example.com", "password": "y"},
]}, "merchants": {}}


def _stub_collect(monkeypatch, seen):
    """Record which accounts _collect_account was asked for, and hand back one
    candidate tagged with that mailbox."""
    def fake(self, account, merchant_filter, since, before):
        seen.append(account["username"])
        return [{"email_uid": f"X:{account['username']}", "merchant": "Target",
                 "order_number": account["username"][0].upper(), "order_date": "2026-07-01"}]
    monkeypatch.setattr(ep.EmailChecker, "_collect_account", fake)


def test_all_accounts_are_scanned_by_default(db, monkeypatch):
    seen = []
    _stub_collect(monkeypatch, seen)
    ep.EmailChecker(TWO_ACCOUNTS).collect_candidates()
    assert seen == ["a@example.com", "b@example.com"]


def test_choosing_an_account_scans_only_that_one(db, monkeypatch):
    seen = []
    _stub_collect(monkeypatch, seen)
    ep.EmailChecker(TWO_ACCOUNTS).collect_candidates(account_filter="b@example.com")
    assert seen == ["b@example.com"]


def test_the_account_choice_is_case_insensitive(db, monkeypatch):
    seen = []
    _stub_collect(monkeypatch, seen)
    ep.EmailChecker(TWO_ACCOUNTS).collect_candidates(account_filter="B@Example.COM")
    assert seen == ["b@example.com"]


def test_an_unknown_account_is_refused_not_silently_widened(db, monkeypatch):
    """Falling back to every mailbox would scan the one they didn't pick."""
    seen = []
    _stub_collect(monkeypatch, seen)
    with pytest.raises(ValueError, match="No configured account"):
        ep.EmailChecker(TWO_ACCOUNTS).collect_candidates(account_filter="nope@example.com")
    assert seen == []


def test_each_candidate_carries_the_mailbox_it_came_from(db, monkeypatch):
    _stub_collect(monkeypatch, [])
    got = ep.EmailChecker(TWO_ACCOUNTS).collect_candidates()
    assert sorted(c["account"] for c in got) == ["a@example.com", "b@example.com"]


def test_the_accounts_route_lists_usernames_without_passwords(client, monkeypatch):
    monkeypatch.setattr(flask_app, "load_config", lambda: TWO_ACCOUNTS)
    body = client.get("/api/fetcher/accounts").get_json()
    assert [a["username"] for a in body] == ["a@example.com", "b@example.com"]
    assert not any("password" in a for a in body)


def test_the_fetch_route_passes_the_account_through(client, monkeypatch):
    captured = {}

    def fake(self, merchant_filter=None, since=None, before=None, account_filter=None):
        captured["account"] = account_filter
        return []

    monkeypatch.setattr(flask_app, "load_config", lambda: TWO_ACCOUNTS)
    monkeypatch.setattr(ep.EmailChecker, "collect_candidates", fake)
    client.post("/api/fetcher/fetch", json={"account": "b@example.com"})
    assert captured["account"] == "b@example.com"


def test_a_bad_account_from_the_route_is_a_400(client, monkeypatch):
    monkeypatch.setattr(flask_app, "load_config", lambda: TWO_ACCOUNTS)
    r = client.post("/api/fetcher/fetch", json={"account": "nope@example.com"})
    assert r.status_code == 400 and "No configured account" in r.get_json()["error"]
