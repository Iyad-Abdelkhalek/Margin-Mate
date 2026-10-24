"""The Holo theme, and showing a queued sale as a slab with its own photo.

Rows clear a backlog fastest, but a Pokemon set ships a dozen products whose
titles differ by two words — "30th Celebration Poster Collection" against "30th
Celebration Tech Sticker Collection" — and at row height they are genuinely
indistinguishable. Matching the wrong one consumes the wrong FIFO lot, which is
the expensive mistake this whole queue exists to prevent.

The picture is what separates them, and eBay has the right one: not a retailer
catalogue shot but the seller's own listing photo. getOrder never returns it,
but every line carries legacyItemId and Browse can look a listing up by exactly
that.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")


# ── The theme is declared in three places and they must agree ─────────────────

def test_holo_is_offered_everywhere_it_has_to_be():
    """A theme lives in the CSS, the JS list, the server whitelist and the
    picker. Miss one and it either cannot be chosen, cannot be saved, or saves
    and then fails validation on the next load."""
    import app as mm
    assert '[data-theme="holo"]' in CSS, "no holo palette"
    assert '"holo"' in JS, "holo missing from the JS theme list"
    assert "holo" in mm._VALID_THEMES, "server would reject holo"
    assert 'data-theme="holo"' in HTML, "no swatch to pick it with"


def test_every_theme_the_server_accepts_has_a_palette():
    import app as mm
    for theme in mm._VALID_THEMES:
        assert (f'[data-theme="{theme}"]' in CSS or theme == "money-ink"), \
            f"{theme} is selectable but has no CSS"


def test_holo_defines_the_tokens_the_app_actually_reads():
    """A partial palette inherits the previous theme's values and renders as a
    muddle of two."""
    block = CSS.split('[data-theme="holo"]')[1].split("}")[0]
    for token in ("--bg", "--bg-card", "--bg-sidebar", "--text", "--t2", "--t3",
                  "--border", "--accent", "--green", "--red", "--yellow", "--purple"):
        assert f"{token}:" in block, f"holo never sets {token}"


def test_the_accent_and_the_fee_colour_are_different():
    """Foil's mistake: mint was the brand accent AND the profit colour, so the
    accent had no scarcity left to signal with. Margin, fee and cost each need
    their own."""
    block = CSS.split('[data-theme="holo"]')[1].split("}")[0]
    accent = re.search(r"--accent:\s*([^;]+);", block).group(1).strip()
    yellow = re.search(r"--yellow:\s*([^;]+);", block).group(1).strip()
    assert accent != yellow


# ── Rows vs slabs ─────────────────────────────────────────────────────────────

def test_the_queue_offers_both_views():
    assert "setReviewView" in JS
    assert 'class="view-toggle"' in JS
    assert "review-slabs" in CSS


def test_the_chosen_view_survives_a_reload():
    """It is a working preference, not a one-off — the queue is opened many
    times over an evening."""
    assert 'localStorage.getItem("mm-review-view")' in JS
    assert 'localStorage.setItem("mm-review-view"' in JS


def test_a_slab_shows_the_whole_title():
    """Truncating is precisely what makes two set-mates look identical, so the
    slab layout has to undo the row layout's ellipsis."""
    block = CSS.split(".review-slabs .ic-title")[1].split("}")[0]
    assert "white-space: normal" in block
    assert "text-overflow: clip" in block


def test_the_slab_thumbnail_prefers_the_sellers_own_photo():
    """A retailer catalogue shot is often missing or wrong for a bundle listing;
    the listing's own photo is the one that identifies it."""
    assert "/api/ebay/listing-image?listing_id=" in JS
    # and still falls back rather than leaving an empty tile
    assert "/api/product-image?name=" in JS


# ── The listing photo lookup ──────────────────────────────────────────────────

def test_the_lookup_asks_browse_for_the_legacy_id():
    import ebay_api
    seen = {}

    def fake(url, token, marketplace):
        seen["url"] = url
        return {"image": {"imageUrl": "https://i.ebayimg.com/x/s-l1600.jpg"}}

    ebay_api._browse_get, real = fake, ebay_api._browse_get
    try:
        out = ebay_api.listing_image("tok", "198524995330", env="production")
    finally:
        ebay_api._browse_get = real
    assert out == "https://i.ebayimg.com/x/s-l1600.jpg"
    assert "get_item_by_legacy_id" in seen["url"]
    assert "legacy_item_id=198524995330" in seen["url"]


def test_a_listing_with_no_id_is_not_looked_up():
    import ebay_api
    assert ebay_api.listing_image("tok", None) is None
    assert ebay_api.listing_image("tok", "") is None


def test_a_failed_lookup_returns_nothing_rather_than_raising():
    """A missing picture is ordinary. It must never take the queue down."""
    import ebay_api

    def boom(*a, **k):
        raise RuntimeError("404: not found")

    ebay_api._browse_get, real = boom, ebay_api._browse_get
    try:
        assert ebay_api.listing_image("tok", "1985") is None
    finally:
        ebay_api._browse_get = real


def test_an_additional_image_is_used_when_the_main_one_is_absent():
    import ebay_api

    def fake(url, token, marketplace):
        return {"additionalImages": [{"imageUrl": "https://i.ebayimg.com/alt.jpg"}]}

    ebay_api._browse_get, real = fake, ebay_api._browse_get
    try:
        assert ebay_api.listing_image("tok", "1985") == "https://i.ebayimg.com/alt.jpg"
    finally:
        ebay_api._browse_get = real


def test_a_cached_photo_is_served_without_asking_ebay_again(db):
    """Twenty queued lines must not mean twenty lookups every time the modal
    opens."""
    import app as mm
    db.cache_product("eBay", "198524995330", "https://i.ebayimg.com/cached.jpg")
    r = mm.app.test_client().get("/api/ebay/listing-image?listing_id=198524995330")
    assert r.status_code == 302
    assert r.headers["Location"] == "https://i.ebayimg.com/cached.jpg"


def test_a_remembered_miss_is_not_retried(db):
    """A listing with no photo would otherwise be looked up on every open,
    forever, for a picture that does not exist."""
    import app as mm
    db.cache_product("eBay", "111", "-")
    assert mm.app.test_client().get("/api/ebay/listing-image?listing_id=111").status_code == 404


def test_no_listing_id_is_a_quiet_404(db):
    import app as mm
    assert mm.app.test_client().get("/api/ebay/listing-image").status_code == 404


# ── The money hero ────────────────────────────────────────────────────────────

def test_the_dashboard_leads_with_the_net_figure():
    assert 'id="money-hero"' in HTML
    assert "_renderMoneyHero" in JS


def test_the_hero_names_both_income_streams():
    """The business is two businesses, and no screen previously put resale next
    to the cook service."""
    block = JS.split("function _renderMoneyHero")[1][:1200]
    assert "product_profit" in block
    assert "bot_income" in block
    assert "expenses_total" in block


def test_boot_takes_the_same_path_as_a_click():
    """Boot used to call loadDashboard() directly, which meant every loader
    switchTab fires had to be repeated by hand — and the one that filled the
    money hero was forgotten, so the largest figure in the app was blank until
    you navigated away and came back. Routing boot through switchTab makes that
    class of bug impossible: whatever a click loads, a launch loads."""
    boot = JS.split("async function init()")[1].split("document.addEventListener")[0]
    assert 'switchTab("today")' in boot
    assert "loadDashboard()" not in boot, "boot must not load a page behind switchTab's back"


def test_switching_to_the_dashboard_also_refreshes_it():
    assert re.search(r'name === "dashboard"\)\s*\{\s*loadDashboard\(\);\s*loadStats\(\)', JS)


# ── Navigation grouping ───────────────────────────────────────────────────────

def test_the_sidebar_holds_five_destinations_not_fourteen():
    """Grouping fourteen flat entries under headings left fourteen entries. The
    sidebar carries the five sections; the pages inside one are reached from the
    rail, so the top level answers "what am I doing" rather than listing every
    screen at once."""
    want = ["today", "money", "stock", "buying", "tools"]
    secs = re.findall(r'data-sec="([a-z]+)"[^>]*onclick="App.switchSection', HTML)
    # Twice over: the sidebar and the mobile bar are the same five in the same
    # order, so the app does not reorganise itself when the window narrows.
    assert secs == want + want, secs
    assert HTML.count("nav-section-label") == 0, "the flat grouped list is gone"
    assert 'id="section-rail"' in HTML, "the second level has to land somewhere"


def test_every_screen_still_has_a_way_in():
    """Collapsing the nav must not drop a destination — the point was fewer
    hops, not fewer screens."""
    from nav import assert_reachable
    for tab in ("today", "dashboard", "orders", "preorders", "fetcher",
                "inventory", "presales", "listings", "sales", "botincome",
                "expenses", "reports", "utilities", "feecalc", "settings"):
        assert_reachable(tab)


def test_a_section_with_nothing_left_in_it_is_not_shown():
    """Rails are built from the panes that are actually on the page, so a
    section whose only screen is switched off does not render an entry that
    throws when pressed."""
    block = JS[JS.index("function _liveSections"):JS.index("function switchSection")]
    assert "document.getElementById(`tab-${t}`)" in block
    assert ".filter(s => s.tabs.length)" in block


# ── The thumbnail fallback is not built by string interpolation ───────────────

def test_the_title_never_lands_inside_an_event_handler():
    """encodeURIComponent guards a URL, not a JS string context. A title with an
    apostrophe -- "Trainer's Box" -- would close the string and break the
    handler, and a crafted one could do worse."""
    seg = JS.split("const fallback =")[1][:700]
    assert not re.search(r'onerror="[^"]*r\.title', seg)
    assert "esc(fallback)" in seg
    assert "_thumbFallback" in JS


# ── The spread bar ────────────────────────────────────────────────────────────
# Cost, the fee bite, and what is left. Three colours meaning the same three
# things on every screen. A thin sale reads as an ordinary row of figures and
# reads as obviously bad as a bar — which matters, because on this ledger six
# sales are at a loss and five more are under 20%, and nothing said so before.

def test_the_spread_bar_is_shared_not_reimplemented():
    """One helper, so grey/amber/mint cannot come to mean different things on
    different screens."""
    assert JS.count("function spreadBar(") == 1
    assert JS.count("spreadBar(") >= 3          # defined once, used on sales and presales


def test_the_bar_splits_cost_fee_and_profit():
    block = JS.split("function spreadBar(")[1][:900]
    for cls in ("sb-cost", "sb-fee", "sb-net", "sb-loss"):
        assert cls in block, f"{cls} missing from the bar"
    for cls in ("sb-cost", "sb-fee", "sb-net", "sb-loss"):
        assert f".{cls}" in CSS, f"{cls} has no colour"


def test_a_loss_is_drawn_differently_from_a_profit():
    """A negative margin must not render as a green segment."""
    block = JS.split("function spreadBar(")[1][:900]
    assert 'loss ? "sb-loss" : "sb-net"' in block


def test_the_bar_survives_a_sale_with_no_figures():
    """Dividing by a zero total would produce NaN widths and an invisible bar."""
    block = JS.split("function spreadBar(")[1][:900]
    assert "if (total <= 0) return" in block


def test_a_thin_margin_is_coloured_not_just_printed():
    """The whole point: 13% looks unremarkable as a number."""
    assert "function marginClass(" in JS
    block = JS.split("function marginClass(")[1][:200]
    assert "0.20" in block and "0.10" in block


def test_the_bar_is_described_for_screen_readers():
    block = JS.split("function spreadBar(")[1][:900]
    assert 'role="img"' in block and "aria-label" in block


def test_sales_and_presales_both_show_it():
    assert "spreadBar(cost," in JS                    # sales card
    assert 'spreadBar(sum("total_cost")' in JS        # presale row


# ── Reports: the receipt ──────────────────────────────────────────────────────

def test_reports_open_with_the_receipt():
    assert "_renderReceipt" in JS
    assert ".receipt" in CSS


def test_the_receipt_shows_the_month_beside_the_year():
    """"Was this month good" and "was this year good" are different questions,
    and the month alone answers neither."""
    block = JS.split("function _renderReceipt")[1][:2400]
    assert "rc-col" in block and "fy_label" in block


def test_the_receipt_does_not_derive_cost_from_gross_profit():
    """fy.gross_profit already has fees netted off, so revenue - gross_profit is
    cost PLUS fees. Labelling that "cost of goods" overstated it by the whole
    fee bill -- $5,191.88 against a real $4,403.12. The fix after that took
    all-time cost from /api/stats, which is wrong for any year but the first;
    the year's column now prints the year's own parts."""
    block = JS.split("function _renderReceipt")[1][:2800]
    assert "fy.gross_profit" not in block, "a line is being back-solved from gross profit"
    assert "overall" not in block, "the year's column is using all-time figures"
    for part in ("fy.cogs", "fy.fees_total", "fy.shipping_out", "fy.postage_in"):
        assert part in block, f"the year's column doesn't print {part}"


def test_the_receipt_reconciles_on_the_real_ledger():
    """The arithmetic the receipt prints must actually close."""
    import app as mm
    c = mm.app.test_client()
    for url in ("/api/summary/fy?year=2026&month=9", "/api/summary?year=2026&month=9"):
        p = c.get(url).get_json()
        assert round(p["revenue"] - p["cogs"] - p["fees_total"] - p["shipping_out"], 2) \
            == round(p["gross_profit"], 2), url
        net = p.get("net_profit")
        assert round(p["gross_profit"] + p["bot_income"] - p["expenses_total"], 2) \
            == round(net, 2), url


# ── Expenses ──────────────────────────────────────────────────────────────────

def test_expenses_are_shown_against_what_they_come_out_of():
    """A running-cost total means little alone. The share of gross earnings is
    the figure that turns it into a decision."""
    block = JS.split("function _renderExpenseStats")[1][:2200]
    assert "product_profit" in block and "bot_income" in block
    assert "exp-against" in block


def test_expense_categories_are_one_bar_not_five_cards():
    """The question is which category dominates, and cards make that a reading
    exercise rather than a glance."""
    assert ".exp-bar" in CSS
    block = JS.split("function _renderExpenseStats")[1][:2200]
    assert "exp-bar" in block and "by_category" in block


def test_the_expense_bar_survives_having_no_expenses():
    block = JS.split("function _renderExpenseStats")[1][:2200]
    assert "total > 0 ?" in block


# ── Orders: what is already committed ─────────────────────────────────────────

def test_orders_report_what_is_already_sold(db):
    """Stock bought but already sold to someone is not stock you can sell
    again, and the Orders list was the last place counting it as if it were."""
    oid = db.save_order_record(
        {"merchant": "Kmart", "order_number": "C1", "status": "confirmed",
         "item_description": "Booster", "amount": 200.0, "currency": "AUD", "quantity": 5}, [])
    db.add_presale({"order_id": oid, "customer": "a", "quantity": 2, "sale_price": 60.0})
    row = next(o for o in db.get_orders() if o["id"] == oid)
    assert row["presold"] == 2


def test_an_untouched_order_reports_nothing_committed(db):
    oid = db.save_order_record(
        {"merchant": "Kmart", "order_number": "C2", "status": "confirmed",
         "item_description": "Booster", "amount": 200.0, "currency": "AUD", "quantity": 5}, [])
    assert next(o for o in db.get_orders() if o["id"] == oid)["presold"] == 0


def test_a_cancelled_presale_frees_the_order_again(db):
    oid = db.save_order_record(
        {"merchant": "Kmart", "order_number": "C3", "status": "confirmed",
         "item_description": "Booster", "amount": 200.0, "currency": "AUD", "quantity": 5}, [])
    pid = db.add_presale({"order_id": oid, "customer": "a", "quantity": 5, "sale_price": 60.0})
    db.delete_presale(pid)
    assert next(o for o in db.get_orders() if o["id"] == oid)["presold"] == 0


def test_the_commit_chip_only_shows_when_something_is_committed():
    block = JS.split("function commitChip")[1][:700]
    assert "if (!presold) return \"\"" in block


def test_nothing_else_pins_to_the_top_of_the_scroller_over_the_rail():
    """The rail and the Settings jump nav both stick to the top of the same
    scrolling box. The jump nav was already there at top:0 with z-index 20, so
    the rail arrived underneath it and Settings — the one page furthest from
    everything else — rendered with no visible way back out.

    They stack now, and the offset is the rail's own height rather than a
    number typed twice, so changing the rail cannot silently re-hide it."""
    jump = CSS[CSS.index(".settings-jump {"):]
    jump = jump[:jump.index("}")]
    assert "top: var(--rail-h)" in jump, "the jump nav must sit below the rail"
    assert "--rail-h:" in CSS, "the offset has to come from the rail's real height"
    rail = CSS[CSS.index("\n.rail {"):]
    rail = rail[:rail.index("}")]
    assert "height: var(--rail-h)" in rail
    # and the rail is the upper layer of the two
    rail_z = int(re.search(r"z-index:\s*(\d+)", rail).group(1))
    jump_z = int(re.search(r"z-index:\s*(\d+)", jump).group(1))
    assert rail_z > jump_z, f"rail z-index {rail_z} is not above the jump nav's {jump_z}"
