"""Generic Shopify order confirmations.

One parser covers every store on Shopify's own mail service, which is a large
share of drop stores. The sender is t.shopifyemail.com rather than the store's
own domain — which is exactly why the old config patterns (myshopify.com,
shopify.com) never matched a real order.
"""
import email
import email.policy
import pathlib

import pytest

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails" / "shopify"


def load(name="confirmed.eml"):
    return email.message_from_bytes((FIXTURES / name).read_bytes(),
                                    policy=email.policy.default)


@pytest.fixture
def rec():
    msg = load()
    parser = rp.find_parser(msg)
    assert isinstance(parser, rp.ShopifyParser), "sender didn't route to Shopify"
    return parser.parse(msg)


def test_the_order_is_identified(rec):
    assert rec.status == "confirmed"
    assert rec.order_number == "LC54368"
    assert not rec.needs_review, rec.review_reasons


def test_the_merchant_is_the_store_not_shopify(rec):
    """Every Shopify store would otherwise collapse into one merchant, and
    their orders, stock and analytics would be indistinguishable."""
    assert rec.merchant == "Luna Cards"


def test_the_total_includes_postage(rec):
    """$149 of product plus $15 shipping — the landed cost is what was paid."""
    assert rec.total == 164.00
    assert rec.currency == "AUD"


def test_the_line_item_is_read(rec):
    assert len(rec.items) == 1
    it = rec.items[0]
    assert it.name == "30th Celebration Elite Trainer Box - New"
    assert it.quantity == 1
    assert it.unit_price == 149.00


def test_the_listed_price_is_the_line_total_not_the_unit_price():
    """Shopify prints the line total beside the quantity. Recording it as the
    unit price would charge a 2-unit line twice what it cost — the same bug
    that had to be fixed in the JB Hi-Fi parser."""
    parser = rp.ShopifyParser()
    items = parser._extract_items(
        "Order summary\n-------------\n\nBooster Box × 4\n\n$400.00\n\nSubtotal\n")
    assert items[0].quantity == 4
    assert items[0].unit_price == 100.00


def test_the_store_blurb_and_address_are_not_read_as_products(rec):
    """Shopify puts the store's own message above the summary and the
    customer's address below it, both full of product-shaped lines."""
    names = " ".join(i.name for i in rec.items)
    for stray in ("grading", "Sampletown", "Standard", "Australia"):
        assert stray not in names


def test_shopifys_own_sending_domain_is_matched():
    """t.shopifyemail.com is the sender; myshopify.com alone never matched a
    real order confirmation."""
    p = rp.ShopifyParser()
    assert p.matches("Luna Cards <store+86357737770@t.shopifyemail.com>", "Order #LC1 confirmed")
    assert p.matches("Shop <a@shop.myshopify.com>", "Order #1 confirmed")
    assert not p.matches("someone@example.com", "Order #1 confirmed")


def test_a_store_with_its_own_parser_still_wins():
    """Mattel Creations is Shopify-backed but has its own layout, so the
    generic parser must be registered last."""
    names = [type(p).__name__ for p in rp.PARSER_REGISTRY]
    assert names.index("ShopifyParser") > names.index("MattelCreationsParser")

    msg = email.message_from_bytes(
        (FIXTURES.parent / "mattel" / "confirmed.eml").read_bytes(),
        policy=email.policy.default)
    assert isinstance(rp.find_parser(msg), rp.MattelCreationsParser)


@pytest.mark.parametrize("subject,expected", [
    ("Order #LC54368 confirmed", "confirmed"),
    ("Your order LC54368 has shipped", "shipped"),
    ("Order #LC54368 cancelled", "cancelled"),
])
def test_status_follows_the_subject(subject, expected):
    msg = load()
    del msg["Subject"]
    msg["Subject"] = subject
    assert rp.ShopifyParser().parse(msg).status == expected


def test_an_unnamed_sender_falls_back_to_shopify():
    msg = load()
    del msg["From"]
    msg["From"] = "store+1@t.shopifyemail.com"
    assert rp.ShopifyParser().parse(msg).merchant == "Shopify"


def test_the_fixture_carries_no_personal_details():
    import re
    body = (FIXTURES / "confirmed.eml").read_text(encoding="utf-8", errors="replace")
    norm = re.sub(r"=\r?\n", "", body)
    norm = re.sub(r"=[cC]2=[aA]0|=20", " ", norm)
    for leak in ("REDACTED",):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in norm.lower(), f"{leak} left, hidden by encoding"


def test_shopify_is_registered_for_email_scanning():
    import json
    cfg = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config.example.json").read_text(encoding="utf-8"))
    assert "shopifyemail.com" in cfg["merchants"]["Shopify"]["sender_patterns"]
