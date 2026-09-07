"""The Settings page is long by nature; its structure is what makes it usable.

14 cards of one-time setup is ~6,000px. The cure is not fewer settings, it is
knowing which of four questions a card answers -- what is it connected to, what
affects the numbers, what happens by itself, how does the app behave -- plus a
way to jump straight there.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def _settings_pane():
    start = HTML.index('id="tab-settings"')
    end = HTML.index('class="tab-pane"', start + 20)
    return HTML[start:end]


SECTIONS = ["Connections", "Money", "Automation", "This app", "Advanced"]


def test_every_section_is_present_and_in_order():
    pane = _settings_pane()
    found = re.findall(r'class="settings-section"[^>]*>([^<]+)<', pane)
    assert found == SECTIONS, f"sections are {found}"


def test_the_headings_span_the_whole_grid():
    """Kept from when .settings-grid was a grid. Harmless now it is a block,
    and still correct if columns ever return."""
    # There are two .settings-section rules; the layout one is the one that
    # declares grid-column, so find that rather than the first match.
    block = CSS[CSS.index(".settings-section {" + chr(10)):]
    assert "grid-column: 1 / -1;" in block[:400]
    blurb = CSS[CSS.index(".settings-section-blurb {"):]
    assert "grid-column: 1 / -1;" in blurb[:200]


def test_connections_come_first():
    """The accounts are what people open Settings to fix."""
    pane = _settings_pane()
    assert pane.index("Connections") < pane.index("Money") < pane.index("Advanced")


def test_the_ebay_card_is_split_from_its_fee_settings():
    """One card mixing OAuth credentials with fee rates was 1,208px and asked
    two unrelated questions."""
    pane = _settings_pane()
    assert "eBay Connection" in pane
    assert 'card-title">eBay Selling Plan' in pane
    assert "eBay Integration" not in pane, "the old combined card is still there"


def test_the_fee_settings_sit_under_money_not_connections():
    """Anchor on the section ids -- the jump bar repeats every section name, so
    matching on text finds the link, not the heading."""
    pane = _settings_pane()
    money = pane.index('id="set-money"')
    automation = pane.index('id="set-automation"')
    plan = pane.index("eBay Selling Plan")
    assert money < plan < automation, "the fee card is not inside the Money section"


def test_a_jump_bar_links_every_section():
    pane = _settings_pane()
    for slug in ("connections", "money", "automation", "this-app", "advanced"):
        assert f'href="#set-{slug}"' in pane, f"no jump link for {slug}"
        assert f'id="set-{slug}"' in pane, f"no anchor for {slug}"


def test_the_jump_bar_sticks():
    block = CSS[CSS.index(".settings-jump {"):]
    assert "position: sticky" in block[:300]


def test_the_jump_finds_the_scrolling_panel_itself():
    """The window does not scroll in this shell, and naming one panel breaks
    the moment the shell changes."""
    fn = JS[JS.index("function jumpToSetting"):]
    fn = fn[:fn.index("\n  }") + 4]
    assert "scrollHeight > box.clientHeight" in fn, "does not look for a real scroller"
    assert "scrollTo" in fn


# ── Modal width ───────────────────────────────────────────────────────────────
# 520px suits a form. The review queue is dozens of long eBay titles each with
# a suggestion dropdown, and it was unusable at that width.

def test_the_review_queue_opens_wide():
    assert 'showModal("Unmatched eBay sales", _reviewQueueHtml(), { wide: true })' in JS


def test_the_wide_class_is_toggled_not_added():
    """Added, it would stick, and every later modal would open at queue width."""
    fn = JS[JS.index("function showModal("):]
    fn = fn[:fn.index("\n  }") + 4]
    assert 'classList.toggle("modal--wide", !!opts.wide)' in fn


def test_the_wide_variant_is_capped_to_the_viewport():
    """min() so a narrow window does not get a modal wider than the screen."""
    block = CSS[CSS.index(".modal--wide {"):]
    assert "min(" in block[:120] and "vw" in block[:120]


def test_the_queue_scrolls_inside_the_modal():
    block = CSS[CSS.index(".modal--wide .review-list {"):]
    assert "overflow-y: auto" in block[:160]


# ── Wasted space ──────────────────────────────────────────────────────────────
# The 2-column grid laid each SECTION out as its own rows, so a section with an
# odd number of cards -- or one tall card beside a short one -- left half-width
# holes all the way down. Columns flow the cards and the holes close up.

def test_each_section_flows_its_cards():
    pane = _settings_pane()
    assert pane.count('class="settings-cards"') == len(SECTIONS)


def test_the_cards_lay_out_horizontally_and_grow_with_the_window():
    """auto-fill + minmax: the MONITOR picks the column count. A fixed count
    looked fine at 1080p and left a third of a 1440p screen empty."""
    block = CSS[CSS.index(".settings-cards {"):]
    block = block[:block.index("}") + 1]
    assert "display: grid" in block
    assert "repeat(auto-fill, minmax(" in block
    assert "1fr))" in block, "columns must stretch to fill, not sit at a fixed width"


def test_the_outer_container_is_not_itself_a_grid():
    """It was, and every flow container became a half-width grid item with the
    entire right-hand column empty."""
    block = CSS[CSS.index(".settings-grid {"):]
    block = block[:block.index("}") + 1]
    assert "display: block" in block
    assert "grid-template-columns" not in block


def test_it_collapses_to_one_column_when_narrow():
    """minmax handles this on its own -- below 440px+gap only one column fits.

    440px keeps 3 columns at 1080p and gives 1440p four roomy ones rather
    than five cramped: these cards are forms, not dashboard tiles."""
    block = CSS[CSS.index(".settings-cards {"):]
    assert "minmax(440px" in block[:400]


def test_no_card_still_carries_the_old_full_width_span():
    """A leftover inline grid-column:1/-1 makes one card swallow the row."""
    assert "grid-column:1/-1" not in _settings_pane()


def test_unmatched_sales_are_reached_by_a_button_not_a_link():
    """It is the one thing on this page with money behind it, and it was a 12px
    link nobody would find twice.

    It sends you to Today rather than opening the queue in a modal on top of the
    settings form: matching is the work, Today is where the work lives, and this
    is a settings page telling you there is some."""
    block = JS[JS.index('set("ebay-review-note"'):]
    block = block[:block.index("Every synced sale matched")]
    assert 'class="btn btn-primary"' in block
    assert "${st.review_open} sold listing" in block
    assert "App.switchSection('today')" in block
    assert "<a href" not in block, "still a link"


# ── Cache busting ─────────────────────────────────────────────────────────────
# The service worker caches CSS and JS, and a replacement worker only takes over
# on a LATER load. So an edit could survive an app restart and still render the
# old page -- which cost real confusion more than once while building this.

def test_the_assets_are_versioned_in_the_template():
    assert 'href="/static/css/style.css?v={{ asset_v }}"' in HTML
    assert 'src="/static/js/app.js?v={{ asset_v }}"' in HTML


def test_the_version_changes_when_a_file_changes(tmp_path, monkeypatch):
    import os
    import app as mm

    before = mm._asset_version()
    css = ROOT / "static" / "css" / "style.css"
    stat = css.stat()
    try:
        # Push it past the CURRENT stamp rather than by a fixed amount. The
        # stamp is a MAX over the asset files, so any constant nudge stops
        # working once the files drift further apart than the constant — which
        # they do simply by being edited on different days. A +100,000s bump
        # once failed because app.js was 114,657s newer than style.css.
        os.utime(css, (stat.st_atime, before + 1_000))
        assert mm._asset_version() > before, "editing an asset did not change the stamp"
    finally:
        os.utime(css, (stat.st_atime, stat.st_mtime))


def test_the_page_renders_the_stamped_urls():
    import app as mm
    html = mm.app.test_client().get("/").get_data(as_text=True)
    assert "/static/css/style.css?v=" in html
    assert "/static/js/app.js?v=" in html


# ── Status rows ───────────────────────────────────────────────────────────────
# .check-row / .check-key / .check-val had NO css at all, so the spans rendered
# inline and collided: the Email Check card read "Statusidle", "Last checkNever",
# "MessageNot checked yet". The labels were invisible as labels.

def test_status_rows_separate_the_key_from_the_value():
    block = CSS[CSS.index(".check-row {"):]
    block = block[:block.index("}") + 1]
    assert "display: flex" in block
    assert "justify-content: space-between" in block


def test_the_status_key_reads_as_a_label():
    block = CSS[CSS.index(".check-key {"):]
    block = block[:block.index("}") + 1]
    assert "text-transform: uppercase" in block


def test_the_status_value_uses_the_mono_face():
    """It is data -- dates, states, counts -- so it lines up like the rest."""
    block = CSS[CSS.index(".check-val {"):]
    block = block[:block.index("}") + 1]
    assert "font-mono" in block


def test_the_markup_that_needs_those_classes_still_uses_them():
    assert 'class="check-row"' in JS and 'class="check-key"' in JS


# ── Reading as sections ───────────────────────────────────────────────────────

def test_a_section_heading_carries_an_accent_mark():
    assert ".settings-section::before" in CSS


def test_settings_cards_get_room_to_breathe():
    """They are forms, not dashboard tiles."""
    assert ".settings-cards > .card { padding:" in CSS
