"""Pre-orders in the Orders tab are a queue, so they sort by release date.

An EB Games pre-order is bought months before it exists, so its order date says
nothing useful — six of them all ordered in July and August land anywhere from
October to March. What matters is which one arrives next, and that date lives on
the linked preorder row (preorders.expected_date), not on the order at all, so
the Orders tab could neither show nor sort by it.

get_orders now surfaces it as release_date and, when the pre-order filter is
active, orders by it. Every other view keeps its newest-first ordering, because
outside the queue the purchase date is still the useful one.
"""


def _order(db, desc, status="preorder", order_date="2026-07-21", merchant="EB Games"):
    return db.save_order_record(
        {"merchant": merchant, "order_number": desc[:8], "status": status,
         "item_description": desc, "amount": 100.0, "currency": "AUD",
         "order_date": order_date}, [])


def _preorder(db, order_id, expected_date, name="Thing"):
    conn = db.get_conn()
    conn.execute("INSERT INTO preorders (product_name, supplier, quantity, unit_cost, "
                 "expected_date, status, order_id) VALUES (?, 'EB Games', 1, 10.0, ?, 'pending', ?)",
                 (name, expected_date, order_id))
    conn.commit(); conn.close()


def test_the_release_date_is_exposed_on_the_order(db):
    oid = _order(db, "One Piece OP-19 Booster")
    _preorder(db, oid, "2027-03-05")
    row = next(o for o in db.get_orders(status="preorder") if o["id"] == oid)
    assert row["release_date"] == "2027-03-05"


def test_preorders_are_listed_by_what_lands_soonest(db):
    late = _order(db, "OP-19 Booster", order_date="2026-08-13")
    soon = _order(db, "Mini Case Set", order_date="2026-07-21")
    mid = _order(db, "Ultra-Premium", order_date="2026-08-31")
    _preorder(db, late, "2027-03-05")
    _preorder(db, soon, "2026-10-30")
    _preorder(db, mid, "2026-11-06")
    assert [o["id"] for o in db.get_orders(status="preorder")] == [soon, mid, late]


def test_the_order_date_no_longer_decides_the_position(db):
    """The newest purchase lands last here, which is the whole point."""
    newest = _order(db, "Bought last", order_date="2026-08-31")
    oldest = _order(db, "Bought first", order_date="2026-07-01")
    _preorder(db, newest, "2026-10-01")
    _preorder(db, oldest, "2027-01-01")
    assert [o["id"] for o in db.get_orders(status="preorder")] == [newest, oldest]


def test_a_preorder_with_no_release_date_sorts_last(db):
    """A missing date must not jump the queue by sorting as an empty string."""
    dated = _order(db, "Has a date")
    undated = _order(db, "No date yet")
    _preorder(db, dated, "2027-03-05")
    assert [o["id"] for o in db.get_orders(status="preorder")] == [dated, undated]


def test_an_order_with_several_lines_takes_the_soonest(db):
    """One order can hold several pre-ordered products; it starts landing when
    the first of them does."""
    oid = _order(db, "Two products")
    _preorder(db, oid, "2027-03-05", name="Later")
    _preorder(db, oid, "2026-10-30", name="Sooner")
    rows = [o for o in db.get_orders(status="preorder") if o["id"] == oid]
    assert len(rows) == 1, "a join duplicated the order once per preorder line"
    assert rows[0]["release_date"] == "2026-10-30"


def test_other_views_still_list_newest_purchase_first(db):
    """Outside the queue the purchase date is the useful one, so that ordering
    must not change."""
    older = _order(db, "Older buy", status="confirmed", order_date="2026-07-01")
    newer = _order(db, "Newer buy", status="confirmed", order_date="2026-08-31")
    ids = [o["id"] for o in db.get_orders(status="confirmed")]
    assert ids.index(newer) < ids.index(older)


def test_the_all_view_is_unchanged_by_a_release_date(db):
    older = _order(db, "Older buy", status="confirmed", order_date="2026-07-01")
    newer = _order(db, "Newer preorder", order_date="2026-08-31")
    _preorder(db, newer, "2027-03-05")      # far future; must not push it down
    ids = [o["id"] for o in db.get_orders()]
    assert ids.index(newer) < ids.index(older)


def test_an_order_with_no_preorder_reports_no_release_date(db):
    oid = _order(db, "Plain order", status="confirmed")
    row = next(o for o in db.get_orders(status="confirmed") if o["id"] == oid)
    assert row["release_date"] is None


def test_filtering_and_searching_still_work_alongside_the_join(db):
    """The subquery sits in the SELECT, so the WHERE clauses had to be requalified
    to the aliased table or they would fail outright."""
    a = _order(db, "Findable Booster")
    _order(db, "Other thing")
    _preorder(db, a, "2026-10-30")
    assert [o["id"] for o in db.get_orders(search="Findable")] == [a]
    assert all(o["merchant"] == "EB Games" for o in db.get_orders(merchant="EB Games"))
