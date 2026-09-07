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
