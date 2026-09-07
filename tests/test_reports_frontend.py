"""Reports tab wiring — the merged monthly summary + performance page.

Summary and Analytics were separate tabs showing the same profit figure and
near-identical month-by-month charts. They're one page now, so what's checked
here is that both halves are still reachable and that the duplicate chart
didn't survive the merge.
"""
import pathlib

from nav import assert_reachable, section_of

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_there_is_one_reports_tab_not_two():
    assert_reachable("reports", "money")
    assert 'id="reports-content"' in HTML
    # the two it replaced are gone from nav, panes and the mobile bar
    for gone in ('id="tab-summary"', 'id="summary-content"',
                 'id="tab-analytics"', 'id="analytics-content"'):
        assert gone not in HTML, gone
    # and neither of them is still filed in a section
    assert section_of("summary") is None
    assert section_of("analytics") is None


def test_the_month_picker_survived_the_merge():
    assert "App.summaryPrevMonth()" in HTML and "App.summaryNextMonth()" in HTML
    assert 'id="summary-month-label"' in HTML


def test_one_loader_fetches_both_halves():
    assert 'if (name === "reports")   { loadReports(); }' in JS
    assert 'if (name === "analytics")' not in JS
    block = JS[JS.index("async function loadReports"):JS.index("function _drawSummaryChart")]
    for endpoint in ("/api/summary?year=", "/api/summary/fy?year=",
                     "/api/analytics/profit", "/api/analytics/inventory"):
        assert endpoint in block, endpoint


def test_both_renderers_still_run():
    block = JS[JS.index("async function loadReports"):JS.index("function _drawSummaryChart")]
    assert "_renderSummary(s, fy)" in block
    assert "_renderAnalytics(profit, inv)" in block
    # _renderAnalytics returns markup now rather than writing to its own pane
    assert "document.getElementById(\"analytics-content\")" not in JS


def test_analytics_failing_does_not_blank_the_month_summary():
    """The month's money is the point of the page; the performance half is
    fetched with a catch so a failure there can't take it down."""
    block = JS[JS.index("async function loadReports"):JS.index("function _drawSummaryChart")]
    assert 'api.get("/api/analytics/profit").catch(() => null)' in block
    assert "(profit && inv ? _renderAnalytics(profit, inv) : \"\")" in block


def test_the_duplicate_profit_chart_is_gone():
    """Both tabs plotted profit by month — that was most of the overlap."""
    assert "_drawProfitTrendChart" not in JS
    assert "an-profit-chart" not in JS
    # the surviving chart plots revenue AND profit, so it's the richer one
    assert "function _drawSummaryChart" in JS
    assert "function _drawAgeChart" in JS


def test_reports_is_exported_and_the_old_names_are_not():
    assert "loadReports, summaryPrevMonth, summaryNextMonth," in JS
    assert "loadAnalytics," not in JS
    assert "loadSummary" not in JS


# ── Clicking a product opens its own history ─────────────────────────────────
# The all-time table says which products made money. Getting from there to
# whether one still is has to be a click on the row you are already looking at.

def test_a_product_row_opens_that_product(pytestconfig):
    from jsdom import run_app
    import shutil
    if shutil.which("node") is None:
        import pytest
        pytest.skip("node is needed to execute app.js")

    profit = {
        "totals": {"profit": 100.0, "roi_pct": 50.0, "margin_pct": 30.0,
                   "sell_through_pct": 40.0, "avg_days_to_sell": 12.0,
                   "revenue": 300.0, "units_sold": 5},
        # A name carrying markup, because these come from eBay listing titles
        # and retailer emails and were interpolated into the row raw.
        "best": [{"name": '<img src=x onerror=alert(1)>', "inventory_id": 9,
                  "units": 5, "revenue": 300.0, "profit": 100.0,
                  "roi_pct": 50.0, "margin_pct": 30.0}],
        "worst": [],
        "trend": [],
    }
    inv = {"valuation": {"units": 3, "cost_value": 10.0, "retail_value": 20.0,
                         "potential_profit": 10.0},
           "dead_stock": [], "dead_stock_value": 0.0, "aging_days": 60,
           "low_stock": [], "low_stock_threshold": 3}
    # The real /api/summary shape — the receipt above the tables reads most of
    # these, and a partial fixture only proves the renderer throws.
    summary = {"year": 2026, "month": 8, "revenue": 5414.57, "cogs": 2654.04,
               "fees_total": 236.25, "shipping_out": 156.33, "gross_profit": 2367.95,
               "net_profit": 2441.94, "bot_income": 815.0, "expenses_total": 741.01,
               "expenses_by_cat": [{"category": "Other", "total": 242.1}],
               "inv_in": 4455.35, "inv_in_units": 56, "preorder_spend": 394.0,
               "pending_count": 4, "pending_value": 1139.7,
               "sales_count": 16, "units_sold": 49}
    fy = {"fy_label": "FY26", "revenue": 5414.57, "gross_profit": 2367.95,
          "net_profit": 2441.94, "bot_income": 815.0, "expenses_total": 741.01}

    out = run_app("loadReports", {
        "/api/summary": summary, "/api/summary/fy": fy,
        "/api/stats": None, "/api/analytics/profit": profit,
        "/api/analytics/inventory": inv,
    }, ["reports-content", "summary-month-label"])
    html = out["reports-content"]

    # the row is the way in, and it knows which product it is
    assert "App.openProductPerformance(9," in html
    # …and the name is escaped rather than injected
    assert "<img src=x" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html


def test_the_performance_panel_is_reachable_from_the_app_surface():
    for fn in ("openProductPerformance", "setPerfRange"):
        assert f"function {fn}" in JS or f"async function {fn}" in JS, fn
        assert f"{fn}," in JS, f"{fn} is not exported, so the row would be dead"
