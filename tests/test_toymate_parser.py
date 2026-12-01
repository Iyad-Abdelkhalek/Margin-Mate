"""Toymate AU order confirmations.

Worth having for pre-orders in particular: the item cell carries an "Expected
release date", and that's the arrival date Presales works off. An order placed
in August for a September release is months apart, so without reading it the
order has no date at all and can't surface at the right time.
"""
import email
import email.policy
import pathlib

import pytest

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails" / "toymate"


def load(name="confirmed.eml"):
    return email.message_from_bytes((FIXTURES / name).read_bytes(),
                                    policy=email.policy.default)


@pytest.fixture
def rec():
    msg = load()
    parser = rp.find_parser(msg)
    assert isinstance(parser, rp.ToymateParser), "sender didn't route to Toymate"
    return parser.parse(msg)


def test_the_order_is_identified(rec):
    assert rec.merchant == "Toymate"
    assert rec.status == "confirmed"
    assert rec.order_number == "424739"
    assert not rec.needs_review, rec.review_reasons


def test_the_total_is_what_was_charged_not_the_subtotal(rec):
    """Postage is part of the landed cost, so the grand total is the figure
    that matters — subtotal here is $647.76, $19.95 less."""
    assert rec.total == 667.71


def test_the_release_date_is_read_and_flagged_as_a_preorder(rec):
    """'16th Sep 2026' — the ordinal suffix and short month both have to parse."""
    assert rec.estimated_delivery == "2026-09-16"
    assert rec.is_preorder is True


def test_the_line_item_reconciles(rec):
    assert len(rec.items) == 1
    it = rec.items[0]
    assert it.name == "Pokemon TCG 30th Celebration Knock Out Collection"
    assert it.sku == "26006943"
    assert it.quantity == 24
    assert it.unit_price == 26.99
    # the email's own line total
    assert round(it.quantity * it.unit_price, 2) == 647.76


def test_the_release_date_does_not_leak_into_the_product_name(rec):
    """It sits in the same cell as the name and price, so a loose pattern
    swallows it and the product is saved with a date stuck on the end."""
    assert "release" not in rec.items[0].name.lower()
    assert "2026" not in rec.items[0].name


def test_the_wrapper_rows_are_not_mistaken_for_line_items(rec):
    """Toymate nests the whole email inside table cells, so several rows
    contain the item text. Only the real one has three cells."""
    assert len(rec.items) == 1


def test_the_sender_is_matched_on_the_domain():
    p = rp.ToymateParser()
    assert p.matches("Toymate <customerservice@toymate.com.au>", "Your Toymate Order Confirmation")
    assert not p.matches("someone@example.com", "Your Toymate Order Confirmation")


@pytest.mark.parametrize("subject,expected", [
    ("Your Toymate Order Confirmation (#424739)", "confirmed"),
    ("Your Toymate order #424739 has shipped", "shipped"),
    ("Your Toymate order #424739 has been cancelled", "cancelled"),
])
def test_status_follows_the_subject(subject, expected):
    msg = load()
    del msg["Subject"]
    msg["Subject"] = subject
    assert rp.ToymateParser().parse(msg).status == expected


def test_the_fixture_carries_no_personal_details(private_strings):
    """It's committed to the repo, so it must not hold a real address or phone.

    Checked after unwrapping quoted-printable as well: those soft line breaks
    can fall mid-word, and a literal search then misses the very strings that
    matter (the Nike fixture kept its address that way through a first scrub).
    """
    import re
    body = (FIXTURES / "confirmed.eml").read_text(encoding="utf-8", errors="replace")
    unwrapped = re.sub(r"=\r?\n", "", body)
    for leak in private_strings("toymate"):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in unwrapped.lower(), f"{leak} left, hidden by line wrapping"


def test_toymate_is_registered_for_email_scanning():
    """A parser nothing routes mail to never runs — the scanner searches by the
    sender patterns in config, not by the parser registry."""
    import json
    cfg = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config.example.json").read_text(encoding="utf-8"))
    assert "toymate.com.au" in cfg["merchants"]["Toymate"]["sender_patterns"]
