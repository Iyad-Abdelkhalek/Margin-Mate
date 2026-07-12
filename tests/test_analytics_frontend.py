"""Analytics tab wiring — nav item, pane, and JS controllers are connected."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_index_has_analytics_tab():
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="analytics"' in html
    assert 'id="tab-analytics"' in html
    assert 'id="analytics-content"' in html


def test_appjs_wires_analytics_controllers():
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'if (name === "analytics")' in js
    for fn in ("async function loadAnalytics", "function _renderAnalytics",
               "function _drawProfitTrendChart", "function _drawAgeChart"):
        assert fn in js, fn
    assert "loadAnalytics," in js       # exported
    # pulls from both analytics endpoints
    assert "/api/analytics/profit" in js and "/api/analytics/inventory" in js
