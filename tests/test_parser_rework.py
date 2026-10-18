"""The parser rework, held to real emails (scrubbed) from July-October 2026.

Each test is a case the old parsers got wrong on a real inbox: an order read as
cancelled when one item was, a delivery read as a dispatch, an order nobody
recognised because a store sent it from its own domain or it was forwarded.
"""
import email
import pathlib

import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails"


def _rec(path):
    with open(FIXTURES / path, "rb") as fh:
        return rp.parse_order_email(email.message_from_binary_file(fh))


def _items(rec):
    return [(i.name, i.quantity, i.unit_price) for i in rec.items]


# ── EB Games ─────────────────────────────────────────────────────────────────

def test_eb_games_names_its_order_only_in_the_invoice_link():
    rec = _rec("ebgames/order_two_lines.eml")
    assert rec.order_number == "10230F6B4D4003B1-A"
    assert _items(rec) == [("One Piece - TCG - [OP-19] Booster", 24, None),
                           ("One Piece - TCG - [OP-19] Hangsell Booster", 24, None)]


def test_an_eb_email_covering_two_orders_is_left_to_the_account_sync():
    rec = _rec("ebgames/order_two_orders.eml")
    assert rec.order_number is None and rec.items == []


# ── Nike ─────────────────────────────────────────────────────────────────────

def test_nike_delivery_confirmed_is_delivered():
    rec = _rec("nike/delivered.eml")
    assert rec.status == "delivered" and rec.order_number


def test_nike_dispatch_finds_its_order_in_the_markup():
    rec = _rec("nike/on_its_way.eml")
    assert rec.status == "shipped" and rec.order_number.startswith("C0")


# ── Target ───────────────────────────────────────────────────────────────────

def test_target_complete_is_dispatched_not_delivered():
    rec = _rec("target/complete.eml")
    assert rec.status == "shipped"
    assert rec.tracking_number == "GPM00000001" and rec.carrier == "GoPeople"


def test_target_could_not_be_processed_cancels_the_order_it_names():
    rec = _rec("target/not_processed.eml")
    assert rec.status == "cancelled" and rec.order_number == "644335616"


# ── Kmart ────────────────────────────────────────────────────────────────────

def test_kmart_partial_dispatch_carries_the_parcels_tracking():
    rec = _rec("kmart/partially_shipped.eml")
    assert rec.status == "shipped"
    assert rec.tracking_number == "PPaaAa0AAAA0B" and rec.carrier == "Shippit"


def test_kmart_cancellation_names_only_what_went():
    rec = _rec("kmart/items_cancelled.eml")
    assert rec.status == "cancelled"
    assert _items(rec) == [("Short Extended Sleeve V-Neck T-shirt", 1, 3.0)]


def test_kmart_refund_is_money_not_a_reconfirmation():
    rec = _rec("kmart/refund.eml")
    assert rec.status == "refunded" and rec.refund_amount == 3.0 and rec.items == []


# ── Mattel ───────────────────────────────────────────────────────────────────

def test_mattel_refund_reads_the_amount_refunded():
    rec = _rec("mattel/refunded.eml")
    assert rec.status == "refunded" and rec.refund_amount == 92.0


def test_mattel_shipping_update_is_the_dispatch_with_global_e_tracking():
    rec = _rec("mattel/shipping_update.eml")
    assert rec.status == "shipped"
    assert rec.tracking_number == "EPG000000000000001" and rec.carrier == "Global-e"


# ── Stores on their own domain, Shopify's template ──────────────────────────

def test_mattel_australia_is_read_by_its_template_with_the_full_name():
    rec = _rec("shopify/mattel_au_confirmed.eml")
    assert rec.merchant == "Mattel Creations Australia"
    assert rec.order_number == "CAP50288" and rec.total == 109.98
    assert _items(rec) == [("Hot Wheels RLC Exclusive Nissan Skyline GT-R (BNR32)", 2, 44.99)]


def test_a_template_dispatch_gives_carrier_and_tracking():
    rec = _rec("shopify/mattel_au_shipped.eml")
    assert rec.status == "shipped"
    assert rec.tracking_number == "34NTQ0000001" and rec.carrier == "Australia Post"


def test_downies_own_template_is_read_without_its_links():
    rec = _rec("shopify/downies_received.eml")
    assert rec.order_number == "4186594" and rec.total == 127.5
    assert _items(rec) == [("Australia Bluey Cricket 2027 $1 Colour Silver Proof Coin", 1, 112.5)]


def test_a_raffle_entry_is_not_an_order():
    rec = _rec("shopify/raffle_entry.eml")
    assert rec.order_number is None and rec.items == [] and rec.total is None


# ── Forwarded ────────────────────────────────────────────────────────────────

def test_a_forwarded_big_w_order_is_read_as_big_w_sent_it():
    rec = _rec("bigw/forwarded_received.eml")
    assert rec.merchant == "BigW" and rec.status == "confirmed"
    assert rec.order_number == "AUBW506453801"
    assert _items(rec) == [("Pokemon TCG: 30th Celebration Elite Trainer Box", 1, 100.0)]


# ── Refunds ──────────────────────────────────────────────────────────────────

def test_jb_refund_reads_its_total():
    rec = _rec("jbhifi/refund.eml")
    assert rec.status == "refunded" and rec.refund_amount == 17.98


def test_amazon_refund_reads_the_order_and_amount():
    rec = _rec("amazon/refund.eml")
    assert rec.status == "refunded" and rec.refund_amount == 9.99
    assert rec.order_number == "D01-3001439-5535418"


# ── Secret Lair ──────────────────────────────────────────────────────────────

def test_secret_lair_confirmation():
    rec = _rec("secretlair/confirmed.eml")
    assert rec.merchant == "Secret Lair" and rec.order_number == "37193422"
    assert _items(rec) == [("Secret Lair Commander Deck: Hatsune Miku", 1, 189.18)]
