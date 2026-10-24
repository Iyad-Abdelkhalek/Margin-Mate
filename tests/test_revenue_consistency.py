"""One sale has one revenue and one profit, whichever screen shows it.

Products and Performance counted the postage a buyer paid as revenue; the
Dashboard, the Today strip, Reports and the financial-year totals did not, yet
still deducted the postage we paid -- so they understated profit by every
dollar of postage buyers had paid ($300.69 on the real ledger). The Dashboard's
Today / This week / This month cards also never deducted selling fees, so they
overstated profit by the fee bill.
"""
import pytest

DAY = "2026-10-21"

# One eBay sale: 2 x $100, buyer paid $12 postage, we paid $9.50 to post it,
# $26.10 in fees, and the goods cost $60 each.
REVENUE = 212.00                                # 200 + 12
PROFIT = 212.00 - 120.00 - 9.50 - 26.10         # 56.40


@pytest.fixture
def one_sale(db):
    inv = db.add_inventory_item({"product_name": "Booster Box", "quantity": 5,
                                 "cost_price": 60.0, "sale_price": 0})
    sale_id, err = db.record_sale({
        "inventory_id": inv, "quantity_sold": 2, "sale_price": 200.0,
        "sale_date": DAY, "platform": "eBay", "shipping_cost": 9.50, "fees": 26.10,
    })
    assert err is None, err
    conn = db.get_conn()
    conn.execute("UPDATE sales SET shipping_charged = 12.0 WHERE id = ?", (sale_id,))
    conn.commit()
    conn.close()
    return db


def test_stats_count_the_postage_the_buyer_paid(one_sale):
    s = one_sale.get_stats()
    assert s["revenue"] == REVENUE
    assert s["postage_in"] == 12.0
    assert s["product_profit"] == round(PROFIT, 2)


def test_the_monthly_and_year_summaries_agree(one_sale):
    for p in (one_sale.get_summary(2026, 10), one_sale.get_fy_summary(2026, 10)):
        assert p["revenue"] == REVENUE
        assert p["postage_in"] == 12.0
        assert p["gross_profit"] == round(PROFIT, 2)
        # The parts the Reports receipt prints have to add up to its total.
        assert round(p["revenue"] - p["cogs"] - p["fees_total"] - p["shipping_out"], 2) \
            == p["gross_profit"]


def test_the_dashboard_cards_deduct_fees_and_count_postage(one_sale):
    d = one_sale.get_dashboard(today=DAY)
    for period in ("today", "week", "month"):
        assert d[period]["revenue"] == REVENUE, period
        assert d[period]["profit"] == round(PROFIT, 2), period
    assert d["top_sellers"][0]["revenue"] == REVENUE
    assert d["top_sellers"][0]["profit"] == round(PROFIT, 2)
    assert d["trend"][-1] == {"date": DAY, "revenue": REVENUE, "profit": round(PROFIT, 2)}


def test_every_screen_reports_the_same_numbers(one_sale):
    stats = one_sale.get_stats()
    month = one_sale.get_summary(2026, 10)
    year = one_sale.get_fy_summary(2026, 10)
    dash = one_sale.get_dashboard(today=DAY)["month"]
    products = one_sale.get_profit_analytics(today=DAY)["totals"]
    revenues = {stats["revenue"], month["revenue"], year["revenue"],
                dash["revenue"], products["revenue"]}
    profits = {stats["product_profit"], month["gross_profit"], year["gross_profit"],
               dash["profit"], products["profit"]}
    assert revenues == {REVENUE}
    assert profits == {round(PROFIT, 2)}


# ── Presales held ─────────────────────────────────────────────────────────────

def test_presales_held_is_the_money_taken_for_goods_not_yet_landed(db):
    # Paid in full: the whole price, buyer's postage included, is in hand.
    db.add_presale({"customer": "Jake", "quantity": 1, "sale_price": 100,
                    "shipping_charged": 10, "payment_type": "full"})
    # A deposit: only the deposit is in hand, the rest is still owed.
    db.add_presale({"customer": "Sam", "quantity": 2, "sale_price": 40,
                    "payment_type": "partial", "deposit_amount": 30})
    s = db.get_stats()
    assert s["presales_held"] == 140.0           # 110 + 30
    assert s["presales_owed"] == 50.0            # 80 - 30
    assert s["presales_count"] == 2


def test_presales_held_is_not_revenue(db):
    db.add_presale({"customer": "Jake", "quantity": 1, "sale_price": 100,
                    "payment_type": "full"})
    s = db.get_stats()
    assert s["presales_held"] == 100.0
    assert s["revenue"] == 0


def test_an_arrived_presale_leaves_held_and_becomes_revenue(db):
    pid = db.add_presale({"customer": "Jake", "quantity": 1, "sale_price": 100,
                          "cost_price": 60, "payment_type": "full"})
    db.mark_presale_arrived(pid, sale_date=DAY, shipping_cost=0)
    s = db.get_stats()
    assert s["presales_held"] == 0
    assert s["presales_count"] == 0
    assert s["revenue"] == 100.0
