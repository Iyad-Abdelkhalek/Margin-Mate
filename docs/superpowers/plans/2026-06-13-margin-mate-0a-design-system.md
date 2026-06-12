# Margin Mate Plan 0a — Design-System Foundation & Theming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **UI QUALITY MANDATE:** Every task that touches visual output (CSS palettes, fonts, the theme picker, component polish — Tasks 2, 3, 6, 7) MUST be executed through the **`frontend-design` skill**. Invoke it at the start of those tasks and follow it for all look-and-feel decisions. The contract tests below guarantee *structure*; `frontend-design` guarantees *quality*. The user explicitly requested frontend-design be used to ensure the best UI.

**Goal:** Refactor Margin Mate's CSS into a tokenized, three-theme system (Money & Ink default, Daylight, Midnight) with a no-flash theme switcher and a Settings → Appearance picker, plus the brand cleanup — making the app visibly redesigned and theme-switchable.

**Architecture:** Keep the existing Flask + vanilla-JS app and refactor in place. The existing `:root` CSS custom-property block (`static/css/style.css:5-56`) is the single seam: components already reference tokens like `var(--bg-card)`, `var(--accent)`, `var(--text)`, so re-theming means **redefining the same token names per `[data-theme]` scope** rather than rewriting component CSS. A tiny inline `<head>` script applies the saved theme before first paint (no FOUC); a `setTheme`/`getTheme` pair in the `App` module persists choice to `localStorage` and syncs the Settings picker.

**Tech Stack:** Flask (Python), vanilla JS (IIFE `App` module in `static/js/app.js`), CSS custom properties (`static/css/style.css`), Google Fonts (Outfit, IBM Plex Mono, + new Fraunces serif for Money & Ink headings). Tests: **pytest** (stdlib `re`/`pathlib` only — no Flask client needed) as structural contract tests.

**Testing approach (read this):** This plan is frontend/visual. Where logic exists (theme parity, presence of the no-FOUC boot script, picker markup, font import) we use **pytest contract tests** that parse the static files — these are real, fail-first, and catch genuine regressions (a token missing from one theme silently breaks that theme). Pure look-and-feel (exact palettes, shadows, serif application, component polish) is verified **visually via the frontend-design skill**, which does its own browser/screenshot verification. We do not write sham unit tests for CSS aesthetics.

**Pre-flight (execution-time, not a task):** The working tree currently has uncommitted changes to `app.py` and `build/` artifacts unrelated to this plan. Before starting, either stash/commit those or run this plan in an isolated worktree (see `superpowers:using-git-worktrees`) so commits here stay clean.

---

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `static/css/style.css` | Shared scale tokens in `:root`; three `[data-theme]` palette blocks; `--font-display` applied to headings; hardcoded component colors tokenized; `.theme-swatch` styles; updated font `@import` | Modify |
| `templates/index.html` | No-FOUC inline boot script in `<head>`; Settings → Appearance card with three theme swatches | Modify |
| `static/js/app.js` | `THEMES`, `getTheme`, `setTheme`, `_syncThemePicker`; call in `init()`; export `setTheme` | Modify |
| `README.md` | Rebrand "Email Order Tracker" → "Margin Mate" | Modify |
| `tests/test_theme_contract.py` | Contract tests: token parity across themes, boot script present, picker markup present, Fraunces imported | Create |
| `requirements-dev.txt` | `pytest` for running the contract tests | Create |

---

## Task 1: Test harness + theme-parity contract test (fails first)

**Files:**
- Create: `requirements-dev.txt`
- Create: `tests/test_theme_contract.py`

- [ ] **Step 1: Create the dev requirements file**

`requirements-dev.txt`:
```
pytest>=8.0
```

- [ ] **Step 2: Install pytest**

Run: `pip install -r requirements-dev.txt`
Expected: pytest installed.

- [ ] **Step 3: Write the failing contract test**

`tests/test_theme_contract.py`:
```python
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
```

- [ ] **Step 4: Run the test to verify it fails**

Run: `pytest tests/test_theme_contract.py -v`
Expected: FAIL — `test_all_three_theme_blocks_exist` errors because no `[data-theme=...]` blocks exist yet.

- [ ] **Step 5: Commit**

```bash
git add requirements-dev.txt tests/test_theme_contract.py
git commit -m "test: add theme-system contract tests (failing)"
```

---

## Task 2: Restructure CSS into shared scale + three theme palettes

> **Invoke the `frontend-design` skill before this task** and follow it for palette/shadow/font refinement. The values below are the agreed starting point from the spec mockups; frontend-design may refine exact shades for contrast/polish but MUST keep every token name present in all three blocks (the contract test enforces this).

**Files:**
- Modify: `static/css/style.css:1` (font `@import`)
- Modify: `static/css/style.css:5-56` (replace the single `:root` token block)

- [ ] **Step 1: Update the font import to add Fraunces (serif, for Money & Ink headings)**

Replace `static/css/style.css:1`:
```css
@import url('https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600&family=Fraunces:opsz,wght@9..144,500;9..144,600;9..144,700&display=swap');
```

- [ ] **Step 2: Replace the `:root` block (lines 5-56) with shared scale + three theme palettes**

Replace the entire `:root { ... }` block with:
```css
/* ── Shared scale (theme-independent) ──────────────────────────────── */
:root {
  --radius-sm: 6px;
  --radius:    10px;
  --radius-lg: 14px;
  --radius-xl: 18px;

  --font:      'Outfit', system-ui, sans-serif;
  --mono:      'IBM Plex Mono', 'Fira Code', monospace;

  --header-h:  58px;
  --sidebar-w: 240px;
  --transition: 150ms cubic-bezier(.4,0,.2,1);
}

/* ── Theme: Money & Ink (DEFAULT) ──────────────────────────────────── */
:root, [data-theme="money-ink"] {
  --bg:          #f6f2e8;
  --bg-card:     #fffdf6;
  --bg-hover:    #f1ece0;
  --bg-input:    #fffdf6;
  --bg-modal:    #fffdf6;
  --bg-sidebar:  #14301f;

  --sidebar-text:       #f3efe3;
  --sidebar-text-muted: #9fc4ac;
  --sidebar-active-bg:  rgba(231,181,60,.18);
  --sidebar-active-text:#e7b53c;

  --b0:          #fffdf6;
  --b1:          #e2dac6;
  --b2:          #d8cdb3;
  --b3:          #c9bb9c;
  --border:      #e2dac6;

  --accent:      #1f7a4d;
  --accent-hi:   #18653f;
  --accent-dim:  rgba(31,122,77,.10);
  --accent-glow: rgba(31,122,77,.05);
  --on-accent:   #ffffff;

  --text:        #14301f;
  --t2:          #4a5b50;
  --t3:          #8a7d5f;
  --t4:          #b3a88c;
  --t5:          #ddd3bd;

  --green:       #1f7a4d;
  --green2:      #18653f;
  --green-dim:   rgba(31,122,77,.10);
  --red:         #c0492f;
  --red2:        #a23c26;
  --red-dim:     rgba(192,73,47,.10);
  --yellow:      #c98a00;
  --yellow-dim:  rgba(231,181,60,.16);
  --blue:        #2f6f8f;
  --blue-dim:    rgba(47,111,143,.10);
  --purple:      #7a5cff;
  --purple-dim:  rgba(122,92,255,.10);

  --shadow-sm:   0 1px 2px rgba(20,48,31,.06);
  --shadow:      0 6px 20px rgba(20,48,31,.08);
  --shadow-lg:   0 14px 36px rgba(20,48,31,.12);

  --font-display:'Fraunces', Georgia, 'Times New Roman', serif;
}

/* ── Theme: Daylight ───────────────────────────────────────────────── */
[data-theme="daylight"] {
  --bg:          #f5f6f9;
  --bg-card:     #ffffff;
  --bg-hover:    #f0f2f6;
  --bg-input:    #ffffff;
  --bg-modal:    #ffffff;
  --bg-sidebar:  #ffffff;

  --sidebar-text:       #11151c;
  --sidebar-text-muted: #8a93a3;
  --sidebar-active-bg:  rgba(14,159,110,.10);
  --sidebar-active-text:#0e9f6e;

  --b0:          #ffffff;
  --b1:          #ebedf2;
  --b2:          #e3e6ec;
  --b3:          #d6dae2;
  --border:      #ebedf2;

  --accent:      #0e9f6e;
  --accent-hi:   #0b8c60;
  --accent-dim:  rgba(14,159,110,.10);
  --accent-glow: rgba(14,159,110,.05);
  --on-accent:   #ffffff;

  --text:        #11151c;
  --t2:          #5b6472;
  --t3:          #8a93a3;
  --t4:          #aeb6c2;
  --t5:          #cfd5de;

  --green:       #0e9f6e;
  --green2:      #0b8c60;
  --green-dim:   rgba(14,159,110,.10);
  --red:         #e0563f;
  --red2:        #c2452f;
  --red-dim:     rgba(224,86,63,.10);
  --yellow:      #d99e00;
  --yellow-dim:  rgba(217,158,0,.12);
  --blue:        #2f74e0;
  --blue-dim:    rgba(47,116,224,.10);
  --purple:      #7c5cff;
  --purple-dim:  rgba(124,92,255,.10);

  --shadow-sm:   0 1px 2px rgba(16,24,40,.05);
  --shadow:      0 4px 16px rgba(16,24,40,.08);
  --shadow-lg:   0 12px 32px rgba(16,24,40,.12);

  --font-display: var(--font);
}

/* ── Theme: Midnight ───────────────────────────────────────────────── */
[data-theme="midnight"] {
  --bg:          #0a0d14;
  --bg-card:     #141b29;
  --bg-hover:    #1a2233;
  --bg-input:    #0e1320;
  --bg-modal:    #141b29;
  --bg-sidebar:  #070a10;

  --sidebar-text:       #e7ecf5;
  --sidebar-text-muted: #7b8499;
  --sidebar-active-bg:  rgba(52,227,154,.14);
  --sidebar-active-text:#34e39a;

  --b0:          #07070a;
  --b1:          #1b2334;
  --b2:          #232a3a;
  --b3:          #30384a;
  --border:      #1b2334;

  --accent:      #34e39a;
  --accent-hi:   #5cf0b0;
  --accent-dim:  rgba(52,227,154,.12);
  --accent-glow: rgba(52,227,154,.06);
  --on-accent:   #04150d;

  --text:        #e7ecf5;
  --t2:          #9aa3b8;
  --t3:          #7b8499;
  --t4:          #4a5468;
  --t5:          #2c3343;

  --green:       #34e39a;
  --green2:      #1fbf80;
  --green-dim:   rgba(52,227,154,.12);
  --red:         #ff5c7a;
  --red2:        #d83a59;
  --red-dim:     rgba(255,92,122,.12);
  --yellow:      #ffd166;
  --yellow-dim:  rgba(255,209,102,.12);
  --blue:        #5aa9ff;
  --blue-dim:    rgba(90,169,255,.12);
  --purple:      #b79cff;
  --purple-dim:  rgba(183,156,255,.12);

  --shadow-sm:   0 1px 3px rgba(0,0,0,.4);
  --shadow:      0 4px 16px rgba(0,0,0,.5);
  --shadow-lg:   0 8px 32px rgba(0,0,0,.6);

  --font-display: var(--font);
}
```

- [ ] **Step 3: Run the contract tests to verify they pass**

Run: `pytest tests/test_theme_contract.py -v`
Expected: PASS — all three theme blocks exist and define identical token sets including `--font-display`, `--border`.

- [ ] **Step 4: Visual smoke check (frontend-design verification)**

Run the app (`python app.py`), open http://localhost:5000. Expected: app now renders on the warm Money & Ink palette (cream background, forest sidebar) by default. Some component colors will still be wrong until Task 3 — that's expected.

- [ ] **Step 5: Commit**

```bash
git add static/css/style.css
git commit -m "feat: tokenize CSS into Money&Ink/Daylight/Midnight theme palettes"
```

---

## Task 3: Apply display font to headings + tokenize hardcoded component colors

> **Continue under the `frontend-design` skill.** This task removes the hardcoded colors that would otherwise ignore the active theme, and applies the serif display font to large headings.

**Files:**
- Modify: `static/css/style.css:93` (`.nav-sidebar` background)
- Modify: `static/css/style.css:258-264` (`.page-title`)
- Modify: `static/css/style.css` `.nav-brand-name`, `.modal-head h2` (display font)
- Modify: `static/css/style.css` remaining hardcoded component colors (sweep)

- [ ] **Step 1: Point the sidebar background at the new token**

Replace `static/css/style.css:93` (`background: #0d0d12;` inside `.nav-sidebar`):
```css
  background: var(--bg-sidebar);
```
Then ensure sidebar text uses the sidebar tokens. In `.nav-sidebar` add (if not present):
```css
  color: var(--sidebar-text);
```

- [ ] **Step 2: Apply the display font to large headings**

Edit `.page-title` (style.css:258-264) to add the display font:
```css
.page-title {
  font-size: 24px;
  font-weight: 700;
  color: var(--text);
  letter-spacing: -.02em;
  line-height: 1;
  font-family: var(--font-display);
}
```
Add `font-family: var(--font-display);` to the `.nav-brand-name` rule (style.css:119) and to the modal heading. If a `.modal-head h2` rule does not exist, add it near the modal styles:
```css
.modal-head h2 { font-family: var(--font-display); }
```

- [ ] **Step 3: Sweep remaining hardcoded colors and map to tokens**

Run: `grep -nE ':\s*#[0-9a-fA-F]{3,8}' static/css/style.css`
For every match **outside** the `:root`/`[data-theme=...]` blocks, replace per this mapping (these are the colors that otherwise ignore the theme):

| Hardcoded value | Replace with |
|---|---|
| `#0d0d12`, near-black panel/sidebar bg | `var(--bg-sidebar)` |
| `rgba(0,230,118,.xx)` (old neon green, any alpha) | `var(--accent-dim)` (fills) or `var(--accent)` (text/stroke) |
| `#fff` / `#ffffff` used as a surface | `var(--bg-card)` |
| `#fff` / `#ffffff` used as text on accent | `var(--on-accent)` |
| `#000` / near-black used as text | `var(--text)` |
| any leftover green hex (`#00e676`, `#00b85a`) | `var(--accent)` / `var(--green2)` |
| any leftover red hex (`#ff4466`, `#cc2244`) | `var(--red)` / `var(--red2)` |

Leave intentional non-theme colors alone (e.g., the multicolor eBay logo letters `#e53238/#0064d2/#f5af02/#86b817`, brand SVG fills). 

- [ ] **Step 4: Re-run the sweep to confirm only intentional colors remain**

Run: `grep -nE ':\s*#[0-9a-fA-F]{3,8}' static/css/style.css`
Expected: remaining matches are only inside the token blocks (`:root`/`[data-theme]`) plus the known intentional brand colors (eBay logo letters). No component backgrounds/text colors hardcoded.

- [ ] **Step 5: Visual check across all three themes (frontend-design verification)**

With the app running, switch `data-theme` manually in DevTools (`document.documentElement.setAttribute('data-theme','daylight')`, then `'midnight'`, then `'money-ink'`). Expected: sidebar, cards, buttons, badges, headings all recolor correctly in each theme; no element stays stuck on an old color. Headings render in Fraunces serif under Money & Ink, sans under the others.

- [ ] **Step 6: Commit**

```bash
git add static/css/style.css
git commit -m "feat: tokenize component colors + serif display headings for Money&Ink"
```

---

## Task 4: No-flash theme boot script + contract test

**Files:**
- Modify: `templates/index.html:3-10` (`<head>`)
- Modify: `tests/test_theme_contract.py`

- [ ] **Step 1: Add the failing test for the boot script**

Append to `tests/test_theme_contract.py`:
```python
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
```

- [ ] **Step 2: Run to verify failure**

Run: `pytest tests/test_theme_contract.py::test_no_fouc_boot_script_present -v`
Expected: FAIL — boot script not yet present. (`test_fraunces_font_imported` should already PASS from Task 2.)

- [ ] **Step 3: Add the no-FOUC inline script in `<head>`**

In `templates/index.html`, immediately after the opening `<head>` line (before the stylesheet `<link>` at line 8), insert:
```html
  <script>
    (function () {
      try {
        var t = localStorage.getItem('mm-theme') || 'money-ink';
        document.documentElement.setAttribute('data-theme', t);
      } catch (e) {
        document.documentElement.setAttribute('data-theme', 'money-ink');
      }
    })();
  </script>
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_theme_contract.py -v`
Expected: PASS (all).

- [ ] **Step 5: Commit**

```bash
git add templates/index.html tests/test_theme_contract.py
git commit -m "feat: apply saved theme before first paint (no FOUC)"
```

---

## Task 5: Theme manager in the App module

**Files:**
- Modify: `static/js/app.js` (add manager near other helpers, call in `init()` at :2598, export `setTheme` at :2611)

- [ ] **Step 1: Add the theme manager functions**

In `static/js/app.js`, after the `esc` helper (around line 53), add:
```js
  // ── Theme manager ──────────────────────────────────────────────
  const THEMES = ["money-ink", "daylight", "midnight"];
  function getTheme() {
    try { return localStorage.getItem("mm-theme") || "money-ink"; }
    catch (e) { return "money-ink"; }
  }
  function setTheme(name) {
    if (!THEMES.includes(name)) name = "money-ink";
    document.documentElement.setAttribute("data-theme", name);
    try { localStorage.setItem("mm-theme", name); } catch (e) {}
    _syncThemePicker(name);
  }
  function _syncThemePicker(name) {
    document.querySelectorAll(".theme-swatch").forEach(el =>
      el.classList.toggle("selected", el.dataset.theme === name));
  }
```

- [ ] **Step 2: Sync the theme on boot**

In `init()` (`static/js/app.js:2598`), add as the first line inside the function body:
```js
    setTheme(getTheme());   // re-asserts attr + syncs picker if rendered
```

- [ ] **Step 3: Export `setTheme` in the public API**

In the returned object (`static/js/app.js:2611`), add `setTheme` to the exported list, e.g. on the `switchTab` line:
```js
    switchTab, setTheme, setSidebarFilter, setSidebarMerchant, _merchantSelectChange,
```

- [ ] **Step 4: Verify in the browser**

Run the app, open console, run `App.setTheme('midnight')` then `App.setTheme('daylight')` then `App.setTheme('money-ink')`. Expected: theme changes live; reload preserves the last choice (persisted to `localStorage`).

- [ ] **Step 5: Commit**

```bash
git add static/js/app.js
git commit -m "feat: add localStorage-backed theme manager (setTheme/getTheme)"
```

---

## Task 6: Settings → Appearance theme picker

> **Under the `frontend-design` skill** for the swatch visuals.

**Files:**
- Modify: `templates/index.html` (Settings tab `settings-grid`, after the "Email Accounts" card ~line 255)
- Modify: `static/css/style.css` (add `.theme-swatch` styles)
- Modify: `static/js/app.js` (sync picker when Settings opens)
- Modify: `tests/test_theme_contract.py`

- [ ] **Step 1: Add the failing test for the picker markup**

Append to `tests/test_theme_contract.py`:
```python
def test_appearance_picker_present():
    for theme in ("money-ink", "daylight", "midnight"):
        assert f"App.setTheme('{theme}')" in HTML, f"missing theme swatch for {theme}"
    assert "theme-swatch" in HTML, "theme swatches must use .theme-swatch class"
```

- [ ] **Step 2: Run to verify failure**

Run: `pytest tests/test_theme_contract.py::test_appearance_picker_present -v`
Expected: FAIL — picker not present.

- [ ] **Step 3: Add the Appearance card to the Settings grid**

In `templates/index.html`, inside `<div class="settings-grid">`, add as the first card (before the "Email Accounts" card):
```html
        <div class="card">
          <h3 class="card-title">Appearance</h3>
          <p style="font-size:12px;color:var(--t3);margin:-6px 0 14px">Pick a theme. Your choice is saved on this device.</p>
          <div class="theme-swatches">
            <button class="theme-swatch" data-theme="money-ink" onclick="App.setTheme('money-ink')">
              <span class="theme-swatch-pv" style="background:#f6f2e8">
                <span class="tsd" style="background:#14301f"></span>
                <span class="tsd" style="background:#1f7a4d"></span>
                <span class="tsd" style="background:#e7b53c"></span>
              </span>
              <span class="theme-swatch-name">Money &amp; Ink</span>
              <span class="theme-swatch-tag">Default</span>
            </button>
            <button class="theme-swatch" data-theme="daylight" onclick="App.setTheme('daylight')">
              <span class="theme-swatch-pv" style="background:#f5f6f9">
                <span class="tsd" style="background:#ffffff;border:1px solid #e3e6ec"></span>
                <span class="tsd" style="background:#0e9f6e"></span>
                <span class="tsd" style="background:#11151c"></span>
              </span>
              <span class="theme-swatch-name">Daylight</span>
            </button>
            <button class="theme-swatch" data-theme="midnight" onclick="App.setTheme('midnight')">
              <span class="theme-swatch-pv" style="background:#0a0d14">
                <span class="tsd" style="background:#070a10"></span>
                <span class="tsd" style="background:#34e39a"></span>
                <span class="tsd" style="background:#e7ecf5"></span>
              </span>
              <span class="theme-swatch-name">Midnight</span>
            </button>
          </div>
        </div>
```

- [ ] **Step 4: Add `.theme-swatch` styles**

Append to `static/css/style.css`:
```css
/* ── Appearance theme picker ───────────────────────────────────────── */
.theme-swatches { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.theme-swatch {
  display: flex; flex-direction: column; gap: 8px; align-items: flex-start;
  padding: 10px; border-radius: var(--radius); cursor: pointer;
  background: var(--bg-input); border: 1.5px solid var(--b1);
  transition: border-color var(--transition), transform var(--transition);
}
.theme-swatch:hover { transform: translateY(-2px); border-color: var(--b3); }
.theme-swatch.selected { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-dim); }
.theme-swatch-pv {
  width: 100%; height: 46px; border-radius: var(--radius-sm);
  display: flex; align-items: center; gap: 6px; padding: 0 10px;
}
.theme-swatch-pv .tsd { width: 14px; height: 14px; border-radius: 50%; }
.theme-swatch-name { font-size: 12.5px; font-weight: 600; color: var(--text); }
.theme-swatch-tag {
  font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em;
  color: var(--accent); background: var(--accent-dim); padding: 1px 6px; border-radius: 999px;
}
@media (max-width: 560px) { .theme-swatches { grid-template-columns: 1fr; } }
```

- [ ] **Step 5: Sync the picker highlight when Settings opens**

In `static/js/app.js`, in `switchTab` (line ~175) where the `settings` branch runs its loaders, add a call so the active swatch is highlighted:
```js
    if (name === "settings")  { loadConfig(); pollEmailStatus(); loadEbaySettings(); _syncThemePicker(getTheme()); }
```

- [ ] **Step 6: Run the contract tests**

Run: `pytest tests/test_theme_contract.py -v`
Expected: PASS (all, including `test_appearance_picker_present`).

- [ ] **Step 7: Visual verification (frontend-design)**

Run the app → Settings. Expected: an Appearance card with three swatches; the active theme is ringed; clicking a swatch re-themes the whole app instantly and persists across reload.

- [ ] **Step 8: Commit**

```bash
git add templates/index.html static/css/style.css static/js/app.js tests/test_theme_contract.py
git commit -m "feat: Settings Appearance theme picker"
```

---

## Task 7: Frontend-design polish pass across all three themes

> **This entire task is executed via the `frontend-design` skill.** Goal: take the now-functional theme system from "correct" to "sale-ready / best-in-class." No new features — refinement only.

**Files:**
- Modify: `static/css/style.css` (component polish only; do NOT remove or rename any token — contract tests must stay green)

- [ ] **Step 1: Invoke `frontend-design` and review each theme end-to-end**

Run the app and walk every tab (Orders, Inventory, Sales, Pre-orders, Expenses, Summary, Utilities, Settings) in all three themes. For each theme, refine via the skill: contrast (WCAG-AA text on every surface), card elevation/shadows, border weights, badge/pill colors, focus-visible states, hover states, the eBay research slide-over, empty states, and the mobile tab bar. For Money & Ink specifically, confirm the Fraunces headings feel editorial and the forest sidebar + gold accents read as premium (not muddy).

- [ ] **Step 2: Add focus-visible + reduced-motion polish**

Append to `static/css/style.css`:
```css
:where(button, a, input, select, textarea):focus-visible {
  outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--radius-sm);
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; animation: none !important; }
}
```

- [ ] **Step 3: Keep contract tests green**

Run: `pytest -q`
Expected: PASS. (If a token was renamed during polish, the parity test fails — fix by keeping the name.)

- [ ] **Step 4: Visual sign-off (frontend-design verification)**

Confirm via the skill's browser/screenshot verification that each theme looks polished and consistent across tabs and at mobile width.

- [ ] **Step 5: Commit**

```bash
git add static/css/style.css
git commit -m "polish: frontend-design pass across Money&Ink/Daylight/Midnight"
```

---

## Task 8: Brand cleanup + final verification

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Rebrand the README**

In `README.md`, replace the title and intro:
```markdown
# Margin Mate

The profit & inventory tracker for online resellers — *every sale, every cent, every margin.*
Connects to your inbox to auto-detect order emails, tracks inventory with FIFO costing, and shows your true margins after fees, postage, and cost of goods. Your data stays on your machine.
```
Then scan the rest of `README.md` for any remaining "Email Order Tracker" and replace with "Margin Mate".

- [ ] **Step 2: Confirm no stale brand strings remain in shipped files**

Run: `grep -rn "Email Order Tracker" README.md templates static`
Expected: no matches.

- [ ] **Step 3: Run the full test suite**

Run: `pytest -q`
Expected: PASS (all contract tests).

- [ ] **Step 4: Final manual verification**

Run the app. Expected: opens on Money & Ink by default; Settings → Appearance switches between all three themes; choice persists on reload; no flash of the wrong theme on load; headings serif under Money & Ink.

- [ ] **Step 5: Commit**

```bash
git add README.md
git commit -m "chore: rebrand README from Email Order Tracker to Margin Mate"
```

---

## Self-Review (completed during planning)

- **Spec coverage (§5.1 theming):** three themes with concrete tokens (Tasks 2-3), Money & Ink default (Task 2 `:root` mapping + Task 4 boot default), switchable in Settings (Task 6) → covered. Brand cleanup (§3) → Task 8. Per-theme serif headings (§5.2 / open decision #2) → Tasks 2-3. `--font-display`, a11y focus/reduced-motion (§5.6) → Task 7.
- **Out of scope for 0a (planned in 0b/0c):** Dashboard/Home tab, `/api/dashboard`, multi-currency formatter, onboarding wizard, PWA/manifest/service worker, Pro hooks. These are intentionally deferred — 0a ships a complete, working, theme-switchable redesign on its own.
- **Placeholder scan:** none — every code step contains complete code; the color sweep (Task 3) is bounded by an explicit mapping table and a re-grep verification.
- **Type/name consistency:** `setTheme`/`getTheme`/`_syncThemePicker`/`THEMES`, token names, `mm-theme` localStorage key, `data-theme` attribute, and `.theme-swatch` class are used identically across Tasks 4-6 and the tests.
