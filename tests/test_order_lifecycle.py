"""Orders over their life: confirmed, part-cancelled, shipped, delivered, refunded.

Cancellation and stock are per line. One cancelled line out of three must leave
the other two to arrive, and a delivered order stocks each product it held.
"""


def _o(db, uid, status, items=(), number="A1", **kw):
    order = {"merchant": "Kmart", "order_number": number, "status": status,
             "email_uid": uid, **kw}
    return db.save_order_record(order, [dict(i) for i in items])


def _item(name, qty=1, price=10.0, sku=None):
    return {"name": name, "quantity": qty, "unit_price": price, "sku": sku}


def _lines(db, number="A1"):
    conn = db.get_conn()
    rows = conn.execute("SELECT i.name, i.quantity, i.quantity_cancelled FROM order_items i "
                        "JOIN orders o ON o.id = i.order_id WHERE o.order_number = ? "
                        "ORDER BY i.id", (number,)).fetchall()
    conn.close()
    return [(r["name"], r["quantity"], r["quantity_cancelled"]) for r in rows]


def _status(db, number="A1"):
    conn = db.get_conn()
    r = conn.execute("SELECT status, amount_refunded FROM orders WHERE order_number = ?",
                     (number,)).fetchone()
    conn.close()
    return r["status"], r["amount_refunded"]


def test_cancelling_one_line_leaves_the_order_live(db):
    _o(db, "e1", "confirmed", [_item("Pants"), _item("Shirt"), _item("Socks")], amount=30)
    _o(db, "e2", "cancelled", [_item("Shirt")])
    assert _status(db)[0] == "confirmed"
    assert _lines(db) == [("Pants", 1, 0), ("Shirt", 1, 1), ("Socks", 1, 0)]


def test_the_order_is_cancelled_once_nothing_is_left(db):
    _o(db, "e1", "confirmed", [_item("Pants"), _item("Shirt")], amount=20)
    _o(db, "e2", "cancelled", [_item("Shirt")])
    _o(db, "e3", "cancelled", [_item("Pants")])
    assert _status(db)[0] == "cancelled"


def test_a_cancellation_naming_nothing_is_the_whole_order(db):
    _o(db, "e1", "confirmed", [_item("Pants", 2), _item("Shirt")], amount=30)
    _o(db, "e2", "cancelled")
    assert _status(db)[0] == "cancelled"
    assert all(q == c for _, q, c in _lines(db))


def test_cancelling_some_units_of_a_line(db):
    _o(db, "e1", "confirmed", [_item("ETB", 3, 100.0)], amount=300)
    _o(db, "e2", "cancelled", [_item("ETB", 1, 100.0)])
    assert _status(db)[0] == "confirmed"
    assert _lines(db) == [("ETB", 3, 1)]


def test_a_rescan_never_cancels_twice(db):
    _o(db, "e1", "confirmed", [_item("ETB", 3, 100.0)], amount=300)
    _o(db, "e2", "cancelled", [_item("ETB", 1, 100.0)])
    _o(db, "e2", "cancelled", [_item("ETB", 1, 100.0)])
    assert _lines(db) == [("ETB", 3, 1)]


def test_a_later_email_relisting_the_order_keeps_the_cancellation(db):
    _o(db, "e1", "confirmed", [_item("Pants"), _item("Shirt")], amount=20)
    _o(db, "e2", "cancelled", [_item("Shirt")])
    _o(db, "e3", "shipped", [_item("Pants"), _item("Shirt")])
    assert _status(db)[0] == "shipped"
    assert ("Shirt", 1, 1) in _lines(db)


def test_a_truncated_name_still_finds_its_line(db):
    full = "Pokemon Trading Card Game: 30th Celebration Knock Out Collection"
    _o(db, "e1", "confirmed", [_item(full, 5, 20.0)], amount=100)
    _o(db, "e2", "cancelled", [_item(full[:50], 2, 20.0)])
    assert _lines(db) == [(full, 5, 2)]


def test_an_order_first_seen_as_a_cancellation_records_what_went(db):
    _o(db, "e1", "cancelled", [_item("Boosters", 1, 255.55)])
    assert _status(db)[0] == "cancelled"
    assert _lines(db) == [("Boosters", 1, 1)]


def test_a_partial_refund_is_money_not_a_status(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 50.0), _item("B", 1, 50.0)], amount=100)
    _o(db, "e2", "refunded", refund_amount=50.0)
    assert _status(db) == ("confirmed", 50.0)


def test_refunds_that_cover_the_order_make_it_refunded(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 100.0)], amount=100)
    _o(db, "e2", "refunded", refund_amount=60.0)
    _o(db, "e3", "refunded", refund_amount=40.0)
    assert _status(db) == ("refunded", 100.0)


def test_a_refund_after_a_cancellation_keeps_it_cancelled(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 100.0)], amount=100)
    _o(db, "e2", "cancelled")
    _o(db, "e3", "refunded", refund_amount=100.0)
    assert _status(db) == ("cancelled", 100.0)


def test_a_cancelled_order_stays_cancelled(db):
    _o(db, "e1", "confirmed", [_item("A")], amount=10)
    _o(db, "e2", "cancelled")
    _o(db, "e3", "shipped")
    assert _status(db)[0] == "cancelled"


def _stock(db):
    return sorted((r["product_name"], r["quantity"], round(r["cost_price"], 2))
                  for r in db.get_inventory())


def test_a_delivered_order_stocks_each_product(db):
    _o(db, "e1", "confirmed", [_item("DualSense Black", 1, 134.0), _item("DualSense White", 1, 134.0)],
       amount=268.0, item_description="DualSense Black; DualSense White")
    _o(db, "e2", "delivered")
    assert _stock(db) == [("DualSense Black", 1, 134.0), ("DualSense White", 1, 134.0)]


def test_cancelled_units_never_reach_stock(db):
    _o(db, "e1", "confirmed", [_item("ETB", 3, 100.0)], amount=300.0)
    _o(db, "e2", "cancelled", [_item("ETB", 1, 100.0)])
    _o(db, "e3", "delivered")
    assert _stock(db) == [("ETB", 2, 100.0)]


def test_shipping_lands_in_the_cost_of_what_it_carried(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 60.0), _item("B", 2, 20.0)], amount=110.0)
    _o(db, "e2", "delivered")
    # $10 shipping on $100 of goods: every unit costs 10% more than its price.
    assert _stock(db) == [("A", 1, 66.0), ("B", 2, 22.0)]


def test_an_order_without_lines_still_stocks_its_description(db):
    _o(db, "e1", "delivered", amount=50.0, item_description="Mystery Box", quantity=2)
    assert _stock(db) == [("Mystery Box", 2, 25.0)]


def test_a_fully_cancelled_order_stocks_nothing_even_if_marked_delivered(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 10.0)], amount=10.0)
    _o(db, "e2", "cancelled", [_item("A", 1, 10.0)])
    conn = db.get_conn()
    oid = conn.execute("SELECT id FROM orders WHERE order_number='A1'").fetchone()["id"]
    db._auto_add_inventory(conn, {"id": oid, "status": "delivered", "amount": 10.0,
                                  "item_description": "A"})
    conn.commit(); conn.close()
    assert _stock(db) == []


def test_a_partial_dispatch_never_drops_the_other_lines(db):
    """Kmart: "part of your order is on its way", naming two lines of three."""
    _o(db, "e1", "confirmed", [_item("Pants"), _item("Shirt"), _item("Socks")], amount=30)
    _o(db, "e2", "shipped", [_item("Pants"), _item("Shirt")])
    assert [n for n, _, _ in _lines(db)] == ["Pants", "Shirt", "Socks"]


def test_a_dispatch_fills_an_order_that_has_no_lines_yet(db):
    _o(db, "e1", "confirmed", amount=30)
    _o(db, "e2", "shipped", [_item("Pants")])
    assert _lines(db) == [("Pants", 1, 0)]


def test_a_refund_of_unshipped_goods_cancels_those_goods(db):
    """Mattel: AUD 92 back on a $140 order, exactly its two cars, no cancellation."""
    _o(db, "e1", "confirmed", [_item("Porsche 959", 2, 46.0), _item("Skyline", 1, 48.0)], amount=140)
    _o(db, "e2", "refunded", refund_amount=92.0)
    assert _lines(db) == [("Porsche 959", 2, 2), ("Skyline", 1, 0)]
    assert _status(db) == ("confirmed", 92.0)


def test_a_refund_after_its_cancellation_cancels_nothing_more(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 50.0), _item("B", 1, 50.0)], amount=100)
    _o(db, "e2", "cancelled", [_item("A", 1, 50.0)])
    _o(db, "e3", "refunded", refund_amount=50.0)
    assert _lines(db) == [("A", 1, 1), ("B", 1, 0)]


def test_an_ambiguous_refund_is_money_only(db):
    _o(db, "e1", "confirmed", [_item("A", 1, 50.0), _item("B", 1, 50.0)], amount=100)
    _o(db, "e2", "refunded", refund_amount=50.0)
    assert _lines(db) == [("A", 1, 0), ("B", 1, 0)]


def test_a_refund_of_everything_unshipped_cancels_the_order(db):
    _o(db, "e1", "confirmed", [_item("A", 2, 46.0)], amount=92)
    _o(db, "e2", "refunded", refund_amount=92.0)
    assert _status(db)[0] in ("cancelled", "refunded")


def test_a_relisting_without_prices_keeps_the_prices(db):
    """JB's tax invoice re-lists the order with no prices."""
    _o(db, "e1", "confirmed", [_item("ETB", 1, 100.0)], amount=109.99)
    _o(db, "e2", "confirmed", [{"name": "ETB", "quantity": 1, "unit_price": None}])
    conn = db.get_conn()
    price = conn.execute("SELECT unit_price FROM order_items").fetchone()[0]
    conn.close()
    assert price == 100.0


def test_a_couriers_notice_finds_the_one_untracked_order_from_its_sender(db):
    db.save_order_record({"merchant": "Toymate", "order_number": "424739", "status": "confirmed",
                          "email_uid": "t1", "amount": 667.71},
                         [{"name": "Knock Out Collection", "quantity": 24, "unit_price": 26.99}])
    assert db.sole_untracked_order_from("TOYMATE")["order_number"] == "424739"
    assert db.sole_untracked_order_from("Big W") is None


def test_two_untracked_orders_from_one_store_are_never_guessed_between(db):
    for n in ("1", "2"):
        db.save_order_record({"merchant": "Downies Collectables", "order_number": n,
                              "status": "shipped", "email_uid": f"d{n}"}, [])
    assert db.sole_untracked_order_from("Downies Collectables") is None


def test_stock_written_off_leaves_oldest_first_and_books_the_loss(db):
    _o(db, "e1", "delivered", [_item("Tech Sticker", 3, 27.0)], amount=81.0, number="K1")
    inv = db.get_inventory()[0]["id"]
    r = db.write_off_stock(inv, 2, "opened, not sold")
    assert r == {"written_off": 2, "cost": 54.0}
    assert db.get_inventory()[0]["quantity"] == 1
    [e] = db.get_expenses()
    assert e["category"] == "Stock write-off" and e["amount"] == 54.0


def test_a_write_off_cannot_take_more_than_is_there(db):
    import pytest
    _o(db, "e1", "delivered", [_item("A", 1, 10.0)], amount=10.0)
    with pytest.raises(ValueError):
        db.write_off_stock(db.get_inventory()[0]["id"], 2, "x")


def test_rebuilding_fifo_sells_what_arrived_first(db):
    """Two lots dated in the wrong order: the dear one sold first. Rebuilt by
    arrival, the sale takes the cheap lot that had landed first."""
    _o(db, "e1", "delivered", [_item("ETB", 1, 141.57)], amount=141.57, number="AMZ")
    _o(db, "e2", "delivered", [_item("ETB", 1, 100.0)], amount=100.0, number="BIGW")
    inv = db.get_inventory()[0]["id"]
    sale_id, err = db.record_sale({"inventory_id": inv, "quantity_sold": 1, "sale_price": 200.0,
                                   "sale_date": "2026-09-20"})
    assert err is None
    conn = db.get_conn()
    cost = conn.execute("SELECT cost_price FROM sales WHERE id = ?", (sale_id,)).fetchone()[0]
    assert cost == 141.57                       # took the lot recorded first
    # The truth: BIG W's box arrived on the 17th, Amazon's on the 25th.
    conn.execute("UPDATE inventory_batches SET received_at = '2026-09-25' WHERE cost_per_unit > 140")
    conn.execute("UPDATE inventory_batches SET received_at = '2026-09-17' WHERE cost_per_unit = 100")
    conn.commit(); conn.close()
    assert db.rebuild_fifo(inv) == {"sales": 1, "cost_before": 141.57, "cost_after": 100.0}
    assert [(i["quantity"], round(i["cost_price"], 2)) for i in db.get_inventory()] == [(1, 141.57)]


def test_rebuilding_refuses_when_stock_left_some_other_way(db):
    _o(db, "e1", "delivered", [_item("Sticker", 3, 27.0)], amount=81.0)
    inv = db.get_inventory()[0]["id"]
    db.write_off_stock(inv, 1, "opened")
    assert db.rebuild_fifo(inv) is None
