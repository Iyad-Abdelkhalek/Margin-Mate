import os

import pytest

import ebgames_account as eb

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def test_parse_preorders_extracts_only_preorders():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert len(rows) == 2
    numbers = {r["order_number"] for r in rows}
    assert numbers == {"EB123456789", "EB987654321"}
    # the Shipped order must not be treated as a preorder
    assert "EB555000111" not in numbers


def test_parse_preorders_fields():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    row = next(r for r in rows if r["order_number"] == "EB123456789")
    assert row["product_name"] == "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
    assert row["quantity"] == 2
    assert row["unit_cost"] == 59.95
    assert row["amount_paid"] == 20.00
    assert row["expected_date"] == "2026-09-15"
    assert row["supplier"] == "EB Games"


def test_signed_out_page_raises_not_empty_list():
    html = _fixture("signed_out.html")
    assert eb.is_signed_out(html) is True
    with pytest.raises(eb.EbGamesAuthError):
        eb.parse_preorders(html)


def test_authenticated_page_is_not_flagged_signed_out():
    assert eb.is_signed_out(_fixture("order_history_sample.html")) is False
