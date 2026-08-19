"""Action buttons have to be visible where they're rendered.

.ic-actions is a hover-reveal pattern: opacity 0 until you hover the .ic card
it lives in. Three things went wrong with that.

1. List rows (Presales, Bot income) used the same class, but a .fetch-row is
   not a .ic, so the reveal rule never matched and the buttons sat at opacity 0
   forever — while still accepting clicks, so a stray click could delete a row
   the user couldn't see.
2. The Expenses card set opacity:0 inline, which beats a stylesheet rule, so
   its edit/delete stayed invisible even on hover.
3. Touch devices have no hover at all, so every card's actions were permanently
   invisible on a phone — and this is an installable PWA.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def _block(selector):
    """The rule whose selector is exactly this, at the start of a line.

    Unanchored matching finds `.ic-actions` inside `.ic:hover .ic-actions` and
    reads the wrong declarations — which is how the hover rule got mistaken for
    the resting one while diagnosing this.
    """
    m = re.search(r"^" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS, re.M)
    assert m, f"{selector} not found in style.css"
    return m.group(1)


# ── 1. list rows ─────────────────────────────────────────────────────────────

def test_list_rows_use_a_class_that_is_always_visible():
    body = _block(".row-actions")
    assert "opacity" not in body, "row actions must not be hover-gated"
    assert "display: flex" in body


def _renderer(name):
    """The body of a render function, up to the next top-level one. Anchored on
    the function rather than on exact markup — the presale row was rewritten
    for bundles and an exact-string assertion broke without anything being
    wrong."""
    start = JS.index(f"function {name}(")
    end = JS.index("\n  function ", start + 1)
    return JS[start:end]


def test_presale_and_bot_income_rows_use_it():
    for name in ("_renderPresaleList", "_renderBotList"):
        body = _renderer(name)
        assert 'class="row-actions"' in body, f"{name} lost its always-visible actions"
        assert 'class="ic-actions"' not in body, f"{name} is back on the hover-reveal class"


# ── 2. the inline override ───────────────────────────────────────────────────

def test_no_inline_opacity_can_beat_the_reveal_rule():
    """An inline style wins over any stylesheet selector, so opacity:0 inline
    made the hover rule unreachable."""
    assert "opacity:0" not in JS.replace(" ", "")
    assert 'class="ic-actions" style="position:static"' in JS


# ── 3. hidden means hidden, and reachable when it matters ────────────────────

def test_hidden_actions_do_not_accept_clicks():
    body = _block(".ic-actions")
    assert "opacity: 0" in body
    assert "pointer-events: none" in body


def test_hovering_a_card_reveals_and_re_enables_its_actions():
    assert ".ic:hover .ic-actions { opacity: 1; pointer-events: auto; }" in CSS


def test_keyboard_focus_reveals_them_too():
    assert ".ic-actions:focus-within { opacity: 1; pointer-events: auto; }" in CSS


def test_touch_devices_get_them_unconditionally():
    m = re.search(r"@media \(hover: none\) \{(.*?)\n\}", CSS, re.S)
    assert m, "no touch fallback — actions are invisible on a phone"
    assert "opacity: 1" in m.group(1) and "pointer-events: auto" in m.group(1)
