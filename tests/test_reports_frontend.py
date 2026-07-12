"""Reports tab wiring — the nav item, pane, controls, and JS controllers exist
and are connected (mirrors the other *_frontend contract tests)."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_index_has_reports_tab_and_controls():
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="reports"' in html            # nav item
    assert 'id="tab-reports"' in html              # pane
    assert 'id="report-fy"' in html                # FY picker
    assert "App.exportTaxCsv()" in html            # export button
    assert "App.printTaxReport()" in html          # print button


def test_appjs_wires_report_controllers():
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'if (name === "reports")' in js         # switchTab dispatch
    for fn in ("async function loadTaxReport", "function _renderTaxReport",
               "function exportTaxCsv", "function printTaxReport"):
        assert fn in js, fn
    # exported on the public App object
    assert "loadTaxReport, exportTaxCsv, printTaxReport" in js
