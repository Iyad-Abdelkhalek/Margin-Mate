import re
import pathlib

CSS = pathlib.Path("static/css/style.css").read_text(encoding="utf-8")
HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")

THEME_SELECTORS = {
    "money-ink": '[data-theme="money-ink"]',
    "daylight": '[data-theme="daylight"]',
    "midnight": '[data-theme="midnight"]',
}


def _block_after(selector: str) -> str:
    """Return the {...} body of the first CSS rule whose selector list contains `selector`."""
    idx = CSS.find(selector)
    assert idx != -1, f"selector {selector!r} not found in style.css"
    open_brace = CSS.find("{", idx)
    assert open_brace != -1, f"no opening brace after {selector!r}"
    depth, i = 0, open_brace
    while i < len(CSS):
        if CSS[i] == "{":
            depth += 1
        elif CSS[i] == "}":
            depth -= 1
            if depth == 0:
                return CSS[open_brace + 1 : i]
        i += 1
    raise AssertionError(f"unbalanced braces after {selector!r}")


def _tokens(selector: str) -> set[str]:
    body = _block_after(selector)
    return set(re.findall(r"(--[A-Za-z0-9-]+)\s*:", body))


def test_all_three_theme_blocks_exist():
    for name, sel in THEME_SELECTORS.items():
        assert sel in CSS, f"missing theme block for {name}"


def test_themes_define_identical_token_sets():
    base = _tokens(THEME_SELECTORS["money-ink"])
    assert base, "money-ink defines no tokens"
    for name in ("daylight", "midnight"):
        toks = _tokens(THEME_SELECTORS[name])
        missing = base - toks
        extra = toks - base
        assert not missing, f"{name} is missing tokens: {sorted(missing)}"
        assert not extra, f"{name} defines unexpected tokens: {sorted(extra)}"


def test_core_tokens_present():
    required = {"--bg", "--bg-card", "--text", "--accent", "--border", "--font-display"}
    base = _tokens(THEME_SELECTORS["money-ink"])
    assert required <= base, f"core tokens missing from money-ink: {sorted(required - base)}"


def test_no_fouc_boot_script_present():
    # Must set data-theme from localStorage BEFORE the stylesheet, defaulting to money-ink.
    assert "localStorage.getItem('mm-theme')" in HTML or \
           'localStorage.getItem("mm-theme")' in HTML, "boot script must read mm-theme"
    assert "setAttribute('data-theme'" in HTML or \
           'setAttribute("data-theme"' in HTML, "boot script must set data-theme"
    assert "money-ink" in HTML, "boot script must default to money-ink"


def test_fraunces_font_imported():
    css = pathlib.Path("static/css/style.css").read_text(encoding="utf-8")
    assert "Fraunces" in css, "Fraunces serif must be imported for Money&Ink headings"


def test_appearance_picker_present():
    for theme in ("money-ink", "daylight", "midnight"):
        assert f"App.setTheme('{theme}')" in HTML, f"missing theme swatch for {theme}"
    assert "theme-swatch" in HTML, "theme swatches must use .theme-swatch class"
