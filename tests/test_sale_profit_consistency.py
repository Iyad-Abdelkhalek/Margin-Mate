"""Every surface has to net selling fees off profit, or they disagree.

The sale modal's preview subtracted shipping AND fees, and so does every SQL
profit figure in database.py (get_stats, the analytics rollups, the tax
report). The Sales tab card did not — it computed revenue - cost - shipping
and dropped `fees` on the floor.

So the same sale read two different profits depending on where you looked, and
the card was always the optimistic one: a $55 sale costing $50 with $5.31
postage and $3.98 of eBay fees showed +$11.70 in the modal's breakdown but
-$0.31 on the card, when the truth is -$4.29. Fees are never negative, so this
could only ever flatter the number.
"""
import pathlib
import re

APP_JS = pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"


def _sales_card_profit_line():
    src = APP_JS.read_text(encoding="utf-8")
    m = re.search(r"^\s*const profit\s*=\s*revenue - cost[^;]*;", src, re.MULTILINE)
    assert m, "sales card profit calculation not found — did renderSalesList change?"
    return m.group(0)


def test_sales_card_profit_subtracts_fees():
    line = _sales_card_profit_line()
    assert "fees" in line, (
        "the Sales tab card must net selling fees off profit; without them it "
        f"overstates every sale. Found: {line.strip()}"
    )


def test_sales_card_profit_subtracts_shipping():
    assert "shipping_cost" in _sales_card_profit_line()


def test_backend_profit_sql_nets_fees_everywhere():
    """The SQL rollups are the reference definition the UI has to match."""
    src = (pathlib.Path(__file__).resolve().parent.parent / "database.py").read_text(encoding="utf-8")
    sums = re.findall(r"SUM\(\(sale_price - cost_price\) \* quantity_sold[^)]*\)[^\n]*", src)
    assert sums, "profit SQL not found"
    for s in sums:
        assert "fees" in s, f"profit SQL omits fees: {s}"
