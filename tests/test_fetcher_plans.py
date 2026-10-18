"""The Fetcher and the inbox scan decide the same thing about every email.

The Fetcher used to save a bare order payload, skipping every rule the scan
applies: a courier's "delivered" notice became an order of its own with no
number or total, a membership went into stock, and a personal store's order
could be imported. Now each candidate carries the email's plan -- what the scan
would do -- and importing it carries that plan out.
"""
import email
import pathlib
from email.message import EmailMessage

import pytest

import app as flask_app
import email_parser as ep

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails"
RULES = {"merchants": {}, "ledger_rules": {
    "personal_stores": ["Chile Mojo"],
    "expense_items": {"Subscriptions": ["Red Line Club", "Membership"]},
}}


def load(name):
    return email.message_from_bytes((FIXTURES / name).read_bytes())


@pytest.fixture
def client(db):
    return flask_app.app.test_client()


def _post(client, cands):
    return client.post("/api/fetcher/commit", json={"orders": cands}).get_json()


def courier_notice(tracking="36CWQ0000002", subject="Your parcel from BIG W has been delivered",
                   msg_id="<notice-1@auspost.test>"):
    msg = EmailMessage()
    msg["From"] = "Australia Post <noreply@notifications.auspost.com.au>"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 05 Oct 2026 03:10:00 +0000"
    msg["Message-ID"] = msg_id
    msg.set_content(f"Your parcel has been delivered.\nTracking number: {tracking}\n")
    return msg


def membership_order(order="CHP10284371", msg_id="<rlc-1@mattel.test>"):
    """A Mattel order with nothing on it but a Red Line Club membership."""
    msg = load("mattel/confirmed.eml")
    del msg["Message-ID"]
    msg["Message-ID"] = msg_id
    return msg


# ── courier notices update the order they belong to ─────────────────────────

def _bigw_order(db, tracking="36CWQ0000002"):
    db.save_order_record({"merchant": "BigW", "order_number": "AUBW1", "status": "shipped",
                          "amount": 89.0, "item_description": "ETB", "quantity": 1,
                          "tracking_number": tracking, "email_uid": "BigW:seed"},
                         [{"name": "ETB", "quantity": 1, "unit_price": 89.0}])


def test_a_courier_notice_is_an_update_to_its_order_not_an_order(db, client):
    _bigw_order(db)
    cand = ep.EmailChecker(RULES)._build_candidate(courier_notice(), "7", "Courier")
    assert cand["action"] == "save"
    assert (cand["merchant"], cand["order_number"]) == ("BigW", "AUBW1")
    assert cand["note"] == "Parcel update: #AUBW1 → delivered"
    assert cand["selectable"] is True

    assert _post(client, [cand])["added"] == 1
    orders = db.get_orders()
    assert len(orders) == 1                          # no orderless "Courier" order
    assert orders[0]["status"] == "delivered"


def test_a_courier_notice_for_no_known_parcel_cannot_be_imported(db, client):
    cand = ep.EmailChecker(RULES)._build_candidate(courier_notice(tracking="ZZZ999999999"), "7", "Courier")
    assert cand["action"] == "unmatched"
    assert cand["selectable"] is False
    assert _post(client, [cand])["added"] == 0
    assert db.get_orders() == []


def test_an_applied_notice_shows_as_already_in_the_ledger(db, client):
    _bigw_order(db)
    checker = ep.EmailChecker(RULES)
    _post(client, [checker._build_candidate(courier_notice(), "7", "Courier")])
    again = checker._build_candidate(courier_notice(), "7", "Courier")
    assert again["already_imported"] is True and again["selectable"] is False


# ── the business rules apply ─────────────────────────────────────────────────

def test_personal_store_orders_cannot_be_imported(db, client, monkeypatch):
    msg = load("target/confirmed.eml")
    checker = ep.EmailChecker({**RULES, "ledger_rules": {"personal_stores": ["Target"]}})
    cand = checker._build_candidate(msg, "1", "Target")
    assert cand["action"] == "personal" and cand["selectable"] is False
    assert _post(client, [cand])["added"] == 0
    assert db.get_orders() == []


def test_membership_lines_become_an_expense_not_stock(db, client, monkeypatch):
    """A mixed order: the membership is booked as an expense and the order
    keeps only the stock line, at the total less the membership."""
    import retailer_parsers as rp
    real = rp.find_parser

    class Mixed:
        def parse(self, msg):
            rec = real(msg).parse(msg)
            rec.items.append(rp.OrderItem(name="Hot Wheels Red Line Club 1-Year Digital Membership",
                                          quantity=1, unit_price=16.0))
            rec.total = (rec.total or 0) + 16.0
            return rec
    monkeypatch.setattr(rp, "find_parser", lambda m: Mixed() if "mattel" in str(m.get("From", "")).lower() else real(m))

    cand = ep.EmailChecker(RULES)._build_candidate(load("mattel/confirmed.eml"), "1", "Mattel Creations")
    assert cand["action"] == "save"
    assert "$16.00 of it booked as an expense" in cand["note"]
    _post(client, [cand])

    order = db.get_orders()[0]
    assert order["amount"] == 130.0                  # the stock and its delivery, not the membership
    conn = db.get_conn()
    rows = conn.execute("SELECT description, amount, category FROM expenses").fetchall()
    conn.close()
    assert [(r["amount"], r["category"]) for r in rows] == [(16.0, "Subscriptions")]


def test_a_membership_only_order_is_booked_as_an_expense(db, client, monkeypatch):
    import retailer_parsers as rp
    real = rp.find_parser

    class OnlyMembership:
        def parse(self, msg):
            rec = real(msg).parse(msg)
            rec.items = [rp.OrderItem(name="1-Year RLC Digital Membership", quantity=1, unit_price=16.0)]
            rec.total = 16.0
            return rec
    monkeypatch.setattr(rp, "find_parser", lambda m: OnlyMembership() if "mattel" in str(m.get("From", "")).lower() else real(m))

    checker = ep.EmailChecker(RULES)
    cand = checker._build_candidate(load("mattel/confirmed.eml"), "1", "Mattel Creations")
    assert cand["action"] == "expense" and cand["selectable"] is True
    assert cand["amount"] == 16.0
    assert _post(client, [cand])["added"] == 1
    assert db.get_orders() == []                     # no stock order
    # fetched again, it says so and can't be booked twice
    again = checker._build_candidate(load("mattel/confirmed.eml"), "1", "Mattel Creations")
    assert again["selectable"] is False and again["note"] == "Already booked as an expense"


def test_rows_without_plans_are_refused_not_saved_raw(db, client):
    r = _post(client, [{"order": {"merchant": "X", "email_uid": "X:1"}, "items": []}])
    assert r == {"success": True, "added": 0, "skipped": 1}
    assert db.get_orders() == []


def test_a_merged_row_applies_its_emails_oldest_first(db, client):
    """The Kmart confirmation, invoice and dispatch arrive as one row; the
    order ends up shipped with its lines, as the scan would leave it."""
    checker = ep.EmailChecker(RULES)
    cands = [checker._build_candidate(load(f"kmart/{n}"), str(i), "Kmart")
             for i, n in enumerate(["shipped.eml", "invoice.eml", "confirmed.eml", "received.eml"])]
    row = ep.EmailChecker._collapse_by_order([c for c in cands if c])[0]
    assert len(row["plans"]) == 4
    _post(client, [row])
    order = db.get_orders()[0]
    assert order["status"] == "shipped"
    assert db.get_order_items(order["id"])


# ── the scan and the Fetcher agree ──────────────────────────────────────────

def test_the_scan_and_the_fetcher_make_the_same_plan(db):
    _bigw_order(db)
    checker = ep.EmailChecker(RULES)
    for msg, merchant in ((load("target/confirmed.eml"), "Target"), (courier_notice(), "Courier"),
                          (load("kmart/invoice.eml"), "Kmart")):
        scan = checker._plan(msg, "1", merchant, enrich=False)
        fetch = checker._build_candidate(msg, "1", merchant)["plans"][0]
        assert scan == fetch
