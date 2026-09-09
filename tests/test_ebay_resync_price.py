"""What a SECOND sync does to a sale it has already recorded.

`sales.sale_price` means the price of ONE unit. eBay reports a line TOTAL, so
`upsert_ebay_sale` is handed the total and something has to divide. On insert
that is record_sale, which divides by quantity_sold -- and tests/
test_ebay_unit_price.py pins the boundary that feeds it.

The update path had no such step. It wrote the line total straight into the
per-unit column, so every re-sync after the first multiplied the sale by its own
quantity. Nothing caught it because a one-unit line is arithmetically identical
either way -- $900 over 1 is $900 -- and re-syncs are constant: a sale is
written unshipped, then updated when it ships, when tracking appears, and on
every pass in between.

It surfaced on the first multi-unit line to sell: fifteen units of a $900 order
read as $13,500 revenue and $12,628.97 profit on $750 of stock.
"""
import database


def _inv(db, name="First Partner Illustration Collection", qty=20, cost=50.0):
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO inventory (product_name, quantity, cost_price) VALUES (?, ?, ?)",
        (name, qty, cost))
    conn.commit()
    rid = cur.lastrowid
    conn.close()
    return rid


def _sale(db):
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM sales ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return dict(row)


def _sync(iid, **over):
    """One sync pass over the same eBay line. sale_price is the LINE TOTAL,
    which is what apply_order passes on every pass."""
    data = {"ebay_order_id": "27-15107-03579", "ebay_line_item_id": "10087852610827",
            "inventory_id": iid, "product_name": "First Partner Illustration Collection",
            "quantity_sold": 15, "sale_price": 900.0, "sale_date": "2026-09-08",
            "status": "presale", "provisional": 1, "source": "ebay"}
    data.update(over)
    return database.upsert_ebay_sale(data)


def test_the_first_sync_stores_the_price_per_unit(db):
    """Fifteen units of a $900 line is $60 each. This half already worked."""
    iid = _inv(db)
    assert _sync(iid) is True
    s = _sale(db)
    assert s["quantity_sold"] == 15
    assert s["sale_price"] == 60.0
    assert round(s["sale_price"] * s["quantity_sold"], 2) == 900.0


def test_a_resync_does_not_multiply_the_sale_by_its_own_quantity(db):
    """The bug: the second pass wrote the $900 line total into a per-unit
    column, and the sale read $13,500."""
    iid = _inv(db)
    _sync(iid)
    assert _sync(iid, status="completed", provisional=0) is False, "should update, not insert"
    s = _sale(db)
    assert s["sale_price"] == 60.0
    assert round(s["sale_price"] * s["quantity_sold"], 2) == 900.0


def test_it_does_not_drift_further_on_every_later_pass(db):
    """A sale is re-synced many times over its life, so the figure has to be
    stable under repetition, not merely right the second time."""
    iid = _inv(db)
    _sync(iid)
    for _ in range(5):
        _sync(iid, status="completed", provisional=0)
    assert _sale(db)["sale_price"] == 60.0


def test_a_single_unit_sale_is_unaffected(db):
    """The case that hid this for so long: dividing by one changes nothing, so
    every one-unit sale was correct the whole time and must stay correct."""
    iid = _inv(db)
    _sync(iid, quantity_sold=1, sale_price=115.0)
    _sync(iid, quantity_sold=1, sale_price=115.0, status="completed")
    s = _sale(db)
    assert s["quantity_sold"] == 1
    assert s["sale_price"] == 115.0


def test_a_resync_that_changes_the_quantity_reprices_per_unit(db):
    """Confirming a pack size in the review queue changes what one listing is
    worth in units, and the per-unit price has to follow the new quantity, not
    the old one."""
    iid = _inv(db)
    _sync(iid, quantity_sold=1, sale_price=900.0)
    _sync(iid, quantity_sold=15, sale_price=900.0)
    s = _sale(db)
    assert s["quantity_sold"] == 15
    assert s["sale_price"] == 60.0
    assert round(s["sale_price"] * s["quantity_sold"], 2) == 900.0


def test_a_resync_still_updates_everything_else(db):
    """The fix touches one field. Shipping, status and fees are why re-syncs
    exist at all, so they still have to land."""
    iid = _inv(db)
    _sync(iid)
    _sync(iid, status="completed", provisional=0, fees=90.3,
          tracking_number="33ABC", carrier="Australia Post")
    s = _sale(db)
    assert s["status"] == "completed"
    assert s["provisional"] == 0
    assert s["fees"] == 90.3
    assert s["tracking_number"] == "33ABC"


def test_a_resync_carrying_no_price_leaves_the_price_alone(db):
    """Not every update is a full sync pass; one that says nothing about the
    price must not be read as saying zero."""
    iid = _inv(db)
    _sync(iid)
    database.upsert_ebay_sale({
        "ebay_order_id": "27-15107-03579", "ebay_line_item_id": "10087852610827",
        "status": "completed",
    })
    assert _sale(db)["sale_price"] == 60.0
