"""Contract tests: Tracking timeline tab markup + JS wiring."""
import pathlib

ROOT = pathlib.Path(__file__).parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")


def test_tracking_tab_markup_present():
    assert 'id="tab-tracking"' in HTML
    assert 'data-tab="tracking"' in HTML          # nav item
    assert 'id="tracking-list"' in HTML


def test_tracking_controller_present():
    for fn in ("loadTracking", "checkTracking", "_toggleTrackingEvents"):
        assert fn in JS, fn
    assert "/api/tracking" in JS
    assert "/api/tracking/check" in JS


def test_switchtab_wires_tracking():
    assert 'name === "tracking"' in JS


def test_tracking_styles_exist():
    assert ".track-card" in CSS
    assert ".track-timeline" in CSS
