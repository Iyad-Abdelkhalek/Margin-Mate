# EB Games Pre-orders as Orders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Represent each EB Games pre-order as an `orders` row so it appears in Orders under its own section, flows into Presales automatically, and settles balance + stock + presales in one step when delivered.

**Architecture:** Each pre-order keeps its `preorders` row (the money ledger: deposit vs balance, plus the `preorder_payments` history) and gains a linked `orders` row with the new status `preorder`, joined by the existing `preorders.order_id`. Presales needs no new code — `get_presale_candidates` already reads orders. Delivery funnels through one entry point: setting that order to `delivered`.

**Tech Stack:** Python 3.13, Flask, raw sqlite3 (`database.py`), vanilla JS (`static/js/app.js`), pytest.

**Spec:** `docs/superpowers/specs/2026-09-01-ebgames-preorders-as-orders-design.md`

---

## Critical context for the implementer

**Read this before Task 1. Two traps have already cost real data in this repo.**

1. **`_preorder_to_order` returns early when the pre-order already has an
   order.** That guard was added after six spam-clicks created six orders and
   144 units of stock from a 24-unit pre-order. It returns *before*
   `_auto_add_inventory`, so once sync pre-creates the order, calling
   `_preorder_to_order` on arrival will **never land stock**. Arrival must
   instead flip the existing order to `delivered` and let `update_order`'s
   existing `_auto_add_inventory` call do the work. This is why Task 4 rewires
   `update_preorder` rather than adding to `_preorder_to_order`.

2. **Guards must be the write, not a prior read.** `update_preorder` and
   `update_order` both read a status, then write much later. Concurrent
   requests all pass a read-based check. Where this plan adds a transition,
   the condition goes in the `UPDATE ... WHERE` clause and `cur.rowcount` is
   checked.

**Do not** write the release date into `orders.expected_arrival`. That column is
the user's manual override and outranks a courier ETA;
`resolve_expected_arrival` already has a `preorder` source that reads
`preorders.expected_date` by `order_number`.

Run the full suite with `python -m pytest -q` (currently 787 passing).

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `database.py` | All SQLite access | Add `_ensure_preorder_order`, `_settle_preorder_for_order`; modify `sync_ebgames_preorders`, `update_preorder`, `update_order` |
| `static/js/app.js` | Desktop UI | Add `preorder` to the status label map, filter pills, badge map |
| `static/js/sw.js` | Service worker | Version bump so the edited JS is not served from cache |
| `tests/test_ebgames_preorder_orders.py` | New — the whole feature | Create |

---

### Task 1: Pin that a `preorder` order reaches Presales

No production code. `_PRESALE_EXCLUDED_ORDER_STATUS` is only
`("delivered", "cancelled", "refunded")`, so a `preorder` row is already
eligible. This test locks that in before anything else depends on it.

**Files:**
- Test: `tests/test_ebgames_preorder_orders.py` (create)

- [ ] **Step 1: Write the test**

```python
"""EB Games pre-orders represented as orders.

A pre-order is a commitment that becomes stock. Keeping it in its own table
left it invisible to Orders and unreachable from Presales, which is
order-driven -- the one thing you most want to presell could not be presold.
"""
import datetime as dt


def _preorder(db, **kw):
    data = {"product_name": "One Piece - TCG - [OP-19] Booster", "supplier": "EB Games",
            "order_number": "EB-P1", "quantity": 24, "unit_cost": 12.95,
            "amount_paid": 72.0, "expected_date": "2026-11-20", "status": "pending"}
    data.update(kw)
    return db.add_preorder(data)


def _order_row(db, order_number):
    return next((o for o in db.get_orders() if o["order_number"] == order_number), None)


def test_a_preorder_status_order_is_eligible_for_presale(db):
    """The status must not be excluded -- this is what makes Presales work."""
    assert "preorder" not in db._PRESALE_EXCLUDED_ORDER_STATUS
```

- [ ] **Step 2: Run it**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: PASS (1 passed).

- [ ] **Step 3: Commit**

```bash
git add tests/test_ebgames_preorder_orders.py
git commit -m "test: pin that a preorder-status order is presale-eligible"
```

---

### Task 2: Sync creates and links the order

**Files:**
- Modify: `database.py` — add `_ensure_preorder_order` next to `_preorder_to_order`
- Test: `tests/test_ebgames_preorder_orders.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_ebgames_preorder_orders.py`:

```python
def test_sync_creates_a_linked_order(db):
    db.sync_ebgames_preorders([
        {"product_name": "One Piece - TCG - [OP-19] Booster", "order_number": "EB-P2",
         "quantity": 24, "unit_cost": 12.95, "amount_paid": 72.0,
         "expected_date": "2026-11-20"},
    ])
    o = _order_row(db, "EB-P2")
    assert o is not None, "sync did not create an order"
    assert o["status"] == "preorder"
    assert o["merchant"] == "EB Games"
    assert o["quantity"] == 24
    assert o["amount"] == 310.80          # 24 x 12.95, the FULL commitment
    assert o["item_description"] == "One Piece - TCG - [OP-19] Booster"


def test_sync_does_not_write_expected_arrival(db):
    """That column is the user's manual override and outranks a courier ETA."""
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P3", "quantity": 1,
         "unit_cost": 10.0, "expected_date": "2026-11-20"},
    ])
    assert _order_row(db, "EB-P3")["expected_arrival"] is None


def test_repeated_syncs_create_exactly_one_order(db):
    rec = {"product_name": "P", "order_number": "EB-P4", "quantity": 1,
           "unit_cost": 10.0, "expected_date": "2026-11-20"}
    for _ in range(5):
        db.sync_ebgames_preorders([dict(rec)])
    orders = [o for o in db.get_orders() if o["order_number"] == "EB-P4"]
    assert len(orders) == 1, f"{len(orders)} orders from one pre-order"


def test_the_preorder_records_its_order_id(db):
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P5", "quantity": 1, "unit_cost": 10.0},
    ])
    pre = next(p for p in db.get_preorders() if p["order_number"] == "EB-P5")
    assert pre["order_id"] == _order_row(db, "EB-P5")["id"]
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: 4 failed — `test_sync_creates_a_linked_order` fails with
`AssertionError: sync did not create an order`.

- [ ] **Step 3: Add the helper**

In `database.py`, immediately **above** `def _preorder_to_order(`:

```python
def _ensure_preorder_order(conn, preorder: dict):
    """The orders row standing for an OPEN pre-order, created once.

    Status `preorder`, so it shows in Orders as its own section and reaches
    Presales (which reads orders) without landing any stock -- stock only lands
    when the order becomes `delivered`.

    `amount` is the full commitment, not the deposit: _auto_add_inventory
    derives cost per unit from amount / quantity, so a deposit here would cost
    the goods at a fraction of what they really cost.

    Deliberately does NOT set expected_arrival -- that is the user's manual
    override, and resolve_expected_arrival already reads the street date from
    preorders.expected_date by order_number.
    """
    existing = preorder.get("order_id")
    if existing and conn.execute(
        "SELECT 1 FROM orders WHERE id = ?", (existing,)
    ).fetchone():
        return existing

    qty = int(preorder.get("quantity") or 1)
    amount = round(qty * float(preorder.get("unit_cost") or 0), 2)
    cols = ["merchant", "order_number", "status", "item_description",
            "amount", "quantity", "order_date", "notes"]
    vals = ["EB Games", preorder.get("order_number") or "", "preorder",
            preorder.get("product_name"), amount, qty,
            (preorder.get("created_at") or _now())[:10], preorder.get("notes")]
    c = conn.cursor()
    c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES "
              f"({', '.join('?' for _ in cols)})", vals)
    order_id = c.lastrowid
    conn.execute("UPDATE preorders SET order_id = ? WHERE id = ?",
                 (order_id, preorder["id"]))
    return order_id
```

- [ ] **Step 4: Call it from sync**

In `sync_ebgames_preorders`, replace the `created += 1` / `continue` block that
follows the `INSERT INTO preorders` with:

```python
            created += 1
            new_id = c.lastrowid
            row = dict(conn.execute(
                "SELECT * FROM preorders WHERE id = ?", (new_id,)).fetchone())
            _ensure_preorder_order(conn, row)
            continue
```

Then, immediately **before** the `flagged = [...]` line near the end of the
function, add:

```python
    # Existing rows too: a pre-order that predates this feature, or whose order
    # was deleted, still needs one. Idempotent by preorders.order_id.
    for row in conn.execute(
        "SELECT * FROM preorders WHERE supplier = 'EB Games' "
        "AND IFNULL(status, '') != 'arrived'"
    ).fetchall():
        _ensure_preorder_order(conn, dict(row))
```

- [ ] **Step 5: Run the tests**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: PASS (5 passed).

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS, 792 passed.

- [ ] **Step 7: Commit**

```bash
git add database.py tests/test_ebgames_preorder_orders.py
git commit -m "feat: give each EB Games pre-order a linked order row"
```

---

### Task 3: Show it in Orders as its own section

**Files:**
- Modify: `static/js/app.js:279` (label map), `:576` (filter pills), `:1736` area (badge map)
- Modify: `static/js/sw.js` (version bump)

- [ ] **Step 1: Add the label**

`static/js/app.js` line 279 — replace:

```javascript
    const labels = { confirmed:"Confirmed", shipped:"Shipped", delivered:"Delivered", cancelled:"Cancelled", refunded:"Refunded" };
```

with:

```javascript
    const labels = { preorder:"EB Games Pre-order", confirmed:"Confirmed", shipped:"Shipped", delivered:"Delivered", cancelled:"Cancelled", refunded:"Refunded" };
```

- [ ] **Step 2: Add the filter pill**

`static/js/app.js` line 576 — replace:

```javascript
      const statuses  = ["confirmed","shipped","delivered","cancelled","refunded"];
```

with:

```javascript
      const statuses  = ["preorder","confirmed","shipped","delivered","cancelled","refunded"];
```

- [ ] **Step 3: Add the badge**

Find `function _orderBadge(` (the map containing `badge-confirmed`, around line
1700) and add `preorder` as the first entry of its map:

```javascript
      preorder:  ["badge-preorder-pending", "EB Games Pre-order"],
```

`badge-preorder-pending` already exists in `static/css/style.css` — reuse it
rather than adding a class.

- [ ] **Step 4: Bump the service worker**

`static/js/sw.js` line 7 — increment the version number by one, e.g.
`margin-mate-v28` becomes `margin-mate-v29`. Without this the browser serves
the cached `app.js` and none of the above appears.

- [ ] **Step 5: Verify in the app**

Run: `python app.py --browser`, open the printed URL, go to Orders.
Expected: a **EB Games Pre-order** filter pill; clicking it lists the
pre-orders; each card's badge reads "EB Games Pre-order", not "Confirmed".

- [ ] **Step 6: Commit**

```bash
git add static/js/app.js static/js/sw.js
git commit -m "feat: show EB Games pre-orders as their own section in Orders"
```

---

### Task 4: Arrival flips the existing order instead of minting one

**Files:**
- Modify: `database.py` — `update_preorder`'s `transitioning_to_arrived` branch
- Test: `tests/test_ebgames_preorder_orders.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_arrival_reuses_the_synced_order(db):
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P6", "quantity": 2, "unit_cost": 10.0},
    ])
    pid = next(p["id"] for p in db.get_preorders() if p["order_number"] == "EB-P6")
    before = _order_row(db, "EB-P6")["id"]

    db.update_preorder(pid, {"status": "arrived"})

    orders = [o for o in db.get_orders() if o["order_number"] == "EB-P6"]
    assert len(orders) == 1, f"{len(orders)} orders after arrival"
    assert orders[0]["id"] == before, "arrival created a second order"
    assert orders[0]["status"] == "delivered"


def test_arrival_lands_the_stock_at_full_unit_cost(db):
    db.sync_ebgames_preorders([
        {"product_name": "Booster Case", "order_number": "EB-P7",
         "quantity": 24, "unit_cost": 12.95, "amount_paid": 72.0},
    ])
    pid = next(p["id"] for p in db.get_preorders() if p["order_number"] == "EB-P7")
    db.update_preorder(pid, {"status": "arrived"})

    inv = next(i for i in db.get_inventory() if i["product_name"] == "Booster Case")
    assert inv["quantity"] == 24
    assert inv["cost_price"] == 12.95      # full cost, not the 72.00 deposit
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: `test_arrival_lands_the_stock_at_full_unit_cost` fails — no inventory
row, because `_preorder_to_order` returns early on the existing `order_id` and
never reaches `_auto_add_inventory`.

- [ ] **Step 3: Rewire the arrival branch**

In `update_preorder`, replace:

```python
        merged["arrived_at"] = data["arrived_at"]
        order_id = _preorder_to_order(conn, merged)
        if order_id:
            conn.execute("UPDATE preorders SET order_id = ? WHERE id = ?", (order_id, item_id))
```

with:

```python
        merged["arrived_at"] = data["arrived_at"]
        # An open pre-order already has an order (sync makes one). Arrival means
        # that order is delivered -- flip it and let the delivered path land the
        # stock. Calling _preorder_to_order here would return the existing id
        # and skip _auto_add_inventory entirely, so nothing would arrive.
        order_id = merged.get("order_id") or _preorder_to_order(conn, merged)
        if order_id:
            conn.execute("UPDATE preorders SET order_id = ? WHERE id = ?",
                         (order_id, item_id))
            row = conn.execute("SELECT * FROM orders WHERE id = ?",
                               (order_id,)).fetchone()
            if row and (row["status"] or "") != "delivered":
                delivered = dict(row)
                delivered["status"] = "delivered"
                conn.execute(
                    "UPDATE orders SET status = 'delivered', updated_at = ? "
                    "WHERE id = ? AND status != 'delivered'", (_now(), order_id))
                _auto_add_inventory(conn, delivered)
```

- [ ] **Step 4: Run the tests**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: PASS (7 passed).

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS, 794 passed.

- [ ] **Step 6: Commit**

```bash
git add database.py tests/test_ebgames_preorder_orders.py
git commit -m "fix: arrival delivers the pre-order's existing order

_preorder_to_order returns early once a pre-order has an order, which is what
stops spam-clicks duplicating stock -- but it returns before _auto_add_inventory,
so with sync pre-creating the order nothing would ever arrive. Arrival now flips
that order to delivered and lets the delivered path land the goods."
```

---

### Task 5: Delivering the order settles the balance

**Files:**
- Modify: `database.py` — add `_settle_preorder_for_order`, call it from `update_order`
- Test: `tests/test_ebgames_preorder_orders.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_delivering_the_order_settles_the_balance(db):
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P8", "quantity": 24,
         "unit_cost": 12.95, "amount_paid": 72.0},
    ])
    oid = _order_row(db, "EB-P8")["id"]

    db.update_order(oid, {"status": "delivered"})

    pre = next(p for p in db.get_preorders(include_arrived=True)
               if p["order_number"] == "EB-P8")
    assert pre["amount_paid"] == 310.80    # 24 x 12.95, deposit topped up
    assert pre["status"] == "arrived"


def test_settling_is_idempotent(db):
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P9", "quantity": 2,
         "unit_cost": 10.0, "amount_paid": 5.0},
    ])
    oid = _order_row(db, "EB-P9")["id"]
    db.update_order(oid, {"status": "delivered"})
    db.update_order(oid, {"status": "delivered"})

    pre = next(p for p in db.get_preorders(include_arrived=True)
               if p["order_number"] == "EB-P9")
    assert pre["amount_paid"] == 20.0      # not 40.0
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: `test_delivering_the_order_settles_the_balance` fails —
`amount_paid` is still `72.0`.

- [ ] **Step 3: Add the helper**

In `database.py`, immediately **below** `_ensure_preorder_order`:

```python
def _settle_preorder_for_order(conn, order_id):
    """Mark the pre-order behind a delivered order fully paid.

    The balance is settled by SETTING amount_paid to the full cost, never by
    adding to it, so delivering twice cannot bill the goods twice.

    Guarded by `status != 'arrived'` in the WHERE clause rather than a prior
    read: concurrent deliveries would both pass a read-based check.
    """
    row = conn.execute(
        "SELECT id, quantity, unit_cost FROM preorders WHERE order_id = ?",
        (order_id,)).fetchone()
    if not row:
        return False
    total = round(int(row["quantity"] or 1) * float(row["unit_cost"] or 0), 2)
    now = _now()
    cur = conn.execute(
        "UPDATE preorders SET status = 'arrived', amount_paid = ?, "
        "arrived_at = ?, updated_at = ? WHERE id = ? AND IFNULL(status,'') != 'arrived'",
        (total, now, now, row["id"]))
    return cur.rowcount > 0
```

- [ ] **Step 4: Call it on delivery**

In `update_order`, replace:

```python
    if transitioning_to_delivered or resync:
        _auto_add_inventory(conn, merged)
```

with:

```python
    if transitioning_to_delivered or resync:
        _auto_add_inventory(conn, merged)
    if transitioning_to_delivered:
        _settle_preorder_for_order(conn, order_id)
```

- [ ] **Step 5: Run the tests**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: PASS (9 passed).

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS, 796 passed.

- [ ] **Step 7: Commit**

```bash
git add database.py tests/test_ebgames_preorder_orders.py
git commit -m "feat: delivering a pre-order's order settles its balance"
```

---

### Task 6: Delivery fulfils linked presales

**Files:**
- Modify: `database.py` — `update_order`, after `_settle_preorder_for_order`
- Test: `tests/test_ebgames_preorder_orders.py`

- [ ] **Step 1: Write the failing test**

```python
def test_delivering_fulfils_a_presale_against_it(db):
    db.sync_ebgames_preorders([
        {"product_name": "Booster Case", "order_number": "EB-P10",
         "quantity": 24, "unit_cost": 12.95, "amount_paid": 72.0},
    ])
    oid = _order_row(db, "EB-P10")["id"]
    pres = db.add_presale({
        "order_id": oid, "product_name": "Booster Case", "customer": "Buyer",
        "quantity": 2, "sale_price": 40.0, "platform": "eBay",
    })
    assert pres, "presale not created"

    db.update_order(oid, {"status": "delivered"})

    rows = [p for p in db.get_presales() if p["order_id"] == oid]
    assert all(p["status"] == "arrived" for p in rows), "presale left open"
    sales = [s for s in db.get_sales() if s["product_name"] == "Booster Case"]
    assert len(sales) == 1
    assert sales[0]["quantity_sold"] == 2
    assert sales[0]["cost_price"] == 12.95        # FIFO cost, not the deposit
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: fails — the presale is still `presold` and no sale exists.

**Ordering matters, and it is not arbitrary.** `mark_presale_arrived` opens its
own connection, so it cannot join the order's transaction. Settle and land stock
first, fulfil presales last: an interruption then leaves goods in stock and paid
for with a presale still open — visible, and fixed by pressing Fulfil. Fulfilling
first would risk a sale with no cost basis, which cannot be repaired by hand.

- [ ] **Step 3: Fulfil open presales on delivery**

In `update_order`, extend the block from Task 5:

```python
    if transitioning_to_delivered:
        _settle_preorder_for_order(conn, order_id)
        # Presold units are owed the moment the goods land. mark_presale_arrived
        # opens its own connection, so commit first and call it after the close
        # below -- collected here, run there.
        pending_presales = [r["id"] for r in conn.execute(
            "SELECT id FROM presales WHERE order_id = ? AND status = 'presold'",
            (order_id,)).fetchall()]
    else:
        pending_presales = []
```

Then, after `conn.close()` and **before** the `return`:

```python
    for presale_id in pending_presales:
        mark_presale_arrived(presale_id)
```

- [ ] **Step 4: Run the tests**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: PASS (10 passed).

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS, 797 passed.

- [ ] **Step 6: Commit**

```bash
git add database.py tests/test_ebgames_preorder_orders.py
git commit -m "feat: delivering a pre-order fulfils presales against it"
```

---

### Task 7: Pin the accounting

Deposits are cash, not a P&L expense. Expensing a deposit *and* costing the
goods at full price on arrival counts the same money twice. `get_stats` ignores
pre-orders today; this locks that in so nobody "fixes" it later.

**Files:**
- Test: `tests/test_ebgames_preorder_orders.py`

- [ ] **Step 1: Write the tests**

```python
def test_a_deposit_does_not_change_reported_profit(db):
    before = db.get_stats()["profit"]
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P11", "quantity": 24,
         "unit_cost": 12.95, "amount_paid": 72.0},
    ])
    assert db.get_stats()["profit"] == before, \
        "a deposit moved profit; it is cash out, not an expense"


def test_the_commitment_is_visible_as_cash(db):
    db.sync_ebgames_preorders([
        {"product_name": "P", "order_number": "EB-P12", "quantity": 24,
         "unit_cost": 12.95, "amount_paid": 72.0},
    ])
    s = db.get_preorder_stats()
    assert s["total_paid"] == 72.0
```

- [ ] **Step 2: Run them**

Run: `python -m pytest tests/test_ebgames_preorder_orders.py -q`
Expected: PASS (12 passed). If `test_the_commitment_is_visible_as_cash` fails
on a key name, read `get_preorder_stats` (around `database.py:2761`) and use
the key it actually returns — do not change the function.

- [ ] **Step 3: Full suite and push**

Run: `python -m pytest -q`
Expected: PASS, 799 passed.

```bash
git add tests/test_ebgames_preorder_orders.py
git commit -m "test: pin that pre-order deposits are cash, not expense"
git push
```

---

## Manual verification

With the app running (`python app.py --browser`):

1. **Orders** — an "EB Games Pre-order" pill; your 6 open pre-orders appear
   under it, badged "EB Games Pre-order" rather than "Confirmed".
2. **Presales** — verified 2026-09-01: none of the six appear, correctly. The
   nearest release (Mini Case Set, 2026-10-30) is **43** business days out, not
   inside 40 — this plan originally predicted it would appear, which was wrong.
   The mechanism was proven separately: `resolve_expected_arrival` returns
   2026-11-20 with source `preorder` for order 360, i.e. the street date is
   found by `order_number` without `expected_arrival` being touched.
3. **Delivery** — mark one delivered in Orders. Stock lands at full unit cost,
   the pre-order shows fully paid, and any presale against it completes.
4. **Reports** — the headline profit must not move when a deposit is recorded.
