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
