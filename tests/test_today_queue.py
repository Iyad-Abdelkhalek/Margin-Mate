"""Today is the landing page, and it has to be right about what is outstanding.

The app used to open on the dashboard — a summary of finished work — while the
work itself was scattered behind tabs and one button on the Settings page.
Twenty sold eBay lines sat unmatched for weeks because nothing on the page you
land on ever said so.

So the lane counts are the whole point of the screen, and they are computed, not
copied: presellable stock is filtered to what is actually free to sell, arrivals
drop anything delivered or cancelled, and the sidebar badge deliberately counts
only the lanes you can clear. A wrong count here is worse than no page at all —
it tells you there is nothing to do when there is.

Regexes over the source cannot check any of that, so this runs the real
function under Node against a stubbed DOM and stubbed fetch (tests/jsdom.py),
then reads the HTML it produced.
"""
import re

from jsdom import needs_node, run_app

pytestmark = needs_node

STATS = {"profit": 3153.15, "revenue": 8321.96, "margin_pct": 37.6,
         "inventory_value": 1600.0, "inventory_items": 13,
         "bot_income": 1461.5, "bot_income_unpaid": 0}


def _sync(**kw):
    s = {"connected": True, "needs_reconnect": False, "last_auth_error": "",
         "auto": True, "interval_minutes": 15, "last_error": "", "review_open": 0,
         "last_success_at": _minutes_ago(4)}
    s.update(kw)
    return s


def _minutes_ago(n):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(minutes=n)).isoformat()


# Deliberately not a module-level constant. It was one, and "4 minutes ago" was
# stamped at import — by the time the full suite reached this file the clock had
# moved on and the assertion read "11 minutes ago". Fixtures that encode a
# relative time have to be built when they are used.


def _review(n):
    return [{"id": i, "title": f"Pokemon TCG item {i}", "sale_price": 94.99,
             "quantity": 1, "shipped": False, "listing_id": None,
             "suggestions": [], "incoming": [], "ref": f"o{i}-1"}
            for i in range(1, n + 1)]


def _group(name, available, quantity=None, **kw):
    g = {"product_name": name, "available": available,
         "quantity": quantity if quantity is not None else available,
         "presold": 0, "merchants": ["Kmart"], "earliest_arrival": "2026-09-16",
         "soonest_business_days": 8, "overdue": False, "undated": False,
         "orders": []}
    g.update(kw)
    return g


_DEFAULT = object()


def _render(*, stats=_DEFAULT, review=(), groups=(), presales=(), orders=(),
            sync=_DEFAULT):
    """Run App.loadToday against these payloads; return what it wrote."""
    return run_app("loadToday", {
        "/api/stats": STATS if stats is _DEFAULT else stats,
        "/api/review-items": list(review),
        "/api/presales/candidates": {"groups": list(groups), "items": [],
                                     "window_business_days": 40},
        "/api/presales": list(presales),
        "/api/orders": list(orders),
        "/api/ebay/sync-status": _sync() if sync is _DEFAULT else sync,
    }, ["today-queue", "today-strip", "today-greeting", "today-date",
        "nav-count-today"])


def _counts(html):
    """Lane key -> what its count badge says."""
    return dict(re.findall(
        r'data-lane="([a-z]+)"[^>]*>\s*<header[^>]*>\s*<span class="lane-count[^"]*">([^<]*)</span>',
        html))


def test_the_four_lanes_are_there_and_count_what_they_hold():
    html = _render(review=_review(4),
                   groups=[_group("A", 3), _group("B", 1)],
                   presales=[{"id": 1, "status": "presold", "customer": "buyer1",
                              "product_name": "A", "quantity": 1, "sale_price": 50,
                              "profit": 12.0, "owed_applies": False, "owed": 0}],
                   orders=[{"id": 1, "status": "confirmed", "merchant": "Kmart",
                            "item_description": "A", "quantity": 2, "amount": 100,
                            "release_date": "2026-09-16"}])["today-queue"]
    assert _counts(html) == {"match": "4", "overdue": "&#10003;", "presell": "2", "waiting": "1",
                             "landing": "1"}


def test_a_lane_with_nothing_in_it_collapses_to_a_tick_with_no_body():
    """Not hidden: a queue that drops finished sections gives you no way to tell
    "done" from "never loaded"."""
    html = _render()["today-queue"]
    assert _counts(html) == {"match": "&#10003;", "overdue": "&#10003;", "presell": "&#10003;",
                             "waiting": "&#10003;", "landing": "&#10003;"}
    assert "lane-body" not in html, "a finished lane should not render its contents"
    assert "lane--done" in html


def test_stock_with_nothing_free_to_sell_is_not_offered():
    """Presold out is not presellable. Offering it is how you sell the same unit
    twice — the rule the presale candidates already follow, applied here too."""
    html = _render(groups=[_group("free", 2), _group("gone", 0, quantity=5, presold=5)])
    assert _counts(html["today-queue"])["presell"] == "1"
    assert "free" in html["today-queue"] and "gone" not in html["today-queue"]


def test_finished_and_cancelled_orders_are_not_still_landing():
    orders = [
        {"id": 1, "status": "confirmed", "merchant": "Kmart", "item_description": "coming",
         "amount": 10, "release_date": "2026-09-16"},
        {"id": 2, "status": "delivered", "merchant": "Kmart", "item_description": "here",
         "amount": 10, "release_date": "2026-09-16"},
        {"id": 3, "status": "cancelled", "merchant": "Kmart", "item_description": "dead",
         "amount": 10, "release_date": "2026-09-16"},
        {"id": 4, "status": "confirmed", "merchant": "Kmart", "item_description": "undated",
         "amount": 10},
    ]
    html = _render(orders=orders)["today-queue"]
    assert _counts(html)["landing"] == "1"
    for gone in ("here", "dead", "undated"):
        assert gone not in html, gone


def test_arrivals_are_listed_soonest_first():
    orders = [{"id": i, "status": "confirmed", "merchant": "Kmart", "amount": 1,
               "item_description": name, "release_date": when}
              for i, (name, when) in enumerate(
                  [("later", "2026-12-01"), ("sooner", "2026-09-16"),
                   ("soonest", "2026-09-01")], start=1)]
    html = _render(orders=orders)["today-queue"]
    assert re.findall(r"soonest|sooner|later", html) == ["soonest", "sooner", "later"]


def test_the_badge_counts_only_what_you_can_clear():
    """Landing soon is a calendar, not a to-do list. Counting it would mean the
    badge never reached zero and so stopped meaning anything."""
    out = _render(review=_review(3), groups=[_group("A", 1)],
                  presales=[{"id": 1, "status": "presold", "customer": "b",
                             "product_name": "A", "quantity": 1, "sale_price": 5,
                             "profit": 1, "owed_applies": False, "owed": 0}],
                  orders=[{"id": 1, "status": "confirmed", "merchant": "K",
                           "item_description": "x", "amount": 1,
                           "release_date": "2026-09-16"}])
    assert out["nav-count-today"] == "4"          # 3 to match + 1 to presell
    assert out["nav-count-today:hidden"] is False


def test_the_badge_disappears_rather_than_showing_a_zero():
    out = _render(orders=[{"id": 1, "status": "confirmed", "merchant": "K",
                           "item_description": "x", "amount": 1,
                           "release_date": "2026-09-16"}])
    assert out["nav-count-today:hidden"] is True


def test_the_queue_shows_a_few_and_offers_the_rest():
    """Twenty queued lines inline pushed the other three lanes off the bottom of
    a page whose whole point is that you can see all of it."""
    html = _render(review=_review(20))["today-queue"]
    assert _counts(html)["match"] == "20", "the count is the real total, not the shown one"
    assert html.count('<div class="ic"') == 3
    assert "Show all 20" in html


def test_a_short_queue_is_not_asked_to_expand():
    html = _render(review=_review(2))["today-queue"]
    assert html.count('<div class="ic"') == 2
    assert "Show all" not in html


def test_one_dead_endpoint_costs_its_lane_not_the_page():
    """Stats is fetched alongside four other things; a null must not blank the
    queue underneath it."""
    out = _render(stats=None, review=_review(2))
    assert out["today-strip"] == ""
    assert _counts(out["today-queue"])["match"] == "2"


def test_the_strip_shows_presales_held_beside_revenue():
    """Cash taken for goods that haven't landed isn't revenue yet, but it is
    money in hand, so it sits next to Revenue with what's still to collect."""
    strip = _render(stats={**STATS, "presales_held": 15262.83,
                           "presales_owed": 7451.25, "presales_count": 37})["today-strip"]
    labels = re.findall(r'class="tstrip-label">([^<]*)<', strip)
    assert labels.index("Presales held") == labels.index("Revenue") + 1
    assert "$15,262.83" in strip
    assert "$7,451.25 still owed" in strip


# ── Where the eBay sync lives ────────────────────────────────────────────────
# It used to be a button in the middle of the eBay credentials form in Settings,
# between Save Settings and Disconnect — a thing you do every day, filed under
# setup, reporting into a paragraph you could only see from that page. It sits
# on the lane it fills now, and it carries the status, because a cleared
# "Match sold listings" lane means one of two opposite things: everything is
# matched, or nothing has been fetched since Tuesday.

def test_the_sync_sits_on_the_lane_it_fills():
    html = _render(review=_review(2))["today-queue"]
    lane = html[html.index('data-lane="match"'):html.index('data-lane="presell"')]
    assert 'id="today-sync-btn"' in lane
    assert "App.syncEbay()" in lane


def test_a_cleared_lane_still_says_when_it_last_ran():
    """The case the whole thing exists for."""
    html = _render(review=())["today-queue"]
    lane = html[html.index('data-lane="match"'):html.index('data-lane="presell"')]
    assert "lane--done" in html
    assert "Synced 4 minutes ago" in lane
    assert 'id="today-sync-btn"' in lane, "you can still run it from a cleared lane"


def test_a_sync_that_has_gone_quiet_warns():
    for quiet in (_sync(auto=False), _sync(last_success_at=_minutes_ago(60 * 30))):
        html = _render(sync=quiet)["today-queue"]
        assert 'class="lane-note warn"' in html, quiet


def test_a_sync_that_is_keeping_up_does_not():
    html = _render(sync=_sync())["today-queue"]
    assert 'class="lane-note warn"' not in html
    assert "checking every 15 min" in html


def test_a_dead_token_says_so_rather_than_showing_an_empty_queue():
    """The failure that looks exactly like success: eBay rejects the refresh
    token, the sync stops, and the lane reads "every sold listing is matched"."""
    html = _render(sync=_sync(needs_reconnect=True,
                              last_auth_error="invalid_grant"))["today-queue"]
    assert "Syncing has stopped" in html
    assert "invalid_grant" in html
    assert "App.switchTab('settings')" in html


def test_nothing_offers_to_sync_an_account_that_was_never_connected():
    html = _render(sync=_sync(connected=False))["today-queue"]
    assert 'id="today-sync-btn"' not in html
    assert "eBay is not connected" in html


def test_the_page_survives_the_status_call_failing():
    html = _render(sync=None)["today-queue"]
    assert "Sync status unavailable" in html
    assert 'id="today-sync-btn"' not in html, "do not offer a sync we cannot vouch for"



def test_a_parcel_shipped_three_weeks_ago_with_no_delivery_is_flagged():
    """A courier that cannot be followed should not leave stock "on the way"
    for ever: past 21 days it comes to Today for a yes or no."""
    import datetime as _dt
    old = (_dt.date.today() - _dt.timedelta(days=30)).isoformat()
    recent = (_dt.date.today() - _dt.timedelta(days=5)).isoformat()
    html = _render(orders=[
        {"id": 7, "status": "shipped", "merchant": "JBHiFi", "order_number": "JB-1",
         "item_description": "ETB", "shipped_date": old, "amount": 100},
        {"id": 8, "status": "shipped", "merchant": "JBHiFi", "order_number": "JB-2",
         "item_description": "ETB", "shipped_date": recent, "amount": 100}])["today-queue"]
    assert _counts(html)["overdue"] == "1"
    assert "markOrderArrived(7)" in html and "markOrderArrived(8)" not in html
