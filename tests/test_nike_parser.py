"""Nike AU order confirmations.

Nike lays its items out as a run of single-cell table rows rather than a real
table, so the parser reads the rendered text and anchors on `Size:` — the one
line that only ever appears inside an item.
"""
import email
import email.policy
import pathlib

import pytest

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails" / "nike"


def load(name="confirmed.eml"):
    return email.message_from_bytes((FIXTURES / name).read_bytes(),
                                    policy=email.policy.default)


@pytest.fixture
def rec():
    msg = load()
    parser = rp.find_parser(msg)
    assert isinstance(parser, rp.NikeParser), "sender didn't route to Nike"
    return parser.parse(msg)


def test_the_order_is_identified(rec):
    assert rec.merchant == "Nike"
    assert rec.status == "confirmed"
    assert rec.order_number == "C01607555795"
    assert not rec.needs_review, rec.review_reasons


def test_both_dates_are_read_as_australian(rec):
    """15/08/2026 is 15 August, not 8 March — an American reading would put the
    order and its arrival in the wrong months."""
    assert rec.order_date == "2026-08-15"
    assert rec.estimated_delivery == "2026-08-20"


def test_the_total_is_the_charged_amount(rec):
    assert rec.total == 220.00


def test_the_size_is_kept_in_the_product_name(rec):
    """A 9.5 and an 11 of the same shoe are different products to a reseller.
    Without the size they'd merge into one inventory row and average their
    costs together."""
    assert len(rec.items) == 1
    it = rec.items[0]
    assert it.name == "Air Jordan 1 Low OG SP (Size 9.5)"
    assert it.unit_price == 220.00
    assert it.quantity == 1


def test_the_subtitle_is_not_mistaken_for_the_product(rec):
    """'Men's Shoes' sits between the name and the size and would otherwise be
    saved as the product."""
    assert "Men's Shoes" not in rec.items[0].name


def test_the_arrival_line_is_not_parsed_as_an_item(rec):
    """It sits immediately above the product name in the same run of rows."""
    assert "Estimated Arrival" not in rec.items[0].name


def test_zero_width_padding_does_not_land_in_the_name(rec):
    """Nike pads its markup with zero-width joiners."""
    assert "‌" not in rec.items[0].name
    assert " " not in rec.items[0].name


def test_the_sender_is_matched_on_the_domain():
    p = rp.NikeParser()
    assert p.matches("Nike <nike@notifications.nike.com>", "We've just received your order")
    assert not p.matches("someone@example.com", "We've just received your order")


@pytest.mark.parametrize("subject,expected", [
    ("We've just received your order", "confirmed"),
    ("Your Nike order has shipped", "shipped"),
    ("Your Nike order was cancelled", "cancelled"),
])
def test_status_follows_the_subject(subject, expected):
    msg = load()
    del msg["Subject"]
    msg["Subject"] = subject
    assert rp.NikeParser().parse(msg).status == expected


def test_the_fixture_carries_no_personal_details(private_strings):
    """Checked after unwrapping quoted-printable too. This email wraps long
    lines with '=\\r\\n', which can land mid-word — the address survived a
    first scrub as '12 =\\nexample street' because of exactly that."""
    import re
    body = (FIXTURES / "confirmed.eml").read_text(encoding="utf-8", errors="replace")
    unwrapped = re.sub(r"=\r?\n", "", body)
    for leak in private_strings("nike"):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in unwrapped.lower(), f"{leak} left, hidden by line wrapping"


def test_nike_is_registered_for_email_scanning():
    """A parser nothing routes mail to never runs — the scanner searches by the
    sender patterns in config, not by the parser registry."""
    import json
    cfg = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config.example.json").read_text(encoding="utf-8"))
    assert "nike.com" in cfg["merchants"]["Nike"]["sender_patterns"]
