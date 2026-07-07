"""Fixture-driven tests for the retailer parser registry (Phase 1).

Each retailer has sanitized real .eml fixtures under tests/fixtures/emails/<retailer>/.
"""
import email
import pathlib

import pytest

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "emails"


def load(name):
    return email.message_from_bytes((FIXTURES / name).read_bytes())


# ── Amazon AU ────────────────────────────────────────────────────────────────

class TestAmazonConfirmed:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("amazon/confirmed.eml"))

    def test_identity_and_status(self, rec):
        assert rec.merchant == "Amazon"
        assert rec.status == "confirmed"
        assert rec.order_number == "250-5329555-7915047"

    def test_order_date_from_email_header(self, rec):
        assert rec.order_date == "2026-07-05"

    def test_line_items(self, rec):
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.name == "5 Packs of 100ct Card Armour Team Bags Resealable Card Protection (500 pc)"
        assert item.quantity == 1
        assert item.unit_price == 19.95

    def test_total_and_currency(self, rec):
        assert rec.total == 19.95
        assert rec.currency == "AUD"

    def test_estimated_delivery_resolves_relative_weekday(self, rec):
        # "Arriving Tuesday" relative to Sun 5 Jul 2026 → Tue 7 Jul 2026
        assert rec.estimated_delivery == "2026-07-07"

    def test_clean_parse_needs_no_review(self, rec):
        assert rec.needs_review is False


class TestAmazonShipped:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("amazon/shipped.eml"))

    def test_identity_and_status(self, rec):
        assert rec.merchant == "Amazon"
        assert rec.status == "shipped"
        assert rec.order_number == "250-5329555-7915047"

    def test_no_order_date_on_shipping_notification(self, rec):
        # The email date is the ship date, not the order date — must not pollute it
        assert rec.order_date is None

    def test_line_items_still_present(self, rec):
        assert len(rec.items) == 1
        assert rec.items[0].name.startswith("5 Packs of 100ct Card Armour")
        assert rec.items[0].unit_price == 19.95

    def test_estimated_delivery_resolves_tomorrow(self, rec):
        # "Arriving tomorrow" relative to Mon 6 Jul 2026 → Tue 7 Jul 2026
        assert rec.estimated_delivery == "2026-07-07"

    def test_tracking_url_extracted(self, rec):
        assert "progress-tracker" in rec.tracking_url
        assert rec.needs_review is False


class TestAmazonDelivered:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("amazon/delivered.eml"))

    def test_status_is_delivered_not_confirmed(self, rec):
        assert rec.status == "delivered"

    def test_order_number_survives_bidi_marks_in_subject(self, rec):
        # Subject wraps the number in U+2066/U+2069 isolate characters
        assert rec.order_number == "250-5329555-7915047"

    def test_no_items_is_fine_on_delivery_notice(self, rec):
        assert rec.items == []
        assert rec.needs_review is False


# ── Registry / fallback ──────────────────────────────────────────────────────

def _make_email(from_addr, subject, body):
    import email.message
    m = email.message.EmailMessage()
    m["From"] = from_addr
    m["Subject"] = subject
    m["Date"] = "Mon, 06 Jul 2026 04:08:22 +0000"
    m.set_content(body)
    return m


def test_unknown_sender_returns_none_for_manual_review():
    msg = _make_email("noreply@randomstore.example", "Your order 123", "Thanks!")
    assert rp.parse_order_email(msg) is None


def test_registry_selects_amazon_by_sender_domain():
    parser = rp.find_parser(load("amazon/confirmed.eml"))
    assert parser is not None
    assert parser.merchant == "Amazon"
