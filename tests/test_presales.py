"""Presales: sell an order before the goods exist, then reconcile on arrival.

The section is driven off ORDERS, not inventory — the whole point is to commit
stock that isn't stock yet. Marking a presale arrived has to do two things at
once: land the ordered quantity, and sell the presold part of it. Getting that
half-right is the expensive failure (stock with no sale, or a sale with no cost
basis), so most of what's tested here is that seam.
"""
import datetime as dt

import pytest


TODAY = dt.date(2026, 7, 29)


def _order(db, **kw):
    """An order in the pipeline, addressed by id.

    Uses save_order_record, the path the retailer parsers actually take — it's
    the one that carries estimated_delivery, which is where most real arrival
    dates come from.
    """
    base = {"merchant": "Kmart", "order_number": "K-1", "status": "confirmed",
            "item_description": "30th Celebration Booster Bundle", "amount": 540.0,
            "quantity": 12, "order_date": "2026-07-01",
            "email_uid": "u-" + str(kw.get("order_number", "K-1"))}
    base.update(kw)
    db.save_order_record(base, [])
    return [o for o in db.get_orders() if o["order_number"] == base["order_number"]][0]["id"]


def _presell(db, order_id, **kw):
    data = {"order_id": order_id, "customer": "Riley", "quantity": 2,
            "sale_price": 95.0, "platform": "eBay"}
    data.update(kw)
    return db.add_presale(data)


# ── Where the arrival date comes from ────────────────────────────────────────

def test_the_date_parsed_from_the_order_email_is_used(db):
    oid = _order(db, estimated_delivery="2026-08-20")
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["expected_arrival"] == "2026-08-20"
    assert got["arrival_source"] == "email"


def test_a_courier_eta_beats_the_emailed_estimate(db):
    """Once the parcel is moving the courier knows better than the shop did."""
    oid = _order(db, estimated_delivery="2026-08-20", status="shipped",
                 tracking_number="GPS123")
    db.upsert_tracking_snapshot(oid, {"status": "in_transit",
                                      "estimated_delivery": "2026-08-05"})
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["expected_arrival"] == "2026-08-05" and got["arrival_source"] == "courier"


def test_a_hand_typed_date_beats_everything(db):
    oid = _order(db, estimated_delivery="2026-08-20", status="shipped",
                 tracking_number="GPS123")
    db.upsert_tracking_snapshot(oid, {"status": "in_transit",
                                      "estimated_delivery": "2026-08-05"})
    db.update_order(oid, {"expected_arrival": "2026-08-11"})
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["expected_arrival"] == "2026-08-11" and got["arrival_source"] == "manual"


def test_a_preorder_release_date_fills_in_when_the_email_had_none(db):
    """EB Games orders carry the street date on the preorder, not the email."""
    db.add_preorder({"product_name": "Magnificent Monsters Tuckbox", "supplier": "EB Games",
                     "quantity": 12, "unit_cost": 95.0, "expected_date": "2026-09-03",
                     "order_number": "EB-9"})
    oid = _order(db, order_number="EB-9", merchant="EB Games", estimated_delivery=None)
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["expected_arrival"] == "2026-09-03" and got["arrival_source"] == "preorder"


def test_an_unreadable_date_is_treated_as_absent_not_crashed_on(db):
    oid = _order(db, estimated_delivery="soon-ish", status="shipped", tracking_number="X1")
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["expected_arrival"] is None


# ── Which orders show up ─────────────────────────────────────────────────────

def test_an_order_landing_inside_the_window_appears(db):
    oid = _order(db, estimated_delivery="2026-08-20")     # ~16 business days
    assert oid in [c["id"] for c in db.get_presale_candidates(today=TODAY)]


def test_an_order_too_far_out_is_held_back(db):
    oid = _order(db, estimated_delivery="2026-12-01")
    assert oid not in [c["id"] for c in db.get_presale_candidates(today=TODAY)]


def test_a_shipped_order_appears_even_with_no_date_at_all(db):
    """It's imminent by definition — waiting for a date would hide it."""
    oid = _order(db, status="shipped", tracking_number="GPS999", estimated_delivery=None)
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid]
    assert got and got[0]["expected_arrival"] is None and got[0]["shipped"] is True


def test_an_undated_unshipped_order_is_not_guessed_at(db):
    """An invented date would drive the window and surface the wrong things."""
    oid = _order(db, estimated_delivery=None)
    assert oid not in [c["id"] for c in db.get_presale_candidates(today=TODAY)]


def test_delivered_and_cancelled_orders_drop_out(db):
    delivered = _order(db, order_number="K-D", status="delivered", estimated_delivery="2026-08-20")
    cancelled = _order(db, order_number="K-C", status="cancelled", estimated_delivery="2026-08-20")
    ids = [c["id"] for c in db.get_presale_candidates(today=TODAY)]
    assert delivered not in ids and cancelled not in ids


def test_an_overdue_date_stays_visible_rather_than_vanishing(db):
    oid = _order(db, estimated_delivery="2026-07-10")
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["overdue"] is True and got["business_days_to_arrival"] < 0


# ── Committing units ─────────────────────────────────────────────────────────

def test_presold_units_come_off_the_available_count(db):
    oid = _order(db, estimated_delivery="2026-08-20")     # 12 units
    _presell(db, oid, quantity=5)
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["presold_quantity"] == 5 and got["available_quantity"] == 7


def test_you_cannot_promise_more_than_the_order_brings_in(db):
    oid = _order(db, estimated_delivery="2026-08-20")
    _presell(db, oid, quantity=10)
    try:
        _presell(db, oid, quantity=5, customer="Someone else")
    except ValueError as e:
        assert "2 of 12" in str(e)
        return
    raise AssertionError("overselling an order must be refused")


def test_cost_and_product_are_taken_from_the_order_not_the_client(db):
    oid = _order(db)                                       # $540 / 12 = $45
    pid = _presell(db, oid, cost_price=0, product_name=None)
    row = [p for p in db.get_presales() if p["id"] == pid][0]
    assert row["cost_price"] == 45.0
    assert row["product_name"] == "30th Celebration Booster Bundle"
    assert row["retailer"] == "Kmart"


def test_presetting_touches_neither_inventory_nor_sales(db):
    """There is no stock yet — writing any would invent it."""
    oid = _order(db, estimated_delivery="2026-08-20")
    _presell(db, oid, quantity=3)
    assert db.get_inventory() == [] and db.get_sales() == []


def test_profit_is_after_fees_and_postage(db):
    oid = _order(db)
    pid = _presell(db, oid, quantity=2, sale_price=95.0, fees=25.0, shipping_cost=10.0)
    row = [p for p in db.get_presales() if p["id"] == pid][0]
    # 2 x 95 = 190 sale, 2 x 45 = 90 cost, less 25 fees and 10 postage
    assert row["total_sale"] == 190.0 and row["profit"] == 65.0


# ── Arrival ──────────────────────────────────────────────────────────────────

def test_arrival_lands_the_whole_order_and_sells_only_the_presold_part(db):
    """A 12-unit order presold 5 leaves 7 in stock afterwards."""
    oid = _order(db, estimated_delivery="2026-08-20")
    pid = _presell(db, oid, quantity=5, sale_price=95.0)

    result, err = db.mark_presale_arrived(pid)
    assert err is None

    inv = db.get_inventory()
    assert len(inv) == 1 and inv[0]["quantity"] == 7
    sales = db.get_sales()
    assert len(sales) == 1 and sales[0]["quantity_sold"] == 5
    assert sales[0]["status"] == "completed"
    assert result["quantity"] == 5


def test_the_sale_carries_the_orders_real_cost(db):
    oid = _order(db)                                       # $45 each
    pid = _presell(db, oid, quantity=2, sale_price=95.0)
    db.mark_presale_arrived(pid)
    sale = db.get_sales()[0]
    assert sale["cost_price"] == 45.0
    assert sale["sale_price"] == 95.0


def test_arrival_carries_the_platform_fees_and_postage_onto_the_sale(db):
    oid = _order(db)
    pid = _presell(db, oid, quantity=2, sale_price=95.0, platform="eBay",
                   fees=25.66, shipping_cost=9.40)
    db.mark_presale_arrived(pid)
    sale = db.get_sales()[0]
    assert sale["platform"] == "eBay"
    assert sale["fees"] == 25.66 and sale["shipping_cost"] == 9.40


def test_the_order_becomes_delivered_so_the_stock_is_traceable_to_it(db):
    oid = _order(db)
    pid = _presell(db, oid, quantity=2)
    db.mark_presale_arrived(pid)
    assert db.get_order(oid)["status"] == "delivered"
    conn = db.get_conn()
    batches = conn.execute("SELECT order_id FROM inventory_batches").fetchall()
    conn.close()
    assert [b["order_id"] for b in batches] == [oid]


def test_an_arrived_presale_leaves_the_open_list(db):
    oid = _order(db, estimated_delivery="2026-08-20")
    pid = _presell(db, oid, quantity=2)
    db.mark_presale_arrived(pid)
    assert [p for p in db.get_presales() if p["status"] == "presold"] == []
    row = [p for p in db.get_presales() if p["id"] == pid][0]
    assert row["status"] == "arrived" and row["sale_id"] and row["arrived_at"]


def test_arriving_twice_is_refused(db):
    """Otherwise a double click sells the same units again."""
    oid = _order(db)
    pid = _presell(db, oid, quantity=2)
    db.mark_presale_arrived(pid)
    result, err = db.mark_presale_arrived(pid)
    assert result is None and "already arrived" in err
    assert len(db.get_sales()) == 1


def test_two_presales_on_one_order_both_fulfil_from_the_same_stock(db):
    oid = _order(db)                                       # 12 units at $45
    a = _presell(db, oid, quantity=5, customer="Riley", sale_price=95.0)
    b = _presell(db, oid, quantity=4, customer="Jordan", sale_price=90.0)

    db.mark_presale_arrived(a)
    db.mark_presale_arrived(b)

    inv = db.get_inventory()
    assert len(inv) == 1 and inv[0]["quantity"] == 3       # 12 - 5 - 4
    sales = db.get_sales()
    assert sorted(s["quantity_sold"] for s in sales) == [4, 5]
    assert all(s["cost_price"] == 45.0 for s in sales)     # one batch, one cost


def test_status_cannot_be_flipped_to_arrived_behind_the_fulfilment(db):
    """Flipping the flag alone would leave a fulfilled presale with no sale."""
    oid = _order(db)
    pid = _presell(db, oid, quantity=2)
    try:
        db.set_presale_status(pid, "arrived")
    except ValueError as e:
        assert "mark_presale_arrived" in str(e)
        assert db.get_sales() == []
        return
    raise AssertionError("set_presale_status must not fulfil a presale")


def test_cancelling_a_presale_returns_the_units_to_the_pool(db):
    oid = _order(db, estimated_delivery="2026-08-20")
    pid = _presell(db, oid, quantity=5)
    db.delete_presale(pid)
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["available_quantity"] == 12


# ── Routes ───────────────────────────────────────────────────────────────────

def test_the_arrival_date_can_be_set_from_the_ui(db):
    import app as flask_app
    oid = _order(db, status="shipped", tracking_number="X9", estimated_delivery=None)
    client = flask_app.app.test_client()
    r = client.put(f"/api/orders/{oid}/expected-arrival",
                   json={"expected_arrival": "2026-08-18"})
    assert r.status_code == 200
    assert db.get_order(oid)["expected_arrival"] == "2026-08-18"

    client.put(f"/api/orders/{oid}/expected-arrival", json={"expected_arrival": ""})
    assert db.get_order(oid)["expected_arrival"] is None


def test_the_arrived_route_fulfils(db):
    import app as flask_app
    oid = _order(db)
    pid = _presell(db, oid, quantity=2)
    r = flask_app.app.test_client().post(f"/api/presales/{pid}/arrived", json={})
    assert r.status_code == 200 and r.get_json()["quantity"] == 2
    assert len(db.get_sales()) == 1


def test_overselling_through_the_route_is_a_400(db):
    import app as flask_app
    oid = _order(db, quantity=2)
    client = flask_app.app.test_client()
    client.post("/api/presales", json={"order_id": oid, "customer": "A", "quantity": 2,
                                       "sale_price": 10})
    r = client.post("/api/presales", json={"order_id": oid, "customer": "B", "quantity": 1,
                                           "sale_price": 10})
    assert r.status_code == 400 and "left to presell" in r.get_json()["error"]


def test_the_arrival_date_can_be_set_by_the_caller(db):
    """The server stamps UTC, which is still yesterday for an AU seller in the
    morning — so the browser sends its own local date."""
    oid = _order(db)
    pid = _presell(db, oid, quantity=1)
    db.mark_presale_arrived(pid, sale_date="2026-07-29")
    assert db.get_sales()[0]["sale_date"] == "2026-07-29"


def test_the_ui_sends_a_local_date_not_a_utc_one():
    """Marking arrived is two functions now — the dialog that asks what postage
    cost, and the call that acts on it — so the date logic lives in the second
    one. It is the same invariant: the browser stamps the date, not the server.
    """
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
          ).read_text(encoding="utf-8")
    block = js[js.index("async function _doPresaleArrived"):]
    assert "getTimezoneOffset()" in block[:900]
    assert "sale_date: local" in block[:900]


def test_arrival_asks_what_it_cost_to_post():
    """The goods are in your hands for the first time, so what posting them
    costs is a real number for the first time. A confirm() box had nowhere to
    ask it, which is why the postage stayed unknown forever."""
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
          ).read_text(encoding="utf-8")
    ask = js[js.index("function markPresaleArrived"):js.index("async function _doPresaleArrived")]
    assert 'id="pa-ship"' in ask, "nothing asks for the postage"
    act = js[js.index("async function _doPresaleArrived"):]
    # Blank must reach the server as null, not as a zero that reads as free post
    assert 'raw === "" ? null' in act[:600]
    assert "shipping_cost" in act[:900]


# ── Window sizing and validation (carried over from the old inventory-driven
#    presales tests, which this file replaced) ────────────────────────────────

def test_the_window_counts_business_days_not_calendar_days(db):
    """40 business days is ~56 calendar days — a calendar-day window would pull
    in arrivals two weeks further out than intended."""
    oid = _order(db, estimated_delivery=(TODAY + dt.timedelta(days=50)).isoformat())
    got = [c for c in db.get_presale_candidates(today=TODAY) if c["id"] == oid][0]
    assert got["business_days_to_arrival"] < 50          # weekends skipped
    assert got["calendar_days_to_arrival"] == 50


def test_the_window_is_configurable(db):
    oid = _order(db, estimated_delivery=(TODAY + dt.timedelta(days=42)).isoformat())
    assert oid in [c["id"] for c in db.get_presale_candidates(today=TODAY)]
    tight = {"preferences": {"presale_window_business_days": 5}}
    assert oid not in [c["id"] for c in db.get_presale_candidates(cfg=tight, today=TODAY)]


def test_a_presale_needs_a_customer(db):
    import pytest
    with pytest.raises(ValueError):
        db.add_presale({"quantity": 1})


def test_a_presale_with_no_order_still_totals(db):
    """Entered by hand, with no order behind it — the money still has to add up."""
    db.add_presale({"customer": "Jake", "quantity": 2, "sale_price": 120,
                    "cost_price": 50, "deposit_amount": 40})
    p = db.get_presales()[0]
    assert p["total_sale"] == 240 and p["total_cost"] == 100
    assert p["profit"] == 140
    assert p["owed"] == 200                             # 240 sale less the 40 deposit


def test_a_hand_entered_presale_still_records_a_sale_on_arrival(db):
    """No order and no stock row, so the agreed cost is the cost basis."""
    pid = db.add_presale({"customer": "Jake", "quantity": 2, "sale_price": 120,
                          "cost_price": 50, "product_name": "Loose box"})
    result, err = db.mark_presale_arrived(pid)
    assert err is None
    sale = db.get_sales()[0]
    assert sale["quantity_sold"] == 2 and sale["cost_price"] == 50.0
    assert sale["product_name"] == "Loose box" and sale["status"] == "completed"


# ── Bundles: several items, one customer, one price ─────────────────────────

def _bundle(db, **kw):
    """A $65 line and a $20 line — deliberately far apart, so an even split
    would be obviously wrong."""
    a = _order(db, order_number="B-A", item_description="Binder Collection",
               amount=195.0, quantity=3)                     # $65 each
    b = _order(db, order_number="B-B", item_description="Booster Pack",
               amount=100.0, quantity=5)                     # $20 each
    data = {"customer": "Riley", "platform": "eBay", "sale_price": 250.0,
            "lines": [{"order_id": a, "quantity": 1}, {"order_id": b, "quantity": 2}]}
    data.update(kw)
    return a, b, db.add_presale_bundle(data)


def _lines(db, bundle_id):
    return [p for p in db.get_presales() if p.get("bundle_id") == bundle_id]


def test_a_bundle_is_ordinary_presale_rows_sharing_an_id(db):
    """Not a new kind of thing, so arrival, FIFO and profit keep working."""
    _a, _b, res = _bundle(db)
    rows = _lines(db, res["bundle_id"])
    assert len(rows) == 2 and all(r["customer"] == "Riley" for r in rows)
    assert all(r["status"] == "presold" for r in rows)


def test_the_price_is_split_by_cost_not_evenly(db):
    """$65 of cost and $40 of cost sharing $250: an even split would report the
    cheap line as wildly profitable and the dear one as a loss."""
    _a, _b, res = _bundle(db)
    rows = sorted(_lines(db, res["bundle_id"]), key=lambda r: -r["cost_price"])
    dear, cheap = rows
    assert round(dear["sale_price"] * dear["quantity"], 2) == 154.76     # 65/105
    assert round(cheap["sale_price"] * cheap["quantity"], 2) == 95.24    # 40/105
    assert round(sum(r["sale_price"] * r["quantity"] for r in rows), 2) == 250.0


def test_fees_postage_and_deposit_are_split_the_same_way(db):
    _a, _b, res = _bundle(db, fees=33.85, shipping_cost=12.0, deposit_amount=100.0)
    rows = _lines(db, res["bundle_id"])
    assert round(sum(r["fees"] for r in rows), 2) == 33.85
    assert round(sum(r["shipping_cost"] for r in rows), 2) == 12.0
    assert round(sum(r["deposit_amount"] for r in rows), 2) == 100.0


def test_the_split_sums_exactly_even_when_it_does_not_divide(db):
    _a, _b, res = _bundle(db, sale_price=100.0)
    rows = _lines(db, res["bundle_id"])
    assert round(sum(r["sale_price"] * r["quantity"] for r in rows), 2) == 100.0


def test_two_bundle_lines_cannot_jointly_oversell_one_order(db):
    """Each looks fine alone; together they'd promise more than exists."""
    oid = _order(db, quantity=3, amount=300.0)
    with pytest.raises(ValueError, match="left to presell"):
        db.add_presale_bundle({"customer": "Riley", "sale_price": 10,
                               "lines": [{"order_id": oid, "quantity": 2},
                                         {"order_id": oid, "quantity": 2}]})
    assert db.get_presales() == []          # nothing half-written


def test_a_bundle_needs_a_customer_and_at_least_one_line(db):
    with pytest.raises(ValueError):
        db.add_presale_bundle({"customer": "Riley", "lines": []})
    with pytest.raises(ValueError):
        db.add_presale_bundle({"customer": "", "lines": [{"order_id": 1, "quantity": 1}]})


def test_arriving_one_line_fulfils_the_whole_bundle(db):
    """You ship a bundle as one thing; leaving half of it open would
    misrepresent both the stock and what the customer is owed."""
    _a, _b, res = _bundle(db)
    rows = _lines(db, res["bundle_id"])

    result, err = db.mark_presale_arrived(rows[0]["id"])
    assert err is None and result["lines"] == 2

    assert [p for p in db.get_presales() if p["status"] == "presold"] == []
    sales = db.get_sales()
    assert len(sales) == 2
    # each product keeps its own cost basis
    assert sorted(s["cost_price"] for s in sales) == [20.0, 65.0]


def test_each_bundle_line_becomes_its_own_sale_at_its_share(db):
    _a, _b, res = _bundle(db)
    db.mark_presale_arrived(_lines(db, res["bundle_id"])[0]["id"])
    revenue = sum(s["sale_price"] * s["quantity_sold"] for s in db.get_sales())
    assert round(revenue, 2) == 250.0


def test_cancelling_a_bundle_cancels_all_of_it(db):
    """It was sold as one lot for one price — half a bundle owes an amount that
    corresponds to nothing."""
    _a, _b, res = _bundle(db)
    rows = _lines(db, res["bundle_id"])
    db.delete_presale(rows[0]["id"])
    assert db.get_presales() == []


def test_a_single_presale_is_unaffected_by_bundling(db):
    """The one-line path shares the validation now, so it has to still work."""
    oid = _order(db)
    pid = _presell(db, oid, quantity=2, sale_price=95.0)
    row = [p for p in db.get_presales() if p["id"] == pid][0]
    assert row["bundle_id"] is None
    assert row["cost_price"] == 45.0 and row["sale_price"] == 95.0
