"""EB Games account scraping — parsing only.

Fixtures mirror the real EB World markup captured 2026-07-21 (names/ids
fabricated). The transport is a real Chrome driven over CDP, so it is exercised
live rather than unit-tested here; these tests pin the parsing rules that the
live capture proved, especially the status vocabulary — matching on the word
"preorder" selects exactly the CANCELLED ones, which is the trap this suite
exists to prevent.
"""
import os

import pytest

import ebgames_account as eb

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


# ── order-history listing ────────────────────────────────────────────────────

def test_only_pending_release_counts_as_an_open_preorder():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    names = [r["product_name"] for r in rows]
    assert names == ["Example TCG - Booster Box", "Example TCG - [OP18] Booster"]
    # a cancelled preorder is NOT open, and completed lines are not preorders
    joined = " ".join(names)
    assert "Cancelled" not in joined
    assert "Membership" not in joined
    assert "Shipped Item" not in joined


def test_order_number_comes_from_the_shipment_link():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert {r["order_number"] for r in rows} == {
        "AAAA1111BBBB2222-A", "CCCC3333DDDD4444-A"}
    assert all(r["supplier"] == "EB Games" for r in rows)
    assert all(r["status"] == "pending" for r in rows)


def test_listing_leaves_release_date_unknown():
    """The listing page has no release date — it must not be invented, and must
    never be filled with the order date."""
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert all(r["expected_date"] is None for r in rows)


# ── invoice detail ───────────────────────────────────────────────────────────

def test_detail_supplies_qty_unit_cost_deposit_and_release():
    d = eb.parse_order_detail(_fixture("invoice_detail.html"),
                              "Example TCG - Booster Box")
    assert d["quantity"] == 12                 # not 343103, the SKU
    assert d["unit_cost"] == 95.00             # $1140.00 / 12
    assert d["amount_paid"] == 120.00          # $10.00 ea x 12
    assert d["expected_date"] == "2026-09-03"


def test_detail_quantity_is_not_the_sku():
    d = eb.parse_order_detail(_fixture("invoice_detail.html"),
                              "Example TCG - Booster Box")
    assert d["quantity"] != 343103


# ── signed-out safety ────────────────────────────────────────────────────────

def test_signed_out_page_raises_rather_than_reporting_zero():
    html = _fixture("signed_out.html")
    assert eb.is_signed_out(html) is True
    with pytest.raises(eb.EbGamesAuthError):
        eb.parse_preorders(html)


def test_authenticated_page_is_not_flagged_signed_out():
    assert eb.is_signed_out(_fixture("order_history_sample.html")) is False


def test_empty_response_is_treated_as_signed_out():
    assert eb.is_signed_out("") is True


# ── "Open Preorders" filter — the authoritative list ─────────────────────────

def test_open_preorders_view_yields_release_date_rrp_and_deposit():
    rows = eb.parse_open_preorders(_fixture("open_preorders.html"))
    assert len(rows) == 2
    first = rows[0]
    assert first["product_name"] == "Example TCG - Illustration Box [IB-08]"
    assert first["expected_date"] == "2026-07-31"      # dd/mm/yyyy -> ISO
    assert first["unit_cost"] == 50.00                 # RRP
    assert first["amount_paid"] == 10.00               # deposit
    assert first["supplier"] == "EB Games"


def test_open_preorders_view_never_guesses_quantity():
    """This view has no quantity column; it must stay None so the caller can
    fill it from the invoice or flag it, rather than silently recording 1."""
    rows = eb.parse_open_preorders(_fixture("open_preorders.html"))
    assert all(r["quantity"] is None for r in rows)


def test_dd_mm_yyyy_is_read_as_australian_order():
    # 03/09/2026 is 3 September, not 9 March
    assert eb._iso_from_dmy("03/09/2026") == "2026-09-03"
    assert eb._iso_from_dmy("31/07/2026") == "2026-07-31"
    assert eb._iso_from_dmy("nonsense") is None


# ── Cloudflare challenge must never read as "no preorders" ──────────────────

def test_cloudflare_challenge_is_detected():
    html = _fixture("cloudflare_challenge.html")
    assert eb.is_challenge(html) is True
    # the trap: it is NOT a sign-in page, so this alone would not catch it
    assert eb.is_signed_out(html) is False


def test_real_pages_are_not_mistaken_for_a_challenge():
    assert eb.is_challenge(_fixture("order_history_sample.html")) is False
    assert eb.is_challenge(_fixture("open_preorders.html")) is False
    assert eb.is_challenge(_fixture("signed_out.html")) is False


# ── The sign-in window has to be visible ──────────────────────────────────────
# Sync parks Chrome at --window-position=-32000,-32000 so it never steals
# focus, and Chrome stores the last position in the profile. So the sign-in
# window — the one thing the user must type into — reopened off-screen, and
# "Connect" looked like it did nothing. Observed live at left=-3170.

def test_signin_launch_pins_the_window_on_screen(monkeypatch):
    captured = {}

    def fake_popen(args, **kw):
        captured["args"] = args
        raise SystemExit                      # stop before a real Chrome starts

    monkeypatch.setattr(eb.shutil, "which", lambda *_a, **_k: "chrome.exe")
    monkeypatch.setattr(eb.subprocess, "Popen", fake_popen)
    with pytest.raises(SystemExit):
        eb._launch_chrome({"ebgames": {"background": True}}, url=eb.SIGN_IN_URL)

    pos = [a for a in captured["args"] if a.startswith("--window-position")]
    assert pos == [f"--window-position={eb._VISIBLE_POS[0]},{eb._VISIBLE_POS[1]}"], (
        "sign-in must pin an on-screen position; without it Chrome restores the "
        f"off-screen one the profile remembers. Got: {pos}"
    )


def test_sync_still_runs_off_screen(monkeypatch):
    """The focus-stealing fix must not regress: sync stays parked."""
    captured = {}

    def fake_popen(args, **kw):
        captured["args"] = args
        raise SystemExit

    monkeypatch.setattr(eb.shutil, "which", lambda *_a, **_k: "chrome.exe")
    monkeypatch.setattr(eb.subprocess, "Popen", fake_popen)
    with pytest.raises(SystemExit):
        eb._launch_chrome({"ebgames": {"background": True}}, url=eb.ORDER_HISTORY_URL)

    assert "--window-position=-32000,-32000" in captured["args"]


def test_show_window_moves_and_raises():
    """Reposition via CDP, then raise. Both are best-effort but both must fire."""
    sent, fronted = [], []

    class Session:
        def send(self, method, params=None):
            sent.append((method, params))
            return {"windowId": 1}

    class Ctx:
        def new_cdp_session(self, _page):
            return Session()

    class Page:
        context = Ctx()
        def bring_to_front(self):
            fronted.append(True)

    eb._show_window(Page())

    methods = [m for m, _ in sent]
    assert "Browser.getWindowForTarget" in methods
    bounds = next(p for m, p in sent if m == "Browser.setWindowBounds")["bounds"]
    assert (bounds["left"], bounds["top"]) == eb._VISIBLE_POS
    assert bounds["windowState"] == "normal"      # un-minimise as well as move
    assert fronted, "window was moved but never raised"


def test_show_window_survives_a_cdp_failure():
    """A browser that won't move is no reason to fail the sign-in."""
    class Ctx:
        def new_cdp_session(self, _page):
            raise RuntimeError("no CDP")

    class Page:
        context = Ctx()
        def bring_to_front(self):
            raise RuntimeError("no focus")

    eb._show_window(Page())      # must not raise
