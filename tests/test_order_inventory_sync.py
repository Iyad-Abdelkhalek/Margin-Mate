"""Editing a delivered order must keep the stock it produced in step.

Inventory is an aggregate (weighted average across orders, with FIFO lots), so
correcting it means finding the lot that order created and rebuilding from
there. Where units have already been sold that is not safe — rewriting them
would change the cost basis of completed sales — so the edit is applied to the
order and the caller is warned instead.
"""


def _delivered_order(db, **kw):
    base = {"merchant": "EB Games", "order_number": "A1", "status": "delivered",
            "item_description": "Booster Box", "amount": 200.0, "quantity": 2,
            "email_uid": "u-" + str(kw.get("order_number", "A1"))}
    base.update(kw)
    db.upsert_order_by_uid(base)
    return [o for o in db.get_orders() if o["order_number"] == base["order_number"]][0]["id"]


def _inv(db, name):
    return next((i for i in db.get_inventory() if i["product_name"] == name), None)


def test_editing_quantity_updates_stock(db):
    oid = _delivered_order(db)
    assert _inv(db, "Booster Box")["quantity"] == 2

    db.update_order(oid, {"quantity": 5, "amount": 500.0})
    row = _inv(db, "Booster Box")
    assert row["quantity"] == 5
    assert row["cost_price"] == 100.0          # 500 / 5


def test_editing_amount_updates_cost_basis(db):
    oid = _delivered_order(db)
    assert _inv(db, "Booster Box")["cost_price"] == 100.0

    db.update_order(oid, {"amount": 300.0})    # same qty 2 -> $150 each
    assert _inv(db, "Booster Box")["cost_price"] == 150.0


def test_renaming_moves_the_stock_and_leaves_no_ghost(db):
    oid = _delivered_order(db)
    db.update_order(oid, {"item_description": "Booster Box (Case)"})

    assert _inv(db, "Booster Box (Case)")["quantity"] == 2
    assert _inv(db, "Booster Box") is None     # the old row is not left empty


def test_edit_does_not_double_count(db):
    """The old contribution is reverted before the new one is applied."""
    oid = _delivered_order(db)
    db.update_order(oid, {"quantity": 3, "amount": 300.0})
    db.update_order(oid, {"quantity": 4, "amount": 400.0})
    assert _inv(db, "Booster Box")["quantity"] == 4      # not 2+3+4


def test_other_orders_stock_is_untouched(db):
    """Two orders merge into one product; editing one must not disturb the other."""
    _delivered_order(db, order_number="A1", quantity=2, amount=200.0)
    oid2 = _delivered_order(db, order_number="A2", quantity=3, amount=600.0)
    assert _inv(db, "Booster Box")["quantity"] == 5

    db.update_order(oid2, {"quantity": 1, "amount": 200.0})
    row = _inv(db, "Booster Box")
    assert row["quantity"] == 3                          # 2 from A1 + 1 from A2
    # weighted average of the two remaining lots: (2x100 + 1x200) / 3
    assert round(row["cost_price"], 2) == 133.33


def test_sold_stock_is_protected_and_warns(db):
    oid = _delivered_order(db, quantity=4, amount=100.0)
    inv = _inv(db, "Booster Box")
    db.record_sale({"inventory_id": inv["id"], "product_name": "Booster Box",
                    "quantity_sold": 1, "sale_price": 50, "sale_date": "2026-07-21"})
    before = _inv(db, "Booster Box")["quantity"]

    result = db.update_order(oid, {"quantity": 99})
    assert result["warning"] and "already been sold" in result["warning"]
    assert _inv(db, "Booster Box")["quantity"] == before      # stock untouched
    assert db.get_sales()[0]["cost_price"] == 25.0            # cost basis intact


def test_undoing_a_delivery_removes_the_stock_it_added(db):
    """A delivery email matched to the wrong order (the F40 parcel recorded as
    the R32s) is corrected by setting the order back to shipped; the two units
    it put on the shelf never arrived and must go with it."""
    oid = _delivered_order(db)
    assert _inv(db, "Booster Box")["quantity"] == 2

    result = db.update_order(oid, {"status": "shipped"})
    assert result["warning"] is None
    assert _inv(db, "Booster Box") is None
    order = next(o for o in db.get_orders() if o["id"] == oid)
    assert order["status"] == "shipped"
    assert order["delivered_at"] is None


def test_undoing_a_delivery_keeps_other_orders_stock(db):
    first = _delivered_order(db, order_number="A1")
    _delivered_order(db, order_number="A2", amount=300.0)
    assert _inv(db, "Booster Box")["quantity"] == 4

    db.update_order(first, {"status": "shipped"})
    row = _inv(db, "Booster Box")
    assert row["quantity"] == 2
    assert row["cost_price"] == 150.0             # only the remaining lot's cost


def test_undoing_a_delivery_whose_stock_was_sold_warns_and_keeps_it(db):
    oid = _delivered_order(db)
    inv = _inv(db, "Booster Box")
    db.record_sale({"inventory_id": inv["id"], "product_name": "Booster Box",
                    "quantity_sold": 1, "sale_price": 150, "sale_date": "2026-07-21"})

    result = db.update_order(oid, {"status": "shipped"})
    assert result["warning"] and "already been sold" in result["warning"]
    assert _inv(db, "Booster Box")["quantity"] == 1
    assert db.get_sales()[0]["cost_price"] == 100.0


def test_bulk_undoing_deliveries_removes_their_stock(db):
    oid = _delivered_order(db)
    assert db.bulk_update_order_status([oid], "shipped") == 1
    assert _inv(db, "Booster Box") is None
    order = next(o for o in db.get_orders() if o["id"] == oid)
    assert order["delivered_at"] is None


def test_non_stock_edits_do_not_disturb_inventory(db):
    oid = _delivered_order(db)
    result = db.update_order(oid, {"notes": "left with neighbour",
                                   "tracking_number": "XYZ123"})
    assert result["warning"] is None
    assert _inv(db, "Booster Box")["quantity"] == 2


def test_undelivered_order_edits_create_no_stock(db):
    db.upsert_order_by_uid({"merchant": "EB", "order_number": "C1", "status": "confirmed",
                            "item_description": "Not Here Yet", "amount": 50.0,
                            "quantity": 1, "email_uid": "uc1"})
    oid = [o for o in db.get_orders() if o["order_number"] == "C1"][0]["id"]
    db.update_order(oid, {"quantity": 9})
    assert _inv(db, "Not Here Yet") is None


def test_batches_are_linked_to_their_order(db):
    """Without this link an edit cannot find the stock it needs to correct."""
    import sqlite3
    oid = _delivered_order(db)
    conn = sqlite3.connect(db.DB_PATH)
    linked = conn.execute("SELECT order_id, quantity_received FROM inventory_batches").fetchall()
    conn.close()
    assert linked == [(oid, 2)]


# ── Idempotency ───────────────────────────────────────────────────────────────
# save_order_record's comment ("_auto_add_inventory is idempotent per delivery")
# was an assumption, not a guarantee: nothing checked whether an order had
# already produced a lot, so any second pass over a delivered order stocked it
# twice. The phantom lot then sat in the FIFO queue and got consumed by a later
# sale, silently costing that sale at the wrong price.

def test_stocking_a_delivered_order_twice_does_not_duplicate(db):
    oid = _delivered_order(db, order_number="IDEM1")
    before = _inv(db, "Booster Box")["quantity"]

    # Second pass over the same delivered order — a re-scan, a duplicate
    # delivery email, or the tracker and the parser both landing it.
    conn = db.get_conn()
    order = dict(conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone())
    db._auto_add_inventory(conn, order)
    conn.commit()
    conn.close()

    assert _inv(db, "Booster Box")["quantity"] == before, "stock was added twice"


def test_stocking_twice_creates_no_second_fifo_lot(db):
    oid = _delivered_order(db, order_number="IDEM2", item_description="Elite Trainer Box")

    conn = db.get_conn()
    order = dict(conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone())
    db._auto_add_inventory(conn, order)
    conn.commit()
    lots = conn.execute(
        "SELECT COUNT(*) n FROM inventory_batches WHERE order_id = ?", (oid,)).fetchone()["n"]
    conn.close()

    assert lots == 1, f"order produced {lots} FIFO lots; a phantom lot corrupts FIFO cost basis"
