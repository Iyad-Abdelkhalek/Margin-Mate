"""What posting a sale cost you, and when that becomes knowable.

Two different numbers live near each other and must never be confused:
`shipping_charged` is what the buyer paid you, which is revenue, and
`shipping_cost` is what posting it cost you, which is not. eBay reports the
first and cannot know the second.

So `shipping_cost` is NULL until someone says otherwise, because 0 reads as free
postage and overstates the profit by the whole amount. The point of this file is
that NULL survives everywhere it should, and stops being NULL exactly when a
person supplies a figure — including a real 0.

For stock already in hand that moment is the sale. For a presale it cannot be:
the goods have not arrived, so they have not been posted, so no such number
exists yet. It arrives with them.
"""
import database
import ebay_sync


def _inv(db, name="Thing", qty=5, cost=10.0):
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO inventory (product_name, quantity, cost_price) VALUES (?, ?, ?)",
        (name, qty, cost))
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def _sale_row(db, sale_id=None):
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM sales WHERE id = COALESCE(?, (SELECT MAX(id) FROM sales))",
                       (sale_id,)).fetchone()
    conn.close()
    return dict(row)


# ── An eBay sale keeps postage unknown until told ────────────────────────────

def test_a_synced_sale_starts_with_postage_unknown(db):
    """eBay knows what the buyer paid. It has no idea what the satchel cost."""
    iid = _inv(db)
    database.upsert_ebay_sale({
        "ebay_order_id": "1-1", "ebay_line_item_id": "L1", "inventory_id": iid,
        "product_name": "Thing", "quantity_sold": 1, "sale_price": 50.0,
        "shipping_charged": 9.95, "sale_date": "2026-08-03", "status": "completed",
    })
    s = _sale_row(db)
    assert s["shipping_cost"] is None, "0 here would read as free postage"
    assert s["shipping_charged"] == 9.95, "what the buyer paid is a different number"


def test_a_seller_who_knows_the_postage_is_believed(db):
    iid = _inv(db)
    database.upsert_ebay_sale({
        "ebay_order_id": "1-1", "ebay_line_item_id": "L1", "inventory_id": iid,
        "product_name": "Thing", "quantity_sold": 1, "sale_price": 50.0,
        "sale_date": "2026-08-03", "status": "completed", "shipping_cost": 12.30,
    })
    assert _sale_row(db)["shipping_cost"] == 12.30


def test_a_free_satchel_is_a_real_zero_not_a_missing_answer(db):
    """The one case where 0 is the truth, and it has to survive the same code
    path that exists to stop 0 being invented."""
    iid = _inv(db)
    database.upsert_ebay_sale({
        "ebay_order_id": "1-1", "ebay_line_item_id": "L1", "inventory_id": iid,
        "product_name": "Thing", "quantity_sold": 1, "sale_price": 50.0,
        "sale_date": "2026-08-03", "status": "completed", "shipping_cost": 0,
    })
    assert _sale_row(db)["shipping_cost"] == 0
    assert _sale_row(db)["shipping_cost"] is not None


def test_postage_can_be_set_on_one_line_of_an_order(db):
    """Matching a queued line re-applies the whole order, so the postage is
    written afterwards against the line's own id."""
    iid = _inv(db)
    for line in ("L1", "L2"):
        database.upsert_ebay_sale({
            "ebay_order_id": "1-1", "ebay_line_item_id": line, "inventory_id": iid,
            "product_name": "Thing", "quantity_sold": 1, "sale_price": 50.0,
            "sale_date": "2026-08-03", "status": "completed",
        })
    assert database.set_ebay_sale_shipping_cost("1-1", "L1", 12.30) == 1

    conn = db.get_conn()
    rows = {r["ebay_line_item_id"]: r["shipping_cost"] for r in
            conn.execute("SELECT ebay_line_item_id, shipping_cost FROM sales")}
    conn.close()
    assert rows["L1"] == 12.30
    # Two items in one parcel are ONE postage charge. Writing it against both
    # would bill the same satchel twice and understate the profit by its value.
    assert rows["L2"] is None


# ── A presale carries the unknown across, and lands with the answer ──────────

def _presale(db, **kw):
    payload = {"product_name": "Thing", "customer": "buyer", "quantity": 1,
               "sale_price": 50.0, "cost_price": 10.0, "status": "presold",
               "platform": "eBay", "shipping_cost": None}
    payload.update(kw)
    return database.add_presale(payload)


def test_arrival_no_longer_invents_a_postage_of_zero(db):
    """The bug: a presale kept postage NULL on purpose, and the moment the goods
    landed it became a confident 0 — free postage on every presale that ever
    settled, with the profit overstated by the whole amount."""
    pid = _presale(db, inventory_id=_inv(db))
    result, err = database.mark_presale_arrived(pid, "2026-08-10")
    assert err is None, err
    assert _sale_row(db, result["sale_id"])["shipping_cost"] is None


def test_the_postage_given_on_arrival_is_the_one_recorded(db):
    pid = _presale(db, inventory_id=_inv(db))
    result, err = database.mark_presale_arrived(pid, "2026-08-10", shipping_cost=14.55)
    assert err is None, err
    assert _sale_row(db, result["sale_id"])["shipping_cost"] == 14.55


def test_a_postage_already_on_the_presale_carries_over(db):
    pid = _presale(db, inventory_id=_inv(db), shipping_cost=9.40)
    result, _ = database.mark_presale_arrived(pid, "2026-08-10")
    assert _sale_row(db, result["sale_id"])["shipping_cost"] == 9.40


def test_what_you_say_on_arrival_beats_what_the_presale_held(db):
    """The presale's figure was a guess made before it shipped; this one was
    read off the receipt."""
    pid = _presale(db, inventory_id=_inv(db), shipping_cost=9.40)
    result, _ = database.mark_presale_arrived(pid, "2026-08-10", shipping_cost=13.20)
    assert _sale_row(db, result["sale_id"])["shipping_cost"] == 13.20


def test_a_free_post_on_arrival_is_kept_as_zero(db):
    pid = _presale(db, inventory_id=_inv(db))
    result, _ = database.mark_presale_arrived(pid, "2026-08-10", shipping_cost=0)
    assert _sale_row(db, result["sale_id"])["shipping_cost"] == 0


# ── Through the routes ───────────────────────────────────────────────────────

def test_blank_postage_from_the_form_stays_unknown(db):
    """An empty input is not a zero, and the route is where the two could be
    confused — "" parses to 0.0 in almost every careless reading."""
    import app as mm
    pid = _presale(db, inventory_id=_inv(db))
    r = mm.app.test_client().post(f"/api/presales/{pid}/arrived",
                                  json={"sale_date": "2026-08-10", "shipping_cost": ""})
    assert r.status_code == 200
    assert _sale_row(db, r.get_json()["sale_id"])["shipping_cost"] is None


def test_a_typed_zero_from_the_form_is_a_real_zero(db):
    import app as mm
    pid = _presale(db, inventory_id=_inv(db))
    r = mm.app.test_client().post(f"/api/presales/{pid}/arrived",
                                  json={"sale_date": "2026-08-10", "shipping_cost": 0})
    assert _sale_row(db, r.get_json()["sale_id"])["shipping_cost"] == 0


def test_matching_a_queued_line_can_record_what_it_cost_to_post(db):
    """The screen this was asked for: stock in hand, already shipped, and the
    postage known at the moment the sale is recorded."""
    iid = _inv(db)
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO review_items (source, ref, title, quantity, sale_price,
                                     status, reason, payload)
           VALUES ('ebay', '1-1:L1', 'Thing', 1, 50.0, 'open', 'no match', '{}')""")
    conn.commit()
    item_id = conn.execute("SELECT MAX(id) FROM review_items").fetchone()[0]
    conn.close()

    order = {"orderId": "1-1", "creationDate": "2026-08-03T00:00:00.000Z",
             "orderFulfillmentStatus": "FULFILLED",
             "lineItems": [{"lineItemId": "L1", "title": "Thing", "quantity": 1,
                            "lineItemCost": {"value": "50.00", "currency": "AUD"},
                            "total": {"value": "50.00", "currency": "AUD"},
                            "lineItemFulfillmentStatus": "FULFILLED"}]}
    out = ebay_sync.apply_review_item(
        database, {"ebay": {}}, item_id, inventory_id=iid,
        fetch_order=lambda *a, **k: order, shipping_cost=11.25)
    assert not out.get("error"), out

    conn = db.get_conn()
    got = conn.execute(
        "SELECT shipping_cost FROM sales WHERE ebay_order_id = '1-1'").fetchone()
    conn.close()
    assert got is not None, "the sale was not recorded"
    assert got["shipping_cost"] == 11.25
