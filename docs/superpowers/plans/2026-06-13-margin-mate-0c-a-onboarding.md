# Margin Mate 0c-a — First-Run Onboarding, Tax & Demo Data Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **UI QUALITY MANDATE:** Tasks that touch visual output (the onboarding wizard markup/CSS in Task 3, the Settings card in Task 4) MUST be executed through the **`frontend-design` skill** — invoke it at the start of those tasks and follow it for all look-and-feel decisions. The contract tests guarantee *structure*; `frontend-design` guarantees *quality* (on-brand across the three 0a themes + mobile). The wizard is a new user's first impression.

**Goal:** A first-run modal wizard (business basics → optional connect → one-click demo data) gated by a persisted `onboarding_complete` flag, plus a tagged demo-data load/clear system (`is_demo`) reachable from the wizard and Settings.

**Architecture:** Keep the Flask + vanilla-JS SPA; refactor in place. Three seams: (1) extend 0b's `preferences` config block with `tax_rate` + `onboarding_complete` (`app.py` defaults + PUT allow-list); (2) a new `database` demo layer — an idempotent `is_demo` column migration plus `load_demo_data()`/`clear_demo_data()`/`demo_status()` and three `/api/demo/*` routes, with `seed_demo.py` reduced to a thin wrapper; (3) a dedicated `#onboarding-overlay` wizard (its own overlay, not the shared `#modal-overlay`) with a small JS controller, gated at boot by `onboarding_complete`, and a Settings "Setup & Sample Data" card.

**Tech Stack:** Flask (Python 3), SQLite, vanilla JS (IIFE `App` module in `static/js/app.js`), CSS custom-property theme tokens (0a), `Intl` (0b). Tests: **pytest** (temp-DB `db` fixture from 0b in `tests/conftest.py`) for backend logic; static-file **contract tests** for frontend wiring; **frontend-design** for visuals.

**Reference (read for context):** spec `docs/superpowers/specs/2026-06-13-margin-mate-0c-a-onboarding-design.md`; the 0b plan `docs/superpowers/plans/2026-06-13-margin-mate-0b-dashboard.md` (same conventions).

**Pre-flight (execution-time, not a task):**
- 0b is merged to `main`; `app.py`/`database.py` are clean (the earlier WIP is already committed). **Create a feature branch** before implementing (do NOT implement on `main`): `git checkout -b 0c-a-onboarding`.
- The working tree still has intentionally-uncommitted `build/`, `dist/`, `build_windows.bat`, and `config.json` (LIVE secrets). Always run a **FULL `git status`** before staging; **stage explicit paths only — never `git add -A`, never `config.json`.**
- Run all `pytest`/`git`/`node` commands from the project root `C:\Users\iyads\Margin-Mate`.
- Note: once `onboarding_complete` defaults to `false`, the wizard will appear on the next launch even for this existing install — that is the intended first-run behavior (skip once; the flag then persists `true`).

---

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `app.py` | `_DEFAULT_PREFERENCES` += `tax_rate`,`onboarding_complete`; PUT `/api/config` accepts them; 3 `/api/demo/*` routes | Modify |
| `database.py` | `is_demo` migration in `init_db`; `load_demo_data()`/`clear_demo_data()`/`demo_status()` appended at end | Modify |
| `seed_demo.py` | reduced to a thin CLI wrapper around `database.load_demo_data()` | Modify |
| `config.example.json` | document `tax_rate`,`onboarding_complete` in `preferences` | Modify |
| `templates/index.html` | `#onboarding-overlay` wizard markup; Settings "Setup & Sample Data" card | Modify |
| `static/js/app.js` | `_prefs` state + boot gate; wizard controller; `taxLabel`; demo load/clear; Settings demo control; exports | Modify |
| `static/css/style.css` | wizard + card styles (token-based; frontend-design) | Modify |
| `tests/test_config_preferences.py` | extend: tax_rate + onboarding_complete defaults & PUT | Modify |
| `tests/test_demo_data.py` | load tags+idempotent; clear removes only demo; status; route smoke | Create |
| `tests/test_onboarding_frontend.py` | contract: wizard markup + boot gate + tax + demo controls + Settings card | Create |

---

## Task 1: Backend — `tax_rate` + `onboarding_complete` preferences (TDD)

**Files:** Modify `app.py`; Modify `tests/test_config_preferences.py`; Modify `config.example.json`.

- [ ] **Step 1: Add failing tests.** Append to `tests/test_config_preferences.py`:
```python
def test_load_config_injects_tax_and_onboarding_defaults(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    cfg = app_module.load_config()
    assert cfg["preferences"]["tax_rate"] is None
    assert cfg["preferences"]["onboarding_complete"] is False


def test_put_config_persists_tax_and_onboarding(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {"accounts": []}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    client = app_module.app.test_client()
    r = client.put("/api/config", json={"preferences": {"tax_rate": 10, "onboarding_complete": True}})
    assert r.status_code == 200
    saved = json.loads(cfgfile.read_text(encoding="utf-8"))
    assert saved["preferences"]["tax_rate"] == 10.0
    assert saved["preferences"]["onboarding_complete"] is True


def test_put_config_tax_rate_blank_clears_and_out_of_range_clamps(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"preferences": {"tax_rate": 10}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    client = app_module.app.test_client()
    client.put("/api/config", json={"preferences": {"tax_rate": ""}})
    assert json.loads(cfgfile.read_text(encoding="utf-8"))["preferences"]["tax_rate"] is None
    client.put("/api/config", json={"preferences": {"tax_rate": 250}})
    assert json.loads(cfgfile.read_text(encoding="utf-8"))["preferences"]["tax_rate"] == 100.0
```

- [ ] **Step 2: Run to verify failure.** `python -m pytest tests/test_config_preferences.py -v` → Expected: the 3 new tests FAIL (KeyError / not persisted); the existing 3 still pass.

- [ ] **Step 3: Extend the defaults.** In `app.py`, replace line 92:
```python
_DEFAULT_PREFERENCES = {"currency": "AUD", "locale": "en-AU"}
```
with:
```python
_DEFAULT_PREFERENCES = {"currency": "AUD", "locale": "en-AU", "tax_rate": None, "onboarding_complete": False}
```

- [ ] **Step 4: Extend the PUT handler.** In `app.py`, in `api_update_config`, replace the `preferences` block (currently lines 457-463, the `if "preferences" in data:` block ending with the locale line) with:
```python
    if "preferences" in data:
        incoming = data["preferences"] or {}
        prefs = cfg.setdefault("preferences", {})
        if incoming.get("currency"):
            prefs["currency"] = str(incoming["currency"])[:8]
        if incoming.get("locale"):
            prefs["locale"] = str(incoming["locale"])[:16]
        if "tax_rate" in incoming:
            tr = incoming["tax_rate"]
            if tr in (None, ""):
                prefs["tax_rate"] = None
            else:
                try:
                    prefs["tax_rate"] = max(0.0, min(100.0, float(tr)))
                except (TypeError, ValueError):
                    prefs["tax_rate"] = None
        if "onboarding_complete" in incoming:
            prefs["onboarding_complete"] = bool(incoming["onboarding_complete"])
```

- [ ] **Step 5: Document in `config.example.json`.** Replace the existing `preferences` block:
```json
  "preferences": {
    "currency": "AUD",
    "locale": "en-AU"
  },
```
with:
```json
  "preferences": {
    "currency": "AUD",
    "locale": "en-AU",
    "tax_rate": null,
    "onboarding_complete": false
  },
```

- [ ] **Step 6: Run to verify pass.** `python -m pytest tests/test_config_preferences.py -v` → Expected: all 6 pass. Then `python -m pytest -q` → Expected: 19 passed (existing) + 3 new = 22 passed.

- [ ] **Step 7: Commit.**
```bash
git add app.py tests/test_config_preferences.py config.example.json
git commit -m "feat: add tax_rate + onboarding_complete to config preferences"
```

---

## Task 2: Backend — tagged demo-data load/clear (TDD)

**Files:** Create `tests/test_demo_data.py`; Modify `database.py`; Modify `app.py`; Modify `seed_demo.py`.

- [ ] **Step 1: Write failing tests.** Create `tests/test_demo_data.py`:
```python
def _add_real_sale(db):
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price, sale_date, status) "
        "VALUES ('REAL ITEM', 1, 100, 50, '2026-06-01', 'completed')"
    )
    conn.commit()
    conn.close()


def test_load_demo_tags_rows_and_is_idempotent(db):
    counts1 = db.load_demo_data()
    assert counts1["orders"] > 0 and counts1["sales"] > 0 and counts1["inventory"] > 0

    conn = db.get_conn()
    untagged = conn.execute("SELECT COUNT(*) FROM orders WHERE is_demo = 0").fetchone()[0]
    tagged = conn.execute("SELECT COUNT(*) FROM orders WHERE is_demo = 1").fetchone()[0]
    conn.close()
    assert untagged == 0
    assert tagged == counts1["orders"]

    counts2 = db.load_demo_data()             # second load is a no-op
    assert all(v == 0 for v in counts2.values())


def test_demo_status_reflects_presence(db):
    assert db.demo_status()["present"] is False
    db.load_demo_data()
    assert db.demo_status()["present"] is True


def test_clear_demo_removes_only_demo_rows(db):
    _add_real_sale(db)
    db.load_demo_data()
    db.clear_demo_data()
    conn = db.get_conn()
    real = conn.execute("SELECT COUNT(*) FROM sales WHERE product_name = 'REAL ITEM'").fetchone()[0]
    demo_sales = conn.execute("SELECT COUNT(*) FROM sales WHERE is_demo = 1").fetchone()[0]
    demo_batches = conn.execute("SELECT COUNT(*) FROM inventory_batches WHERE is_demo = 1").fetchone()[0]
    conn.close()
    assert real == 1            # real data untouched
    assert demo_sales == 0
    assert demo_batches == 0
    assert db.demo_status()["present"] is False


def test_demo_routes_smoke(db):
    import app as app_module
    c = app_module.app.test_client()
    assert c.get("/api/demo/status").get_json()["present"] is False
    assert c.post("/api/demo/load").status_code == 200
    assert c.get("/api/demo/status").get_json()["present"] is True
    assert c.post("/api/demo/clear").status_code == 200
    assert c.get("/api/demo/status").get_json()["present"] is False
```

- [ ] **Step 2: Run to verify failure.** `python -m pytest tests/test_demo_data.py -v` → Expected: FAIL — `module 'database' has no attribute 'load_demo_data'`.

- [ ] **Step 3: Add the `is_demo` migration.** In `database.py` `init_db`, immediately after the inventory `retailer`/`order_number` ALTER loop (the block ending at line 153 `pass  # column already exists`) and BEFORE the `# Backfill inventory_batches` comment (line 155), insert:
```python
    # Migrate: add is_demo flag for taggable sample data (0c-a)
    for tbl in ("orders", "inventory", "sales", "preorders", "expenses", "inventory_batches"):
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN is_demo INTEGER DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists
```

- [ ] **Step 4: Append `demo_status` + `clear_demo_data` to the END of `database.py`:**
```python


# ── Demo data ───────────────────────────────────────────────────────────────

_DEMO_TABLES = ("orders", "inventory", "sales", "preorders", "expenses", "inventory_batches")


def demo_status():
    """Whether any demo rows exist, with per-table counts."""
    conn = get_conn()
    c = conn.cursor()
    counts = {t: c.execute(f"SELECT COUNT(*) FROM {t} WHERE is_demo = 1").fetchone()[0] for t in _DEMO_TABLES}
    conn.close()
    return {"present": any(counts.values()), "counts": counts}


def clear_demo_data():
    """Delete ONLY is_demo=1 rows; real data (is_demo=0) is never touched. Returns delete counts."""
    conn = get_conn()
    c = conn.cursor()
    # FK-safe order: child rows (batches, sales) before inventory
    order = ("inventory_batches", "sales", "orders", "preorders", "expenses", "inventory")
    counts = {}
    for t in order:
        counts[t] = c.execute(f"DELETE FROM {t} WHERE is_demo = 1").rowcount
    conn.commit()
    conn.close()
    return counts
```

- [ ] **Step 5: Append `load_demo_data` to the END of `database.py`** (after `clear_demo_data`). Move the demo dataset out of `seed_demo.py` into this function. **The five data lists are exactly those currently in `seed_demo.py`** — `orders` (lines 33-59), `inventory_items` (78-95), `sales` (122-138), `expenses` (162-171), `preorders` (190-194). Copy each list **verbatim**, then use the insert logic below (which differs from the script only by adding the `is_demo` column set to `1`, accumulating counts, and short-circuiting when demo data already exists):
```python
def load_demo_data():
    """Insert the sample dataset with every row tagged is_demo=1. Idempotent: a no-op if demo data is already present. Returns per-table insert counts."""
    counts = {"orders": 0, "inventory": 0, "sales": 0, "expenses": 0, "preorders": 0}
    if demo_status()["present"]:
        return counts

    conn = get_conn()
    c = conn.cursor()

    def days_ago(n):
        return (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%d")

    # --- copy these 5 lists VERBATIM from seed_demo.py (see line refs above) ---
    orders = [
        # (merchant, item, amount, status, days_ago, order_number, qty)
        # ... exactly as seed_demo.py:33-59 ...
    ]
    inventory_items = [
        # (name, cost, sale, qty, retailer)
        # ... exactly as seed_demo.py:78-95 ...
    ]
    sales = [
        # (product_name, qty, sale_price_total, cost_per_unit, platform, days_ago, shipping)
        # ... exactly as seed_demo.py:122-138 ...
    ]
    expenses = [
        # (description, amount, category, date)  -- NOTE: in seed_demo.py the date is days_ago(N); keep those calls
        # ... exactly as seed_demo.py:162-171 ...
    ]
    preorders = [
        # (name, supplier, qty, unit_cost, amount_paid, expected_date, status)
        # ... exactly as seed_demo.py:190-194 ...
    ]

    for merchant, item, amount, status, age, order_num, qty in orders:
        c.execute(
            """INSERT INTO orders (merchant, order_number, status, item_description, amount,
                                   currency, order_date, email_uid, quantity, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
            (merchant, order_num, status, item, amount, "AUD", days_ago(age),
             f"demo-{order_num}", qty, _now(), _now()),
        )
        counts["orders"] += 1

    for name, cost, sale, qty, retailer in inventory_items:
        c.execute(
            """INSERT INTO inventory (product_name, retailer, quantity, cost_price, sale_price, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,?,1,?,?)""",
            (name, retailer, qty, cost, sale, _now(), _now()),
        )
        inv_id = c.lastrowid
        if qty > 0:
            c.execute(
                """INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, received_at, is_demo)
                   VALUES (?,?,?,?,1)""",
                (inv_id, qty, cost, _now()),
            )
        counts["inventory"] += 1

    def get_inv(name):
        row = c.execute("SELECT id FROM inventory WHERE product_name LIKE ?", (f"%{name}%",)).fetchone()
        return row["id"] if row else None

    for product, qty, total_price, cost_unit, platform, age, shipping in sales:
        c.execute(
            """INSERT INTO sales (inventory_id, product_name, quantity_sold, sale_price, cost_price,
                                  sale_date, platform, status, shipping_cost, is_demo, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,?)""",
            (get_inv(product), product, qty, round(total_price / qty, 4), cost_unit,
             days_ago(age), platform, "completed", shipping, _now()),
        )
        counts["sales"] += 1

    for desc, amount, cat, date in expenses:
        c.execute(
            """INSERT INTO expenses (description, amount, category, expense_date, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,1,?,?)""",
            (desc, amount, cat, date, _now(), _now()),
        )
        counts["expenses"] += 1

    for name, supplier, qty, unit_cost, amount_paid, expected, status in preorders:
        c.execute(
            """INSERT INTO preorders (product_name, supplier, quantity, unit_cost, amount_paid,
                                      expected_date, status, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,1,?,?)""",
            (name, supplier, qty, unit_cost, amount_paid, expected, status, _now(), _now()),
        )
        counts["preorders"] += 1

    conn.commit()
    conn.close()
    return counts
```
> Note: `seed_demo.py`'s `expenses` list uses `days_ago(N)` inline for the date element — keep those calls inside the list literal (the `days_ago` helper is defined above). The `sales` list's 7-tuple matches the unpacking above. Do not add the per-row "skip if exists" guards from the script — idempotency here is the single `demo_status()` short-circuit at the top.

- [ ] **Step 6: Add the routes.** In `app.py`, immediately after the `api_dashboard` route (currently lines 221-223), add:
```python


@app.route("/api/demo/load", methods=["POST"])
def api_demo_load():
    return jsonify({"success": True, "counts": database.load_demo_data()})


@app.route("/api/demo/clear", methods=["POST"])
def api_demo_clear():
    return jsonify({"success": True, "counts": database.clear_demo_data()})


@app.route("/api/demo/status", methods=["GET"])
def api_demo_status():
    return jsonify(database.demo_status())
```

- [ ] **Step 7: Reduce `seed_demo.py` to a wrapper.** Replace the ENTIRE contents of `seed_demo.py` with:
```python
"""Populate Margin Mate with realistic demo data.  Usage:  python seed_demo.py"""
import database

if __name__ == "__main__":
    database.init_db()
    counts = database.load_demo_data()
    print("Seeded demo data:", counts)
```

- [ ] **Step 8: Run to verify pass.** `python -m pytest tests/test_demo_data.py -v` → Expected: 5 pass. Then `python -m pytest -q` → Expected: 27 passed (22 + 5).

- [ ] **Step 9: Commit.**
```bash
git add database.py app.py seed_demo.py tests/test_demo_data.py
git commit -m "feat: tagged demo-data load/clear (is_demo) + /api/demo endpoints"
```

---

## Task 3: Frontend — first-run onboarding wizard

> **Invoke the `frontend-design` skill** for the wizard's visuals (on-brand across Money & Ink / Daylight / Midnight, mobile-friendly). The markup/CSS below are a complete, working baseline; frontend-design elevates the look.

**Files:** Modify `templates/index.html`, `static/js/app.js`, `static/css/style.css`; Create `tests/test_onboarding_frontend.py`.

- [ ] **Step 1: Write failing contract tests.** Create `tests/test_onboarding_frontend.py`:
```python
import pathlib

HTML = pathlib.Path("templates/index.html").read_text(encoding="utf-8")
JS = pathlib.Path("static/js/app.js").read_text(encoding="utf-8")


def test_wizard_markup_present():
    assert 'id="onboarding-overlay"' in HTML
    assert HTML.count("wiz-step") >= 3
    assert 'data-step="1"' in HTML and 'data-step="2"' in HTML and 'data-step="3"' in HTML
    assert 'id="wiz-currency"' in HTML and 'id="wiz-locale"' in HTML and 'id="wiz-tax"' in HTML


def test_boot_gate_and_controller_present():
    assert "openOnboarding" in JS
    assert "onboarding_complete" in JS         # boot gate + finish persistence
    assert "function taxLabel" in JS
    assert "/api/demo/load" in JS


def test_finish_persists_flag():
    assert "onboarding_complete: true" in JS
```

- [ ] **Step 2: Run to verify failure.** `python -m pytest tests/test_onboarding_frontend.py -v` → Expected: all FAIL (markup/JS not present yet).

- [ ] **Step 3: Add the wizard markup.** In `templates/index.html`, immediately AFTER the shared modal block (the `<div id="modal-overlay" ...> ... </div>` that ends around line 615), insert:
```html
<!-- ── Onboarding Wizard ─────────────────────────────────────── -->
<div id="onboarding-overlay" class="overlay hidden">
  <div class="wiz">
    <div class="wiz-head">
      <div class="wiz-progress">
        <span class="wiz-dot active" data-step="1"></span>
        <span class="wiz-dot" data-step="2"></span>
        <span class="wiz-dot" data-step="3"></span>
      </div>
      <button class="wiz-skip" onclick="App.onboardingSkip()">Skip</button>
    </div>

    <div class="wiz-step active" data-step="1">
      <h2 class="wiz-title">Welcome to Margin Mate</h2>
      <p class="wiz-sub">Set up your business basics — you can change these later in Settings.</p>
      <label class="wiz-label" for="wiz-currency">Currency</label>
      <select id="wiz-currency" class="input input-full">
        <option value="AUD">AUD — Australian Dollar</option>
        <option value="USD">USD — US Dollar</option>
        <option value="GBP">GBP — British Pound</option>
        <option value="EUR">EUR — Euro</option>
        <option value="CAD">CAD — Canadian Dollar</option>
        <option value="NZD">NZD — New Zealand Dollar</option>
        <option value="JPY">JPY — Japanese Yen</option>
        <option value="SGD">SGD — Singapore Dollar</option>
      </select>
      <label class="wiz-label" for="wiz-locale">Number &amp; date format</label>
      <select id="wiz-locale" class="input input-full" onchange="App._wizTaxLabel()">
        <option value="en-AU">English (Australia)</option>
        <option value="en-US">English (United States)</option>
        <option value="en-GB">English (United Kingdom)</option>
        <option value="en-CA">English (Canada)</option>
        <option value="en-NZ">English (New Zealand)</option>
        <option value="de-DE">Deutsch (Germany)</option>
        <option value="fr-FR">Français (France)</option>
        <option value="ja-JP">日本語 (Japan)</option>
      </select>
      <label class="wiz-label" for="wiz-tax"><span id="wiz-tax-label">Tax</span> rate (%)</label>
      <input id="wiz-tax" class="input input-full" type="number" min="0" max="100" step="0.01" placeholder="e.g. 10" />
      <p class="wiz-hint">Leave blank if you're not registered. Stored for tax reports later.</p>
    </div>

    <div class="wiz-step" data-step="2">
      <h2 class="wiz-title">Connect your accounts</h2>
      <p class="wiz-sub">Optional — Margin Mate can auto-detect order emails and sync eBay sales. Do it now or anytime in Settings.</p>
      <div class="wiz-connect">
        <button class="btn btn-secondary" onclick="App.onboardingConnect('email')">Connect email</button>
        <button class="btn btn-secondary" onclick="App.onboardingConnect('ebay')">Connect eBay</button>
      </div>
      <p class="wiz-hint">No rush — skip ahead and connect later.</p>
    </div>

    <div class="wiz-step" data-step="3">
      <h2 class="wiz-title">Try it with sample data</h2>
      <p class="wiz-sub">Load a realistic demo dataset to explore the dashboard right away. You can clear it anytime in Settings.</p>
      <button id="wiz-demo-btn" class="btn btn-primary" onclick="App.onboardingLoadDemo()">Load sample data</button>
      <p class="wiz-hint" id="wiz-demo-hint"></p>
    </div>

    <div class="wiz-foot">
      <button class="btn btn-ghost hidden" id="wiz-back" onclick="App.onboardingBack()">Back</button>
      <span class="wiz-foot-spacer"></span>
      <button class="btn btn-primary" id="wiz-next" onclick="App.onboardingNext()">Next</button>
      <button class="btn btn-primary hidden" id="wiz-finish" onclick="App.onboardingFinish()">Finish</button>
    </div>
  </div>
</div>
```

- [ ] **Step 4: Add `_prefs` state and capture it at boot.** In `static/js/app.js`, in the State block after `let _money = {...};`, add:
```js
  let _prefs      = {};          // full preferences object from /api/config (onboarding_complete, tax_rate, …)
```
Then in `loadMoneyPrefs` (currently lines 55-62), set `_prefs` from the fetched config — replace the body's `const p = cfg.preferences || {};` line and the `_money = ...` line so it reads:
```js
  async function loadMoneyPrefs() {
    try {
      const cfg = await api.get("/api/config");
      const p = cfg.preferences || {};
      _prefs = p;
      _money = { currency: p.currency || "AUD", locale: p.locale || "en-AU" };
    } catch (e) { /* keep defaults */ }
    return _money;
  }
```

- [ ] **Step 5: Add the wizard controller.** In `static/js/app.js`, immediately before the `// ── Init ──` comment, add:
```js
  // ── Onboarding wizard ──────────────────────────────────────────
  let _wizStep = 1;

  function taxLabel(locale) {
    locale = locale || "";
    if (locale.endsWith("-AU") || locale.endsWith("-NZ")) return "GST";
    if (locale.endsWith("-GB") || locale === "de-DE" || locale === "fr-FR") return "VAT";
    if (locale.endsWith("-US")) return "Sales tax";
    return "Tax";
  }

  function _wizTaxLabel() {
    const loc = document.getElementById("wiz-locale")?.value || _money.locale;
    const el = document.getElementById("wiz-tax-label");
    if (el) el.textContent = taxLabel(loc);
  }

  function _wizShow(n) {
    _wizStep = Math.max(1, Math.min(3, n));
    document.querySelectorAll("#onboarding-overlay .wiz-step").forEach(s =>
      s.classList.toggle("active", Number(s.dataset.step) === _wizStep));
    document.querySelectorAll("#onboarding-overlay .wiz-dot").forEach(d =>
      d.classList.toggle("active", Number(d.dataset.step) <= _wizStep));
    document.getElementById("wiz-back").classList.toggle("hidden", _wizStep === 1);
    document.getElementById("wiz-next").classList.toggle("hidden", _wizStep === 3);
    document.getElementById("wiz-finish").classList.toggle("hidden", _wizStep !== 3);
  }

  function openOnboarding() {
    _wizStep = 1;
    const cur = document.getElementById("wiz-currency");
    const loc = document.getElementById("wiz-locale");
    const tax = document.getElementById("wiz-tax");
    if (cur) cur.value = _money.currency;
    if (loc) loc.value = _money.locale;
    if (tax) tax.value = (_prefs.tax_rate == null ? "" : _prefs.tax_rate);
    _wizTaxLabel();
    _wizShow(1);
    document.getElementById("onboarding-overlay").classList.remove("hidden");
  }

  async function onboardingNext() {
    if (_wizStep === 1) {
      const currency = document.getElementById("wiz-currency").value || "AUD";
      const locale   = document.getElementById("wiz-locale").value || "en-AU";
      const taxRaw   = document.getElementById("wiz-tax").value;
      const tax_rate = taxRaw === "" ? null : parseFloat(taxRaw);
      try {
        await api.put("/api/config", { preferences: { currency, locale, tax_rate } });
        _money = { currency, locale };
        _prefs = { ..._prefs, currency, locale, tax_rate };
      } catch (e) { toast(e.message, "error"); return; }
    }
    _wizShow(_wizStep + 1);
  }

  function onboardingBack() { _wizShow(_wizStep - 1); }

  function onboardingConnect(which) {
    _finishOnboarding();
    switchTab("settings");
    toast(which === "ebay" ? "Connect eBay below in Settings." : "Add your email account below in Settings.", "info");
  }

  async function onboardingLoadDemo() {
    const btn = document.getElementById("wiz-demo-btn");
    const hint = document.getElementById("wiz-demo-hint");
    if (btn) { btn.disabled = true; btn.textContent = "Loading…"; }
    try {
      await api.post("/api/demo/load", {});
      if (btn) btn.textContent = "Sample data loaded ✓";
      if (hint) hint.textContent = "Your dashboard is now populated. Finish to explore.";
      loadDashboard();
    } catch (e) {
      toast(e.message, "error");
      if (btn) { btn.disabled = false; btn.textContent = "Load sample data"; }
    }
  }

  function onboardingFinish() { _finishOnboarding(); }
  function onboardingSkip()   { _finishOnboarding(); }

  async function _finishOnboarding() {
    document.getElementById("onboarding-overlay").classList.add("hidden");
    _prefs = { ..._prefs, onboarding_complete: true };
    try { await api.put("/api/config", { preferences: { onboarding_complete: true } }); } catch (e) {}
  }
```

- [ ] **Step 6: Wire the boot gate.** In `static/js/app.js` `init()` (currently lines 2764-2773), add the gate as the last line inside the function body (after the `inv-action-btn` setup):
```js
    if (!_prefs.onboarding_complete) openOnboarding();   // first-run gate
```

- [ ] **Step 7: Export the wizard functions.** In the public `return { ... }` object, add a line (e.g. after the `closeModal, debounce,` line):
```js
    openOnboarding, onboardingNext, onboardingBack, onboardingConnect, onboardingLoadDemo, onboardingFinish, onboardingSkip, _wizTaxLabel,
```

- [ ] **Step 8: Add baseline wizard CSS.** Append to `static/css/style.css`:
```css
/* ── Onboarding wizard ─────────────────────────────────────────────── */
#onboarding-overlay { display: flex; align-items: center; justify-content: center; z-index: 1000; }
.wiz {
  width: min(460px, 92vw); background: var(--bg-card); border: 1px solid var(--border);
  border-radius: var(--radius-xl); box-shadow: var(--shadow-lg); padding: 24px; max-height: 90vh; overflow-y: auto;
}
.wiz-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 18px; }
.wiz-progress { display: flex; gap: 8px; }
.wiz-dot { width: 26px; height: 5px; border-radius: 999px; background: var(--b2); transition: background var(--transition); }
.wiz-dot.active { background: var(--accent); }
.wiz-skip { background: none; border: none; color: var(--t3); font-size: 13px; cursor: pointer; }
.wiz-skip:hover { color: var(--text); }
.wiz-step { display: none; }
.wiz-step.active { display: block; animation: fadeIn var(--transition); }
.wiz-title { font-family: var(--font-display); font-size: 22px; font-weight: 700; color: var(--text); margin: 0 0 6px; }
.wiz-sub { font-size: 13.5px; color: var(--t2); margin: 0 0 18px; line-height: 1.5; }
.wiz-label { display: block; font-size: 12px; font-weight: 600; color: var(--t2); margin: 14px 0 6px; }
.wiz-hint { font-size: 12px; color: var(--t3); margin: 10px 0 0; }
.wiz-connect { display: flex; gap: 10px; flex-wrap: wrap; }
.wiz-foot { display: flex; align-items: center; gap: 10px; margin-top: 24px; }
.wiz-foot-spacer { flex: 1; }
@media (max-width: 480px) { .wiz { padding: 18px; } .wiz-connect { flex-direction: column; } }
```
*(If `@keyframes fadeIn` is not already defined in the file, add `@keyframes fadeIn { from { opacity: 0 } to { opacity: 1 } }`.)*

- [ ] **Step 9: Run contract tests + verify the gate doesn't break the app.** `python -m pytest tests/test_onboarding_frontend.py -v` → Expected: 3 pass. `python -m pytest -q` → Expected: 27 passed (unchanged — frontend isn't exercised by pytest). `node --check static/js/app.js` → exit 0.

- [ ] **Step 10: Visual check (frontend-design).** Run `python app.py`; because `onboarding_complete` defaults false, the wizard opens. Walk all three steps in each theme: progress dots advance, Back/Next/Finish/Skip behave, step 1 persists currency/locale/tax (reload → no wizard), step 3 "Load sample data" populates the dashboard. Verify mobile width.

- [ ] **Step 11: Commit.**
```bash
git add templates/index.html static/js/app.js static/css/style.css tests/test_onboarding_frontend.py
git commit -m "feat: first-run onboarding wizard (business basics, connect, demo data)"
```

---

## Task 4: Frontend — Settings "Setup & Sample Data" card

> **Invoke the `frontend-design` skill** for the card (consistent with the Appearance / Currency cards from 0a/0b).

**Files:** Modify `templates/index.html`, `static/js/app.js`; Modify `tests/test_onboarding_frontend.py`.

- [ ] **Step 1: Add a failing assertion.** Append to `tests/test_onboarding_frontend.py`:
```python
def test_settings_demo_card_present():
    assert 'id="demo-data-control"' in HTML
    assert "Re-run setup" in HTML
    assert "loadDemoControl" in JS and "clearDemoData" in JS and "loadDemoFromSettings" in JS
```

- [ ] **Step 2: Run to verify failure.** `python -m pytest tests/test_onboarding_frontend.py::test_settings_demo_card_present -v` → Expected: FAIL.

- [ ] **Step 3: Add the Settings card.** In `templates/index.html`, inside `<div class="settings-grid">` (line 248), add this card (e.g. right after the "Currency & Region" card's closing `</div>`):
```html
        <div class="card">
          <h3 class="card-title">Setup &amp; Sample Data</h3>
          <p style="font-size:12px;color:var(--t3);margin:-6px 0 14px">Re-run the first-run setup, or load/remove demo data for screenshots and trials.</p>
          <button class="btn btn-secondary" onclick="App.openOnboarding()">Re-run setup wizard</button>
          <div id="demo-data-control" style="margin-top:14px"></div>
        </div>
```

- [ ] **Step 4: Add the demo-control JS.** In `static/js/app.js`, immediately after the `_finishOnboarding` function (from Task 3), add:
```js
  async function loadDemoControl() {
    const el = document.getElementById("demo-data-control");
    if (!el) return;
    try {
      const s = await api.get("/api/demo/status");
      el.innerHTML = s.present
        ? `<button class="btn btn-ghost" onclick="App.clearDemoData()">Clear sample data</button>
           <span style="font-size:12px;color:var(--t3);margin-left:8px">Demo data is currently loaded.</span>`
        : `<button class="btn btn-secondary" onclick="App.loadDemoFromSettings()">Load sample data</button>`;
    } catch (e) { /* leave empty */ }
  }

  async function loadDemoFromSettings() {
    try {
      await api.post("/api/demo/load", {});
      toast("Sample data loaded", "success");
      loadDemoControl();
      loadDashboard();
    } catch (e) { toast(e.message, "error"); }
  }

  async function clearDemoData() {
    if (!confirm("Remove all sample data? Your real records are kept.")) return;
    try {
      await api.post("/api/demo/clear", {});
      toast("Sample data cleared", "info");
      loadDemoControl();
      loadDashboard();
    } catch (e) { toast(e.message, "error"); }
  }
```

- [ ] **Step 5: Load the control when Settings opens.** In `static/js/app.js` `switchTab`, the settings branch currently reads:
```js
    if (name === "settings")  { loadConfig(); pollEmailStatus(); loadEbaySettings(); _syncThemePicker(getTheme()); }
```
Add `loadDemoControl();`:
```js
    if (name === "settings")  { loadConfig(); pollEmailStatus(); loadEbaySettings(); _syncThemePicker(getTheme()); loadDemoControl(); }
```

- [ ] **Step 6: Export the handlers.** In the public `return { ... }` object, add to the onboarding export line (or a new line):
```js
    loadDemoFromSettings, clearDemoData,
```

- [ ] **Step 7: Run tests + syntax.** `python -m pytest tests/test_onboarding_frontend.py -v` → Expected: 4 pass. `python -m pytest -q` → 27 passed. `node --check static/js/app.js` → exit 0.

- [ ] **Step 8: Visual check (frontend-design).** Settings → "Setup & Sample Data": "Re-run setup wizard" reopens the wizard; the demo control shows **Load** when none present and **Clear** (with confirm) when present; both refresh the dashboard. Verify across themes.

- [ ] **Step 9: Commit.**
```bash
git add templates/index.html static/js/app.js tests/test_onboarding_frontend.py
git commit -m "feat: Settings Setup & Sample Data card (re-run wizard + load/clear demo)"
```

---

## Task 5: Final verification & frontend-design sign-off

**Files:** Modify `static/css/style.css` only if the frontend-design pass finds polish items.

- [ ] **Step 1: Full suite green.** `python -m pytest -q` → Expected: 27 passed (3 theme + 6 config + 5 dashboard + 5 dashboard-frontend + 5 demo + 3 onboarding-frontend... recount during run; all green).

- [ ] **Step 2: End-to-end (read-only where possible).** Run a Flask test-client check: `GET /` serves the `#onboarding-overlay` markup; `GET /api/demo/status` returns `present` correctly; a load→status→clear→status round-trip works; `GET /api/config` exposes `tax_rate` + `onboarding_complete` in `preferences`. (Loading/clearing demo here writes to the dev DB — clear afterward so the dev DB is left as found.)

- [ ] **Step 3: Manual end-to-end.** Run `python app.py`:
  - First launch shows the wizard (because `onboarding_complete` is false); completing/​skipping it never shows again (reload).
  - Step 1 persists currency/locale/tax (check Settings → Currency & Region reflects them; the tax label matches locale).
  - Step 3 "Load sample data" populates the dashboard; Settings → "Clear sample data" removes ONLY demo rows (any real records remain).
  - "Re-run setup wizard" from Settings reopens it without wiping data.
  - No console errors; 0a themes + 0b dashboard/currency still correct.

- [ ] **Step 4: Frontend-design sign-off.** Via the `frontend-design` skill, confirm the wizard and the Settings card are sale-ready across Money & Ink / Daylight / Midnight and at mobile width; apply any final token-based CSS polish (do not rename theme tokens — 0a contract tests must stay green).

- [ ] **Step 5: Commit any polish.**
```bash
git add static/css/style.css
git commit -m "polish: onboarding wizard frontend-design sign-off across themes"
```

---

## Self-Review (completed during planning)

- **Spec coverage** (against `…0c-a-onboarding-design.md`):
  - §3.1 first-run detection + wizard shell → Task 3 (`onboarding_complete` gate in `init`, `#onboarding-overlay`). ✔
  - §3.2 three steps (basics/connect/demo) → Task 3 markup + controller. ✔
  - §3.3 tax preference (rate + locale label, stored) → Task 1 (config) + Task 3 (`taxLabel`, step-1 persistence). ✔
  - §3.4 demo tagged load/clear + status (6 tables incl. `inventory_batches`) → Task 2. ✔
  - §3.5 `/api/demo/load|clear|status` → Task 2. ✔
  - §3.6 Settings "Setup & Sample Data" card → Task 4. ✔
  - §5 testing (pytest demo/config + contract + frontend-design visual) → Tasks 1-5. ✔
- **Placeholder scan:** the only non-inlined code is the five demo data lists in Task 2 Step 5, which are an explicit verbatim move of existing `seed_demo.py` lines (exact line refs given) — not a placeholder; every other step has complete code. No "TBD/handle edge cases/etc."
- **Type/name consistency:** `_prefs`, `_money`, `tax_rate`, `onboarding_complete`, `taxLabel`, `openOnboarding`/`onboardingNext`/`onboardingBack`/`onboardingConnect`/`onboardingLoadDemo`/`onboardingFinish`/`onboardingSkip`/`_wizTaxLabel`/`_wizShow`/`_finishOnboarding`, `load_demo_data`/`clear_demo_data`/`demo_status`, `loadDemoControl`/`loadDemoFromSettings`/`clearDemoData`, the `/api/demo/*` routes, the `is_demo` column, and the `#onboarding-overlay`/`#demo-data-control`/`wiz-*` ids/classes are used identically across backend, frontend, tests, and CSS. The demo INSERT column lists include `is_demo` and match the existing schema (orders/inventory/sales/preorders/expenses/inventory_batches).
- **Out of scope (other sub-projects):** PWA (0c-b), Pro/upsell (0c-c), actual tax computation (Phase 1) — no task touches them.
