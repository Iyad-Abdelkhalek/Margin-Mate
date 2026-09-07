"""Courier tracking is shelved, and shelving it means the poll too.

The statuses it produced were not reliable enough to act on, so the tab is gone.
The background courier check matters just as much: it defaulted to ON every six
hours, so hiding only the page would have left a shelved feature calling
couriers forever with nobody reading the answers.

Deliberately one switch over deleted code. The parsers, the routes and the
ledger's tracking columns are all fine — it is the courier lookups that are not
— and this is meant to come back, so TRACKING_ENABLED restores the sidebar
entry, the page and the poll together.
"""

import pathlib

import app as mm


def _html():
    return mm.app.test_client().get("/").get_data(as_text=True)


def test_the_tab_is_not_offered_while_it_is_shelved():
    assert mm.TRACKING_ENABLED is False, "tracking was switched back on"
    html = _html()
    assert 'id="tab-tracking"' not in html, "the Tracking page is still rendered"


def test_every_other_tab_is_untouched():
    """Hiding one section must not take its neighbours with it."""
    html = _html()
    for tab in ("dashboard", "orders", "fetcher", "inventory", "sales",
                "listings", "preorders", "presales", "expenses", "reports",
                "settings"):
        assert f'id="tab-{tab}"' in html, f"{tab} disappeared"


def test_an_order_still_shows_its_own_tracking_details():
    """The Orders detail panel has its own tracking cell, which is a different
    thing from the tab and stays."""
    src = (mm.os.path.dirname(mm.os.path.abspath(mm.__file__)))
    js = open(src + "/static/js/app.js", encoding="utf-8").read()
    assert "function trackCell(" in js
    assert '"__tracking__"' in js


def test_the_courier_poll_is_not_scheduled():
    """A shelved feature must not keep calling couriers in the background."""
    cfg = mm.load_config()
    mm.reschedule_courier_tracker(cfg)
    assert mm.scheduler.get_job("courier_check") is None


def test_the_poll_stays_off_even_when_config_asks_for_it():
    """tracking.auto_check defaults to True and there is no config entry, so the
    switch has to win or the job comes straight back."""
    mm.reschedule_courier_tracker({"tracking": {"auto_check": True,
                                                "check_interval_hours": 6}})
    assert mm.scheduler.get_job("courier_check") is None


def test_one_switch_brings_the_whole_feature_back(monkeypatch):
    """The point of a switch rather than a deletion."""
    monkeypatch.setattr(mm, "TRACKING_ENABLED", True)
    html = _html()
    assert 'id="tab-tracking"' in html
    try:
        mm.reschedule_courier_tracker({"tracking": {"auto_check": True}})
        assert mm.scheduler.get_job("courier_check") is not None
    finally:
        monkeypatch.setattr(mm, "TRACKING_ENABLED", False)
        mm.reschedule_courier_tracker(mm.load_config())
    assert mm.scheduler.get_job("courier_check") is None


def test_the_page_is_the_only_thing_that_needs_gating():
    """It used to take three {% if %} blocks — the page, the nav entry, and the
    "Parcels" heading that would otherwise sit alone over an empty group — and
    each was a chance to re-enable one without the others. The rail is built
    from the panes that exist, so gating the page now takes the way in with it
    and one block is the whole switch."""
    here = mm.os.path.dirname(mm.os.path.abspath(mm.__file__))
    tpl = open(here + "/templates/index.html", encoding="utf-8").read()
    assert tpl.count("{% if tracking_enabled %}") == 1
    gate = tpl.index("{% if tracking_enabled %}")
    assert 'id="tab-tracking"' in tpl[gate:tpl.index("{% endif %}", gate)]


def test_no_way_in_is_rendered_while_the_page_is_off():
    """A rail entry over a pane that is not there throws the moment it is
    pressed, so the entry has to disappear with the page."""
    html = _html()
    assert 'id="tab-tracking"' not in html
    js = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")
    live = js[js.index("function _liveSections"):js.index("function switchSection")]
    assert "document.getElementById(`tab-${t}`)" in live


def test_the_tracking_routes_are_left_in_place():
    """Shelved, not removed: the API stays so switching back needs no rebuild."""
    rules = {str(r) for r in mm.app.url_map.iter_rules()}
    assert "/api/tracking" in rules
    assert "/api/tracking/check" in rules
