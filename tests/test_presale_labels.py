"""A presale moves into sales on its own only once its eBay postage is known.

Delivery used to be enough: the F40 order landed on 21 Oct and the buyer9999
presale against it became a sale that afternoon, with no postage and a profit
that read as settled. Now both have to be true: the goods have landed, and a
postage label bought through eBay for the presale's eBay order has synced.
"""
import pytest

EBAY_ORDER = "01-15109-71479"


def _order(db, number="CHP1", status="shipped", qty=2, amount=192.0):
    db.upsert_order_by_uid({"merchant": "Mattel Creations", "order_number": number,
                            "status": status, "item_description": "Ferrari F40",
                            "amount": amount, "quantity": qty, "email_uid": "u-" + number})
    return next(o for o in db.get_orders() if o["order_number"] == number)["id"]


def _presale(db, order_id, ebay_order=EBAY_ORDER, platform="eBay", **kw):
    data = {"order_id": order_id, "product_name": "Ferrari F40", "customer": "buyer9999",
            "quantity": 2, "sale_price": 520.0, "platform": platform, "fees": 87.14,
            "notes": f"eBay {ebay_order}" if ebay_order else None}
    data.update(kw)
    return db.add_presale(data)


def _status(db, presale_id):
    return next(p for p in db.get_presales() if p["id"] == presale_id)["status"]


def test_delivery_without_a_label_leaves_the_presale_waiting(db):
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    assert _status(db, pid) == "presold"
    assert db.get_sales() == []


def test_a_synced_label_moves_a_landed_presale_with_its_postage(db):
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    db.save_label_postage({EBAY_ORDER: 14.35})

    assert db.arrive_presales_with_labels() == [pid]
    assert _status(db, pid) == "arrived"
    sale = db.get_sales()[0]
    assert sale["shipping_cost"] == 14.35
    assert sale["postage_source"] == "ebay_label"
    assert sale["quantity_sold"] == 2


def test_postage_typed_on_the_presale_is_kept(db):
    """The same rule as any sale: what you entered is never overwritten."""
    oid = _order(db)
    _presale(db, oid, shipping_cost=12.0)
    db.update_order(oid, {"status": "delivered"})
    db.save_label_postage({EBAY_ORDER: 14.35})
    db.arrive_presales_with_labels()
    assert db.get_sales()[0]["shipping_cost"] == 12.0


def test_a_label_does_not_move_goods_that_have_not_landed(db):
    """Buying the label early must not mark someone else's parcel delivered."""
    oid = _order(db, status="shipped")
    pid = _presale(db, oid)
    db.save_label_postage({EBAY_ORDER: 14.35})
    assert db.arrive_presales_with_labels() == []
    assert _status(db, pid) == "presold"
    assert next(o for o in db.get_orders() if o["id"] == oid)["status"] == "shipped"


def test_delivery_moves_it_when_the_label_came_first(db):
    oid = _order(db)
    pid = _presale(db, oid)
    db.save_label_postage({EBAY_ORDER: 14.35})
    db.update_order(oid, {"status": "delivered"})
    assert _status(db, pid) == "arrived"
    assert db.get_sales()[0]["shipping_cost"] == 14.35


def test_another_orders_label_moves_nothing(db):
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    db.save_label_postage({"99-99999-99999": 14.35})
    assert db.arrive_presales_with_labels() == []
    assert _status(db, pid) == "presold"


def test_a_voided_label_moves_nothing(db):
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    db.save_label_postage({EBAY_ORDER: 0.0})
    assert db.arrive_presales_with_labels() == []
    assert _status(db, pid) == "presold"


@pytest.mark.parametrize("platform", ["Discord", "Facebook"])
def test_presales_off_ebay_only_move_by_hand(db, platform):
    oid = _order(db)
    pid = _presale(db, oid, ebay_order=None, platform=platform)
    db.update_order(oid, {"status": "delivered"})
    assert db.arrive_presales_with_labels() == []
    assert _status(db, pid) == "presold"
    result, err = db.mark_presale_arrived(pid)       # the Arrived button still works
    assert err is None and _status(db, pid) == "arrived"


def test_one_label_for_two_presales_is_split_by_sale_value(db):
    """One eBay order filled from two supplier orders ships in one parcel."""
    first, second = _order(db, "CHP1"), _order(db, "CHP2")
    a = _presale(db, first, quantity=1, sale_price=300.0)
    b = _presale(db, second, quantity=1, sale_price=100.0)
    db.update_order(first, {"status": "delivered"})
    db.update_order(second, {"status": "delivered"})
    db.save_label_postage({EBAY_ORDER: 20.0})

    assert sorted(db.arrive_presales_with_labels()) == sorted([a, b])
    postage = sorted(s["shipping_cost"] for s in db.get_sales())
    assert postage == [5.0, 15.0]


def test_the_label_sync_moves_waiting_presales(db):
    import ebay_sync
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    cfg = {"ebay": {"granted_scope": __import__("ebay_api").FINANCES_SCOPE}}
    txns = [{"transactionType": "SHIPPING_LABEL", "bookingEntry": "DEBIT",
             "amount": {"value": "14.35"}, "orderId": EBAY_ORDER}]
    result = ebay_sync.sync_label_postage(db, cfg, fetch_labels=lambda *a: txns)
    assert result.get("presales_moved") == 1, result
    assert _status(db, pid) == "arrived"
    assert db.get_sales()[0]["shipping_cost"] == 14.35


# ── Moving on the shipment, before eBay posts the label's charge ─────────────
# eBay posts label charges the morning after (the F40's $12.78 label, bought at
# 5:20 pm, had no charge that evening). The shipment and its EBA... tracking
# number show straight away.

def _shipped(tracking):
    return lambda ebay, oid: ([{"shipmentTrackingNumber": tracking}] if oid == EBAY_ORDER else [])


def test_a_presale_sent_on_an_ebay_label_moves_with_postage_pending(db):
    import ebay_sync
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})

    out = ebay_sync.sync_presale_shipments(db, {"ebay": {}},
                                           fetch_fulfillments=_shipped("EBA00000000201000000002"))
    assert out["moved"] == 1
    assert _status(db, pid) == "arrived"
    sale = db.get_sales()[0]
    assert sale["shipping_cost"] is None and sale["provisional"] == 1


def test_the_charge_then_fills_the_postage_and_settles_it(db):
    import ebay_sync
    oid = _order(db)
    _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    ebay_sync.sync_presale_shipments(db, {"ebay": {}},
                                     fetch_fulfillments=_shipped("EBA00000000201000000002"))
    db.save_label_postage({EBAY_ORDER: 12.78})
    db.apply_label_postage({EBAY_ORDER: 12.78})
    sale = db.get_sales()[0]
    assert sale["shipping_cost"] == 12.78 and sale["provisional"] == 0


def test_tracking_from_a_label_bought_elsewhere_does_not_move_it(db):
    import ebay_sync
    oid = _order(db)
    pid = _presale(db, oid)
    db.update_order(oid, {"status": "delivered"})
    out = ebay_sync.sync_presale_shipments(db, {"ebay": {}},
                                           fetch_fulfillments=_shipped("34NTQ0000001"))
    assert out["moved"] == 0 and _status(db, pid) == "presold"


def test_only_landed_presales_are_asked_about(db):
    """Goods still in transit to you can't have been sent on to the buyer."""
    import ebay_sync
    oid = _order(db, status="shipped")
    _presale(db, oid)
    asked = []
    ebay_sync.sync_presale_shipments(db, {"ebay": {}},
                                     fetch_fulfillments=lambda e, o: asked.append(o) or [])
    assert asked == []


def test_one_order_failing_to_load_does_not_stop_the_rest(db):
    import ebay_sync
    first, second = _order(db, "CHP1"), _order(db, "CHP2")
    _presale(db, first, ebay_order="11-11111-11111")
    pid = _presale(db, second)
    db.update_order(first, {"status": "delivered"})
    db.update_order(second, {"status": "delivered"})

    def fetch(ebay, oid):
        if oid == "11-11111-11111":
            raise RuntimeError("eBay timed out")
        return [{"shipmentTrackingNumber": "EBA0001"}]
    out = ebay_sync.sync_presale_shipments(db, {"ebay": {}}, fetch_fulfillments=fetch)
    assert out["moved"] == 1 and _status(db, pid) == "arrived"
    assert out["errors"] and "timed out" in out["errors"][0]
