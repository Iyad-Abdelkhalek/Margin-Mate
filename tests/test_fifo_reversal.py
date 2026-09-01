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


# ── The presale path consumes FIFO too ────────────────────────────────────────
# mark_presale_arrived inserts its sale row directly rather than going through
# record_sale, so it was draining lots without recording which ones. Reversing
# such a sale would silently fall back to the legacy quantity-only restore --
# the exact drift this ledger exists to stop.

def test_a_presale_arrival_also_records_its_lots(db):
    inv_id = _stocked(db, name="Presold Box")
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO presales (inventory_id, product_name, customer, quantity, "
        "sale_price, status) VALUES (?, 'Presold Box', 'Buyer', 3, 300.0, 'presold')",
        (inv_id,))
    presale_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit(); conn.close()

    result, err = db.mark_presale_arrived(presale_id)
    assert err is None, err

    conn = db.get_conn()
    rows = [(r["quantity"], r["cost_per_unit"]) for r in conn.execute(
        "SELECT quantity, cost_per_unit FROM sale_lot_consumption "
        "WHERE sale_id = ? ORDER BY id", (result["sale_id"],))]
    conn.close()
    assert rows == [(3, 10.0)], "presale arrival drained lots without recording them"
