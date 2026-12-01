"""BIG W orders that arrive through an iCloud Hide My Email relay.

Reported as "I fetched from BigW and it fetched 300 emails but none of them were
order emails". The parser was fine — it read the order number, status, date and
total off that exact message without complaint. It was simply never offered it,
because Apple does not forward from the retailer's address:

    noreply_bigw@bigw.com.au
    -> noreply_bigw_at_bigw_com_au_aaaaaaaaaaaaaa_00000000@icloud.com

The domain survives with underscores where the dots were, so "bigw.com.au"
matches nothing — not the IMAP search that decides which messages to fetch, and
not the parser that decides which of them it owns. The failure is silent by
construction: mail is read, no orders are found, and nothing says which step
dropped them.

The same message also caught a second, unrelated break: BIG W changed the item
markup, so the order would have landed with a $300 total and no line items.
"""
import email
import pathlib

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails" / "bigw"

RELAYED = "noreply_bigw_at_bigw_com_au_aaaaaaaaaaaaaa_00000000@icloud.com"
DIRECT = "noreply_bigw@bigw.com.au"


def _load(name):
    with open(FIXTURES / name, "rb") as fh:
        return email.message_from_binary_file(fh)


# ── The sender ───────────────────────────────────────────────────────────────

def test_a_relayed_sender_is_recognised():
    assert rp.BigWParser().matches(f"BIG W <{RELAYED}>", "") is True


def test_the_direct_sender_still_is():
    """A mailbox holds both — orders placed before the relay, and after."""
    assert rp.BigWParser().matches(f"BIG W <{DIRECT}>", "") is True


def test_an_unrelated_sender_is_not_swept_in():
    """The underscore spelling must not be so loose that it matches anything
    from iCloud, or every personal email becomes a BIG W order."""
    for other in ("someone@icloud.com",
                  "noreply_target_at_target_com_au_abc_123@icloud.com",
                  "news@bigwatches.com"):
        assert rp.BigWParser().matches(other, "") is False, other


def test_every_configured_domain_gains_its_relayed_spelling():
    assert rp.sender_variants("bigw.com.au") == ("bigw.com.au", "bigw_com_au")
    assert rp.sender_variants("order.jbhifi.com.au") == (
        "order.jbhifi.com.au", "order_jbhifi_com_au")


def test_a_pattern_with_no_dots_is_left_alone():
    """Nothing to rewrite, and duplicating it would fetch the same mail twice."""
    assert rp.sender_variants("localhost") == ("localhost",)


def test_the_imap_search_looks_for_both_spellings():
    """Where the 300-and-nothing actually happened: the search runs server-side,
    so a message the search misses is never seen by any parser at all."""
    import email_parser as ep
    terms = ep._sender_search_terms({"sender_patterns": ["bigw.com.au"]})
    assert terms == ["bigw.com.au", "bigw_com_au"]


def test_the_search_terms_are_deduped():
    """Both spellings match one message when the mailbox has it under both, and
    fetching it twice is how one order becomes two."""
    import email_parser as ep
    terms = ep._sender_search_terms(
        {"sender_patterns": ["bigw.com.au", "bigw_com_au", "bigw.com.au"]})
    assert terms == ["bigw.com.au", "bigw_com_au"]


# ── The message itself ───────────────────────────────────────────────────────

def test_the_relayed_order_parses_end_to_end():
    rec = rp.parse_order_email(_load("received_relayed.eml"))
    assert rec.merchant == "BigW"
    assert rec.order_number == "AUBW620209893"
    assert rec.status == "confirmed"
    assert rec.order_date == "2026-09-01"
    assert rec.total == 300.00


def test_the_current_template_still_yields_line_items():
    """BIG W moved the product code out of the table and into the URL, so the
    row-shape reader stopped finding anything. An order with a total and no
    items cannot be costed per unit, and so cannot be sold from."""
    rec = rp.parse_order_email(_load("received_relayed.eml"))
    assert len(rec.items) == 1
    item = rec.items[0]
    assert item.name == "Pokemon TCG: 30th Celebration Elite Trainer Box"
    assert item.sku == "6087705"
    assert item.quantity == 3
    assert item.unit_price == 100.00


def test_the_unit_price_is_not_the_line_total():
    """The cell carries "$100.00 ... Sub total: $300.00". Reading the last or
    the largest price would treble the cost basis of every multi-unit order."""
    rec = rp.parse_order_email(_load("received_relayed.eml"))
    item = rec.items[0]
    assert item.unit_price * item.quantity == rec.total


def test_the_release_date_is_read_as_the_arrival():
    """A pre-order: this is what puts it in the presale window."""
    rec = rp.parse_order_email(_load("received_relayed.eml"))
    assert rec.estimated_delivery == "2026-09-16"


def test_the_retailers_own_photo_is_kept():
    """It sits in the cell beside the link rather than inside it, and it is the
    right product by construction — unlike anything matched by name later."""
    rec = rp.parse_order_email(_load("received_relayed.eml"))
    assert "bigw.com.au" in (rec.items[0].image_url or "")


# ── The older template must not have been traded away ────────────────────────

def test_both_templates_are_read(  ):
    """Two readers, because both layouts are in the mailbox. Swapping one for
    the other only changes which orders come through empty."""
    for name, sku, qty, price in (
        ("received.eml", "6039990", 1, 140.00),
        ("cancelled.eml", "334503", 1, 40.00),
        ("received_relayed.eml", "6087705", 3, 100.00),
    ):
        rec = rp.parse_order_email(_load(name))
        assert len(rec.items) == 1, name
        assert rec.items[0].sku == sku, name
        assert rec.items[0].quantity == qty, name
        assert rec.items[0].unit_price == price, name


# ── The fixture carries no one's details ─────────────────────────────────────

def test_the_fixture_is_scrubbed(private_strings):
    """It is a real order email, so it arrived carrying a name, a home address,
    a phone number, a card's last four and two mailboxes."""
    raw = (FIXTURES / "received_relayed.eml").read_text(encoding="utf-8")
    for leak in private_strings("bigw_relayed"):
        assert leak not in raw, leak


# ── A catalogue is not a receipt ─────────────────────────────────────────────
# Parsers are chosen by SENDER, so the one that reads BIG W receipts is handed
# every catalogue BIG W sends. Those parsed "successfully" — a status falls out
# of the subject line — and arrived carrying nothing at all: 265 copies of
# "Deals? We've got a catalogue full" in the fetcher, each asking to be reviewed
# by hand, and a parse-failure log that was 192 rows of marketing across five
# retailers. Not BigW-specific; this rule is what every parser is measured by.

def _marketing_email(subject="Deals? We have got a catalogue full."):
    return email.message_from_string(
        "From: BIG W <noreply_bigw_at_bigw_com_au_abc_123@icloud.com>\n"
        f"Subject: {subject}\n"
        "Date: Fri, 4 Sep 2026 01:00:00 +0000\n"
        "MIME-Version: 1.0\n"
        'Content-Type: text/html; charset="utf-8"\n'
        "\n"
        "<html><body><h1>Our new catalogue is here</h1>"
        "<p>Shop the latest deals in store and online.</p></body></html>\n")


def test_a_catalogue_still_parses_to_a_status():
    """Which is exactly why the status check alone never caught these — the
    subject has no "cancel" or "on its way" in it, so it falls to confirmed."""
    import email_parser as ep
    rec = rp.find_parser(_marketing_email()).parse(_marketing_email())
    assert rec.status == "confirmed"
    assert rec.order_number is None and not rec.items and rec.total is None
    assert ep._looks_like_an_order(rec) is False


def test_a_catalogue_is_not_offered_as_a_candidate():
    """The fetcher's own docstring already promised None for anything that is
    not a recognisable order. The test it used was just too weak."""
    import email_parser as ep
    fetcher = ep.EmailChecker.__new__(ep.EmailChecker)
    fetcher.config = {}
    assert fetcher._build_candidate(_marketing_email(), "1", "BigW") is None


def test_every_real_order_is_still_recognised():
    """The rule has to be loose enough that a real order missing one of the
    three still counts — a cancellation carries no total, a dispatch no price."""
    import email_parser as ep
    for name in ("received.eml", "shipped.eml", "cancelled.eml",
                 "received_relayed.eml"):
        rec = rp.parse_order_email(_load(name))
        assert ep._looks_like_an_order(rec) is True, name


def test_any_one_of_the_three_is_enough():
    import email_parser as ep

    class Rec:
        order_number = None
        items = ()
        total = None

    assert ep._looks_like_an_order(Rec()) is False
    only_number = Rec(); only_number.order_number = "AUBW1"
    assert ep._looks_like_an_order(only_number) is True
    only_items = Rec(); only_items.items = [object()]
    assert ep._looks_like_an_order(only_items) is True
    only_total = Rec(); only_total.total = 12.50
    assert ep._looks_like_an_order(only_total) is True
