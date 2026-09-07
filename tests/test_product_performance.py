"""One product's history over a window.

The all-time table says which products made money. It cannot say whether one
still is: a line that earned well in July and has been sliding since reads
exactly like a line that is climbing. This answers that, and the ways it could
lie are specific.

Identity is the first. The same goods go out under several spellings — this
ledger really does hold "First Partners Illustration Collection Series 2 -
Assorted" and "First Partner Illustration Collection Series 2" as one product
sold 24 times — so grouping on the name splits one history into two halves that
each look like a minor line.

Gaps are the second. A period with nothing sold is the most useful thing a
performance chart can say, and a series that omits it draws a straight line
over the hole.
"""
import database


def _inv(db, name, qty=0, cost=10.0, created_at="2026-01-01", sku=None):
    conn = db.get_conn()
    cur = conn.execute(
        """INSERT INTO inventory (product_name, sku, quantity, cost_price, created_at)
           VALUES (?, ?, ?, ?, ?)""", (name, sku, qty, cost, created_at))
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def _sale(db, name, qty, price, cost, sale_date, inventory_id=None,
          shipping=0.0, fees=0.0, charged=0.0):
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price,
                              sale_date, status, shipping_cost, fees,
                              shipping_charged, inventory_id)
           VALUES (?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?)""",
        (name, qty, price, cost, sale_date, shipping, fees, charged, inventory_id))
    conn.commit()
    conn.close()


# ── Identity ─────────────────────────────────────────────────────────────────

def test_one_product_sold_under_two_names_is_one_history(db):
    """The real case: the same stock row, two wordings, and by name it was two
    products that each looked half as important as the one that exists."""
    iid = _inv(db, "First Partner Illustration Collection", qty=26, cost=50)
    _sale(db, "First Partner Illustration Collection", 2, 100, 50, "2026-08-03", iid)
    _sale(db, "First Partners Illustration Collection - Assorted", 3, 100, 50,
          "2026-08-04", iid)
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-01",
                                            date_to="2026-08-31", today="2026-08-31")
    assert perf["totals"]["units"] == 5
    assert perf["totals"]["sales"] == 2


def test_the_current_name_is_the_one_shown(db):
    """Renaming the stock row renames its history, rather than leaving the panel
    titled with whatever wording the oldest sale happened to use."""
    iid = _inv(db, "Proper Name", qty=1)
    _sale(db, "old wording", 1, 10, 5, "2026-08-03", iid)
    perf = database.get_product_performance(inventory_id=iid, today="2026-08-31")
    assert perf["product"]["name"] == "Proper Name"


def test_the_all_time_table_groups_on_the_stock_row_too(db):
    """Otherwise clicking a row could not know which product it meant, and the
    table it was clicked from would disagree with the panel it opened."""
    iid = _inv(db, "One Product", qty=0, cost=50)
    _sale(db, "wording A", 2, 100, 50, "2026-08-03", iid)
    _sale(db, "wording B", 3, 100, 50, "2026-08-04", iid)
    a = database.get_profit_analytics(today="2026-08-31")
    rows = [p for p in a["best"] if p["inventory_id"] == iid]
    assert len(rows) == 1, "the same product still appears twice"
    assert rows[0]["units"] == 5
    assert rows[0]["name"] == "One Product"


# ── The window and the one before it ─────────────────────────────────────────

def test_the_comparison_window_is_the_same_length_immediately_before(db):
    iid = _inv(db, "Thing", qty=0, cost=5)
    _sale(db, "Thing", 4, 10, 5, "2026-08-20", iid)      # inside
    _sale(db, "Thing", 1, 10, 5, "2026-08-05", iid)      # the window before
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-11",
                                            date_to="2026-08-20", today="2026-08-20")
    assert perf["totals"]["units"] == 4
    assert perf["previous"]["units"] == 1
    assert perf["previous"]["from"] == "2026-08-01"
    assert perf["previous"]["to"] == "2026-08-10"
    assert perf["change"]["units_pct"] == 300.0


def test_a_first_period_reports_no_change_rather_than_plus_one_hundred(db):
    """There is only a beginning to compare against, and calling that growth is
    the flattering lie this figure exists to avoid."""
    iid = _inv(db, "New thing", qty=0, cost=5)
    _sale(db, "New thing", 4, 10, 5, "2026-08-20", iid)
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-11",
                                            date_to="2026-08-20", today="2026-08-20")
    assert perf["previous"]["units"] == 0
    assert perf["change"]["units_pct"] is None
    assert perf["change"]["profit_pct"] is None


def test_a_sale_on_the_first_and_last_day_is_inside_the_window(db):
    iid = _inv(db, "Edge", qty=0, cost=5)
    _sale(db, "Edge", 1, 10, 5, "2026-08-11", iid)
    _sale(db, "Edge", 1, 10, 5, "2026-08-20", iid)
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-11",
                                            date_to="2026-08-20", today="2026-08-20")
    assert perf["totals"]["units"] == 2


def test_all_time_starts_at_this_products_first_sale(db):
    """Not the ledger's. Opening at the first sale of anything would draw a
    chart mostly made of a product that did not exist yet."""
    other = _inv(db, "Something older", qty=0, cost=5)
    _sale(db, "Something older", 1, 10, 5, "2020-01-01", other)
    iid = _inv(db, "Newer", qty=0, cost=5)
    _sale(db, "Newer", 1, 10, 5, "2026-08-03", iid)
    perf = database.get_product_performance(inventory_id=iid, date_from="all",
                                            today="2026-08-31")
    assert perf["range"]["from"] == "2026-08-03"


# ── Buckets ──────────────────────────────────────────────────────────────────

def test_a_period_with_no_sales_is_present_and_empty(db):
    """Skipping it draws a line straight over the month nothing sold."""
    iid = _inv(db, "Patchy", qty=0, cost=5)
    _sale(db, "Patchy", 1, 10, 5, "2026-01-15", iid)
    _sale(db, "Patchy", 1, 10, 5, "2026-04-15", iid)
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-01-01",
                                            date_to="2026-06-30", today="2026-06-30")
    assert perf["range"]["bucket"] == "month"
    months = [b["period"] for b in perf["buckets"]]
    assert months == ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
    empty = next(b for b in perf["buckets"] if b["period"] == "2026-02")
    assert empty["units"] == 0
    assert empty["avg_price"] is None, "an empty period has no price, not a price of zero"


def test_short_windows_bucket_by_week_and_long_ones_by_month(db):
    """Three monthly points is not a trend, it is three numbers."""
    iid = _inv(db, "Thing", qty=0, cost=5)
    short = database.get_product_performance(inventory_id=iid, date_from="2026-08-01",
                                             date_to="2026-08-31", today="2026-08-31")
    assert short["range"]["bucket"] == "week"
    long = database.get_product_performance(inventory_id=iid, date_from="2026-01-01",
                                            date_to="2026-08-31", today="2026-08-31")
    assert long["range"]["bucket"] == "month"


def test_weekly_buckets_start_on_a_monday(db):
    iid = _inv(db, "Thing", qty=0, cost=5)
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-05",
                                            date_to="2026-08-20", today="2026-08-20")
    from datetime import date
    for b in perf["buckets"]:
        assert date.fromisoformat(b["period"]).weekday() == 0, b["period"]


# ── The figures themselves ───────────────────────────────────────────────────

def test_average_price_is_per_unit_not_per_sale(db):
    """One order of six and six orders of one are the same thing to a price
    trend. Averaging over sales makes a bundle look like a price rise."""
    iid = _inv(db, "Thing", qty=0, cost=5)
    _sale(db, "Thing", 6, 10, 5, "2026-08-03", iid)     # one sale, six units
    _sale(db, "Thing", 1, 20, 5, "2026-08-04", iid)     # one sale, one unit
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-01",
                                            date_to="2026-08-31", today="2026-08-31")
    assert perf["totals"]["units"] == 7
    assert perf["totals"]["avg_price"] == round(80 / 7, 2)   # not (10 + 20) / 2


def test_profit_matches_the_figure_the_totals_use(db):
    """A product's own page disagreeing with the report it sits inside is worse
    than either being wrong on its own."""
    iid = _inv(db, "Thing", qty=0, cost=40)
    _sale(db, "Thing", 2, 100, 40, "2026-08-03", iid, shipping=5, fees=13, charged=8)
    perf = database.get_product_performance(inventory_id=iid, date_from="2026-08-01",
                                            date_to="2026-08-31", today="2026-08-31")
    # (100-40)*2 + 8 charged - 5 postage - 13 fees
    assert perf["totals"]["profit"] == 110.0
    a = database.get_profit_analytics(today="2026-08-31")
    assert next(p for p in a["best"] if p["inventory_id"] == iid)["profit"] == 110.0


def test_it_reports_what_is_still_on_the_shelf(db):
    """The question the panel exists to answer is whether to buy more, and that
    needs what is already sitting there."""
    iid = _inv(db, "Thing", qty=26, cost=50)
    perf = database.get_product_performance(inventory_id=iid, today="2026-08-31")
    assert perf["product"]["on_hand"] == 26
    assert perf["product"]["stock_cost"] == 1300.0


def test_days_to_sell_is_this_products_own_not_the_ledger_average(db):
    fast = _inv(db, "Fast", qty=0, cost=5, created_at="2026-08-01")
    slow = _inv(db, "Slow", qty=0, cost=5, created_at="2026-01-01")
    _sale(db, "Fast", 1, 10, 5, "2026-08-03", fast)
    _sale(db, "Slow", 1, 10, 5, "2026-08-03", slow)
    assert database.get_product_performance(
        inventory_id=fast, today="2026-08-31")["avg_days_to_sell"] == 2.0


def test_a_product_that_never_sold_is_a_zero_not_an_error(db):
    iid = _inv(db, "Never sold", qty=4, cost=5)
    perf = database.get_product_performance(inventory_id=iid, date_from="all",
                                            today="2026-08-31")
    assert perf["totals"]["units"] == 0
    assert perf["totals"]["avg_price"] is None
    assert perf["avg_days_to_sell"] is None
    assert perf["sales"] == []


# ── Route ────────────────────────────────────────────────────────────────────

def test_the_route_needs_something_to_look_up(db):
    import app as mm
    c = mm.app.test_client()
    assert c.get("/api/analytics/product").status_code == 400


def test_the_route_returns_the_history(db):
    import app as mm
    iid = _inv(db, "Thing", qty=1, cost=5)
    _sale(db, "Thing", 2, 10, 5, "2026-08-03", iid)
    r = mm.app.test_client().get(
        f"/api/analytics/product?inventory_id={iid}&from=2026-08-01&to=2026-08-31")
    assert r.status_code == 200
    assert r.get_json()["totals"]["units"] == 2
