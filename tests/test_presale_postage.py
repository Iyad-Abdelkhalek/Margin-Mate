"""Postage the buyer paid is revenue, and it has to survive into the ledger.

The app only ever modelled postage as a COST — `shipping_cost`, what it costs us
to post something, subtracted from profit. Money the buyer paid to have it
posted had nowhere to live at all, so it was simply dropped. eBay reports it per
line, and 30 of the 49 lines in the first real sync carried one: on a $1.50 card
with $1.20 postage it is most of the takings.

`shipping_charged` holds it, deliberately as its own figure rather than folded
into the unit price, so the price still matches the listing. These tests pin
that it reaches profit, that what the buyer owes accounts for it, and above all
that it is carried across when a presale becomes a real sale — the same place
the earlier pricing bug survived into the ledger.
"""


def _stocked(db, name="Presold Box", lots=((10, 10.0),)):
    """An inventory item backed by real FIFO lots, as arrival expects."""
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, quantity, cost_price, sale_price) "
                 "VALUES (?, 0, 0, 0)", (name,))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    for qty, cost in lots:
        db._insert_inventory_batch(conn, inv_id, qty, cost)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


def _presale(db, inv_id, **over):
    row = {"inventory_id": inv_id, "product_name": "Presold Box", "customer": "eBay buyer",
           "quantity": 2, "sale_price": 100.0, "cost_price": 10.0,
           "payment_type": "full", "deposit_amount": 200.0, "status": "presold"}
    row.update(over)
    return db.add_presale(row)


def _find(db, pid):
    return next(p for p in db.get_presales() if p["id"] == pid)


def test_postage_the_buyer_paid_counts_towards_profit(db):
    inv_id = _stocked(db)
    pid = _presale(db, inv_id, shipping_charged=23.40, deposit_amount=223.40)
    p = _find(db, pid)
    assert p["total_sale"] == 200.0          # the goods alone
    assert p["total_received"] == 223.40     # what actually came in
    assert p["profit"] == 203.40             # 223.40 - 20.00 cost


def test_our_own_postage_cost_still_comes_off(db):
    """The two are opposites and must not cancel each other out by accident."""
    inv_id = _stocked(db)
    pid = _presale(db, inv_id, shipping_charged=23.40, shipping_cost=9.10,
                   deposit_amount=223.40)
    assert _find(db, pid)["profit"] == 194.30    # 223.40 - 20.00 - 9.10


def test_a_buyer_who_paid_postage_owes_nothing_further(db):
    inv_id = _stocked(db)
    pid = _presale(db, inv_id, shipping_charged=23.40, deposit_amount=223.40)
    assert _find(db, pid)["owed"] == 0.0


def test_paying_only_for_the_goods_leaves_the_postage_owing(db):
    """The amount owed has to be measured against everything they were charged,
    or a part payment reads as settled."""
    inv_id = _stocked(db)
    pid = _presale(db, inv_id, shipping_charged=23.40, deposit_amount=200.0,
                   payment_type="deposit")
    assert _find(db, pid)["owed"] == 23.40


def test_no_postage_behaves_exactly_as_before(db):
    inv_id = _stocked(db)
    pid = _presale(db, inv_id)
    p = _find(db, pid)
    assert p["total_received"] == p["total_sale"] == 200.0
    assert p["profit"] == 180.0
    assert p["owed"] == 0.0


def test_the_postage_survives_into_the_sale_on_arrival(db):
    """The whole point. mark_presale_arrived writes the sale row directly, so a
    field it does not copy is lost the moment the goods land — which is exactly
    how the earlier pricing error reached the ledger."""
    inv_id = _stocked(db)
    pid = _presale(db, inv_id, shipping_charged=23.40, deposit_amount=223.40)
    result, err = db.mark_presale_arrived(pid)
    assert err is None, err

    conn = db.get_conn()
    row = conn.execute("SELECT sale_price, quantity_sold, shipping_charged FROM sales "
                       "WHERE id = ?", (result["sale_id"],)).fetchone()
    conn.close()
    assert row["shipping_charged"] == 23.40
    assert row["sale_price"] == 100.0, "postage must not be folded into the unit price"


def test_the_arrived_sale_reports_the_same_profit_as_the_presale_did(db):
    """A presale that changes its mind about profit the moment it lands is the
    drift this ledger exists to prevent."""
    inv_id = _stocked(db)
    pid = _presale(db, inv_id, shipping_charged=23.40, deposit_amount=223.40)
    before = _find(db, pid)["profit"]
    result, err = db.mark_presale_arrived(pid)
    assert err is None, err

    conn = db.get_conn()
    row = conn.execute(
        "SELECT (sale_price - cost_price) * quantity_sold + COALESCE(shipping_charged, 0) "
        "- COALESCE(shipping_cost, 0) - COALESCE(fees, 0) AS profit "
        "FROM sales WHERE id = ?", (result["sale_id"],)).fetchone()
    conn.close()
    assert round(row["profit"], 2) == before
