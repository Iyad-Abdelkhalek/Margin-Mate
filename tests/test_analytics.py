"""Profit analytics (best/worst SKUs, ROI, sell-through, days-to-sell, trend) and
inventory intelligence (valuation, low-stock, aging/dead-stock)."""
import database


def _inv(db, name, qty, cost, created_at, sale_price=None, sku=None):
    conn = db.get_conn()
    cur = conn.execute(
        """INSERT INTO inventory (product_name, sku, quantity, cost_price, sale_price, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (name, sku, qty, cost, sale_price, created_at))
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def _sale(db, name, qty, price, cost, sale_date, inventory_id=None, shipping=0.0):
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price,
                              sale_date, status, shipping_cost, inventory_id)
           VALUES (?, ?, ?, ?, ?, 'completed', ?, ?)""",
        (name, qty, price, cost, sale_date, shipping, inventory_id))
    conn.commit()
    conn.close()


# ── Profit analytics ─────────────────────────────────────────────────────────

def test_best_and_worst_skus_by_profit(db):
    _sale(db, "Winner", 2, 100, 40, "2026-03-01", shipping=5)   # profit (60*2)-5 = 115
    _sale(db, "Loser",  1,  50, 60, "2026-03-02")               # profit -10
    a = database.get_profit_analytics(today="2026-03-15")
    assert a["best"][0]["name"] == "Winner"
    assert a["best"][0]["profit"] == 115
    assert a["best"][0]["roi_pct"] == round(115 / 80 * 100, 1)
    assert any(p["name"] == "Loser" and p["profit"] == -10 for p in a["worst"])


def test_profit_totals_and_efficiency(db):
    _sale(db, "A", 2, 100, 40, "2026-03-01", shipping=5)   # rev200 cogs80 profit115
    _sale(db, "B", 1,  50, 60, "2026-03-02")               # rev50 cogs60 profit-10
    _inv(db, "On hand", 3, 10, "2026-03-01")               # 3 units still in stock
    t = database.get_profit_analytics(today="2026-03-15")["totals"]
    assert t["revenue"] == 250 and t["profit"] == 105 and t["units_sold"] == 3
    assert t["margin_pct"] == round(105 / 250 * 100, 1)
    assert t["sell_through_pct"] == round(3 / (3 + 3) * 100, 1)   # 50%


def test_avg_days_to_sell_uses_inventory_created(db):
    iid = _inv(db, "Card", 1, 20, "2026-03-01")
    _sale(db, "Card", 1, 50, 20, "2026-03-11", inventory_id=iid)   # 10 days
    t = database.get_profit_analytics(today="2026-03-20")["totals"]
    assert t["avg_days_to_sell"] == 10.0


def test_profit_trend_is_continuous(db):
    _sale(db, "A", 1, 100, 40, "2026-02-15")   # profit 60 in Feb
    a = database.get_profit_analytics(today="2026-03-15", trend_months=3)
    months = [x["month"] for x in a["trend"]]
    assert months == ["2026-01", "2026-02", "2026-03"]     # continuous, gaps filled
    feb = next(x for x in a["trend"] if x["month"] == "2026-02")
    assert feb["profit"] == 60
    assert next(x for x in a["trend"] if x["month"] == "2026-03")["profit"] == 0.0


# ── Inventory intelligence ───────────────────────────────────────────────────

def test_inventory_valuation(db):
    _inv(db, "X", 4, 10, "2026-03-01", sale_price=25)   # cost 40, retail 100
    _inv(db, "Y", 2, 30, "2026-03-01", sale_price=50)   # cost 60, retail 100
    v = database.get_inventory_intelligence(today="2026-03-15")["valuation"]
    assert v["units"] == 6
    assert v["cost_value"] == 100
    assert v["retail_value"] == 200
    assert v["potential_profit"] == 100


def test_low_stock_alerts(db):
    _inv(db, "Low", 2, 10, "2026-03-01")
    _inv(db, "Fine", 20, 10, "2026-03-01")
    r = database.get_inventory_intelligence(low_stock_threshold=3, today="2026-03-15")
    names = [x["name"] for x in r["low_stock"]]
    assert names == ["Low"]


def test_dead_stock_aging(db):
    _inv(db, "Fresh", 1, 10, "2026-03-01")     # 14 days old
    _inv(db, "Stale", 2, 25, "2025-11-01")     # ~134 days old
    r = database.get_inventory_intelligence(aging_days=60, today="2026-03-15")
    assert [x["name"] for x in r["dead_stock"]] == ["Stale"]
    assert r["dead_stock"][0]["days_in_stock"] >= 60
    assert r["dead_stock_value"] == 50          # 2 * 25
    # age buckets cover every dollar of cost value
    total_bucketed = sum(b["value"] for b in r["age_buckets"])
    assert total_bucketed == 10 + 50            # Fresh 10 + Stale 50


# ── API routes ───────────────────────────────────────────────────────────────

def test_analytics_routes(db):
    import app as app_module
    _sale(db, "A", 2, 100, 40, "2026-03-01", shipping=5)
    _inv(db, "Stale", 2, 25, "2025-11-01")
    client = app_module.app.test_client()

    p = client.get("/api/analytics/profit")
    assert p.status_code == 200
    assert p.get_json()["best"][0]["name"] == "A"

    inv = client.get("/api/analytics/inventory")
    assert inv.status_code == 200
    assert inv.get_json()["valuation"]["cost_value"] == 50
