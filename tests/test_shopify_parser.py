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
    assert not p.matches("someone@gmail.com", "Order #1 confirmed")


def test_a_store_on_its_own_domain_is_known_by_shopifys_template():
    """Downies, Mastercoins, Mattel Creations Australia: Shopify stores that
    send from their own domain. The template's subjects give them away."""
    p = rp.ShopifyParser()
    assert p.matches("Mattel Creations Australia <mattelcreations@retailors.com>", "Order CAP50288 confirmed")
    assert p.matches("Downies <orders@downies.com>", "A shipment from order #1043 is on the way")
    assert p.matches("Mastercoins <a@mastercoins.com.au>", "Order #2210 has been canceled")
    assert not p.matches("Shop <news@shop.com>", "Our biggest sale ever")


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


def test_the_fixture_carries_no_personal_details(private_strings):
    import re
    body = (FIXTURES / "confirmed.eml").read_text(encoding="utf-8", errors="replace")
    norm = re.sub(r"=\r?\n", "", body)
    norm = re.sub(r"=[cC]2=[aA]0|=20", " ", norm)
    for leak in private_strings("shopify"):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in norm.lower(), f"{leak} left, hidden by encoding"


def test_shopify_is_registered_for_email_scanning():
    import json
    cfg = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config.example.json").read_text(encoding="utf-8"))
    assert "shopifyemail.com" in cfg["merchants"]["Shopify"]["sender_patterns"]


# ── A Shopify store on its own domain ─────────────────────────────────────────
# Select Cards runs on Shopify — same plain-text template, same "Order summary"
# block, same "<name> × <qty>" line — but sends from selectcards.com.au, where
# nothing in the address says "Shopify". So the template parsed fine while
# find_parser returned None and the email was never picked up. Custom-domain
# stores need their domain registered; they do NOT need a parser of their own.

def _selectcards():
    import email
    return email.message_from_bytes(
        (FIXTURES / "selectcards_confirmed.eml").read_bytes())


def test_a_custom_domain_shopify_store_is_routed_to_the_shopify_parser():
    assert isinstance(rp.find_parser(_selectcards()), rp.ShopifyParser)


def test_select_cards_order_parses_end_to_end():
    rec = rp.parse_order_email(_selectcards())
    assert rec.merchant == "Select Cards"      # display name, never "Shopify"
    assert rec.order_number == "SA100291579"
    assert rec.status == "confirmed"
    assert rec.total == 265.85                 # 250.00 goods + 15.85 postage
    assert rec.currency == "AUD"
    assert not rec.needs_review


def test_select_cards_line_total_is_divided_into_a_unit_price():
    """Shopify prints the LINE total beside the quantity, not the unit price."""
    item = rp.parse_order_email(_selectcards()).items[0]
    assert item.name == "2026 NRL Brilliance Box"
    assert item.quantity == 2
    assert item.unit_price == 125.0            # 250.00 / 2, not 250.00


def test_select_cards_domain_is_registered_for_email_scanning():
    import json
    cfg = json.loads((pathlib.Path(__file__).resolve().parent.parent
                      / "config.example.json").read_text(encoding="utf-8"))
    assert "selectcards.com.au" in cfg["merchants"]["Shopify"]["sender_patterns"], \
        "IMAP search uses config sender_patterns; the class tuple alone won't fetch it"


def test_the_select_cards_fixture_carries_no_personal_details(private_strings):
    import re
    body = (FIXTURES / "selectcards_confirmed.eml").read_text(encoding="utf-8", errors="replace")
    norm = re.sub(r"=\r?\n", "", body)
    norm = re.sub(r"=[cC]2=[aA]0|=20", " ", norm)
    for leak in private_strings("shopify_selectcards"):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in norm.lower(), f"{leak} left, hidden by encoding"


# ── A store outside Australia ─────────────────────────────────────────────────
# Topps UK is on Shopify Email, so it routed correctly and the merchant came
# through — but nothing else did. Two assumptions baked into the patterns were
# Australia-shaped: that the order number is written "Order #1234" (Topps omits
# the hash) and that money starts with "$" (Topps bills in GBP, so every amount
# begins with "£"). The result was an order with no number, no items and no
# total, landing in the review queue.

def _topps():
    import email
    return email.message_from_bytes((FIXTURES / "topps_uk_confirmed.eml").read_bytes())


def test_an_order_number_without_a_hash_is_still_found():
    assert rp.parse_order_email(_topps()).order_number == "UK-1264282-S"


def test_order_summary_is_not_mistaken_for_an_order_number():
    """Dropping the '#' must not let the words 'Order summary' match."""
    rec = rp.parse_order_email(_topps())
    assert rec.order_number is not None
    assert "summary" not in rec.order_number.lower()


def test_a_pound_total_is_read_with_its_currency():
    rec = rp.parse_order_email(_topps())
    assert rec.total == 419.00        # 400.00 goods + 19.00 postage
    assert rec.currency == "GBP"      # not the AUD default


def test_a_pound_line_item_is_read_and_divided():
    item = rp.parse_order_email(_topps()).items[0]
    assert item.name == "Topps F1® Eccellenza 2026"
    assert item.quantity == 2
    assert item.unit_price == 200.0   # £400.00 line total / 2


def test_a_foreign_currency_order_is_not_flagged_for_review():
    assert not rp.parse_order_email(_topps()).needs_review


def test_the_topps_fixture_carries_no_personal_details(private_strings):
    import re
    body = (FIXTURES / "topps_uk_confirmed.eml").read_text(encoding="utf-8", errors="replace")
    norm = re.sub(r"=\r?\n", "", body)
    norm = re.sub(r"=[cC]2=[aA]0|=20", " ", norm)
    for leak in private_strings("shopify_topps_uk"):
        assert leak.lower() not in body.lower(), f"{leak} left in the fixture"
        assert leak.lower() not in norm.lower(), f"{leak} left, hidden by encoding"
