"""EB Games account scraping — parsing only.

Fixtures mirror the real EB World markup captured 2026-07-21 (names/ids
fabricated). The transport is a real Chrome driven over CDP, so it is exercised
live rather than unit-tested here; these tests pin the parsing rules that the
live capture proved, especially the status vocabulary — matching on the word
"preorder" selects exactly the CANCELLED ones, which is the trap this suite
exists to prevent.
"""
import os

import pytest

import ebgames_account as eb

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


# ── order-history listing ────────────────────────────────────────────────────

def test_only_pending_release_counts_as_an_open_preorder():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    names = [r["product_name"] for r in rows]
    assert names == ["Example TCG - Booster Box", "Example TCG - [OP18] Booster"]
    # a cancelled preorder is NOT open, and completed lines are not preorders
    joined = " ".join(names)
    assert "Cancelled" not in joined
    assert "Membership" not in joined
    assert "Shipped Item" not in joined


def test_order_number_comes_from_the_shipment_link():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert {r["order_number"] for r in rows} == {
        "AAAA1111BBBB2222-A", "CCCC3333DDDD4444-A"}
    assert all(r["supplier"] == "EB Games" for r in rows)
    assert all(r["status"] == "pending" for r in rows)


def test_listing_leaves_release_date_unknown():
    """The listing page has no release date — it must not be invented, and must
    never be filled with the order date."""
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert all(r["expected_date"] is None for r in rows)


# ── invoice detail ───────────────────────────────────────────────────────────

def test_detail_supplies_qty_unit_cost_deposit_and_release():
    d = eb.parse_order_detail(_fixture("invoice_detail.html"),
                              "Example TCG - Booster Box")
    assert d["quantity"] == 12                 # not 343103, the SKU
    assert d["unit_cost"] == 95.00             # $1140.00 / 12
    assert d["amount_paid"] == 120.00          # $10.00 ea x 12
    assert d["expected_date"] == "2026-09-03"


def test_detail_quantity_is_not_the_sku():
    d = eb.parse_order_detail(_fixture("invoice_detail.html"),
                              "Example TCG - Booster Box")
    assert d["quantity"] != 343103


# ── signed-out safety ────────────────────────────────────────────────────────

def test_signed_out_page_raises_rather_than_reporting_zero():
    html = _fixture("signed_out.html")
    assert eb.is_signed_out(html) is True
    with pytest.raises(eb.EbGamesAuthError):
        eb.parse_preorders(html)


def test_authenticated_page_is_not_flagged_signed_out():
    assert eb.is_signed_out(_fixture("order_history_sample.html")) is False


def test_empty_response_is_treated_as_signed_out():
    assert eb.is_signed_out("") is True
