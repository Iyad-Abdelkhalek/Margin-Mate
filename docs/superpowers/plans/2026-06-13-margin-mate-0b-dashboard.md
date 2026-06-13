# Margin Mate Plan 0b — Hero Dashboard, `/api/dashboard` & Multi-Currency Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **UI QUALITY MANDATE:** Every task that touches visual output (the Dashboard markup, KPI band, alert cards, top-sellers list, the profit-trend chart, and the Settings currency card — Tasks 3, 5, 6) MUST be executed through the **`frontend-design` skill**. The Dashboard is the demo/screenshot hero of the whole product (spec §10: "opens to a Dashboard that sells itself in a single screenshot"). The contract/pytest tests below guarantee *structure and numbers*; `frontend-design` guarantees *visual quality*.

**Goal:** Add a hero Dashboard/Home tab (the new landing screen) backed by a `/api/dashboard` aggregate endpoint, and replace the hardcoded `$`/`en-AU` money formatting with a central, config-driven multi-currency + locale formatter selectable in Settings.

**Architecture:** Keep the Flask + vanilla-JS app and refactor in place (spec §6). Three seams: (1) the existing `fmtAUD`/`fmtDate` helpers in `static/js/app.js` become config-driven `fmtMoney`/`fmtDate` reading a `_money = {currency, locale}` state hydrated from `/api/config`; (2) a new `database.get_dashboard()` aggregator mirrors the proven `get_stats`/`get_summary` SQL patterns and is exposed via a one-line `/api/dashboard` route; (3) a new `#tab-dashboard` pane + nav item becomes the default landing tab, rendered by a new `loadDashboard()` that draws a theme-aware Chart.js line chart. Currency/locale persist in a new `preferences` block in `config.json`.

**Tech Stack:** Flask (Python 3), SQLite, vanilla JS (IIFE `App` module), Chart.js 4.4.0 (already loaded in `templates/index.html:19`), `Intl.NumberFormat`/`Intl.DateTimeFormat` for currency/locale, CSS custom properties (theme tokens from Plan 0a). Tests: **pytest** (already the project's dev dependency) — real fail-first unit tests for the aggregation logic and config defaults (using a temp SQLite DB via monkeypatch), plus structural contract tests that parse the static files for the frontend wiring.

**Testing approach (read this):** Plan 0b adds genuine backend logic, so it is TDD-first where logic lives:
- **`database.get_dashboard()`** and the **config `preferences` defaults/persistence** get real pytest unit tests (seed a temp DB / temp config, assert exact numbers and shapes) — these fail first and catch real regressions.
- **Frontend wiring** (the formatter is config-driven, the Dashboard is the default tab, the currency picker exists, `/api/dashboard` is called) is verified with **contract tests that parse `index.html`/`app.js`** — same pragmatic style as Plan 0a's `test_theme_contract.py`.
- **Pure look-and-feel** (dashboard layout, chart polish, responsiveness, contrast across the three themes) is verified **visually via the `frontend-design` skill**, which does its own browser/screenshot verification. We do not write sham unit tests for CSS aesthetics.

**Pre-flight (execution-time, not a task):**
- The working tree already has **unrelated uncommitted WIP in `app.py` and `database.py`** (plus `build/`, `dist/`, `config.json`, `build_windows.bat`, `config.example.json`) — see the project memory `margin-mate-redesign`. This plan edits `app.py`, `database.py`, and `config.example.json`, so its commits will otherwise bundle that WIP. **Before starting, decide with the user:** commit/stash the existing WIP separately, or accept bundling (as was done for 0a). Either way:
  - Always run a **FULL `git status`** before staging.
  - **Stage explicit paths only — never `git add -A`/`git add .`** (that would sweep `build/`, `dist/`, and especially `config.json`, which contains live email/eBay secrets).
  - **Never stage `config.json`.** It is intentionally uncommitted and holds secrets.
- Run all `pytest` and `git` commands from the project root `C:\Users\iyads\Margin-Mate` (the contract tests read files via relative paths).

---

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `tests/conftest.py` | Shared `db` fixture: point `database.DB_PATH` at a temp SQLite file, `init_db()`, yield | Create |
| `tests/test_config_preferences.py` | `load_config()` injects currency/locale defaults; `PUT /api/config` persists `preferences` | Create |
| `tests/test_dashboard.py` | `database.get_dashboard()` aggregation correctness + `/api/dashboard` route smoke | Create |
| `tests/test_dashboard_frontend.py` | Contract tests: dashboard nav/pane present & default, currency picker present, formatter is config-driven, endpoint wired | Create |
| `app.py` | `_DEFAULT_PREFERENCES`; `load_config()` default-injection; `PUT /api/config` accepts `preferences`; new `GET /api/dashboard` route | Modify |
| `database.py` | extend datetime import; new `get_dashboard(today, low_stock_threshold)` aggregator appended after `get_fy_summary` | Modify |
| `config.example.json` | document the new `preferences` block (`currency`, `locale`) | Modify |
| `static/js/app.js` | `_money` state + `loadMoneyPrefs`; `fmtAUD`→config-driven `fmtMoney`; `fmtDate` locale-aware; `loadDashboard`/`_renderDashboard`/`_drawDashboardChart`; `_dashChart` state; `saveMoneyPrefs`; populate currency selects in `loadConfig`; `dashboard` case in `switchTab`; async `init` lands on dashboard; export `loadDashboard`,`saveMoneyPrefs` | Modify |
| `templates/index.html` | Dashboard nav item (first, active) + mobile mtab; `#tab-dashboard` pane (default active); Settings "Currency & Region" card | Modify |
| `static/css/style.css` | Dashboard layout/component styles (`.dash-*`); frontend-design polish | Modify |

---

## Task 1: Backend — currency/locale `preferences` in config (TDD)

**Files:**
- Create: `tests/conftest.py`
- Create: `tests/test_config_preferences.py`
- Modify: `app.py` (`load_config` at `app.py:92-95`; `PUT /api/config` at `app.py:420-447`)
- Modify: `config.example.json`

- [ ] **Step 1: Create the shared temp-DB fixture (used by later tasks too)**

`tests/conftest.py`:
```python
import pytest
import database


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Point the database module at a fresh temp SQLite file and initialise the schema."""
    dbfile = tmp_path / "test.db"
    monkeypatch.setattr(database, "DB_PATH", str(dbfile))
    database.init_db()
    return database
```

- [ ] **Step 2: Write the failing config tests**

`tests/test_config_preferences.py`:
```python
import json
import app as app_module


def test_load_config_injects_currency_defaults(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))

    cfg = app_module.load_config()

    assert cfg["preferences"]["currency"] == "AUD"
    assert cfg["preferences"]["locale"] == "en-AU"


def test_load_config_preserves_existing_preferences(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"preferences": {"currency": "USD"}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))

    cfg = app_module.load_config()

    assert cfg["preferences"]["currency"] == "USD"   # kept
    assert cfg["preferences"]["locale"] == "en-AU"    # default filled in


def test_put_config_persists_preferences(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {"accounts": []}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))

    client = app_module.app.test_client()
    r = client.put("/api/config", json={"preferences": {"currency": "USD", "locale": "en-US"}})

    assert r.status_code == 200
    saved = json.loads(cfgfile.read_text(encoding="utf-8"))
    assert saved["preferences"]["currency"] == "USD"
    assert saved["preferences"]["locale"] == "en-US"
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `pytest tests/test_config_preferences.py -v`
Expected: FAIL — `cfg["preferences"]` raises `KeyError` (no defaults injected) and the PUT does not persist `preferences`.

- [ ] **Step 4: Add the defaults constant and make `load_config` inject them**

In `app.py`, replace the `load_config` function (currently `app.py:92-95`):
```python
def load_config():
    import json
    with open(CONFIG_PATH) as f:
        return json.load(f)
```
with:
```python
_DEFAULT_PREFERENCES = {"currency": "AUD", "locale": "en-AU"}


def load_config():
    import json
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    prefs = cfg.setdefault("preferences", {})
    for k, v in _DEFAULT_PREFERENCES.items():
        prefs.setdefault(k, v)
    return cfg
```

- [ ] **Step 5: Make `PUT /api/config` accept and persist `preferences`**

In `app.py`, in `api_update_config` (the `PUT /api/config` handler), find the `if "merchants" in data:` block (currently `app.py:443-444`):
```python
    if "merchants" in data:
        cfg["merchants"] = data["merchants"]
    save_config(cfg)
```
and insert a `preferences` block immediately before `save_config(cfg)`:
```python
    if "merchants" in data:
        cfg["merchants"] = data["merchants"]
    if "preferences" in data:
        incoming = data["preferences"] or {}
        prefs = cfg.setdefault("preferences", {})
        if incoming.get("currency"):
            prefs["currency"] = str(incoming["currency"])[:8]
        if incoming.get("locale"):
            prefs["locale"] = str(incoming["locale"])[:16]
    save_config(cfg)
```

- [ ] **Step 6: Document the block in `config.example.json`**

In `config.example.json`, add a top-level `"preferences"` block (insert after the opening `{` on line 1, before `"ebay"`):
```json
  "preferences": {
    "currency": "AUD",
    "locale": "en-AU"
  },
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `pytest tests/test_config_preferences.py -v`
Expected: PASS (all three).

- [ ] **Step 8: Commit**

```bash
git add tests/conftest.py tests/test_config_preferences.py app.py config.example.json
git commit -m "feat: currency/locale preferences in config (defaults + PUT persistence)"
```

---

## Task 2: Frontend — config-driven money & date formatter

> Goal: one central, locale-aware money formatter. The misnamed `fmtAUD` (it always formats AUD) becomes `fmtMoney`, driven by `_money = {currency, locale}` hydrated from config at boot.

**Files:**
- Modify: `static/js/app.js` (state block `:5-15`; `fmtAUD`/`fmtDate` `:44-51`; `init` `:2615-2624`; summary chart tooltip `:2150`; public API `:2629-2651`)

- [ ] **Step 1: Add `_money` state**

In `static/js/app.js`, in the State block, after `let _config     = {};` (currently `app.js:9`) add:
```js
  let _money      = { currency: "AUD", locale: "en-AU" };  // hydrated from /api/config at boot
```

- [ ] **Step 2: Replace `fmtAUD` with a config-driven `fmtMoney`, and make `fmtDate` locale-aware**

In `static/js/app.js`, replace the helpers block (currently `app.js:44-51`):
```js
  const fmtAUD = v => v == null ? "—" :
    new Intl.NumberFormat("en-AU", { style:"currency", currency:"AUD" }).format(v);

  const fmtDate = s => {
    if (!s) return "—";
    const d = new Date(s);
    return isNaN(d) ? s.slice(0,10) : d.toLocaleDateString("en-AU", { day:"2-digit", month:"short", year:"numeric" });
  };
```
with:
```js
  const fmtMoney = v => v == null ? "—" :
    new Intl.NumberFormat(_money.locale, { style:"currency", currency:_money.currency }).format(v);

  const fmtDate = s => {
    if (!s) return "—";
    const d = new Date(s);
    return isNaN(d) ? s.slice(0,10) : d.toLocaleDateString(_money.locale, { day:"2-digit", month:"short", year:"numeric" });
  };

  async function loadMoneyPrefs() {
    try {
      const cfg = await api.get("/api/config");
      const p = cfg.preferences || {};
      _money = { currency: p.currency || "AUD", locale: p.locale || "en-AU" };
    } catch (e) { /* keep defaults */ }
    return _money;
  }
```

- [ ] **Step 3: Rename every `fmtAUD(` call site to `fmtMoney(`**

Use the editor's replace-all to change all remaining occurrences of `fmtAUD(` to `fmtMoney(` across `static/js/app.js` (there are ~30, e.g. lines 308, 353, 652, 221, 226-228, 2599-2610). Do **not** leave any `fmtAUD` reference behind.

- [ ] **Step 4: Make the existing Summary chart tooltip use the central formatter**

In `static/js/app.js`, in `_drawSummaryChart`, replace the hardcoded tooltip formatter (currently `app.js:2150`):
```js
              label: ctx => ` ${ctx.dataset.label}: ${new Intl.NumberFormat("en-AU",{style:"currency",currency:"AUD"}).format(ctx.raw)}`,
```
with:
```js
              label: ctx => ` ${ctx.dataset.label}: ${fmtMoney(ctx.raw)}`,
```
*(The compact `$`-prefixed y-axis tick on this secondary chart is left as-is; the hero Dashboard chart in Task 6 is fully currency-correct.)*

- [ ] **Step 5: Hydrate money prefs at boot (before first render)**

In `static/js/app.js`, replace the `init` function (currently `app.js:2615-2624`):
```js
  function init() {
    setTheme(getTheme());   // re-asserts attr + syncs picker if rendered
    loadStats();
    loadOrders();
    pollEmailStatus();
    loadEbaySelling();   // so fee calcs work before visiting Settings
    // Set up inventory subtab button on first render
    const btn = document.getElementById("inv-action-btn");
    if (btn) btn.innerHTML = `<button class="btn btn-primary" onclick="App.openInventoryModal()">+ Add Item</button>`;
  }
```
with:
```js
  async function init() {
    setTheme(getTheme());           // re-asserts attr + syncs picker if rendered
    await loadMoneyPrefs();         // currency/locale ready before first money render
    loadDashboard();                // Dashboard is the landing tab (Task 5/6)
    pollEmailStatus();
    loadEbaySelling();              // so fee calcs work before visiting Settings
    // Set up inventory subtab button on first render
    const btn = document.getElementById("inv-action-btn");
    if (btn) btn.innerHTML = `<button class="btn btn-primary" onclick="App.openInventoryModal()">+ Add Item</button>`;
  }
```
*(`loadDashboard` is defined in Task 6. After Task 2 it is referenced but not yet defined — that's expected; the app's landing render fully works once Task 6 lands. Do not run a full browser smoke of the landing screen until Task 6.)*

- [ ] **Step 6: Verify no `fmtAUD` remains and the formatter is config-driven**

Run: `grep -n "fmtAUD" static/js/app.js`
Expected: **no matches**.
Run: `grep -n "_money.currency\|_money.locale\|loadMoneyPrefs" static/js/app.js`
Expected: matches in `fmtMoney`, `fmtDate`, and `loadMoneyPrefs`.

- [ ] **Step 7: Commit**

```bash
git add static/js/app.js
git commit -m "refactor: config-driven fmtMoney/fmtDate replacing hardcoded AUD formatter"
```

---

## Task 3: Settings — "Currency & Region" picker

> **Invoke the `frontend-design` skill** for the card's visual treatment (keep it consistent with the Appearance card from Plan 0a). Markup below is structurally complete and dependency-free; the skill refines spacing/labels.

**Files:**
- Modify: `templates/index.html` (Settings grid, after the Appearance card at `templates/index.html:237-267`)
- Modify: `static/js/app.js` (`loadConfig` at `app.js:1752-1786`; add `saveMoneyPrefs`; export it `app.js:2642`)

- [ ] **Step 1: Add the "Currency & Region" card to the Settings grid**

In `templates/index.html`, the Appearance card closes with `</div>` on line 267, immediately before the Email Accounts card (`<div class="card">` / `<h3 class="card-title">Email Accounts</h3>` at lines 269-270). Insert this card between them (after line 267):
```html
        <div class="card">
          <h3 class="card-title">Currency &amp; Region</h3>
          <p style="font-size:12px;color:var(--t3);margin:-6px 0 14px">How amounts and dates are shown across the app. Saved on this device.</p>
          <label style="display:block;font-size:12px;font-weight:600;color:var(--t2);margin-bottom:6px">Currency</label>
          <select id="cfg-currency" class="input input-full" onchange="App.saveMoneyPrefs()">
            <option value="AUD">AUD — Australian Dollar</option>
            <option value="USD">USD — US Dollar</option>
            <option value="GBP">GBP — British Pound</option>
            <option value="EUR">EUR — Euro</option>
            <option value="CAD">CAD — Canadian Dollar</option>
            <option value="NZD">NZD — New Zealand Dollar</option>
            <option value="JPY">JPY — Japanese Yen</option>
            <option value="SGD">SGD — Singapore Dollar</option>
          </select>
          <label style="display:block;font-size:12px;font-weight:600;color:var(--t2);margin:14px 0 6px">Number &amp; date format</label>
          <select id="cfg-locale" class="input input-full" onchange="App.saveMoneyPrefs()">
            <option value="en-AU">English (Australia)</option>
            <option value="en-US">English (United States)</option>
            <option value="en-GB">English (United Kingdom)</option>
            <option value="en-CA">English (Canada)</option>
            <option value="en-NZ">English (New Zealand)</option>
            <option value="de-DE">Deutsch (Germany)</option>
            <option value="fr-FR">Français (France)</option>
            <option value="ja-JP">日本語 (Japan)</option>
          </select>
        </div>
```

- [ ] **Step 2: Populate the selects when Settings loads**

In `static/js/app.js`, in `loadConfig`, find where the merchant toggles are rendered and `pollEmailStatus();` is called near the end of the `try` block (currently `app.js:1784`). Immediately before `pollEmailStatus();` add:
```js
      const prefs = _config.preferences || {};
      const curEl = document.getElementById("cfg-currency");
      const locEl = document.getElementById("cfg-locale");
      if (curEl) curEl.value = prefs.currency || "AUD";
      if (locEl) locEl.value = prefs.locale  || "en-AU";
```

- [ ] **Step 3: Add the `saveMoneyPrefs` handler**

In `static/js/app.js`, immediately after the `saveConfig` function (ends at `app.js:1798`), add:
```js
  async function saveMoneyPrefs() {
    const currency = document.getElementById("cfg-currency")?.value || "AUD";
    const locale   = document.getElementById("cfg-locale")?.value   || "en-AU";
    try {
      await api.put("/api/config", { preferences: { currency, locale } });
      _money = { currency, locale };
      toast("Currency updated", "success");
      loadStats();   // re-render the money on cards immediately
      if (document.getElementById("tab-dashboard")?.classList.contains("active")) loadDashboard();
    } catch (e) { toast(e.message, "error"); }
  }
```

- [ ] **Step 4: Export `saveMoneyPrefs`**

In `static/js/app.js`, in the public `return { ... }` object, find the line (currently `app.js:2642`):
```js
    checkEmails, checkEmailsToday, saveConfig, saveMerchants,
```
and add `saveMoneyPrefs`:
```js
    checkEmails, checkEmailsToday, saveConfig, saveMerchants, saveMoneyPrefs,
```

- [ ] **Step 5: Commit**

```bash
git add templates/index.html static/js/app.js
git commit -m "feat: Settings Currency & Region picker (persists + re-renders money)"
```

---

## Task 4: Backend — `database.get_dashboard()` + `/api/dashboard` (TDD)

**Files:**
- Create: `tests/test_dashboard.py`
- Modify: `database.py` (datetime import `database.py:4`; append aggregator after `get_fy_summary`, which ends at `database.py:1164`)
- Modify: `app.py` (new route after `/api/stats` at `app.py:209-211`)

- [ ] **Step 1: Write the failing dashboard tests**

`tests/test_dashboard.py`:
```python
def _add_sale(db, product, qty, price, cost, sale_date, status="completed", shipping=0):
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price,
                              sale_date, status, shipping_cost)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (product, qty, price, cost, sale_date, status, shipping),
    )
    conn.commit()
    conn.close()


def _add_inv(db, name, qty, cost=0):
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO inventory (product_name, quantity, cost_price) VALUES (?, ?, ?)",
        (name, qty, cost),
    )
    conn.commit()
    conn.close()


def test_today_week_month_aggregates(db):
    _add_sale(db, "A", 1, 100, 60, "2026-06-13", shipping=5)  # today
    _add_sale(db, "B", 2,  50, 20, "2026-06-10")              # within week & month
    _add_sale(db, "C", 1,  80, 80, "2026-05-30")              # last month

    d = db.get_dashboard(today="2026-06-13")

    assert d["today"]["revenue"] == 100
    assert d["today"]["profit"] == 35           # 100 - 60 - 5
    assert d["today"]["sales_count"] == 1
    assert d["week"]["revenue"] == 200          # A(100) + B(2*50)
    assert d["month"]["revenue"] == 200         # June only
    assert d["month"]["profit"] == 95           # A:35 + B:(100-40)=60


def test_presales_excluded_from_revenue_and_listed_to_ship(db):
    _add_sale(db, "Pre", 1, 100, 40, "2026-06-13", status="presale")

    d = db.get_dashboard(today="2026-06-13")

    assert d["today"]["revenue"] == 0
    assert d["to_ship_count"] == 1
    assert d["to_ship"][0]["product_name"] == "Pre"


def test_low_stock_threshold(db):
    _add_inv(db, "Low", 2)
    _add_inv(db, "Plenty", 50)
    _add_inv(db, "Zero", 0)

    d = db.get_dashboard(today="2026-06-13", low_stock_threshold=3)

    names = [x["product_name"] for x in d["low_stock"]]
    assert "Low" in names
    assert "Plenty" not in names   # above threshold
    assert "Zero" not in names     # 0 = out of stock, not "low"
    assert d["low_stock_count"] == 1


def test_top_sellers_and_30_day_trend(db):
    _add_sale(db, "Hot",  3, 100, 50, "2026-06-12")  # profit 150
    _add_sale(db, "Mild", 1, 100, 90, "2026-06-12")  # profit 10

    d = db.get_dashboard(today="2026-06-13")

    assert d["top_sellers"][0]["product_name"] == "Hot"
    assert d["top_sellers"][0]["profit"] == 150
    assert len(d["trend"]) == 30
    assert d["trend"][-1]["date"] == "2026-06-13"
    assert d["trend"][-1]["profit"] == 0            # nothing sold today
    assert d["trend"][-2]["date"] == "2026-06-12"
    assert d["trend"][-2]["profit"] == 160          # 150 + 10


def test_dashboard_route_smoke(db):
    import app as app_module
    client = app_module.app.test_client()
    r = client.get("/api/dashboard")
    assert r.status_code == 200
    j = r.get_json()
    for k in ("today", "week", "month", "low_stock", "low_stock_count",
              "to_ship", "to_ship_count", "top_sellers", "trend"):
        assert k in j
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_dashboard.py -v`
Expected: FAIL — `AttributeError: module 'database' has no attribute 'get_dashboard'`.

- [ ] **Step 3: Extend the datetime import in `database.py`**

Replace `database.py:4`:
```python
from datetime import datetime, timezone
```
with:
```python
from datetime import datetime, timezone, timedelta, date
```

- [ ] **Step 4: Append `get_dashboard` to the end of `database.py`**

Add at the end of `database.py` (after `get_fy_summary`, which ends at `database.py:1164`):
```python


# ── Dashboard ───────────────────────────────────────────────────────────────

def get_dashboard(today=None, low_stock_threshold=3):
    """Aggregates for the hero Dashboard. `today` is an ISO date string (injectable for tests)."""
    if today is None:
        today = datetime.now(timezone.utc).date().isoformat()
    today_d     = date.fromisoformat(today)
    week_start  = (today_d - timedelta(days=6)).isoformat()
    trend_start = (today_d - timedelta(days=29)).isoformat()
    ym          = today[:7]

    conn = get_conn()
    c = conn.cursor()

    def _period(where, params):
        revenue, cost, shipping, count, units = c.execute(f"""
            SELECT
              COALESCE(SUM(sale_price * quantity_sold), 0),
              COALESCE(SUM(cost_price  * quantity_sold), 0),
              COALESCE(SUM(shipping_cost), 0),
              COUNT(*),
              COALESCE(SUM(quantity_sold), 0)
            FROM sales
            WHERE status = 'completed' AND {where}
        """, params).fetchone()
        profit = revenue - cost - shipping
        margin = (profit / revenue * 100) if revenue > 0 else 0
        return {
            "revenue":     round(revenue, 2),
            "profit":      round(profit, 2),
            "margin_pct":  round(margin, 2),
            "sales_count": count,
            "units":       units,
        }

    today_stats = _period("date(sale_date) = ?", (today,))
    week_stats  = _period("date(sale_date) BETWEEN ? AND ?", (week_start, today))
    month_stats = _period("strftime('%Y-%m', sale_date) = ?", (ym,))

    low_stock = [dict(r) for r in c.execute("""
        SELECT id, product_name, sku, quantity
        FROM inventory
        WHERE quantity > 0 AND quantity <= ?
        ORDER BY quantity ASC, product_name ASC
        LIMIT 8
    """, (low_stock_threshold,)).fetchall()]
    low_stock_count = c.execute(
        "SELECT COUNT(*) FROM inventory WHERE quantity > 0 AND quantity <= ?",
        (low_stock_threshold,),
    ).fetchone()[0]

    to_ship = [dict(r) for r in c.execute("""
        SELECT id, product_name, quantity_sold, sale_price, sale_date
        FROM sales
        WHERE status = 'presale'
        ORDER BY sale_date ASC, id ASC
        LIMIT 8
    """).fetchall()]
    to_ship_count = c.execute(
        "SELECT COUNT(*) FROM sales WHERE status = 'presale'"
    ).fetchone()[0]

    top_sellers = [
        {
            "product_name": r["product_name"],
            "units":        r["units"],
            "revenue":      round(r["revenue"], 2),
            "profit":       round(r["profit"], 2),
        }
        for r in c.execute("""
            SELECT product_name,
                   COALESCE(SUM(quantity_sold), 0) AS units,
                   COALESCE(SUM(sale_price * quantity_sold), 0) AS revenue,
                   COALESCE(SUM(sale_price * quantity_sold
                                - cost_price * quantity_sold
                                - COALESCE(shipping_cost, 0)), 0) AS profit
            FROM sales
            WHERE status = 'completed'
            GROUP BY product_name
            ORDER BY profit DESC, revenue DESC
            LIMIT 5
        """).fetchall()
    ]

    trend_rows = {
        r["d"]: r
        for r in c.execute("""
            SELECT date(sale_date) AS d,
                   COALESCE(SUM(sale_price * quantity_sold), 0) AS revenue,
                   COALESCE(SUM(sale_price * quantity_sold
                                - cost_price * quantity_sold
                                - COALESCE(shipping_cost, 0)), 0) AS profit
            FROM sales
            WHERE status = 'completed' AND date(sale_date) BETWEEN ? AND ?
            GROUP BY date(sale_date)
        """, (trend_start, today)).fetchall()
    }
    trend = []
    for i in range(29, -1, -1):
        dstr = (today_d - timedelta(days=i)).isoformat()
        row = trend_rows.get(dstr)
        trend.append({
            "date":    dstr,
            "revenue": round(row["revenue"], 2) if row else 0,
            "profit":  round(row["profit"], 2) if row else 0,
        })

    conn.close()
    return {
        "today":            today_stats,
        "week":             week_stats,
        "month":            month_stats,
        "low_stock":        low_stock,
        "low_stock_count":  low_stock_count,
        "to_ship":          to_ship,
        "to_ship_count":    to_ship_count,
        "top_sellers":      top_sellers,
        "trend":            trend,
    }
```

- [ ] **Step 5: Add the `/api/dashboard` route**

In `app.py`, after the `/api/stats` route (currently `app.py:209-211`):
```python
@app.route("/api/stats", methods=["GET"])
def api_stats():
    return jsonify(database.get_stats())
```
add:
```python


@app.route("/api/dashboard", methods=["GET"])
def api_dashboard():
    return jsonify(database.get_dashboard())
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `pytest tests/test_dashboard.py -v`
Expected: PASS (all six).

- [ ] **Step 7: Commit**

```bash
git add tests/test_dashboard.py database.py app.py
git commit -m "feat: /api/dashboard aggregate endpoint (today/week/month, alerts, top sellers, trend)"
```

---

## Task 5: Dashboard tab — markup, navigation & default landing

> **Invoke the `frontend-design` skill** for the nav icon and pane scaffold. This task wires the new tab into navigation and makes it the default landing tab; the rich rendering comes in Task 6.

**Files:**
- Modify: `templates/index.html` (nav `:37`, mobile tabs `:512`, panes `:108`)
- Modify: `static/js/app.js` (`switchTab` `:178-195`; export `loadDashboard` `:2629-2651`)
- Create: `tests/test_dashboard_frontend.py`

- [ ] **Step 1: Write the failing frontend contract tests**

`tests/test_dashboard_frontend.py`:
```python
import pathlib

HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")
JS   = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")


def test_dashboard_nav_and_pane_present():
    assert 'data-tab="dashboard"' in HTML
    assert 'id="tab-dashboard"' in HTML


def test_dashboard_is_default_active_pane():
    assert 'id="tab-dashboard" class="tab-pane active"' in HTML
    # Orders must no longer be the default landing pane
    assert 'id="tab-orders" class="tab-pane active"' not in HTML


def test_currency_picker_present():
    assert 'id="cfg-currency"' in HTML
    assert 'id="cfg-locale"' in HTML


def test_money_formatter_is_config_driven():
    assert "loadMoneyPrefs" in JS
    assert "_money.currency" in JS and "_money.locale" in JS
    assert "fmtAUD" not in JS, "fmtAUD must be renamed to fmtMoney"


def test_dashboard_endpoint_and_loader_wired():
    assert "/api/dashboard" in JS
    assert "function loadDashboard" in JS
```

- [ ] **Step 2: Run to verify failure**

Run: `pytest tests/test_dashboard_frontend.py -v`
Expected: FAIL — dashboard nav/pane not present, orders still default, `loadDashboard` not yet defined. (`test_currency_picker_present` and `test_money_formatter_is_config_driven` should already PASS from Tasks 2-3.)

- [ ] **Step 3: Add the Dashboard nav item (first) and de-activate Orders in the sidebar**

In `templates/index.html`, the "Main" nav section starts at line 35 (`<p class="nav-section-label">Main</p>`). The Orders button is currently the first item and is marked active (`templates/index.html:37`):
```html
      <button class="nav-item active" data-tab="orders" onclick="App.switchTab('orders')">
```
Change it to remove `active`:
```html
      <button class="nav-item" data-tab="orders" onclick="App.switchTab('orders')">
```
Then insert the Dashboard button immediately after the `<p class="nav-section-label">Main</p>` line (line 35), before the Orders button:
```html
      <button class="nav-item active" data-tab="dashboard" onclick="App.switchTab('dashboard')">
        <span class="nav-icon"><svg width="15" height="15" viewBox="0 0 15 15" fill="none"><rect x="1" y="1" width="6" height="8" rx="1.2" fill="currentColor"/><rect x="8" y="1" width="6" height="4" rx="1.2" fill="currentColor" opacity=".6"/><rect x="8" y="6" width="6" height="8" rx="1.2" fill="currentColor" opacity=".8"/><rect x="1" y="10" width="6" height="4" rx="1.2" fill="currentColor" opacity=".4"/></svg></span>
        <span class="nav-label">Dashboard</span>
      </button>
```

- [ ] **Step 4: Add the Dashboard mobile tab (first) and de-activate the Orders mobile tab**

In `templates/index.html`, the mobile tab bar's first button is currently the active Orders tab (`templates/index.html:512`):
```html
    <button class="mtab active" data-tab="orders" onclick="App.switchTab('orders')">
```
Change it to remove `active`:
```html
    <button class="mtab" data-tab="orders" onclick="App.switchTab('orders')">
```
Then insert a Dashboard mobile tab immediately before it:
```html
    <button class="mtab active" data-tab="dashboard" onclick="App.switchTab('dashboard')">
      <span class="mtab-icon">▦</span>
      <span class="mtab-label">Home</span>
    </button>
```
*(This makes 6 mobile tabs; the `frontend-design` polish in Task 6 ensures the bar fits/scrolls cleanly. Match the inner markup of the adjacent `.mtab` buttons if it differs from the `mtab-icon`/`mtab-label` shape shown here.)*

- [ ] **Step 5: Add the Dashboard pane (default active) and de-activate the Orders pane**

In `templates/index.html`, the Orders pane is currently the default-active first pane (`templates/index.html:108`):
```html
    <div id="tab-orders" class="tab-pane active">
```
Change it to remove `active`:
```html
    <div id="tab-orders" class="tab-pane">
```
Then insert the Dashboard pane immediately before it (before line 108, after the `<!-- ── Orders ... -->` comment — or add your own comment):
```html
    <!-- ── Dashboard ───────────────────────────────────────────── -->
    <div id="tab-dashboard" class="tab-pane active">
      <div class="page-head">
        <h1 class="page-title">Dashboard</h1>
      </div>
      <div id="dashboard-content"></div>
    </div>

```

- [ ] **Step 6: Add the `dashboard` case to `switchTab`**

In `static/js/app.js`, in `switchTab`, add a branch as the first `if` in the load section (currently the block at `app.js:186-194` begins with `if (name === "orders")`). Add above it:
```js
    if (name === "dashboard") { loadDashboard(); }
```

- [ ] **Step 7: Export `loadDashboard`**

In `static/js/app.js`, in the public `return { ... }` object, find the first export line (currently `app.js:2630`):
```js
    switchTab, setTheme, setSidebarFilter, setSidebarMerchant, _merchantSelectChange,
```
and add `loadDashboard`:
```js
    switchTab, setTheme, loadDashboard, setSidebarFilter, setSidebarMerchant, _merchantSelectChange,
```

- [ ] **Step 8: Add a temporary `loadDashboard` stub so the tests pass (replaced in Task 6)**

In `static/js/app.js`, immediately before the `// ── Init ──` comment (currently `app.js:2614`), add a minimal stub (Task 6 replaces it with the full implementation):
```js
  // ── Dashboard (full implementation in Task 6) ──────────────────
  async function loadDashboard() {
    const el = document.getElementById("dashboard-content");
    if (!el) return;
    try {
      const d = await api.get("/api/dashboard");
      el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">📊</div><p>Dashboard loading… ${d.month.sales_count} sales this month.</p></div>`;
    } catch (e) { el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⚠️</div><p>Couldn't load dashboard.</p></div>`; }
  }
```

- [ ] **Step 9: Run the contract tests to verify they pass**

Run: `pytest tests/test_dashboard_frontend.py -v`
Expected: PASS (all five).

- [ ] **Step 10: Visual smoke check**

Run the app (`python app.py`), open http://localhost:5000. Expected: the app **opens on the Dashboard tab** (not Orders), the sidebar shows Dashboard first and highlighted, and the placeholder text renders with the live month sales count. Switching to other tabs and back works.

- [ ] **Step 11: Commit**

```bash
git add templates/index.html static/js/app.js tests/test_dashboard_frontend.py
git commit -m "feat: Dashboard tab + nav, set as default landing tab"
```

---

## Task 6: Dashboard rendering + theme-aware profit-trend chart

> **This entire task runs under the `frontend-design` skill.** The Dashboard is the product's screenshot hero — KPI band, alert cards, top sellers, and a clean profit-trend line chart that recolors with the active theme and formats money in the chosen currency. The baseline JS/CSS below is complete and working; the skill elevates it to sale-ready and verifies it in the browser across all three themes.

**Files:**
- Modify: `static/js/app.js` (replace the Task 5 `loadDashboard` stub; add `_dashChart` state, `_renderDashboard`, `_drawDashboardChart`)
- Modify: `static/css/style.css` (append `.dash-*` styles)

- [ ] **Step 1: Add `_dashChart` state**

In `static/js/app.js`, in the State block, after the `_money` line added in Task 2, add:
```js
  let _dashChart  = null;        // Chart.js instance for the dashboard trend
```

- [ ] **Step 2: Replace the `loadDashboard` stub with the full implementation**

In `static/js/app.js`, replace the entire Task 5 stub (the `// ── Dashboard (full implementation in Task 6) ──` block and its `loadDashboard` function) with:
```js
  // ── Dashboard ──────────────────────────────────────────────────
  async function loadDashboard() {
    const el = document.getElementById("dashboard-content");
    if (!el) return;
    el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⏳</div><p>Loading…</p></div>`;
    try {
      const d = await api.get("/api/dashboard");
      el.innerHTML = _renderDashboard(d);
      _drawDashboardChart(d.trend);
    } catch (e) {
      console.error(e);
      el.innerHTML = `<div class="empty-state"><div class="empty-state-icon">⚠️</div><p>Couldn't load the dashboard.</p></div>`;
    }
  }

  function _renderDashboard(d) {
    const kpi = (title, p) => `
      <div class="dash-kpi">
        <p class="dash-kpi-title">${title}</p>
        <p class="dash-kpi-revenue">${fmtMoney(p.revenue)}</p>
        <div class="dash-kpi-meta">
          <span class="${p.profit >= 0 ? "green" : "red"}">${fmtMoney(p.profit)} profit</span>
          <span class="dash-kpi-sep">·</span>
          <span>${p.margin_pct.toFixed(1)}% margin</span>
          <span class="dash-kpi-sep">·</span>
          <span>${p.sales_count} sale${p.sales_count === 1 ? "" : "s"}</span>
        </div>
      </div>`;

    const lowStock = d.low_stock.length
      ? d.low_stock.map(i => `<li><span class="dash-alert-name">${esc(i.product_name)}</span><span class="dash-alert-qty">${i.quantity} left</span></li>`).join("")
      : `<li class="dash-alert-empty">All stocked up 👍</li>`;

    const toShip = d.to_ship.length
      ? d.to_ship.map(s => `<li><span class="dash-alert-name">${esc(s.product_name)}</span><span class="dash-alert-qty">×${s.quantity_sold}</span></li>`).join("")
      : `<li class="dash-alert-empty">Nothing waiting to ship ✓</li>`;

    const topSellers = d.top_sellers.length
      ? d.top_sellers.map((t, i) => `
          <li class="dash-top-row">
            <span class="dash-top-rank">${i + 1}</span>
            <span class="dash-top-name">${esc(t.product_name)}</span>
            <span class="dash-top-units">${t.units} sold</span>
            <span class="dash-top-profit ${t.profit >= 0 ? "green" : "red"}">${fmtMoney(t.profit)}</span>
          </li>`).join("")
      : `<li class="dash-alert-empty">No sales yet — record your first sale to see your top earners.</li>`;

    return `
      <div class="dash-kpis">
        ${kpi("Today", d.today)}
        ${kpi("This week", d.week)}
        ${kpi("This month", d.month)}
      </div>

      <div class="dash-grid">
        <div class="card dash-chart-card">
          <h3 class="card-title">Net profit — last 30 days</h3>
          <div class="dash-chart-wrap"><canvas id="dashboard-chart"></canvas></div>
        </div>

        <div class="card dash-alert-card">
          <h3 class="card-title">Low stock <span class="dash-alert-count">${d.low_stock_count}</span></h3>
          <ul class="dash-alert-list">${lowStock}</ul>
        </div>

        <div class="card dash-alert-card">
          <h3 class="card-title">To ship <span class="dash-alert-count">${d.to_ship_count}</span></h3>
          <ul class="dash-alert-list">${toShip}</ul>
        </div>

        <div class="card dash-top-card">
          <h3 class="card-title">Top sellers</h3>
          <ul class="dash-top-list">${topSellers}</ul>
        </div>
      </div>`;
  }

  function _drawDashboardChart(trend) {
    const canvas = document.getElementById("dashboard-chart");
    if (!canvas || typeof Chart === "undefined") return;
    if (_dashChart) { _dashChart.destroy(); _dashChart = null; }

    const css    = getComputedStyle(document.documentElement);
    const accent = (css.getPropertyValue("--green") || css.getPropertyValue("--accent") || "#1f7a4d").trim();
    const grid   = (css.getPropertyValue("--border") || "rgba(0,0,0,.08)").trim();
    const tick   = (css.getPropertyValue("--t3") || "#888").trim();

    const labels = trend.map(t => t.date.slice(5));   // MM-DD
    const profit = trend.map(t => t.profit);

    _dashChart = new Chart(canvas, {
      type: "line",
      data: {
        labels,
        datasets: [{
          label: "Net profit",
          data: profit,
          borderColor: accent,
          backgroundColor: accent + "22",
          borderWidth: 2,
          tension: 0.35,
          pointRadius: 0,
          fill: true,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: ctx => " " + fmtMoney(ctx.raw) } },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: tick, maxTicksLimit: 8, font: { size: 10 } } },
          y: { grid: { color: grid }, ticks: { color: tick, font: { size: 10 }, callback: v => fmtMoney(v) } },
        },
      },
    });
  }
```

- [ ] **Step 3: Append baseline Dashboard styles (frontend-design refines these)**

Append to `static/css/style.css`:
```css
/* ── Dashboard ─────────────────────────────────────────────────────── */
.dash-kpis {
  display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-bottom: 16px;
}
.dash-kpi {
  background: var(--bg-card); border: 1px solid var(--border);
  border-radius: var(--radius-lg); padding: 16px 18px; box-shadow: var(--shadow-sm);
}
.dash-kpi-title { font-size: 12px; font-weight: 600; color: var(--t3); text-transform: uppercase; letter-spacing: .04em; margin: 0 0 6px; }
.dash-kpi-revenue { font-family: var(--font-display); font-size: 28px; font-weight: 700; color: var(--text); line-height: 1; margin: 0 0 8px; }
.dash-kpi-meta { font-size: 12.5px; color: var(--t2); display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.dash-kpi-sep { color: var(--t4); }

.dash-grid { display: grid; grid-template-columns: 2fr 1fr; gap: 14px; }
.dash-chart-card { grid-row: span 2; }
.dash-chart-wrap { position: relative; height: 280px; }

.dash-alert-card .card-title, .dash-top-card .card-title { display: flex; align-items: center; gap: 8px; }
.dash-alert-count {
  font-size: 11px; font-weight: 700; color: var(--on-accent); background: var(--accent);
  border-radius: 999px; padding: 1px 8px; min-width: 20px; text-align: center;
}
.dash-alert-list, .dash-top-list { list-style: none; margin: 8px 0 0; padding: 0; }
.dash-alert-list li { display: flex; justify-content: space-between; align-items: center; padding: 7px 0; border-bottom: 1px solid var(--border); font-size: 13px; }
.dash-alert-list li:last-child { border-bottom: none; }
.dash-alert-name { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dash-alert-qty { color: var(--t2); font-family: var(--mono); font-size: 12px; flex-shrink: 0; margin-left: 10px; }
.dash-alert-empty { color: var(--t3); font-size: 13px; padding: 7px 0; }

.dash-top-row { display: grid; grid-template-columns: 22px 1fr auto auto; align-items: center; gap: 10px; padding: 7px 0; border-bottom: 1px solid var(--border); font-size: 13px; }
.dash-top-row:last-child { border-bottom: none; }
.dash-top-rank { font-family: var(--mono); font-weight: 600; color: var(--t3); }
.dash-top-name { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dash-top-units { color: var(--t3); font-size: 12px; }
.dash-top-profit { font-family: var(--mono); font-weight: 600; }

@media (max-width: 900px) {
  .dash-kpis { grid-template-columns: 1fr; }
  .dash-grid { grid-template-columns: 1fr; }
  .dash-chart-card { grid-row: auto; }
}
```

- [ ] **Step 4: Walk the Dashboard in all three themes (frontend-design verification)**

Run the app. On the Dashboard: confirm the three KPI cards (Today/This week/This month) show revenue, profit, margin, and sale count; the low-stock and to-ship cards list items with correct counts; top sellers ranks by profit; and the profit-trend line chart renders. Switch themes via Settings → Appearance and confirm the chart line, grid, and ticks recolor (they read `--green`/`--border`/`--t3`). Switch currency via Settings → Currency & Region (e.g. USD/en-US) and confirm every figure — KPI cards, top sellers, **and the chart axis/tooltip** — reformats. Check mobile width: KPIs and grid stack, the mobile tab bar fits or scrolls.

- [ ] **Step 5: Keep all tests green**

Run: `pytest -q`
Expected: PASS (theme + config + dashboard + frontend contract tests).

- [ ] **Step 6: Commit**

```bash
git add static/js/app.js static/css/style.css
git commit -m "feat: hero Dashboard render + theme-aware multi-currency profit-trend chart"
```

---

## Task 7: Final verification & polish

**Files:**
- Modify: `static/css/style.css` (only if the frontend-design pass finds polish items)

- [ ] **Step 1: Full suite green**

Run: `pytest -q`
Expected: PASS — every test (Plan 0a theme contract + 0b config, dashboard, frontend contract).

- [ ] **Step 2: End-to-end manual verification**

Run the app and confirm the success criteria for this phase:
- App **opens on the Dashboard** by default (not Orders); Dashboard is first + highlighted in the sidebar and mobile bar.
- KPI band, alerts, top sellers, and profit-trend chart all render with live data.
- Settings → **Currency & Region** changes currency/locale; the choice **persists across reload** (written to `config.json` `preferences`) and **all money everywhere** (Dashboard, Orders, Inventory, Sales, Summary, Fee calculator) reformats.
- Settings → **Appearance** still switches all three themes (no Plan 0a regression); the Dashboard chart recolors per theme.
- No console errors; no flash of the wrong theme on load.

- [ ] **Step 3: Final frontend-design sign-off**

Via the `frontend-design` skill's browser/screenshot verification, confirm the Dashboard is "screenshot-hero" quality in **Money & Ink** (and acceptable in Daylight/Midnight): editorial Fraunces KPI numbers, balanced card grid, readable chart, WCAG-AA contrast. Apply any final CSS polish (tokens only — do not rename theme tokens; Plan 0a's `test_theme_contract.py` must stay green).

- [ ] **Step 4: Commit any polish**

```bash
git add static/css/style.css
git commit -m "polish: dashboard frontend-design sign-off across themes"
```

---

## Self-Review (completed during planning)

- **Spec coverage:**
  - §4 Phase 0 "Dashboard / Home screen … today/week/month revenue, net profit, margin %, sales count, low-stock + ship-today alerts, profit-trend chart, top sellers … demo/screenshot hero" → Tasks 4 (data), 5 (tab/default), 6 (render + chart). ✔
  - §4/§5.5/§6 "Multi-currency & locale — replace hardcoded `$` with a central money formatter" → Tasks 1 (config), 2 (formatter), 3 (picker). ✔
  - §5.3 "Dashboard / Home becomes the landing tab (app currently opens to Orders)" → Task 5 (default-active pane + `init` lands on dashboard). ✔
  - §6 touch points: `/api/dashboard` aggregate (Task 4), `static/js/app.js` central currency formatter (Task 2), `app.py` currency in config (Task 1), keep `database.py` access centralized (Task 4 adds one aggregator, no schema change). ✔
  - §5.6 a11y/theming preserved — chart reads theme tokens; no token renames; 0a contract tests kept green (Tasks 6-7). ✔
- **Out of scope for 0b (deferred to 0c+, per memory roadmap):** onboarding wizard, `seed_demo` toggle, PWA/manifest/service worker, Pro badges/upsell hooks, tax-rate preference, CSV/multi-platform import, tax reports. Not referenced by any task. The `preferences` block is intentionally currency+locale only (tax added in 0c).
- **Placeholder scan:** none — every code step contains complete, runnable code. The only intentional interim is the Task 5 `loadDashboard` stub, which is explicitly replaced in Task 6 Step 2 (and `init` referencing `loadDashboard` before Task 6 is called out in Task 2 Step 5).
- **Type/name consistency:** `_money` (`{currency, locale}`), `fmtMoney`, `fmtDate`, `loadMoneyPrefs`, `saveMoneyPrefs`, `loadDashboard`, `_renderDashboard`, `_drawDashboardChart`, `_dashChart`, the `preferences.currency`/`preferences.locale` config keys, the `cfg-currency`/`cfg-locale` element ids, the `/api/dashboard` route, `database.get_dashboard(today, low_stock_threshold)` and its return keys (`today`/`week`/`month`/`low_stock`/`low_stock_count`/`to_ship`/`to_ship_count`/`top_sellers`/`trend`) are used identically across backend, frontend, and tests. The `_period` helper's profit math (`revenue − cost − shipping`) matches `get_stats`/`get_summary`. Test seed columns (`product_name, quantity_sold, sale_price, cost_price, sale_date, status, shipping_cost`) all exist in the `sales` schema (`database.py:60-72` + migrations).
- **Test integrity:** `tests/conftest.py`'s `db` fixture monkeypatches `database.DB_PATH` before `init_db()`; `get_conn()` reads that module global at call time, so all queries hit the temp DB. The route smoke test and config PUT test use `app.test_client()`; both monkeypatch the relevant module global (`database.DB_PATH` / `app.CONFIG_PATH`) so no real DB or `config.json` is touched.
