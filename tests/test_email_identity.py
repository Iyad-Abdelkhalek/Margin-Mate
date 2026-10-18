"""Every email has a permanent name, so it is applied once.

Emails were named by their position in the inbox, which shifts whenever an
earlier email is archived or deleted -- the next scan met emails it had applied
under new names and applied them again, adding a refund to its order twice.
And the two inboxes number their mail separately, so an email in one could be
skipped because a different one sat at the same position in the other.
"""
import email
import pathlib
from email.message import EmailMessage

import email_parser as ep

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails"


def load(name, message_id=None):
    msg = email.message_from_bytes((FIXTURES / name).read_bytes())
    if message_id:
        del msg["Message-ID"]
        msg["Message-ID"] = message_id
    return msg


def test_the_name_comes_from_the_message_id_not_the_inbox_position():
    msg = load("target/confirmed.eml")
    assert ep.email_key(msg, "101") == ep.email_key(msg, "57")
    assert ep.email_key(msg, "101").startswith("m")


def test_without_a_message_id_the_sender_date_and_subject_stand_in():
    msg = EmailMessage()
    msg["From"] = "orders@shop.example"
    msg["Date"] = "Mon, 05 Oct 2026 03:10:00 +0000"
    msg["Subject"] = "Your order"
    assert ep.email_key(msg, "1") == ep.email_key(msg, "2")
    other = EmailMessage()
    other["From"] = "orders@shop.example"
    other["Date"] = "Mon, 05 Oct 2026 03:11:00 +0000"
    other["Subject"] = "Your order"
    assert ep.email_key(other, "1") != ep.email_key(msg, "1")


def test_with_nothing_to_go_on_the_inbox_position_is_used():
    assert ep.email_key(EmailMessage(), "42") == "42"


def _jb_order(db):
    db.save_order_record({"merchant": "JBHiFi", "order_number": "JB-25972444", "status": "confirmed",
                          "amount": 40.0, "item_description": "Sleeves", "quantity": 2,
                          "email_uid": "JBHiFi:seed"},
                         [{"name": "Sleeves", "quantity": 2, "unit_price": 20.0}])


def _refunded(db):
    conn = db.get_conn()
    v = conn.execute("SELECT amount_refunded FROM orders WHERE order_number = 'JB-25972444'").fetchone()[0]
    conn.close()
    return v


def test_a_refund_is_not_added_twice_when_the_inbox_shifts(db):
    """The same refund email met at position 9, then -- after something earlier
    was archived -- at position 8."""
    _jb_order(db)
    checker = ep.EmailChecker({"merchants": {}})
    msg = load("jbhifi/refund.eml", "<refund-1@jbhifi.test>")
    assert checker._process(msg, "9", "JBHiFi", None) is True
    first = _refunded(db)
    assert first and first > 0
    assert checker._process(msg, "8", "JBHiFi", None) is False
    assert _refunded(db) == first


def test_two_inboxes_with_mail_at_the_same_position_are_both_read(db):
    """Different emails at position 7 in each inbox are different emails."""
    checker = ep.EmailChecker({"merchants": {}})
    a = load("kmart/invoice.eml", "<a@kmart.test>")
    b = load("target/confirmed.eml", "<b@target.test>")
    assert checker._process(a, "7", "Kmart", None) is True
    # the same merchant, the same position, a different email
    c = load("kmart/cancelled.eml", "<c@kmart.test>")
    assert checker._process(c, "7", "Kmart", None) is True
    assert checker._process(b, "7", "Target", None) is True
    assert {o["order_number"] for o in db.get_orders()} >= {"620123990", "582131072"}


def test_the_same_email_in_both_inboxes_is_applied_once(db):
    _jb_order(db)
    checker = ep.EmailChecker({"merchants": {}})
    msg = load("jbhifi/refund.eml", "<refund-2@jbhifi.test>")
    checker._process(msg, "3", "JBHiFi", None)
    first = _refunded(db)
    checker._process(msg, "3120", "JBHiFi", None)     # the copy in the other inbox
    assert _refunded(db) == first


# ── the sidebar keeps what the last import did ──────────────────────────────

def test_a_check_that_finds_nothing_keeps_the_last_import(monkeypatch):
    import app as mm
    counts = iter([9, 0])
    monkeypatch.setattr(mm.ep.EmailChecker, "check_and_process", lambda self: next(counts))
    monkeypatch.setattr(mm, "load_config", lambda: {})
    mm.email_status.update(last_import_at=None, last_import_count=0)
    mm.run_email_check()
    assert mm.email_status["message"] == "Done — 9 new or updated"
    stamp = mm.email_status["last_import_at"]
    assert stamp and mm.email_status["last_import_count"] == 9
    mm.run_email_check()
    assert mm.email_status["message"] == "Up to date — nothing new"
    assert mm.email_status["last_import_at"] == stamp
    assert mm.email_status["last_import_count"] == 9
