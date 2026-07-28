"""Marketplace selling fees are recorded per sale and deducted from profit.

Before this, an eBay sale's fees were previewed in the modal but never stored,
so every profit figure — dashboard, monthly summary, analytics and the tax
report — overstated profit by the commission (~13% on eBay AU).
"""


def _stocked(db, cost=100.0, qty=10):
    return db.add_inventory_item({"product_name": "Booster Box", "quantity": qty,
                                  "cost_price": cost, "sale_price": 0})


def _sell(db, inv_id, price=200.0, fees=0.0, shipping=0.0, qty=1, date="2026-07-21"):
    sale_id, err = db.record_sale({
        "inventory_id": inv_id, "quantity_sold": qty, "sale_price": price,
        "sale_date": date, "platform": "eBay", "shipping_cost": shipping, "fees": fees,
    })
    assert err is None, err
    return sale_id


def test_fees_are_stored_on_the_sale(db):
    inv = _stocked(db)
    _sell(db, inv, price=200.0, fees=26.10)
    sale = db.get_sales()[0]
    assert sale["fees"] == 26.10


def test_fees_default_to_zero_when_not_supplied(db):
    inv = _stocked(db)
    db.record_sale({"inventory_id": inv, "quantity_sold": 1, "sale_price": 200.0,
                    "sale_date": "2026-07-21"})
    assert db.get_sales()[0]["fees"] == 0


def test_profit_deducts_fees(db):
    inv = _stocked(db, cost=100.0)
    _sell(db, inv, price=200.0, fees=26.10)
    # 200 revenue - 100 cost - 26.10 fees = 73.90
    assert round(db.get_stats()["profit"], 2) == 73.90


def test_profit_deducts_fees_and_shipping_together(db):
    inv = _stocked(db, cost=100.0)
    _sell(db, inv, price=200.0, fees=26.10, shipping=9.50)
    assert round(db.get_stats()["profit"], 2) == 64.40


def test_tax_report_treats_fees_as_a_deduction(db):
    inv = _stocked(db, cost=100.0)
    _sell(db, inv, price=200.0, fees=26.10, date="2026-07-21")
    rep = db.get_tax_report("2026-07-01", "2026-07-31")

    assert rep["fees_total"] == 26.10
    assert rep["revenue"] == 200.0
    assert rep["cogs"] == 100.0
    # fees join postage and expenses in deductions, and reduce net profit
    assert rep["total_deductions"] == 26.10
    assert rep["net_profit"] == 73.90


def test_monthly_summary_reports_fees(db):
    inv = _stocked(db, cost=100.0)
    _sell(db, inv, price=200.0, fees=26.10, date="2026-07-21")
    summary = db.get_summary(2026, 7)
    assert summary["fees_total"] == 26.10
    assert round(summary["gross_profit"], 2) == 73.90


def test_zero_fee_platforms_are_unaffected(db):
    """A cash/Facebook sale records no fee and its profit is unchanged."""
    inv = _stocked(db, cost=100.0)
    db.record_sale({"inventory_id": inv, "quantity_sold": 1, "sale_price": 200.0,
                    "sale_date": "2026-07-21", "platform": "Facebook Marketplace"})
    assert round(db.get_stats()["profit"], 2) == 100.00


import pathlib as _pathlib
JS = (_pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
      ).read_text(encoding="utf-8")


# ── The headline profit must be after fees ──────────────────────────────────
# It used to be sale - cost - shipping only, so a $129.99 eBay sale showed
# "+$54.23" in the big green box while the breakdown directly below it said
# "+$32.61". Two profit figures on one screen, and the prominent one was wrong.

def test_profit_preview_subtracts_the_selling_fee():
    assert "const fees = _renderSaleEbayFees(totalSale, totalCost, shipping, anyPrice);" in JS
    assert "const perRowFee = _saleRowIds.length > 0 ? fees / _saleRowIds.length : 0;" in JS
    assert "const profit = price - rowCost - perRow - perRowFee;" in JS


def test_the_fee_render_runs_before_the_profit_is_shown():
    """The fee isn't known until the totals are, so the order matters."""
    body = JS[JS.index("function _saleTotalProfit"):JS.index("function _saleModeChange")]
    assert body.index("_renderSaleEbayFees(") < body.index("const profit = price")
    assert body.index("const profit = price") < body.index("profit-preview")


def test_the_fee_render_reports_what_will_be_saved():
    body = JS[JS.index("function _renderSaleEbayFees"):JS.index("function _saleModeChange")]
    assert "return applied;" in body
    # a hand-typed fee on a non-eBay sale is still saved, so it still counts
    assert 'return _saleFeesTouched ? (parseFloat(feesEl?.value) || 0) : 0;' in body


def test_the_label_says_after_fees_only_when_there_are_fees():
    assert '${fees > 0 ? " (after fees)" : ""}' in JS
