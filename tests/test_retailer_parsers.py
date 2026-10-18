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


class TestAmazonCancelledVoluntary:
    """User-initiated cancellation: 'Item cancelled successfully: ...'"""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("amazon/cancelled_voluntary.eml"))

    def test_status_cancelled(self, rec):
        assert rec.status == "cancelled"
        assert rec.order_number == "249-8793822-8574235"

    def test_item_with_whole_dollar_price(self, rec):
        # This email prices the item as "100 AUD" — no decimals
        assert len(rec.items) == 1
        assert rec.items[0].name == "Pokemon TCG Mega Evolutions 4 Elite Trainer Box"
        assert rec.items[0].quantity == 1
        assert rec.items[0].unit_price == 100.0

    def test_no_review_needed(self, rec):
        assert rec.needs_review is False


class TestAmazonCancelledByAmazon:
    """Supplier cancellation: 'Important Information Regarding Your ... Order #...'"""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("amazon/cancelled_by_amazon.eml"))

    def test_status_cancelled_from_body_confirmation(self, rec):
        # Subject is generic; the body says "we've had to cancel them from your order"
        assert rec.status == "cancelled"
        assert rec.order_number == "249-5149556-3776617"

    def test_item_name_from_free_text_body(self, rec):
        # No line-item block here — name appears after "for the following item(s):"
        assert len(rec.items) == 1
        assert rec.items[0].name == "Pokemon TCG Mega Evolutions 1 Enhance DISPLAY"
        assert rec.items[0].unit_price is None

    def test_no_review_needed(self, rec):
        assert rec.needs_review is False


def test_important_information_without_cancel_language_is_flagged():
    """The generic 'Important Information' subject must not blindly map to cancelled."""
    msg = _make_email(
        '"Amazon.com.au" <order-update@amazon.com.au>',
        "Important Information Regarding Your Amazon.com.au Order #123-4567890-1234567",
        "Hello, there is a delay with your order #123-4567890-1234567. New arrival date: soon.",
    )
    rec = rp.parse_order_email(msg)
    assert rec.status is None
    assert rec.needs_review is True


# ── Target AU ────────────────────────────────────────────────────────────────

class TestTargetConfirmed:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("target/confirmed.eml"))

    def test_identity_and_status(self, rec):
        assert rec.merchant == "Target"
        assert rec.status == "confirmed"
        assert rec.order_number == "582131072"

    def test_order_date_from_labelled_body_field(self, rec):
        # "Order Placed: 03/07/2026" is DD/MM/YYYY (AU)
        assert rec.order_date == "2026-07-03"

    def test_line_item_with_sku(self, rec):
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.name == "Pokemon TCG: First Partners Illustration Collection Series 2 - Assorted"
        # "Item Code" is wrapped in zero-width non-joiners in the HTML — must be stripped
        assert item.sku == "72979174"
        assert item.quantity == 1
        assert item.unit_price == 30.00

    def test_total_and_delivery_method(self, rec):
        assert rec.total == 30.00
        assert rec.delivery_method == "delivery"
        assert rec.needs_review is False


class TestTargetShipped:
    """Target's shipped email is HTML-only — no plain-text part at all."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("target/shipped.eml"))

    def test_identity_and_status(self, rec):
        assert rec.merchant == "Target"
        assert rec.status == "shipped"
        assert rec.order_number == "582131072"

    def test_order_date_taken_from_labelled_field_even_on_shipped(self, rec):
        # Unlike Amazon, Target repeats "Order Placed: 03/07/2026" on every email
        assert rec.order_date == "2026-07-03"

    def test_gopeople_tracking_extracted(self, rec):
        assert rec.tracking_number == "GPM00000001"
        assert rec.carrier == "GoPeople"
        assert "gopeople.com.au" in rec.tracking_url

    def test_estimated_delivery_resolves_yearless_date(self, rec):
        # "Estimate delivery time: Friday, 10 July" — year comes from the email date
        assert rec.estimated_delivery == "2026-07-10"

    def test_line_item_still_present(self, rec):
        assert len(rec.items) == 1
        assert rec.items[0].sku == "72979174"
        assert rec.items[0].unit_price == 30.00
        assert rec.needs_review is False


class TestTargetShippedAuspost:
    """Same template, Australia Post consignment (digit-prefixed format)."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("target/shipped_auspost.eml"))

    def test_core_fields(self, rec):
        assert rec.status == "shipped"
        assert rec.order_number == "426346536"
        assert rec.order_date == "2025-11-17"

    def test_auspost_tracking_detected(self, rec):
        assert rec.tracking_number == "36UAR00000001"
        assert rec.carrier == "Australia Post"
        assert "auspost.com.au" in rec.tracking_url

    def test_item_with_qty_5(self, rec):
        assert len(rec.items) == 1
        assert rec.items[0].name == "Pokemon TCG: Mega Evolution - Phantasmal Flames Blisters - Assorted"
        assert rec.items[0].sku == "72086971"
        assert rec.items[0].quantity == 5
        assert rec.items[0].unit_price == 8.50
        assert rec.total == 42.50

    def test_eta_november(self, rec):
        # "Monday, 24 November" with email dated 17 Nov 2025
        assert rec.estimated_delivery == "2025-11-24"


class TestTargetShippedCouriersPlease:
    """Couriers Please consignments are mixed-case ('PPAa00A0A0aaa')."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("target/shipped_couriersplease.eml"))

    def test_core_fields(self, rec):
        assert rec.status == "shipped"
        assert rec.order_number == "576433627"
        assert rec.order_date == "2026-06-16"

    def test_mixed_case_couriers_please_tracking(self, rec):
        assert rec.tracking_number == "PPAa00A0A0aaa"
        assert rec.carrier == "Couriers Please"
        assert "couriersplease.com.au" in rec.tracking_url

    def test_item_and_eta(self, rec):
        assert rec.items[0].sku == "69562792"
        assert rec.items[0].unit_price == 0.50
        assert rec.total == 0.50
        assert rec.estimated_delivery == "2026-06-23"


class TestTargetCancelled:
    """'Order update: Order cancelled' — insufficient stock, refund promised."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("target/cancelled.eml"))

    def test_status_cancelled(self, rec):
        assert rec.status == "cancelled"
        assert rec.order_number == "559264496"
        assert rec.order_date == "2026-04-24"

    def test_cancelled_item_details(self, rec):
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.name.startswith("Pokemon TCG: Mega Evolution")
        assert item.name.endswith("- Assorted")
        assert item.sku == "72474310"
        assert item.quantity == 1
        assert item.unit_price == 44.00

    def test_total_and_no_review(self, rec):
        assert rec.total == 44.00
        assert rec.tracking_number is None
        assert rec.needs_review is False


# ── Kmart AU ─────────────────────────────────────────────────────────────────

class TestKmartInvoice:
    """The tax-invoice email is the only one carrying the item line + SKU."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("kmart/invoice.eml"))

    def test_identity(self, rec):
        assert rec.merchant == "Kmart"
        assert rec.status == "confirmed"
        assert rec.order_number == "620123990"

    def test_order_date_ddmmyyyy(self, rec):
        assert rec.order_date == "2026-04-27"

    def test_line_item_with_sku_qty_price(self, rec):
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.sku == "43756032"
        assert item.quantity == 10
        assert item.unit_price == 7.65
        # Kmart truncates the product name in the email — SKU is the reliable key
        assert item.name.startswith("Pokemon Trading Card Game")

    def test_preorder_release_date_as_estimated_delivery(self, rec):
        assert rec.estimated_delivery == "2026-05-22"

    def test_order_total_is_captured(self, rec):
        # Was silently None, so Kmart orders imported with no price at all
        assert rec.total == 76.50


class TestKmartTotals:
    @pytest.mark.parametrize("fixture", ["kmart/confirmed.eml", "kmart/invoice.eml"])
    def test_order_total_incl_gst(self, fixture):
        assert rp.parse_order_email(load(fixture)).total == 76.50

    def test_total_is_not_invented_when_absent(self):
        # "Order Received" carries no money; a guess would be worse than None
        assert rp.parse_order_email(load("kmart/received.eml")).total is None


class TestKmartLifecycle:
    @pytest.mark.parametrize("fixture,status", [
        ("kmart/received.eml", "confirmed"),
        ("kmart/confirmed.eml", "confirmed"),
        ("kmart/shipped.eml", "shipped"),
        ("kmart/cancelled.eml", "cancelled"),
    ])
    def test_status(self, fixture, status):
        rec = rp.parse_order_email(load(fixture))
        assert rec.merchant == "Kmart"
        assert rec.status == status

    def test_cancelled_order_number_differs(self):
        rec = rp.parse_order_email(load("kmart/cancelled.eml"))
        assert rec.order_number == "632500982"
        assert rec.order_date == "2026-06-11"

    def test_a_dispatch_lists_only_the_parcel_it_is_about(self):
        # A dispatch names the lines in that parcel. It merges into the order by
        # number and never replaces the order's own lines (test_order_lifecycle).
        rec = rp.parse_order_email(load("kmart/shipped.eml"))
        assert rec.status == "shipped"
        assert all(i.sku and i.quantity >= 1 for i in rec.items)


# ── BIG W ────────────────────────────────────────────────────────────────────

class TestBigWReceived:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("bigw/received.eml"))

    def test_identity(self, rec):
        assert rec.merchant == "BigW"
        assert rec.status == "confirmed"
        assert rec.order_number == "AUBW429121858"

    def test_order_date_dd_mon_yyyy(self, rec):
        assert rec.order_date == "2025-08-27"

    def test_full_line_item(self, rec):
        # BIG W gives the full product name + product code (no lookup needed)
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.sku == "6039990"
        assert item.name.startswith("Pok") and "Prismatic Evolutions" in item.name
        assert item.quantity == 1
        assert item.unit_price == 140.00

    def test_preorder_release_date(self, rec):
        assert rec.estimated_delivery == "2025-10-10"


class TestBigWShipped:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("bigw/shipped.eml"))

    def test_status_and_order(self, rec):
        assert rec.status == "shipped"
        assert rec.order_number == "AUBW429121858"

    def test_shippit_tracking_extracted_from_redirect(self, rec):
        # The Shippit link is wrapped in an AWS awstrack.me redirect
        assert rec.tracking_number == "ppaaaaaaaaa0d"
        assert rec.carrier == "Shippit"
        assert rec.tracking_url == "https://app.shippit.com/tracking/ppaaaaaaaaa0d"


class TestBigWCancelled:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("bigw/cancelled.eml"))

    def test_status_order_item(self, rec):
        assert rec.status == "cancelled"
        assert rec.order_number == "AUBW403479653"
        assert rec.order_date == "2025-03-03"
        assert len(rec.items) == 1
        assert rec.items[0].sku == "334503"
        assert rec.items[0].name == "Pokemon TCG Scarlet & Violet 151 Booster Bundle Set"
        assert rec.items[0].quantity == 1
        assert rec.items[0].unit_price == 40.00


# ── JB Hi-Fi ─────────────────────────────────────────────────────────────────

class TestJBHifiConfirmed:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("jbhifi/confirmed.eml"))

    def test_identity(self, rec):
        assert rec.merchant == "JBHiFi"
        assert rec.status == "confirmed"
        assert rec.order_number == "JB-25977146"

    def test_order_date_placed_on(self, rec):
        assert rec.order_date == "2026-06-03"

    def test_line_item(self, rec):
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.name.startswith("Pokemon TCG - Scarlet & Violet")
        assert item.quantity == 1
        assert item.unit_price == 19.00

    def test_total_and_preorder_release(self, rec):
        assert rec.total == 24.99
        assert rec.estimated_delivery == "2026-06-27"


class TestJBHifiTwoShipments:
    """JB splits an order across shipments and prints one "x <qty>" block per
    shipment, so two of the same product arrive as two blocks of "x 1" under a
    "Shipment #2:" heading -- never one block of "x 2".

    Reading only the first block recorded one unit out of two. Both $279.98
    PS5 controller orders on 10 September 2026 were $134.00 x 1 twice, and the
    second controller was never tracked: not in the stock count, not sellable
    as a presale, and not in the cost basis.

    The give-away is that the order total does not reconcile. $134.00 plus
    $11.98 delivery is $145.98, not $279.98 -- two units plus delivery is.
    """

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("jbhifi/confirmed_two_shipments.eml"))

    def test_both_shipments_are_read(self, rec):
        assert len(rec.items) == 2

    def test_the_units_add_up_to_what_was_bought(self, rec):
        """The order's quantity is the sum of its lines, so this is the number
        that decides how many units the ledger believes you own."""
        assert sum(i.quantity for i in rec.items) == 2

    def test_each_line_keeps_its_own_price(self, rec):
        """Not the order total, and not the subtotal -- the price of one unit,
        which is what the FIFO cost basis is built from."""
        assert [i.unit_price for i in rec.items] == [134.00, 134.00]

    def test_the_lines_reconcile_with_the_order_total(self, rec):
        """$134.00 x 2 plus $11.98 delivery. At one line it came to $145.98
        against a $279.98 order and nothing complained."""
        assert rec.total == 279.98
        goods = sum(i.quantity * i.unit_price for i in rec.items)
        assert round(rec.total - goods, 2) == 11.98

    def test_it_is_still_one_product(self, rec):
        assert all(i.name.startswith("PS5 PlayStation 5 DualSense") for i in rec.items)

    def test_the_release_date_still_lands(self, rec):
        assert rec.estimated_delivery == "2026-11-19"

    def test_a_single_shipment_order_is_unchanged(self):
        """The common case, and the one that hid this: at one line per order
        reading the first is reading all of them."""
        one = rp.parse_order_email(load("jbhifi/confirmed.eml"))
        assert len(one.items) == 1
        assert one.items[0].quantity == 1
        assert one.items[0].unit_price == 19.00


class TestJBHifiShipped:
    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("jbhifi/shipped.eml"))

    def test_status_and_auspost_tracking(self, rec):
        assert rec.status == "shipped"
        assert rec.order_number == "JB-25977146"
        assert rec.tracking_number == "36CWQ0000001"
        assert rec.carrier == "Australia Post"
        assert "auspost.com.au" in rec.tracking_url


class TestJBHifiInvoiceAndCancelled:
    def test_invoice_parses_as_confirmed(self):
        # The tax invoice (PDF attached) repeats the order summary in its body —
        # it classifies as confirmed and merges with the confirmation by order number
        rec = rp.parse_order_email(load("jbhifi/invoice.eml"))
        assert rec.status == "confirmed"
        assert rec.order_number == "JB-25977146"
        if rec.items:
            assert rec.items[0].name.startswith("Pokemon TCG - Scarlet & Violet")

    def test_cancelled(self):
        rec = rp.parse_order_email(load("jbhifi/cancelled.eml"))
        assert rec.status == "cancelled"
        assert rec.order_number == "JB-25984653"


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


# ── JB Hi-Fi NZ ──────────────────────────────────────────────────────────────

class TestJBHifiNZ:
    """Same template as AU, but a different domain, order prefix and currency."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("jbhifi_nz/confirmed.eml"))

    def test_routed_to_the_nz_parser_not_au(self, rec):
        # jbhifi.co.nz doesn't contain jbhifi.com.au, so AU can't claim it —
        # but before this parser existed nothing matched and the email was dropped
        assert rec.merchant == "JBHiFiNZ"

    def test_nz_order_number_prefix(self, rec):
        assert rec.order_number == "JBNZ-1385609"

    def test_amount_is_recorded_in_nzd(self, rec):
        assert rec.total == 264.99
        assert rec.currency == "NZD"

    def test_preorder_release_date(self, rec):
        assert rec.estimated_delivery == "2026-10-02"

    def test_line_item_price_is_per_unit_not_the_line_total(self, rec):
        # JB prints the line total beside the item; at qty 10 that recorded
        # $240 as the unit cost
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.quantity == 10
        assert item.unit_price == 24.00
        assert round(item.unit_price * item.quantity, 2) == 240.00

    def test_au_order_numbers_are_not_claimed_by_nz(self):
        au = rp.parse_order_email(load("jbhifi/confirmed.eml"))
        assert au.merchant == "JBHiFi"
        assert au.currency == "AUD"
        assert au.order_number.startswith("JB-")


# ── Premium Bandai AU ────────────────────────────────────────────────────────

class TestBandaiConfirmed:
    """Sender is p-bandai.com — NOT premiumbandai.com.au or bandai.com.au, so a
    guessed domain would have matched nothing at all."""

    @pytest.fixture(scope="class")
    def rec(self):
        return rp.parse_order_email(load("bandai/confirmed.eml"))

    def test_identity_and_status(self, rec):
        assert rec.merchant == "Bandai"
        assert rec.status == "confirmed"

    def test_order_number_from_labelled_block(self, rec):
        assert rec.order_number == "1000877980"

    def test_order_date(self, rec):
        # "[Order Date]  16 Jul. 2026" — note the abbreviation carries a period
        assert rec.order_date == "2026-07-16"

    def test_total_is_the_amount_charged_not_the_item_subtotal(self, rec):
        # Item Total 13.82 + Shipping 28.00 + Tax 4.18 = 46.00 landed
        assert rec.total == 46.00

    def test_line_item(self, rec):
        assert len(rec.items) == 1
        item = rec.items[0]
        assert item.name.startswith("ONE PIECE CARD GAME Premium Card Collection")
        assert item.quantity == 1
        assert item.unit_price == 13.82

    def test_clean_parse_needs_no_review(self, rec):
        assert rec.needs_review is False


def test_bandai_price_line_handles_non_ascii_operators():
    """The email uses U+00D7 for x and the FULLWIDTH U+FF1D for =, so an ASCII
    pattern silently matches nothing."""
    bandai = next(p for p in rp.PARSER_REGISTRY if p.merchant == "Bandai")
    text = "Some Product Name\n  AU$ 13.82 \u00d7 3 \uff1d AU$ 41.46\n"
    items = bandai._extract_items(text)
    assert len(items) == 1
    assert items[0].quantity == 3 and items[0].unit_price == 13.82


def test_bandai_flags_an_unrecognised_layout():
    """A format change must be flagged for review, not silently half-parsed."""
    msg = _make_email('"PREMIUM BANDAI AU" <info-au@p-bandai.com>',
                      "[PREMIUM BANDAI] Order Confirmation",
                      "Totally different layout with no labelled fields.")
    rec = rp.parse_order_email(msg)
    assert rec.needs_review is True
    assert any("order number" in r for r in rec.review_reasons)
