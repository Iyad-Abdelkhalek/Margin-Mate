# Automatic eBay Order Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Link eBay once, then pull sold orders on a schedule and fill in sale details automatically — unshipped orders arriving as provisional presales with no shipping cost recorded.

**Architecture:** A new `ebay_sync.py` orchestrates: fetch (delta on `lastmodifieddate`, cursor in `ebay_sync_state`) → map each **line item** to a sale → match to inventory by SKU, then listing id, then title → record through the existing `record_sale` so FIFO behaves identically to a manual sale. Unconfident matches go to a new `review_items` table. Reversal is made exact first, by recording which lots each sale consumed.

**Tech Stack:** Python 3.13, Flask, APScheduler, raw sqlite3 (`database.py`), vanilla JS (`static/js/app.js`), pytest.

**Spec:** `docs/superpowers/specs/2026-09-01-ebay-order-sync-design.md`

---

## Critical context for the implementer

**Read before Task 1.**

- `database.py` is raw sqlite3, ~4000 lines, no ORM. Schema changes go in
  `init_db()` as idempotent `ALTER TABLE` / `CREATE TABLE IF NOT EXISTS` guarded
  by try/except, matching the existing migration style there (search for
  `col_def` around line 405).
- **Guards must be the write, not a prior read.** This file has already produced
  two data incidents from read-then-write races (six orders and 144 units of
  stock from one 24-unit pre-order). Where a transition is added, put the
  condition in the `UPDATE ... WHERE` clause and check `cur.rowcount`.
- **Never `git add -A`.** Stage explicit paths. Never commit `config.json`, any
  `.db`, or `.env*`.
- Do not add a `Co-Authored-By` trailer.
- Full suite: `python -m pytest -q` (~3 minutes; use a background run or a long
  timeout). Currently **799 passing**.

**The money rules this feature must not break:**

1. Fees come off profit everywhere. Every profit figure in the app nets
   `shipping_cost` and `fees`.
2. `shipping_cost` NULL means "not yet known"; `0` means "free postage". For an
   unshipped sale it must be **NULL**.
3. Cost basis comes from FIFO lots, never from a blended average.

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `database.py` | All SQLite access | Schema; `sale_lot_consumption`; exact reversal; `review_items`; `ebay_sync_state` accessors |
| `ebay_fees.py` | AU fee model in Python (fallback only) | Create |
| `ebay_api.py` | eBay HTTP client | Delta `get_orders`, backoff; delete `map_order` |
| `ebay_sync.py` | Orchestration: fetch → map → match → record | Create |
| `app.py` | Routes + scheduler | Delete old sync route; add sync-now/status/settings; scheduled job |
| `static/js/app.js`, `templates/index.html` | UI | Settings card, source + provisional badges |
| `tests/fixtures/ebay/*.json` | Scrubbed order payloads | Create |
| `tests/test_fifo_reversal.py`, `test_ebay_fees.py`, `test_ebay_sync.py` | Tests | Create |

---

# Phase A — Foundation

### Task 1: Record which lots a sale consumed, and reverse exactly

This is the prerequisite for cancellations. Nothing currently records which FIFO
lots a sale drew from, so returning stock to the right lot is impossible.

**Files:**
- Modify: `database.py` — `_consume_fifo_batches`, `record_sale`, `delete_sale`, `init_db`
- Test: `tests/test_fifo_reversal.py` (create)

- [ ] **Step 1: Write the failing tests**

```python
"""Reversing a sale must put the units back in the lots they came from.

sales keeps only a blended cost_price, so nothing knew which lots a sale drew
from. delete_sale restored inventory.quantity and left the lots untouched --
every delete drifted the two apart permanently, twice in the real ledger. eBay
sync cancels orders automatically and unattended, so approximate reversal is
not survivable here.
"""


def _stocked(db, name="Booster Box", lots=((5, 10.0), (5, 20.0))):
    """An inventory item with two lots at different costs, oldest first."""
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, quantity, cost_price, sale_price) "
                 "VALUES (?, 0, 0, 0)", (name,))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    for qty, cost in lots:
        db._insert_inventory_batch(conn, inv_id, qty, cost)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


def _lots(db, inv_id):
    conn = db.get_conn()
    rows = [(r["id"], r["quantity_remaining"], r["cost_per_unit"]) for r in conn.execute(
        "SELECT id, quantity_remaining, cost_per_unit FROM inventory_batches "
        "WHERE inventory_id = ? ORDER BY id", (inv_id,))]
    conn.close()
    return rows


def test_a_sale_records_the_lots_it_consumed(db):
    inv_id = _stocked(db)
    sale_id, err = db.record_sale({"inventory_id": inv_id, "quantity_sold": 7,
                                   "sale_price": 700.0, "sale_date": "2026-09-01"})
    assert err is None
    conn = db.get_conn()
    rows = [(r["quantity"], r["cost_per_unit"]) for r in conn.execute(
        "SELECT quantity, cost_per_unit FROM sale_lot_consumption "
        "WHERE sale_id = ? ORDER BY id", (sale_id,))]
    conn.close()
    assert rows == [(5, 10.0), (2, 20.0)], "FIFO consumption was not recorded"


def test_deleting_a_sale_restores_the_exact_lots(db):
    inv_id = _stocked(db)
    before = _lots(db, inv_id)
    sale_id, _ = db.record_sale({"inventory_id": inv_id, "quantity_sold": 7,
                                 "sale_price": 700.0, "sale_date": "2026-09-01"})
    db.delete_sale(sale_id)
    assert _lots(db, inv_id) == before, "units did not return to their own lots"


def test_reversal_leaves_quantity_and_lots_in_step(db):
    inv_id = _stocked(db)
    sale_id, _ = db.record_sale({"inventory_id": inv_id, "quantity_sold": 3,
                                 "sale_price": 300.0, "sale_date": "2026-09-01"})
    db.delete_sale(sale_id)
    conn = db.get_conn()
    qty = conn.execute("SELECT quantity FROM inventory WHERE id = ?", (inv_id,)).fetchone()[0]
    lots = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                        "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert qty == lots == 10, f"quantity={qty} lots={lots}; the drift bug is back"


def test_consumption_rows_go_when_the_sale_goes(db):
    inv_id = _stocked(db)
    sale_id, _ = db.record_sale({"inventory_id": inv_id, "quantity_sold": 2,
                                 "sale_price": 200.0, "sale_date": "2026-09-01"})
    db.delete_sale(sale_id)
    conn = db.get_conn()
    n = conn.execute("SELECT COUNT(*) FROM sale_lot_consumption WHERE sale_id = ?",
                     (sale_id,)).fetchone()[0]
    conn.close()
    assert n == 0, "orphan consumption rows would double-restore on a re-delete"


def test_a_legacy_sale_with_no_record_still_restores_quantity(db):
    """Sales predating this table cannot be reconstructed; do not invent a lot."""
    inv_id = _stocked(db)
    sale_id, _ = db.record_sale({"inventory_id": inv_id, "quantity_sold": 2,
                                 "sale_price": 200.0, "sale_date": "2026-09-01"})
    conn = db.get_conn()
    conn.execute("DELETE FROM sale_lot_consumption WHERE sale_id = ?", (sale_id,))
    conn.commit(); conn.close()

    db.delete_sale(sale_id)          # must not raise
    conn = db.get_conn()
    qty = conn.execute("SELECT quantity FROM inventory WHERE id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert qty == 10, "legacy fallback must still return the units to quantity"
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_fifo_reversal.py -q`
Expected: failures citing `no such table: sale_lot_consumption`.

- [ ] **Step 3: Create the table**

In `database.py` `init_db()`, alongside the other `CREATE TABLE IF NOT EXISTS`
statements:

```python
    c.execute("""CREATE TABLE IF NOT EXISTS sale_lot_consumption (
        id INTEGER PRIMARY KEY,
        sale_id INTEGER NOT NULL,
        batch_id INTEGER NOT NULL,
        quantity INTEGER NOT NULL,
        cost_per_unit REAL NOT NULL,
        created_at TEXT
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_slc_sale ON sale_lot_consumption(sale_id)")
```

- [ ] **Step 4: Make `_consume_fifo_batches` report what it took**

Change its return from a float to `(total, taken_lots)` where `taken_lots` is a list of
`{"batch_id", "quantity", "cost_per_unit"}`. Inside the loop, after each
`UPDATE inventory_batches`, append `{"batch_id": b["id"], "quantity": take,
"cost_per_unit": b["cost_per_unit"]}`. The shortfall branch (`remaining > 0`)
appends nothing — there is no lot to return those units to.

Its only caller is `record_sale`. Update that call site to unpack the tuple.

- [ ] **Step 5: Write the rows in `record_sale`**

In `record_sale`, the FIFO branch becomes:

```python
        fifo_total, taken_lots = _consume_fifo_batches(conn, inventory_id, qty)
        cost_price = round(fifo_total / qty, 4) if qty else 0
```

and after `sale_id = c.lastrowid`, before `conn.commit()`:

```python
    if taken_lots:
        now = _now()
        c.executemany(
            "INSERT INTO sale_lot_consumption "
            "(sale_id, batch_id, quantity, cost_per_unit, created_at) VALUES (?,?,?,?,?)",
            [(sale_id, t["batch_id"], t["quantity"], t["cost_per_unit"], now)
             for t in taken_lots])
```

Initialise `taken_lots = []` where `cost_price` is first set, so the non-FIFO
branches (presale, preorder) leave it empty.

Note `sale_id = c.lastrowid` currently sits **after** the inventory UPDATE; keep
that order and insert the consumption rows after it.

- [ ] **Step 6: Reverse exactly in `delete_sale`**

Add above `delete_sale`:

```python
def _restore_sale_lots(conn, sale_id):
    """Put a sale's units back in the lots they came from.

    Returns True when the lots were restored, False when this sale predates the
    consumption ledger -- its lots are unknowable, so the caller falls back to
    restoring inventory.quantity rather than inventing one.
    """
    rows = conn.execute(
        "SELECT batch_id, quantity FROM sale_lot_consumption WHERE sale_id = ?",
        (sale_id,)).fetchall()
    if not rows:
        return False
    inv_ids = set()
    for r in rows:
        conn.execute(
            "UPDATE inventory_batches SET quantity_remaining = quantity_remaining + ? "
            "WHERE id = ?", (r["quantity"], r["batch_id"]))
        row = conn.execute("SELECT inventory_id FROM inventory_batches WHERE id = ?",
                           (r["batch_id"],)).fetchone()
        if row:
            inv_ids.add(row["inventory_id"])
    conn.execute("DELETE FROM sale_lot_consumption WHERE sale_id = ?", (sale_id,))
    for inv_id in inv_ids:
        _recompute_inventory_from_batches(conn, inv_id)
    return True
```

Then in `delete_sale`, replace the quantity-restore block with:

```python
    if sale and sale["inventory_id"] and (sale["status"] or "completed") == "completed":
        # Exact restore when we know the lots; otherwise the legacy behaviour,
        # which leaves quantity and lots out of step but is the best available
        # for a sale recorded before the ledger existed.
        if not _restore_sale_lots(conn, sale_id):
            conn.execute(
                "UPDATE inventory SET quantity = quantity + ?, updated_at = ? WHERE id = ?",
                (sale["quantity_sold"], _now(), sale["inventory_id"]),
            )
```

- [ ] **Step 7: Run the tests**

Run: `python -m pytest tests/test_fifo_reversal.py -q` → 6 passed.

- [ ] **Step 8: Full suite**

Run: `python -m pytest -q` → 805 passed. `_consume_fifo_batches` changed shape,
so any other caller or test touching it must be updated — if a pre-existing test
fails, report it rather than editing it to suit.

- [ ] **Step 9: Commit**

```bash
git add database.py tests/test_fifo_reversal.py
git commit -m "fix: reverse a sale into the lots it actually consumed

sales keeps only a blended cost_price, so nothing recorded which FIFO lots a
sale drew from and delete_sale could only restore inventory.quantity -- every
delete drifted quantity and lots apart permanently. sale_lot_consumption
records the draw and reversal restores it exactly. Sales predating the table
fall back to the old behaviour rather than inventing a lot."
```

---

### Task 2: Python fee model (fallback only)

**Files:**
- Create: `ebay_fees.py`
- Test: `tests/test_ebay_fees.py` (create)

- [ ] **Step 1: Write the failing tests**

```python
"""The AU fee model in Python, used only when eBay does not report real fees.

The authoritative engine is in app.js and runs on every keystroke in the sale
modal; duplicating it is a deliberate trade against a round trip per character.
The parity test is what stops the two drifting -- which is exactly how the
Sales-card bug happened, where the card omitted fees that every other figure
subtracted.
"""
import pathlib
import re

import ebay_fees

JS = (pathlib.Path(__file__).resolve().parent.parent
      / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_basic_sale():
    # 0.30 fixed + 13.4% of 100.00
    assert ebay_fees.calculate(100.0) == 13.70


def test_the_high_band_applies_above_4000():
    # 0.30 + 13.4% of 4000 + 2.5% of the excess
    got = ebay_fees.calculate(5000.0)
    assert got == round(0.30 + 4000 * 0.134 + 1000 * 0.025, 2)


def test_a_promoted_listing_adds_gst_on_top_of_the_ad_rate():
    """The ad rate is GST-EXCLUSIVE, unlike the final value fee."""
    base = ebay_fees.calculate(100.0)
    promoted = ebay_fees.calculate(100.0, ad_rate=0.03)
    assert round(promoted - base, 2) == round(100.0 * 0.03 * 1.10, 2)


def test_shipping_is_part_of_the_fee_base():
    """eBay charges its cut on what the buyer paid, postage included."""
    assert ebay_fees.calculate(100.0, shipping=10.0) == ebay_fees.calculate(110.0)


def test_python_and_js_agree_on_the_constants():
    """Drift between the two implementations must fail the build."""
    for name, value in (("EBAY_FIXED_FEE", ebay_fees.FIXED_FEE),
                        ("EBAY_BAND", ebay_fees.BAND),
                        ("EBAY_RATE_LOW", ebay_fees.RATE_LOW),
                        ("EBAY_RATE_HIGH", ebay_fees.RATE_HIGH),
                        ("EBAY_AD_GST", ebay_fees.AD_GST)):
        m = re.search(rf"const {name}\s*=\s*([\d.]+)", JS)
        assert m, f"{name} not found in app.js"
        assert float(m.group(1)) == value, \
            f"{name}: app.js has {m.group(1)}, ebay_fees has {value}"
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_ebay_fees.py -q`
Expected: `ModuleNotFoundError: No module named 'ebay_fees'`.

- [ ] **Step 3: Write the module**

Create `ebay_fees.py`:

```python
"""eBay AU selling fees — the fallback used when an order reports none.

Mirrors the engine in static/js/app.js, which stays authoritative for the sale
modal. tests/test_ebay_fees.py pins the constants in both so they cannot drift.

The ad rate is GST-EXCLUSIVE: promoted listings carry 10% on top, while the
final value fee is already GST-inclusive. Missing that understates every
promoted sale, which a real eBay invoice caught once already.
"""

FIXED_FEE = 0.30    # per order
BAND      = 4000    # band boundary, AUD
RATE_LOW  = 0.134   # to the band
RATE_HIGH = 0.025   # above it
AD_GST    = 0.10    # added to the ad rate only


def calculate(sale_price, shipping=0.0, ad_rate=0.0, fvf_discount=0.0):
    """Total selling fee for one sale, in AUD.

    `sale_price` and `shipping` are what the buyer paid; eBay charges on both.
    `ad_rate` is a fraction (0.03 for 3%). `fvf_discount` discounts the final
    value fee only, as an eBay promo does.
    """
    total = float(sale_price or 0) + float(shipping or 0)
    if total <= 0:
        return 0.0

    if total <= BAND:
        fvf = total * RATE_LOW
    else:
        fvf = BAND * RATE_LOW + (total - BAND) * RATE_HIGH

    discount = min(1.0, max(0.0, float(fvf_discount or 0)))
    fvf -= fvf * discount

    ad_fee = total * float(ad_rate or 0) * (1 + AD_GST)
    return round(FIXED_FEE + fvf + ad_fee, 2)
```

- [ ] **Step 4: Run the tests**

Run: `python -m pytest tests/test_ebay_fees.py -q` → 5 passed.

If the parity test fails, the JS constant names differ from those assumed —
read them out of `app.js` and fix the **test's** expected names, never the
values.

- [ ] **Step 5: Full suite**

Run: `python -m pytest -q` → 810 passed.

- [ ] **Step 6: Commit**

```bash
git add ebay_fees.py tests/test_ebay_fees.py
git commit -m "feat: AU eBay fee model in Python as the sync fallback"
```

---

### Task 3: Schema for sync

**Files:**
- Modify: `database.py` — `init_db`
- Test: `tests/test_ebay_sync.py` (create)

- [ ] **Step 1: Write the failing test**

```python
"""Schema and helpers behind eBay order sync."""


def _cols(db, table):
    conn = db.get_conn()
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    conn.close()
    return cols


def test_sales_carries_ebay_identity_and_provenance(db):
    cols = _cols(db, "sales")
    for col in ("source", "ebay_order_id", "ebay_line_item_id", "ebay_listing_id",
                "buyer_state", "buyer_postcode", "fees_estimated", "provisional",
                "tracking_number", "carrier"):
        assert col in cols, f"sales is missing {col}"


def test_a_line_item_cannot_be_recorded_twice(db):
    import sqlite3
    conn = db.get_conn()
    for _ in range(2):
        try:
            conn.execute(
                "INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price, "
                "sale_date, ebay_order_id, ebay_line_item_id) VALUES ('P',1,10,5,'2026-09-01','O-1','L-1')")
        except sqlite3.IntegrityError:
            conn.close()
            return
    conn.close()
    raise AssertionError("duplicate eBay line item was accepted")


def test_manual_sales_are_not_constrained_by_the_ebay_index(db):
    """Two manual sales both have NULL ebay ids and must both be allowed."""
    conn = db.get_conn()
    for _ in range(2):
        conn.execute("INSERT INTO sales (product_name, quantity_sold, sale_price, "
                     "cost_price, sale_date) VALUES ('P',1,10,5,'2026-09-01')")
    conn.commit(); conn.close()


def test_sync_state_and_review_tables_exist(db):
    assert "cursor_modified_at" in _cols(db, "ebay_sync_state")
    assert "payload" in _cols(db, "review_items")
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_ebay_sync.py -q` → failures on missing columns
and `no such table`.

- [ ] **Step 3: Add the schema**

In `init_db()`, with the other migrations:

```python
    for col_def in ("source TEXT DEFAULT 'manual'", "ebay_order_id TEXT",
                    "ebay_line_item_id TEXT", "ebay_listing_id TEXT",
                    "buyer_state TEXT", "buyer_postcode TEXT",
                    "fees_estimated INTEGER DEFAULT 0",
                    "provisional INTEGER DEFAULT 0",
                    "tracking_number TEXT", "carrier TEXT"):
        try:
            c.execute(f"ALTER TABLE sales ADD COLUMN {col_def}")
        except sqlite3.OperationalError:
            pass    # already migrated

    # Partial index: manual sales leave these NULL and must stay unconstrained.
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_sales_ebay_line "
              "ON sales(ebay_order_id, ebay_line_item_id) "
              "WHERE ebay_order_id IS NOT NULL")

    c.execute("""CREATE TABLE IF NOT EXISTS ebay_sync_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        cursor_modified_at TEXT, last_run_at TEXT,
        last_success_at TEXT, last_error TEXT
    )""")
    c.execute("INSERT OR IGNORE INTO ebay_sync_state (id) VALUES (1)")

    c.execute("""CREATE TABLE IF NOT EXISTS review_items (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL, ref TEXT NOT NULL,
        title TEXT, sku TEXT, listing_id TEXT,
        quantity INTEGER, sale_price REAL,
        payload TEXT, reason TEXT NOT NULL,
        status TEXT DEFAULT 'open', created_at TEXT
    )""")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_review_items_ref "
              "ON review_items(source, ref)")
```

- [ ] **Step 4: Run the tests**

Run: `python -m pytest tests/test_ebay_sync.py -q` → 4 passed.

- [ ] **Step 5: Full suite**

Run: `python -m pytest -q` → 814 passed.

- [ ] **Step 6: Commit**

```bash
git add database.py tests/test_ebay_sync.py
git commit -m "feat: schema for eBay order sync"
```

---

# Phase B — Sync core

### Task 4: Delete the broken sync

`/api/ebay/sync` maps orders where the user is the **seller** into the `orders`
(purchases) table. Verified it never ran: 0 eBay rows in `orders`.

**Files:**
- Modify: `app.py` (remove `api_ebay_sync`), `ebay_api.py` (remove `map_order`)

- [ ] **Step 1: Delete `api_ebay_sync`** from `app.py` — the whole
      `@app.route("/api/ebay/sync", methods=["POST"])` function.

- [ ] **Step 2: Delete `map_order`** from `ebay_api.py`, including its
      `# ── Order mapping ──` banner comment.

- [ ] **Step 3: Confirm nothing else referenced them**

Run: `grep -rn "map_order\|api/ebay/sync" --include='*.py' --include='*.js' --include='*.html' . | grep -v node_modules`
Expected: no output. If the JS calls `/api/ebay/sync`, remove that call too and
report it.

- [ ] **Step 4: Full suite**

Run: `python -m pytest -q` → 814 passed.

- [ ] **Step 5: Commit**

```bash
git add app.py ebay_api.py
git commit -m "refactor: delete the eBay sync that recorded sales as purchases

It called Fulfillment getOrders -- orders where the user is the seller -- and
mapped them into the orders table, so sales would have appeared as things
bought. It filtered on creationdate with no cursor. Verified it never ran
against live data: 0 eBay rows in orders, so nothing to clean up."
```

---

### Task 5: Token refresh that fails visibly

**Files:**
- Modify: `app.py` — `_ensure_ebay_token`
- Test: `tests/test_ebay_sync.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_a_missing_expiry_still_refreshes(monkeypatch):
    """An empty token_expiry used to return early and never refresh."""
    import app as mm
    calls = []
    monkeypatch.setattr(mm.ebay_api, "refresh_access_token",
                        lambda *a, **k: calls.append(1) or
                        {"access_token": "new", "expires_in": 7200})
    monkeypatch.setattr(mm, "save_config", lambda cfg: None)
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    out = mm._ensure_ebay_token({"client_id": "c", "client_secret": "s",
                                 "refresh_token": "r", "token_expiry": ""})
    assert calls, "no refresh attempted"
    assert out["access_token"] == "new"


def test_a_failed_refresh_reports_reconnect_instead_of_raising(monkeypatch):
    import app as mm

    def boom(*a, **k):
        raise RuntimeError("invalid_grant")

    monkeypatch.setattr(mm.ebay_api, "refresh_access_token", boom)
    monkeypatch.setattr(mm, "save_config", lambda cfg: None)
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    out = mm._ensure_ebay_token({"client_id": "c", "client_secret": "s",
                                 "refresh_token": "r", "token_expiry": ""})
    assert out.get("needs_reconnect") is True
    assert "invalid_grant" in (out.get("last_auth_error") or "")
```

- [ ] **Step 2: Run to verify they fail.**

Run: `python -m pytest tests/test_ebay_sync.py -q`

- [ ] **Step 3: Rewrite `_ensure_ebay_token`**

```python
def _ensure_ebay_token(ebay):
    """Refresh the access token when it is missing, expired, or nearly so.

    A refresh token is scope-bound and can be revoked; when that happens the
    only fix is the user reconnecting. Say so on the dict instead of raising, so
    a background sync degrades into a visible "reconnect" state rather than a
    500 nobody sees.
    """
    from datetime import timedelta
    expiry = ebay.get("token_expiry", "")
    due = True
    if expiry:
        exp_dt = datetime.fromisoformat(expiry)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        due = exp_dt <= datetime.now(timezone.utc) + timedelta(minutes=5)
    if not due or not ebay.get("refresh_token"):
        return ebay

    try:
        tokens = ebay_api.refresh_access_token(
            ebay["client_id"], ebay["client_secret"],
            ebay["refresh_token"], ebay.get("environment", "sandbox"),
        )
    except Exception as e:                       # noqa: BLE001 - surfaced to the UI
        ebay["needs_reconnect"] = True
        ebay["last_auth_error"] = str(e)
        cfg = load_config(); cfg["ebay"] = ebay; save_config(cfg)
        return ebay

    ebay["access_token"] = tokens["access_token"]
    if "refresh_token" in tokens:
        ebay["refresh_token"] = tokens["refresh_token"]
    ebay["token_expiry"] = (
        datetime.now(timezone.utc) + timedelta(seconds=tokens.get("expires_in", 7200))
    ).isoformat()
    ebay["needs_reconnect"] = False
    ebay["last_auth_error"] = ""
    cfg = load_config(); cfg["ebay"] = ebay; save_config(cfg)
    return ebay
```

- [ ] **Step 4: Run the tests** → 6 passed in that file.
- [ ] **Step 5: Full suite** → 816 passed.
- [ ] **Step 6: Commit**

```bash
git add app.py tests/test_ebay_sync.py
git commit -m "fix: refresh eBay tokens on a missing expiry, fail into a reconnect state"
```

---

### Task 6: Delta fetch with backoff

**Files:**
- Modify: `ebay_api.py` — replace `get_orders`
- Test: `tests/test_ebay_sync.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_the_delta_filter_uses_lastmodifieddate(monkeypatch):
    import ebay_api
    seen = []

    def fake_get(url, headers):
        seen.append(url)
        return {"orders": []}

    monkeypatch.setattr(ebay_api, "_get", fake_get)
    ebay_api.get_orders("tok", env="sandbox", modified_since="2026-09-01T00:00:00.000Z")
    assert "lastmodifieddate" in seen[0]
    assert "creationdate" not in seen[0]


def test_pagination_follows_every_page(monkeypatch):
    import ebay_api
    pages = [{"orders": [{"orderId": str(i)} for i in range(50)]}, {"orders": [{"orderId": "x"}]}]
    monkeypatch.setattr(ebay_api, "_get", lambda url, headers: pages.pop(0))
    out = ebay_api.get_orders("tok", modified_since="2026-09-01T00:00:00.000Z")
    assert len(out) == 51


def test_a_rate_limit_is_retried_then_gives_up(monkeypatch):
    import ebay_api
    attempts = []

    def always_429(url, headers):
        attempts.append(1)
        raise ebay_api.EbayRateLimited("429")

    monkeypatch.setattr(ebay_api, "_get", always_429)
    monkeypatch.setattr(ebay_api.time, "sleep", lambda s: None)   # no real waiting
    try:
        ebay_api.get_orders("tok", modified_since="2026-09-01T00:00:00.000Z")
    except ebay_api.EbayRateLimited:
        assert len(attempts) == 5, f"expected 5 attempts, got {len(attempts)}"
        return
    raise AssertionError("a permanent 429 should surface, not return empty")
```

- [ ] **Step 2: Run to verify they fail.**

- [ ] **Step 3: Replace `get_orders`**

In `ebay_api.py`, add `import time` at the top if absent, then:

```python
class EbayRateLimited(RuntimeError):
    """eBay asked us to slow down, or is briefly unavailable."""


_MAX_ATTEMPTS = 5


def get_orders(access_token, env="sandbox", modified_since=None, days_back=30):
    """Sold orders modified since `modified_since` (ISO-8601 Z), paginated.

    Delta on lastmodifieddate, not creationdate: an order's fulfilment,
    cancellation or refund changes it long after it was created, and those are
    exactly the transitions sync exists to notice.

    Raises EbayRateLimited after exhausting backoff. The caller must NOT advance
    its cursor on that, or the unread window is skipped forever.
    """
    urls = _urls(env)
    if not modified_since:
        modified_since = (datetime.now(timezone.utc)
                          - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    all_orders, limit, offset = [], 50, 0
    while True:
        qs = urllib.parse.urlencode({
            "filter": f"lastmodifieddate:[{modified_since}..]",
            "limit":  limit,
            "offset": offset,
        })
        headers = {"Authorization": f"Bearer {access_token}",
                   "Content-Type": "application/json"}
        for attempt in range(_MAX_ATTEMPTS):
            try:
                data = _get(f"{urls['orders']}?{qs}", headers)
                break
            except EbayRateLimited:
                if attempt == _MAX_ATTEMPTS - 1:
                    raise
                time.sleep(2 ** attempt)
        batch = data.get("orders", [])
        all_orders.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return all_orders
```

And in `_get`, translate the retryable statuses:

```python
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            raise EbayRateLimited(f"eBay {e.code}")
        raise
```

Place that branch before any existing generic error handling in `_get`; keep the
existing behaviour for other statuses.

- [ ] **Step 4: Run the tests** → 9 passed in that file.
- [ ] **Step 5: Full suite** → 819 passed.
- [ ] **Step 6: Commit**

```bash
git add ebay_api.py tests/test_ebay_sync.py
git commit -m "feat: eBay delta fetch on lastmodifieddate with backoff"
```

---

### Task 7: Map, match, and record

**Files:**
- Create: `ebay_sync.py`, `tests/fixtures/ebay/single_shipped.json`,
  `tests/fixtures/ebay/multi_unshipped.json`
- Modify: `database.py` — `add_review_item`, `get_review_items`, sync-state accessors
- Test: `tests/test_ebay_sync.py`

- [ ] **Step 1: Write the fixtures**

The spec asks for six cases. `single_shipped` doubles as the **promoted listing
fees** case — its `marketplaceFees` carries both a `FINAL_VALUE_FEE` and an
`AD_FEE`, which is what a promoted sale looks like. The other four arrive in
Tasks 8 and 9.

`tests/fixtures/ebay/single_shipped.json` — one shipped line item, real eBay
shape, all personal details fabricated:

```json
{
  "orderId": "12-34567-89012",
  "creationDate": "2026-08-20T04:11:02.000Z",
  "lastModifiedDate": "2026-08-22T09:30:00.000Z",
  "orderFulfillmentStatus": "FULFILLED",
  "orderPaymentStatus": "PAID",
  "cancelStatus": {"cancelState": "NONE_REQUESTED"},
  "pricingSummary": {
    "priceSubtotal": {"value": "120.00", "currency": "AUD"},
    "deliveryCost": {"value": "12.00", "currency": "AUD"},
    "total": {"value": "132.00", "currency": "AUD"}
  },
  "fulfillmentStartInstructions": [{
    "shippingStep": {
      "shipTo": {"contactAddress": {"stateOrProvince": "VIC", "postalCode": "3000"}}
    }
  }],
  "fulfillmentHrefs": ["https://api.ebay.com/sell/fulfillment/v1/order/12-34567-89012/shipping_fulfillment/1"],
  "lineItems": [{
    "lineItemId": "1000000001",
    "legacyItemId": "225000000001",
    "sku": "PKMN-ETB-30TH",
    "title": "Pokemon TCG 30th Celebration Elite Trainer Box",
    "quantity": 1,
    "lineItemCost": {"value": "120.00", "currency": "AUD"},
    "deliveryCost": {"shippingCost": {"value": "12.00", "currency": "AUD"}},
    "lineItemFulfillmentStatus": "FULFILLED",
    "ebayCollectAndRemitTaxes": [],
    "marketplaceFees": [
      {"feeType": "FINAL_VALUE_FEE", "amount": {"value": "17.99", "currency": "AUD"}},
      {"feeType": "AD_FEE", "amount": {"value": "4.29", "currency": "AUD"}}
    ]
  }]
}
```

`tests/fixtures/ebay/multi_unshipped.json` — two line items, nothing shipped, no
`marketplaceFees` (so the Python model is exercised):

```json
{
  "orderId": "12-34567-89013",
  "creationDate": "2026-08-28T01:00:00.000Z",
  "lastModifiedDate": "2026-08-28T01:00:00.000Z",
  "orderFulfillmentStatus": "NOT_STARTED",
  "orderPaymentStatus": "PAID",
  "cancelStatus": {"cancelState": "NONE_REQUESTED"},
  "pricingSummary": {
    "priceSubtotal": {"value": "80.00", "currency": "AUD"},
    "deliveryCost": {"value": "0.00", "currency": "AUD"},
    "total": {"value": "80.00", "currency": "AUD"}
  },
  "fulfillmentStartInstructions": [{
    "shippingStep": {
      "shipTo": {"contactAddress": {"stateOrProvince": "NSW", "postalCode": "2000"}}
    }
  }],
  "lineItems": [
    {"lineItemId": "2000000001", "legacyItemId": "225000000002",
     "sku": "OP-17-BOOSTER", "title": "One Piece OP-17 Booster",
     "quantity": 2, "lineItemCost": {"value": "50.00", "currency": "AUD"},
     "lineItemFulfillmentStatus": "NOT_STARTED"},
    {"lineItemId": "2000000002", "legacyItemId": "225000000003",
     "sku": "UNKNOWN-SKU-XYZ", "title": "Something Not In Inventory",
     "quantity": 1, "lineItemCost": {"value": "30.00", "currency": "AUD"},
     "lineItemFulfillmentStatus": "NOT_STARTED"}
  ]
}
```

- [ ] **Step 2: Write the failing tests**

```python
import json, pathlib
FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "ebay"


def _fixture(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def _inv(db, name, sku=None, qty=10, cost=10.0):
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, sku, quantity, cost_price, sale_price) "
                 "VALUES (?,?,0,0,0)", (name, sku))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db._insert_inventory_batch(conn, inv_id, qty, cost)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


def test_a_shipped_order_becomes_a_completed_sale(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))

    s = db.get_sales()[0]
    assert s["source"] == "ebay"
    assert s["ebay_order_id"] == "12-34567-89012"
    assert s["status"] == "completed"
    assert s["provisional"] == 0
    assert s["sale_price"] * s["quantity_sold"] == 120.00
    assert s["shipping_cost"] is None      # buyer paid postage; ours is unknown
    assert s["fees"] == 22.28              # eBay's own figures: 17.99 + 4.29
    assert s["fees_estimated"] == 0
    assert s["buyer_state"] == "VIC"


def test_real_fees_are_preferred_over_the_model(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert db.get_sales()[0]["fees_estimated"] == 0


def test_the_model_fills_in_when_ebay_reports_no_fees(db):
    import ebay_sync, ebay_fees
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["fees_estimated"] == 1
    assert s["fees"] == ebay_fees.calculate(50.00)


def test_an_unmatched_line_goes_to_review_not_a_guess(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))

    refs = [r["ref"] for r in db.get_review_items()]
    assert "12-34567-89013:2000000002" in refs
    assert not any(s["ebay_line_item_id"] == "2000000002" for s in db.get_sales())


def test_resyncing_updates_and_never_duplicates(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    for _ in range(3):
        ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert len(db.get_sales()) == 1


def test_a_matched_line_consumes_fifo(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 9
    assert db.get_sales()[0]["cost_price"] == 40.0
```

- [ ] **Step 3: Confirm they fail** (`ModuleNotFoundError: ebay_sync`).

- [ ] **Step 4: Add the database helpers**

In `database.py`:

```python
def add_review_item(source, ref, reason, **fields):
    """Queue a line we will not guess at. Idempotent on (source, ref)."""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO review_items (source, ref, title, sku, listing_id, "
        "quantity, sale_price, payload, reason, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,'open',?)",
        (source, ref, fields.get("title"), fields.get("sku"), fields.get("listing_id"),
         fields.get("quantity"), fields.get("sale_price"), fields.get("payload"),
         reason, _now()))
    conn.commit(); conn.close()
    return True


def get_review_items(status="open"):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM review_items WHERE status = ? ORDER BY id DESC",
                        (status,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_ebay_sync_state():
    conn = get_conn()
    row = conn.execute("SELECT * FROM ebay_sync_state WHERE id = 1").fetchone()
    conn.close()
    return dict(row) if row else {}


def set_ebay_sync_state(**fields):
    allowed = ("cursor_modified_at", "last_run_at", "last_success_at", "last_error")
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return False
    conn = get_conn()
    conn.execute(f"UPDATE ebay_sync_state SET {', '.join(f'{k} = ?' for k in sets)} "
                 "WHERE id = 1", list(sets.values()))
    conn.commit(); conn.close()
    return True


def find_inventory_for_ebay(sku=None, listing_id=None, title=None):
    """SKU, then listing id, then exact title. None when not confident.

    Deliberately no fuzzy fallback: a wrong match consumes the wrong cost lot,
    which corrupts both this sale's profit and the remaining stock's basis.
    """
    conn = get_conn()
    try:
        for sql, val in (("SELECT id FROM inventory WHERE sku = ? AND sku IS NOT NULL AND sku != ''", sku),
                         ("SELECT id FROM inventory WHERE ebay_listing_id = ?", listing_id),
                         ("SELECT id FROM inventory WHERE LOWER(TRIM(product_name)) = LOWER(TRIM(?))", title)):
            if not val:
                continue
            try:
                row = conn.execute(sql + " LIMIT 1", (val,)).fetchone()
            except sqlite3.OperationalError:
                continue        # column not present in this schema
            if row:
                return row["id"]
        return None
    finally:
        conn.close()
```

If `inventory` has no `sku` or `ebay_listing_id` column, add them in `init_db`
with the same `try/except OperationalError` pattern as Task 3.

- [ ] **Step 5: Write `ebay_sync.py`**

```python
"""Turn eBay sold orders into Margin Mate sales.

One sale per LINE ITEM, so a multi-line order gets a cost basis per item.
Matching is deliberately strict -- SKU, then listing id, then exact title, then
the review queue. A wrong match consumes the wrong FIFO lot, which corrupts the
sale's profit and the remaining stock's cost basis at the same time.
"""
import json
import logging

import ebay_fees

logger = logging.getLogger("margin_mate.ebay_sync")

_CANCELLED = ("CANCEL_REQUESTED", "CANCEL_CLOSED_FOR_COMMITMENT", "COMPLETED")


def _money(node, *path):
    for key in path:
        node = (node or {}).get(key) or {}
    try:
        return float(node.get("value"))
    except (TypeError, ValueError):
        return None


def _buyer_address(order):
    for f in order.get("fulfillmentStartInstructions") or []:
        addr = ((f.get("shippingStep") or {}).get("shipTo") or {}).get("contactAddress") or {}
        if addr:
            return addr.get("stateOrProvince"), addr.get("postalCode")
    return None, None


def _reported_fees(line):
    """eBay's own fee figures for a line, or None when it reports none."""
    fees = line.get("marketplaceFees")
    if not fees:
        return None
    total = 0.0
    for f in fees:
        v = _money(f, "amount")
        if v:
            total += v
    return round(total, 2) if total else None


def is_shipped(order, line):
    return (line.get("lineItemFulfillmentStatus") == "FULFILLED"
            or order.get("orderFulfillmentStatus") == "FULFILLED"
            or bool(order.get("fulfillmentHrefs")))


def is_cancelled(order):
    return (order.get("cancelStatus") or {}).get("cancelState") in _CANCELLED


def apply_order(db, order):
    """Record or update every line of one eBay order. Returns a small report."""
    order_id = order.get("orderId")
    state, postcode = _buyer_address(order)
    sale_date = (order.get("creationDate") or "")[:10]
    report = {"recorded": 0, "updated": 0, "review": 0, "reversed": 0}

    for line in order.get("lineItems") or []:
        line_id = line.get("lineItemId")
        ref = f"{order_id}:{line_id}"
        qty = int(line.get("quantity") or 1)
        gross = _money(line, "lineItemCost") or 0.0

        if is_cancelled(order):
            if db.reverse_ebay_sale(order_id, line_id):
                report["reversed"] += 1
            continue

        inv_id = db.find_inventory_for_ebay(
            sku=line.get("sku"), listing_id=line.get("legacyItemId"),
            title=line.get("title"))
        if inv_id is None:
            db.add_review_item(
                "ebay", ref, "no confident inventory match",
                title=line.get("title"), sku=line.get("sku"),
                listing_id=line.get("legacyItemId"), quantity=qty,
                sale_price=gross, payload=json.dumps(line))
            report["review"] += 1
            continue

        fees = _reported_fees(line)
        estimated = 0
        if fees is None:
            fees = ebay_fees.calculate(gross)
            estimated = 1

        shipped = is_shipped(order, line)
        created = db.upsert_ebay_sale({
            "ebay_order_id": order_id, "ebay_line_item_id": line_id,
            "ebay_listing_id": line.get("legacyItemId"),
            "inventory_id": inv_id, "product_name": line.get("title"),
            "quantity_sold": qty, "sale_price": gross,
            "sale_date": sale_date, "platform": "eBay", "source": "ebay",
            "fees": fees, "fees_estimated": estimated,
            "buyer_state": state, "buyer_postcode": postcode,
            "status": "completed" if shipped else "presale",
            "provisional": 0 if shipped else 1,
            "order_ref": order_id,
        })
        report["recorded" if created else "updated"] += 1
    return report
```

- [ ] **Step 6: Add `upsert_ebay_sale` and `reverse_ebay_sale` to `database.py`**

```python
_EBAY_SALE_UPDATABLE = ("status", "provisional", "fees", "fees_estimated",
                        "tracking_number", "carrier", "sale_price", "quantity_sold")


def upsert_ebay_sale(data: dict):
    """Create the sale on first sight, update it on every later sync.

    Returns True when created. Cost basis is taken by record_sale exactly as a
    manual sale does, so FIFO behaves identically -- and is NOT re-taken on
    update, or a re-sync would drain stock again.
    """
    conn = get_conn()
    row = conn.execute(
        "SELECT id FROM sales WHERE ebay_order_id = ? AND ebay_line_item_id = ?",
        (data["ebay_order_id"], data["ebay_line_item_id"])).fetchone()
    conn.close()

    if row:
        sets = {k: data[k] for k in _EBAY_SALE_UPDATABLE if k in data}
        if not sets:
            return False
        conn = get_conn()
        conn.execute(f"UPDATE sales SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                     list(sets.values()) + [row["id"]])
        conn.commit(); conn.close()
        return False

    sale_id, err = record_sale({
        "inventory_id": data["inventory_id"],
        "product_name": data.get("product_name"),
        "quantity_sold": data["quantity_sold"],
        "sale_price": data["sale_price"],
        "sale_date": data.get("sale_date"),
        "platform": "eBay",
        "order_ref": data.get("order_ref"),
        "fees": data.get("fees") or 0,
        # shipping_cost deliberately omitted: NULL means "not yet known", while
        # 0 would read as free postage and inflate profit.
        "status": "completed" if data.get("status") == "completed" else "presale",
    })
    if err:
        logger.warning("eBay sale %s not recorded: %s", data["ebay_order_id"], err)
        return False

    extra = {k: data.get(k) for k in
             ("source", "ebay_order_id", "ebay_line_item_id", "ebay_listing_id",
              "buyer_state", "buyer_postcode", "fees_estimated", "provisional")}
    conn = get_conn()
    conn.execute(f"UPDATE sales SET {', '.join(f'{k} = ?' for k in extra)} WHERE id = ?",
                 list(extra.values()) + [sale_id])
    conn.commit(); conn.close()
    return True


def reverse_ebay_sale(ebay_order_id, ebay_line_item_id):
    """Cancellation or refund: undo the sale and return its units to their lots."""
    conn = get_conn()
    row = conn.execute(
        "SELECT id FROM sales WHERE ebay_order_id = ? AND ebay_line_item_id = ?",
        (ebay_order_id, ebay_line_item_id)).fetchone()
    conn.close()
    if not row:
        return False
    delete_sale(row["id"])
    return True
```

`record_sale` must accept `fees`; it already does. Add `import logging` and a
`logger` to `database.py` if absent.

- [ ] **Step 7: Run the tests** → the eBay sync tests pass.
- [ ] **Step 8: Full suite** → report the count.
- [ ] **Step 9: Commit**

```bash
git add ebay_sync.py database.py tests/test_ebay_sync.py tests/fixtures/ebay/
git commit -m "feat: map eBay line items into sales with strict matching"
```

---

# Phase C — Lifecycle

### Task 8: Fulfilment flips a provisional sale

**Files:** modify `ebay_sync.py` / `database.py` as needed; fixtures
`partial_shipment.json`; tests in `tests/test_ebay_sync.py`.

- [ ] **Step 1: Fixture** — `tests/fixtures/ebay/partial_shipment.json`: same
  order id as `multi_unshipped` (`12-34567-89013`), a later `lastModifiedDate`,
  `orderFulfillmentStatus: "IN_PROGRESS"`, line `2000000001` now
  `"lineItemFulfillmentStatus": "FULFILLED"` with a `fulfillmentStartInstructions`
  entry carrying `"trackingNumber": "36CWQ0000001"` and
  `"shippingCarrierCode": "AUSTRALIA_POST"`; line `2000000002` unchanged.

- [ ] **Step 2: Failing tests**

```python
def test_fulfilment_flips_the_sale_out_of_presale(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["status"] == "presale" and s["provisional"] == 1

    ebay_sync.apply_order(db, _fixture("partial_shipment"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["status"] == "completed"
    assert s["provisional"] == 0
    assert s["tracking_number"] == "36CWQ0000001"


def test_shipping_cost_stays_null_until_the_user_fills_it(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    ebay_sync.apply_order(db, _fixture("partial_shipment"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["shipping_cost"] is None, "0 would read as free postage"


def test_a_provisional_sale_does_not_count_as_firm_profit(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    before = db.get_stats()["profit"]
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    assert db.get_stats()["profit"] == before, \
        "an unshipped sale inflated reported profit"
```

- [ ] **Step 3:** Extract tracking in `ebay_sync` (`fulfillmentStartInstructions[]
  .shippingStep.trackingNumber` / `.shippingCarrierCode`) and include
  `tracking_number` / `carrier` in the upsert payload. `_EBAY_SALE_UPDATABLE`
  already carries them.

  For the profit test: `get_stats` counts `status='completed'` only, so a
  `presale` row is already excluded — confirm that, and if it is not, exclude
  `provisional = 1` explicitly in the profit SQL.

- [ ] **Step 4-6:** targeted tests → full suite → commit
  `"feat: flip eBay sales out of presale when fulfilment appears"`.

---

### Task 9: Cancellations and refunds

**Files:** fixtures `cancelled.json`, `refunded.json`; tests.

- [ ] **Step 1: Fixtures** — `cancelled.json`: order `12-34567-89012` with
  `"cancelStatus": {"cancelState": "COMPLETED"}` and a later
  `lastModifiedDate`. `refunded.json`: same order with
  `"orderPaymentStatus": "REFUNDED"` and a `paymentSummary.refunds` entry.

- [ ] **Step 2: Failing tests**

```python
def test_a_cancellation_reverses_the_sale_and_restores_the_lot(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    ebay_sync.apply_order(db, _fixture("cancelled"))

    assert db.get_sales() == []
    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    qty = conn.execute("SELECT quantity FROM inventory WHERE id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 10, "units did not return to the lot"
    assert qty == 10 == remaining, "quantity and lots drifted apart"


def test_a_refund_reverses_the_sale_too(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    ebay_sync.apply_order(db, _fixture("refunded"))
    assert db.get_sales() == []


def test_cancelling_twice_does_not_double_restore(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    ebay_sync.apply_order(db, _fixture("cancelled"))
    ebay_sync.apply_order(db, _fixture("cancelled"))
    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 10, "a second cancellation restored the units again"
```

- [ ] **Step 3:** Extend `is_cancelled` to treat a refunded payment status as a
  reversal too. `reverse_ebay_sale` already returns False when no sale exists,
  which is what makes the double-cancel test pass.

- [ ] **Step 4-6:** targeted tests → full suite → commit
  `"feat: reverse eBay sales on cancellation or refund"`.

---

# Phase D — Wiring and UI

### Task 10: Scheduler, endpoints, settings

**Files:** `app.py`, `templates/index.html`, `static/js/app.js`, `static/js/sw.js`.

- [ ] **Step 1: `run_sync` in `ebay_sync.py`**

```python
def run_sync(db, cfg, fetch=None):
    """One sync pass. `fetch` is injectable so tests never touch the network.

    The cursor advances only on a clean pass: aborting mid-way with it moved
    would skip the unread window forever.
    """
    from datetime import datetime, timedelta, timezone
    ebay = cfg.get("ebay", {})
    state = db.get_ebay_sync_state()
    db.set_ebay_sync_state(last_run_at=datetime.now(timezone.utc).isoformat())

    since = state.get("cursor_modified_at")
    try:
        orders = (fetch or _default_fetch)(ebay, since)
    except Exception as e:                       # noqa: BLE001 - reported to the UI
        db.set_ebay_sync_state(last_error=str(e))
        return {"error": str(e)}

    totals = {"recorded": 0, "updated": 0, "review": 0, "reversed": 0}
    high = since
    for o in orders:
        for k, v in apply_order(db, o).items():
            totals[k] += v
        mod = o.get("lastModifiedDate")
        if mod and (high is None or mod > high):
            high = mod

    if high:
        # Rewind slightly: eBay timestamps are not strictly ordered across
        # writes, and re-reading a few is free where missing one is not.
        cursor = (datetime.fromisoformat(high.replace("Z", "+00:00"))
                  - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        db.set_ebay_sync_state(cursor_modified_at=cursor)
    db.set_ebay_sync_state(last_success_at=datetime.now(timezone.utc).isoformat(),
                           last_error="")
    totals["orders"] = len(orders)
    return totals


def _default_fetch(ebay, since):
    import ebay_api
    return ebay_api.get_orders(ebay["access_token"], ebay.get("environment", "sandbox"),
                               modified_since=since)
```

- [ ] **Step 2: Test that a failure does not move the cursor**

```python
def test_a_failed_fetch_leaves_the_cursor_alone(db):
    import ebay_sync
    db.set_ebay_sync_state(cursor_modified_at="2026-08-01T00:00:00.000Z")

    def boom(ebay, since):
        raise RuntimeError("429")

    out = ebay_sync.run_sync(db, {"ebay": {}}, fetch=boom)
    assert "error" in out
    assert db.get_ebay_sync_state()["cursor_modified_at"] == "2026-08-01T00:00:00.000Z"
```

- [ ] **Step 3: Routes in `app.py`**

```python
@app.route("/api/ebay/sync-now", methods=["POST"])
def api_ebay_sync_now():
    import ebay_sync
    cfg = load_config()
    ebay = _ensure_ebay_token(cfg.get("ebay", {}))
    if ebay.get("needs_reconnect"):
        return jsonify({"error": "eBay needs reconnecting", "needs_reconnect": True}), 401
    if not ebay.get("access_token"):
        return jsonify({"error": "eBay not connected"}), 400
    cfg["ebay"] = ebay
    return jsonify(ebay_sync.run_sync(database, cfg))


@app.route("/api/ebay/sync-status", methods=["GET"])
def api_ebay_sync_status():
    cfg = load_config()
    ebay = cfg.get("ebay", {})
    state = database.get_ebay_sync_state()
    return jsonify({
        "connected": bool(ebay.get("refresh_token")),
        "needs_reconnect": bool(ebay.get("needs_reconnect")),
        "auto": bool(ebay.get("sync_auto")),
        "interval_minutes": int(ebay.get("sync_interval_minutes") or 15),
        "last_success_at": state.get("last_success_at"),
        "last_run_at": state.get("last_run_at"),
        "last_error": state.get("last_error"),
        "review_open": len(database.get_review_items()),
    })
```

- [ ] **Step 4: Scheduled job** — mirror the existing `email_check` /
  `courier_check` pattern (`app.py` ~line 148): remove any existing
  `ebay_sync` job, then add one on `sync_interval_minutes` (default 15) when
  `sync_auto` is set and a refresh token exists.

- [ ] **Step 5: Settings card** in `templates/index.html` beside the existing
  eBay card: connection status, last sync time, open-review count, a **Sync
  now** button, an auto-sync toggle, an interval input, and a **Reconnect eBay**
  call to action shown when `needs_reconnect`. Wire it in `app.js` against
  `/api/ebay/sync-status` and `/api/ebay/sync-now`. Bump `sw.js`.

- [ ] **Step 6-8:** targeted tests → full suite → commit
  `"feat: eBay sync scheduling, endpoints and settings"`.

---

### Task 11: Badges in the sales list

**Files:** `static/js/app.js`, `static/css/style.css`, `static/js/sw.js`.

- [ ] **Step 1:** In `renderSalesList`, add an **eBay** source chip when
  `s.source === "ebay"` and a **Provisional** badge when `s.provisional`. Reuse
  `_platformBadge` for the source chip if it already renders an eBay pill;
  otherwise add `.badge-provisional` to `style.css` in the yellow/warning
  palette.

- [ ] **Step 2:** A provisional sale's profit must read as provisional — show
  the figure with a `~` prefix and the badge, so an unshipped sale is never
  mistaken for settled margin.

- [ ] **Step 3:** Bump `sw.js`, verify in the browser (Sales tab shows the chip
  and badge, no console errors), commit
  `"feat: source and provisional badges on sales"`.

---

## Manual verification

1. **Settings** — Connect eBay, then Sync now. Status shows a last-sync time.
2. **Sales** — synced sales carry an eBay chip; unshipped ones show Provisional
   and a `~` profit, with postage blank rather than `$0.00`.
3. **Reports** — the headline profit must not move when an unshipped sale lands.
4. **Review** — a line with an unknown SKU appears in review rather than
   attaching itself to the wrong product.
5. **Reversal** — cancel a test order on eBay, sync, and confirm the sale
   disappears and the FIFO lot returns to its previous quantity.
