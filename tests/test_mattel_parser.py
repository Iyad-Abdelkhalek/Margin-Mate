"""Mattel Creations (Hot Wheels RLC) order confirmations.

The plain-text part is cleaner than the HTML, so the parser reads that. The
hazard is the "You May Also Like" block: four more products with names and
links, in the same document, that must not become line items.
"""
import email
import email.policy
import pathlib

import pytest

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails" / "mattel"


def load(name="confirmed.eml"):
    return email.message_from_bytes((FIXTURES / name).read_bytes(),
                                    policy=email.policy.default)


@pytest.fixture
def rec():
    msg = load()
    parser = rp.find_parser(msg)
    assert isinstance(parser, rp.MattelCreationsParser), "sender didn't route to Mattel"
    return parser.parse(msg)


def test_the_order_is_identified(rec):
    assert rec.merchant == "Mattel Creations"
    assert rec.status == "confirmed"
    assert rec.order_number == "CHP9790022"
    assert not rec.needs_review, rec.review_reasons


def test_the_order_date_comes_from_the_body_not_the_header(rec):
    """The email was sent 23 July UTC but the order is dated 24 July — the
    body's date is the one Mattel considers the order date."""
    assert rec.order_date == "2026-07-24"


def test_the_total_includes_postage(rec):
    """$98 of product plus $32 shipping — the landed cost is what was charged."""
    assert rec.total == 130.00


def test_the_line_item_reconciles(rec):
    assert len(rec.items) == 1
    it = rec.items[0]
    assert it.name == "Hot Wheels KPop Demon Hunters Porsche 911 GT3 R (992)"
    assert it.sku == "JTG62"
    assert it.quantity == 2
    assert it.unit_price == 49.00
    assert round(it.quantity * it.unit_price, 2) == 98.00     # the email's subtotal


def test_the_recommendations_are_not_treated_as_purchases(rec):
    """'You May Also Like' lists four other Hot Wheels with names and links. A
    parser that matched on product links would import all of them as bought."""
    assert len(rec.items) == 1
    names = " ".join(i.name for i in rec.items)
    for not_bought in ("Shelby Cobra", "Nissan 720", "Subaru Impreza", "Datsun 510"):
        assert not_bought not in names


def test_the_product_name_is_the_plain_one_not_the_markdown_link(rec):
    """The name appears twice — once as '[name](url)' and once plain."""
    assert "[" not in rec.items[0].name and "](" not in rec.items[0].name
    assert "http" not in rec.items[0].name


def test_the_currency_is_read_rather_than_assumed(rec):
    """Mattel is an American store billing this customer in AUD. Assuming AUD
    would silently understate a USD order's cost by about a third."""
    assert rec.currency == "AUD"


def test_a_usd_order_is_not_recorded_as_australian_dollars():
    msg = load()
    parser = rp.MattelCreationsParser()
    original = parser.parse(msg)
    assert original.currency == "AUD"

    # same email, priced in USD
    raw = (FIXTURES / "confirmed.eml").read_bytes().replace(b"AUD", b"USD")
    swapped = email.message_from_bytes(raw, policy=email.policy.default)
    assert parser.parse(swapped).currency == "USD"


def test_the_sender_is_matched_on_the_domain():
    p = rp.MattelCreationsParser()
    assert p.matches("Mattel Creations <orders@mattel.com>", "Your order is confirmed")
    assert not p.matches("someone@example.com", "Your order is confirmed")


@pytest.mark.parametrize("subject,expected", [
    ("Your Mattel Creations Order #CHP9790022 is confirmed", "confirmed"),
    ("Your Mattel Creations order has shipped", "shipped"),
    ("Your Mattel Creations order was cancelled", "cancelled"),
])
def test_status_follows_the_subject(subject, expected):
    msg = load()
    del msg["Subject"]
    msg["Subject"] = subject
    assert rp.MattelCreationsParser().parse(msg).status == expected


def test_the_fixture_carries_no_personal_details(private_strings):
    """Checked after unwrapping quoted-printable too — those soft line breaks
    land mid-word and hid a real address in the Nike fixture."""
    import re
    body = (FIXTURES / "confirmed.eml").read_text(encoding="utf-8", errors="replace")
    unwrapped = re.sub(r"=\r?\n", "", body)
    for leak in private_strings("mattel"):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in unwrapped.lower(), f"{leak} left, hidden by line wrapping"


def test_mattel_is_registered_for_email_scanning():
    import json
    cfg = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config.example.json").read_text(encoding="utf-8"))
    assert "mattel.com" in cfg["merchants"]["Mattel Creations"]["sender_patterns"]
