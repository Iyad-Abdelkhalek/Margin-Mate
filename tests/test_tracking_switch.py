"""Courier tracking is one switch: the tab, its page and the background poll.

It was shelved once, when the courier lookups were not reliable enough to act
on, and is back on: Australia Post and StarTrack (which refuse automated
lookups) are tracked by the emails they send, Kmart by its own guest-tracking
record, and only verified carriers are polled. The switch still has to move
the page and the poll together -- a page with no poll goes stale, and a poll
with no page calls couriers with nobody reading the answers.
"""

import pathlib

import app as mm


def _html():
    return mm.app.test_client().get("/").get_data(as_text=True)


def test_tracking_is_on():
    assert mm.TRACKING_ENABLED is True
    assert 'id="tab-tracking"' in _html()


def test_every_other_tab_is_untouched():
    html = _html()
    for tab in ("dashboard", "orders", "fetcher", "inventory", "sales",
                "listings", "preorders", "presales", "expenses", "reports",
                "settings"):
        assert f'id="tab-{tab}"' in html, f"{tab} disappeared"


def test_an_order_still_shows_its_own_tracking_details():
    src = (mm.os.path.dirname(mm.os.path.abspath(mm.__file__)))
    js = open(src + "/static/js/app.js", encoding="utf-8").read()
    assert "function trackCell(" in js
    assert '"__tracking__"' in js


def test_the_courier_poll_is_scheduled():
    mm.reschedule_courier_tracker({"tracking": {"auto_check": True, "check_interval_hours": 2}})
    assert mm.scheduler.get_job("courier_check") is not None


def test_one_switch_takes_the_whole_feature_away(monkeypatch):
    monkeypatch.setattr(mm, "TRACKING_ENABLED", False)
    try:
        assert 'id="tab-tracking"' not in _html()
        mm.reschedule_courier_tracker({"tracking": {"auto_check": True}})
        assert mm.scheduler.get_job("courier_check") is None
    finally:
        monkeypatch.setattr(mm, "TRACKING_ENABLED", True)
        mm.reschedule_courier_tracker({"tracking": {"auto_check": True}})
    assert mm.scheduler.get_job("courier_check") is not None


def test_the_page_is_the_only_thing_that_needs_gating():
    """The rail is built from the panes that exist, so gating the page takes
    the way in with it and one block is the whole switch."""
    here = mm.os.path.dirname(mm.os.path.abspath(mm.__file__))
    tpl = open(here + "/templates/index.html", encoding="utf-8").read()
    assert tpl.count("{% if tracking_enabled %}") == 1
    gate = tpl.index("{% if tracking_enabled %}")
    assert 'id="tab-tracking"' in tpl[gate:tpl.index("{% endif %}", gate)]


def test_the_rail_follows_the_panes_that_exist():
    js = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")
    live = js[js.index("function _liveSections"):js.index("function switchSection")]
    assert "document.getElementById(`tab-${t}`)" in live


def test_the_tracking_routes_are_in_place():
    rules = {str(r) for r in mm.app.url_map.iter_rules()}
    assert "/api/tracking" in rules
    assert "/api/tracking/check" in rules
