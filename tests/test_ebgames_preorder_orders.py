"""EB Games pre-orders represented as orders.

A pre-order is a commitment that becomes stock. Keeping it in its own table
left it invisible to Orders and unreachable from Presales, which is
order-driven -- the one thing you most want to presell could not be presold.
"""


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


def test_delivering_fulfils_a_presale_once_its_ebay_label_is_known(db):
    """Landing alone no longer moves a presale (see test_presale_labels.py);
    with its eBay label already synced, delivery is the last thing missing."""
    db.sync_ebgames_preorders([
        {"product_name": "Booster Case", "order_number": "EB-P10",
         "quantity": 24, "unit_cost": 12.95, "amount_paid": 72.0},
    ])
    oid = _order_row(db, "EB-P10")["id"]
    pres = db.add_presale({
        "order_id": oid, "product_name": "Booster Case", "customer": "Buyer",
        "quantity": 2, "sale_price": 40.0, "platform": "eBay",
        "notes": "eBay 01-11111-22222",
    })
    assert pres, "presale not created"
    db.save_label_postage({"01-11111-22222": 9.5})

    db.update_order(oid, {"status": "delivered"})

    rows = [p for p in db.get_presales() if p["order_id"] == oid]
    assert all(p["status"] == "arrived" for p in rows), "presale left open"
    sales = [s for s in db.get_sales() if s["product_name"] == "Booster Case"]
    assert len(sales) == 1
    assert sales[0]["quantity_sold"] == 2
    assert sales[0]["cost_price"] == 12.95        # FIFO cost, not the deposit
    assert sales[0]["shipping_cost"] == 9.5       # the label's cost, not a guess


# ── Accounting ────────────────────────────────────────────────────────────────
# Deposits are cash out, not a P&L expense. Expensing a deposit AND costing the
# goods at full price on arrival counts the same money twice -- once as an
# expense, once inside COGS. Cost reaches profit only through FIFO on sale.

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
