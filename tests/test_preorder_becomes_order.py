"""An arrived pre-order becomes a real order.

A pre-order is a commitment; once the goods land it's an order like any other,
so it belongs in Orders with everything else rather than sitting in a separate
list forever. The pre-order row is kept for its payment history but drops out
of the Pre-orders view — the order carries it from here.

The trap this has to avoid is counting the same goods twice: once as a
delivered order and again as an arrived pre-order.
"""
import pytest


def _preorder(db, **kw):
    data = {"product_name": "One Piece - TCG - [OP-17] Booster", "supplier": "EB Games",
            "order_number": "EB-17", "quantity": 4, "unit_cost": 9.95,
            "expected_date": "2026-08-28", "status": "pending"}
    data.update(kw)
    return db.add_preorder(data)


# ── the move ─────────────────────────────────────────────────────────────────

def test_arriving_creates_a_delivered_order(db):
    pid = _preorder(db)
    db.update_preorder(pid, {"status": "arrived"})

    orders = [o for o in db.get_orders() if o["merchant"] == "EB Games"]
    assert len(orders) == 1
    o = orders[0]
    assert o["status"] == "delivered"
    assert o["item_description"] == "One Piece - TCG - [OP-17] Booster"
    assert o["quantity"] == 4
    assert o["amount"] == 39.80                 # 4 x 9.95
    assert o["order_number"] == "EB-17"


def test_it_leaves_the_preorders_tab(db):
    pid = _preorder(db)
    assert pid in [p["id"] for p in db.get_preorders()]
    db.update_preorder(pid, {"status": "arrived"})
    assert pid not in [p["id"] for p in db.get_preorders()]


def test_the_row_is_kept_so_the_payment_history_survives(db):
    """Hidden from the tab, not deleted — deposits are a paper trail."""
    pid = _preorder(db)
    db.add_preorder_payment(pid, 20.0, notes="deposit")
    db.update_preorder(pid, {"status": "arrived"})

    assert pid not in [p["id"] for p in db.get_preorders()]
    kept = [p for p in db.get_preorders(include_arrived=True) if p["id"] == pid]
    assert kept and kept[0]["status"] == "arrived"
    assert db.get_preorder_payments(pid)


def test_the_two_are_linked(db):
    pid = _preorder(db)
    db.update_preorder(pid, {"status": "arrived"})
    row = [p for p in db.get_preorders(include_arrived=True) if p["id"] == pid][0]
    order = next(o for o in db.get_orders() if o["merchant"] == "EB Games")
    assert row["order_id"] == order["id"]


# ── the stock comes with it ──────────────────────────────────────────────────

def test_the_stock_lands_once_and_is_traceable_to_the_order(db):
    pid = _preorder(db)
    db.update_preorder(pid, {"status": "arrived"})

    inv = [i for i in db.get_inventory()
           if i["product_name"] == "One Piece - TCG - [OP-17] Booster"]
    assert len(inv) == 1 and inv[0]["quantity"] == 4

    order = next(o for o in db.get_orders() if o["merchant"] == "EB Games")
    conn = db.get_conn()
    batches = conn.execute(
        "SELECT order_id, quantity_received, cost_per_unit FROM inventory_batches "
        "WHERE inventory_id = ?", (inv[0]["id"],)).fetchall()
    conn.close()
    # the pre-order path used to write a batch with no order behind it
    assert [b["order_id"] for b in batches] == [order["id"]]
    assert batches[0]["quantity_received"] == 4
    assert batches[0]["cost_per_unit"] == 9.95


def test_arriving_twice_does_not_duplicate_anything(db):
    pid = _preorder(db)
    db.update_preorder(pid, {"status": "arrived"})
    db.update_preorder(pid, {"status": "arrived"})

    assert len([o for o in db.get_orders() if o["merchant"] == "EB Games"]) == 1
    inv = [i for i in db.get_inventory()
           if i["product_name"] == "One Piece - TCG - [OP-17] Booster"]
    assert inv[0]["quantity"] == 4


# ── the double count this had to avoid ───────────────────────────────────────

def test_stock_in_counts_the_goods_once_not_twice(db):
    """The month's Stock In sums delivered orders AND arrived pre-orders. Now
    that one becomes the other, counting both would report it twice."""
    pid = _preorder(db)
    db.update_preorder(pid, {"status": "arrived"})
    row = [p for p in db.get_preorders(include_arrived=True) if p["id"] == pid][0]
    y, m = int(row["arrived_at"][:4]), int(row["arrived_at"][5:7])

    linked = db.get_summary(y, m)

    conn = db.get_conn()
    conn.execute("UPDATE preorders SET order_id = NULL WHERE id = ?", (pid,))
    conn.commit()
    conn.close()
    unlinked = db.get_summary(y, m)

    # order_date is the month it was placed, so the order side may land in a
    # different month; either way, dropping the link can only ever inflate.
    assert unlinked["inv_in"] > linked["inv_in"]
    assert round(unlinked["inv_in"] - linked["inv_in"], 2) == 39.80


# ── existing arrivals ────────────────────────────────────────────────────────

def test_pre_existing_arrivals_are_given_an_order_without_re_adding_stock(db):
    """Arrived before this existed: they'd vanish from both tabs otherwise. The
    goods are already in inventory, so only the order is reconstructed."""
    pid = _preorder(db)
    conn = db.get_conn()
    conn.execute("UPDATE preorders SET status = 'arrived', arrived_at = '2026-07-31T00:00:00', "
                 "order_id = NULL WHERE id = ?", (pid,))
    conn.commit()
    conn.close()
    before = {i["product_name"]: i["quantity"] for i in db.get_inventory()}

    db.init_db()                       # runs the backfill

    row = [p for p in db.get_preorders(include_arrived=True) if p["id"] == pid][0]
    assert row["order_id"], "an arrived pre-order must end up with an order"
    assert {i["product_name"]: i["quantity"] for i in db.get_inventory()} == before


def test_the_backfill_does_not_run_twice(db):
    pid = _preorder(db)
    conn = db.get_conn()
    conn.execute("UPDATE preorders SET status = 'arrived', order_id = NULL WHERE id = ?", (pid,))
    conn.commit()
    conn.close()

    db.init_db()
    count = len(db.get_orders())
    db.init_db()
    assert len(db.get_orders()) == count


# ── the presale path arrives the same way ────────────────────────────────────

def test_fulfilling_a_presale_also_moves_its_preorder(db):
    """Otherwise one arrival route leaves a pre-order with no order behind it."""
    pid = _preorder(db)
    sale_id, err = db.record_sale({
        "preorder_id": pid, "product_name": "One Piece - TCG - [OP-17] Booster",
        "quantity_sold": 1, "sale_price": 25.0, "sale_date": "2026-08-01",
        "status": "presale", "platform": "eBay",
    })
    assert err is None

    ok, _ = db.fulfill_presale(sale_id)
    assert ok

    assert pid not in [p["id"] for p in db.get_preorders()]
    row = [p for p in db.get_preorders(include_arrived=True) if p["id"] == pid][0]
    assert row["status"] == "arrived" and row["order_id"]
    assert [o for o in db.get_orders() if o["merchant"] == "EB Games"]


# ── Double-arrival ────────────────────────────────────────────────────────────
# Marking a pre-order arrived was guarded by reading its status and comparing,
# then writing much later. Six rapid clicks put six requests in flight that all
# read "pending" before any of them committed, so every one passed the guard:
# six delivered orders, six FIFO lots, 6x the stock. The guard has to be the
# write itself (UPDATE ... WHERE status != 'arrived'), not a prior read.

def test_preorder_to_order_is_idempotent(db):
    """The helper must not mint a second order for a pre-order that has one."""
    pid = _preorder(db, order_number="EB-IDEM")
    db.update_preorder(pid, {"status": "arrived"})

    conn = db.get_conn()
    row = dict(conn.execute("SELECT * FROM preorders WHERE id = ?", (pid,)).fetchone())
    first = row["order_id"]
    again = db._preorder_to_order(conn, row)
    conn.commit()
    n = conn.execute("SELECT COUNT(*) c FROM orders WHERE order_number = 'EB-IDEM'").fetchone()["c"]
    conn.close()

    assert again == first, "a second conversion minted a new order"
    assert n == 1, f"{n} orders exist for one pre-order"


def test_arriving_twice_does_not_double_the_stock(db):
    pid = _preorder(db, order_number="EB-TWICE", quantity=24)
    db.update_preorder(pid, {"status": "arrived"})
    stock = lambda: next((i["quantity"] for i in db.get_inventory()
                          if i["product_name"] == "One Piece - TCG - [OP-17] Booster"), 0)
    assert stock() == 24

    db.update_preorder(pid, {"status": "arrived"})
    assert stock() == 24, "second arrival added the goods again"
    orders = [o for o in db.get_orders() if o["order_number"] == "EB-TWICE"]
    assert len(orders) == 1, f"{len(orders)} orders for one pre-order"
