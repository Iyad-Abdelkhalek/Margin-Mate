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
