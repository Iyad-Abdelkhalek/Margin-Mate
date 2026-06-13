# Margin Mate 0c-a — First-Run Onboarding, Tax & Demo Data Design

**Date:** 2026-06-13
**Status:** Approved (brainstorm) — ready for implementation plan
**Parent:** `docs/superpowers/specs/2026-06-13-margin-mate-redesign-design.md` (master redesign spec, §4 Phase 0, §5.5)
**Predecessors:** 0a (themes, merged) · 0b (Dashboard + `/api/dashboard` + multi-currency, merged)

> **Decomposition note:** The master spec's Phase 0c bundles five independent subsystems. It is split into three sub-projects, each with its own spec → plan → build:
> - **0c-a — First-run onboarding** (this doc): first-run wizard + tax preference + demo-data load/clear.
> - **0c-b — PWA / installable** (later): `manifest.webmanifest`, icons, service worker / offline shell, install prompt.
> - **0c-c — Pro & upsell hooks** (later): Pro-state stub, Pro badges on designated features, one swappable upgrade surface.

---

## 1. Goal

Get a brand-new user set up in under a minute and land them on a **populated, demo-able dashboard** — so the app sells itself on first open and in screenshots/trials. A first-run wizard captures business basics (currency / locale / tax), offers optional connection of email/eBay, and one-click loads sample data. Setup can be re-run and sample data loaded/cleared anytime from Settings.

**Success criteria**
- On first launch the wizard appears once; finishing or skipping it means it never reappears (persisted).
- A user can reach a fully populated dashboard in one click ("Load sample data") and later remove that sample data **without touching any real records**.
- Currency, locale, and tax rate captured in the wizard persist and drive the app (currency/locale already wired in 0b; tax stored for Phase 1 reporting).
- Re-run setup + load/clear sample data are available in Settings.
- No regression to 0a themes or 0b dashboard/currency; all existing tests stay green.

---

## 2. Decisions (locked during brainstorming, 2026-06-13)

| Decision | Choice |
|---|---|
| **Wizard delivery** | **(A) Modal overlay** inside the existing SPA — reuses existing modal/JS patterns, no routing or template split, re-openable from Settings. (Rejected: separate `/onboarding` server route; inline-only empty-state nudges.) |
| **Tax model** | **Optional rate + locale-aware label.** One numeric "Tax rate (%)" field; label derived from locale (GST = AU/NZ, VAT = UK/EU, Sales tax = US, default "Tax"); defaults to 10% when locale is `en-AU`/`en-NZ`, else blank. Blank/0 = not registered. Stored only; Phase 1 tax reports consume it. |
| **Demo data** | **Tagged rows with clean load/clear.** An `is_demo` flag on the data tables; load inserts tagged rows; clear deletes only tagged rows, never real data. Available from wizard + Settings. (Rejected: load-only-into-empty-DB; full-reset/sandbox.) |
| **Connect step** | **Optional, non-blocking.** Buttons jump to the existing Settings email/eBay sections; the wizard does **not** re-implement IMAP/OAuth. "I'll do this later" always available. |
| **First-run detection** | A `preferences.onboarding_complete` boolean (default `false`), extending 0b's `preferences` config block. |

---

## 3. Architecture

Keep the Flask + vanilla-JS SPA; refactor in place. Three seams:

1. **Config (`app.py` + `config.json`):** extend the 0b `preferences` block with `onboarding_complete` (bool) and `tax_rate` (number|null); both flow through `load_config()` defaults and the `PUT /api/config` allow-list (same pattern 0b used for `currency`/`locale`).
2. **Data layer (`database.py`):** an `is_demo` column migration + `load_demo_data()` / `clear_demo_data()` / `demo_status()` functions; `seed_demo.py` becomes a thin CLI wrapper.
3. **Frontend (`templates/index.html` + `static/js/app.js` + `static/css/style.css`):** a modal wizard gated by `onboarding_complete`, hydrated at boot; a Settings "Setup & Sample Data" card; the tax field reusing the 0b currency/locale selects.

### 3.1 First-run detection & wizard shell
- `loadMoneyPrefs()` (0b) already fetches `/api/config` at boot; reuse/extend that read so the boot path also knows `onboarding_complete`. If `false`, open the wizard modal over the dashboard; if `true`, do nothing.
- The wizard is a full-viewport modal overlay (vanilla JS, consistent with existing modals): a header with a 3-dot **progress indicator**, a top-right **Skip**, body per step, and **Back / Next / Finish** controls.
- **Finishing or skipping** calls `PUT /api/config { preferences: { onboarding_complete: true } }` and closes the wizard. It will not reappear on reload.
- Visual quality (layout, on-brand Money & Ink treatment, the three themes, mobile) is delivered via the **`frontend-design` skill** during implementation; contract tests guarantee structure only.

### 3.2 Wizard steps
- **① Business basics.** Currency `<select>` + locale `<select>` (the exact 0b option lists, reused) + a **Tax rate (%)** number input whose label is computed client-side from the chosen locale (`taxLabel(locale)` → "GST"/"VAT"/"Sales tax"/"Tax"). Default tax 10% when locale starts with `en-AU`/`en-NZ`, else blank. On Next, persist via `PUT /api/config { preferences: { currency, locale, tax_rate } }` and update the in-memory `_money` (currency/locale) so the rest of the app reformats immediately.
- **② Connect (optional).** Short explainer + two buttons — "Connect email" and "Connect eBay" — that close the wizard and `switchTab('settings')` scrolled/anchored to the relevant card (reusing existing flows). Plus "I'll do this later." Nothing here blocks Finish; the wizard can be re-opened later.
- **③ Try it with demo data.** A primary "Load sample data" button calling `POST /api/demo/load`; on success it re-loads the dashboard (`loadDashboard()`) so the user sees populated KPIs/chart, and notes the data is removable in Settings. Then **Finish**.

### 3.3 Tax preference
- `_DEFAULT_PREFERENCES` (app.py, from 0b) gains `tax_rate: null` (and the existing `currency`/`locale`). `onboarding_complete: false` is also added.
- `PUT /api/config` `preferences` handler accepts `tax_rate` (coerce to float, or `null`/omit when blank; clamp 0–100) and `onboarding_complete` (bool).
- `tax_label` is **not** stored — derived client-side from locale via a small `taxLabel(locale)` helper. No change to current margin/summary math; the rate is captured for the Phase 1 tax-reporting work.

### 3.4 Demo data — tagged load/clear
- **Migration (`database.init_db`):** add `is_demo INTEGER DEFAULT 0` to `orders`, `inventory`, `sales`, `preorders`, `expenses`, and `inventory_batches`, using the existing idempotent `try/except OperationalError` ALTER-TABLE pattern already in `init_db`.
- **`database.load_demo_data()`:** the data currently in `seed_demo.py` (24 orders, 15 inventory items + batches, 14 sales, 8 expenses, 3 pre-orders) moved into this function, inserting every row with `is_demo=1`. Idempotent — if demo rows already exist it is a no-op (keep the existing per-row "skip if exists" guards, or short-circuit when `demo_status()` reports demo rows present). Returns counts.
- **`database.clear_demo_data()`:** delete `WHERE is_demo=1` from each table in FK-safe order (`inventory_batches` and `sales` before `inventory`; orders/preorders/expenses independent). Real (`is_demo=0`) rows are never touched. Returns counts.
- **`database.demo_status()`:** returns `{ "present": bool, "counts": {...} }` based on `is_demo=1` row counts, so the UI shows **Load** vs **Clear**.
- **`seed_demo.py`:** reduced to a thin CLI wrapper that calls `database.load_demo_data()` (keep the `python seed_demo.py` convenience).

### 3.5 API endpoints (`app.py`)
- `POST /api/demo/load` → `database.load_demo_data()` → `{ success, counts }`.
- `POST /api/demo/clear` → `database.clear_demo_data()` → `{ success, counts }`.
- `GET /api/demo/status` → `database.demo_status()`.
- (Config already has `GET`/`PUT /api/config` from 0b; this only extends the accepted `preferences` keys.)

### 3.6 Settings integration
- A new **"Setup & Sample Data"** card in the Settings grid:
  - **Re-run setup wizard** — re-opens the wizard (does **not** reset data or the `onboarding_complete` flag until the user finishes/skips again).
  - **Load / Clear sample data** — a single state-aware control driven by `GET /api/demo/status` (shows "Load sample data" when none present, "Clear sample data" when present), with a confirm on clear.

---

## 4. File-level impact (for the implementation plan)

| File | Change |
|---|---|
| `app.py` | `_DEFAULT_PREFERENCES` += `onboarding_complete`, `tax_rate`; `PUT /api/config` accepts them; 3 new `/api/demo/*` routes |
| `database.py` | `is_demo` migration in `init_db`; `load_demo_data()`, `clear_demo_data()`, `demo_status()` |
| `seed_demo.py` | reduce to a CLI wrapper around `database.load_demo_data()` |
| `config.example.json` | document `onboarding_complete`, `tax_rate` in `preferences` |
| `templates/index.html` | wizard modal markup; Settings "Setup & Sample Data" card |
| `static/js/app.js` | wizard controller (open/step/skip/finish), boot gate on `onboarding_complete`, `taxLabel(locale)`, demo load/clear/status calls, Settings wiring; exports |
| `static/css/style.css` | wizard + card styles (token-based; frontend-design pass) |
| `tests/test_demo_data.py` | `load_demo_data` tags + idempotent; `clear_demo_data` removes only demo; `demo_status` |
| `tests/test_config_preferences.py` | extend: `tax_rate` + `onboarding_complete` defaults + PUT persistence |
| `tests/test_onboarding_frontend.py` | contract: wizard markup + `onboarding_complete` gate + tax field + demo controls + Settings card |

---

## 5. Testing approach

- **Backend (pytest, TDD, temp-DB `db` fixture from 0b):**
  - `load_demo_data()` inserts rows with `is_demo=1`; running it twice does not duplicate (idempotent); returns counts.
  - `clear_demo_data()` deletes only `is_demo=1` rows — seed one real row + demo rows, clear, assert the real row survives and demo rows are gone (including `inventory_batches`).
  - `demo_status()` reports presence correctly before/after load/clear.
  - `tax_rate` + `onboarding_complete` default correctly in `load_config()` and persist via `PUT /api/config`.
- **Frontend (contract tests parsing the static files, same style as 0a/0b):** wizard markup present; boot reads `onboarding_complete`; tax input present; demo Load/Clear + Re-run controls present in Settings.
- **Visual (frontend-design skill):** wizard across the three themes + mobile; populated-dashboard hand-off after demo load.

---

## 6. Out of scope

- **0c-b (PWA)** and **0c-c (Pro/upsell)** — separate sub-projects.
- **Actual tax computation / reports** — Phase 1 (the rate is only captured here).
- **Inline IMAP/eBay OAuth inside the wizard** — the wizard links to the existing Settings flows.
- Payment/licensing — Phase 3 / 0c-c stub.
