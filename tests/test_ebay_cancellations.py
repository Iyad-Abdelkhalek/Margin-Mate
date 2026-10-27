"""A cancelled eBay order is undone wherever its line had got to.

Only a line recorded straight from eBay as a sale used to be undone. On 26 Oct
two cancelled Mega Box orders were still counted: one waiting in the review
queue (buyer6666), asking for a box that wasn't there, and one presale
(buyer88_w) still holding a box from the Topps order of five.
"""
import ebay_sync

ORDER, LINE = "10-15332-77673", "10085878737510"


def _ebay_order(cancel="CANCELED", payment="FULLY_REFUNDED", refunds=1):
    return {"orderId": ORDER, "creationDate": "2026-10-23T07:38:07.000Z",
            "cancelStatus": {"cancelState": cancel}, "orderPaymentStatus": payment,
            "paymentSummary": {"refunds": [{"amount": {"value": "325.0"}}] * refunds},
            "lineItems": [{"lineItemId": LINE, "title": "PRESALE Topps Chrome F1 Mega Box",
                           "quantity": 1, "lineItemCost": {"value": "325.0"}}]}


def _topps(db, qty=5):
    db.upsert_order_by_uid({"merchant": "Topps", "order_number": "US-1", "status": "shipped",
                            "item_description": "Topps Chrome F1 Mega Box", "amount": 600.56,
                            "quantity": qty, "email_uid": "u-topps"})
    return next(o for o in db.get_orders() if o["order_number"] == "US-1")["id"]


def _presale(db, order_id, ebay_order=ORDER, **kw):
    data = {"order_id": order_id, "product_name": "Topps Chrome F1 Mega Box",
            "customer": "buyer6666", "quantity": 1, "sale_price": 325.0,
            "platform": "eBay", "notes": f"eBay {ebay_order}"}
    data.update(kw)
    return db.add_presale(data)


def _presale_row(db, pid):
    return next(p for p in db.get_presales() if p["id"] == pid)


def _open_queue(db):
    conn = db.get_conn()
    rows = [r["ref"] for r in conn.execute(
        "SELECT ref FROM review_items WHERE status = 'open'").fetchall()]
    conn.close()
    return rows


def test_a_cancelled_line_leaves_the_review_queue(db):
    db.add_review_item("ebay", f"{ORDER}:{LINE}", "no confident inventory match",
                       title="PRESALE Topps Chrome F1 Mega Box", quantity=1, sale_price=325.0)
    ebay_sync.apply_order(db, _ebay_order())
    assert _open_queue(db) == []
    assert f"{ORDER}:{LINE}" in db.dismissed_refs()


def test_a_cancelled_presale_frees_the_stock_it_held(db):
    oid = _topps(db)
    pid = _presale(db, oid)
    other = _presale(db, oid, ebay_order="27-15283-79958", customer="buyer7buyer7")

    ebay_sync.apply_order(db, _ebay_order())

    assert _presale_row(db, pid)["status"] == "cancelled"
    assert "cancelled on eBay" in _presale_row(db, pid)["notes"]
    assert _presale_row(db, other)["status"] == "presold"      # someone else's, untouched


def test_a_presale_that_already_became_a_sale_is_undone(db):
    oid = _topps(db, qty=2)
    pid = _presale(db, oid, cost_price=120.0)
    db.update_order(oid, {"status": "delivered"})
    db.mark_presale_arrived(pid)
    assert len(db.get_sales()) == 1
    stock = lambda: next(i for i in db.get_inventory()
                         if i["product_name"] == "Topps Chrome F1 Mega Box")["quantity"]
    assert stock() == 1

    ebay_sync.apply_order(db, _ebay_order())

    assert db.get_sales() == []
    assert stock() == 2                                         # back on the shelf
    row = _presale_row(db, pid)
    assert row["status"] == "cancelled" and row["sale_id"] is None


def test_a_partial_refund_does_not_cancel_the_presale(db):
    """A postage difference or a discount still leaves a sale behind it."""
    oid = _topps(db)
    pid = _presale(db, oid)
    ebay_sync.apply_order(db, _ebay_order(cancel="NONE_REQUESTED", payment="PARTIALLY_REFUNDED"))
    assert _presale_row(db, pid)["status"] == "presold"


def test_a_live_order_is_left_alone(db):
    oid = _topps(db)
    pid = _presale(db, oid)
    db.add_review_item("ebay", f"{ORDER}:{LINE}", "no confident inventory match")
    ebay_sync.apply_order(db, _ebay_order(cancel="NONE_REQUESTED", payment="PAID", refunds=0))
    assert _presale_row(db, pid)["status"] == "presold"
    assert _open_queue(db) == [f"{ORDER}:{LINE}"]


def test_seeing_the_cancellation_again_changes_nothing(db):
    oid = _topps(db)
    pid = _presale(db, oid)
    ebay_sync.apply_order(db, _ebay_order())
    notes = _presale_row(db, pid)["notes"]
    out = ebay_sync.apply_order(db, _ebay_order())
    assert out["reversed"] == 0
    assert _presale_row(db, pid)["notes"] == notes
