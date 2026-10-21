"""What you can presell is a property of the PRODUCT, not of the purchase order.

Six Kmart orders of the same booster bundle is one thing you can sell twelve
of. Listing them per-order made you add up your own stock before you could
list anything, and hid that two orders were the same product at all.
"""


def _order(db, name, qty, merchant="Kmart", arrival="2026-09-20", cost=10.0):
    conn = db.get_conn()
    conn.execute("INSERT INTO orders (merchant, order_number, status, item_description, "
                 "amount, quantity, expected_arrival) VALUES (?,?,'confirmed',?,?,?,?)",
                 (merchant, f"{merchant}-{name}-{qty}", name, cost * qty, qty, arrival))
    oid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit(); conn.close()
    return oid


def _groups(db):
    return db.group_presale_candidates(db.get_presale_candidates())


def test_the_same_product_across_orders_becomes_one_row(db):
    _order(db, "30th Celebration Booster Bundle", 5)
    _order(db, "30th Celebration Booster Bundle", 5)
    _order(db, "Something Else", 2)

    groups = _groups(db)
    bundle = next(g for g in groups if "Booster" in g["product_name"])
    assert len(bundle["orders"]) == 2
    assert bundle["quantity"] == 10
    assert bundle["available"] == 10, "the point is a single total you can sell"


def test_different_products_are_not_merged(db):
    _order(db, "Booster Bundle", 5)
    _order(db, "Binder Collection", 3)
    assert len({g["product_name"] for g in _groups(db)}) == 2


def test_wording_differences_do_not_merge_two_products(db):
    """Loose matching here would let you sell stock you do not have."""
    _order(db, "Elite Trainer Box", 2)
    _order(db, "Elite Trainer Box Plus", 2)
    assert len(_groups(db)) == 2


def test_only_whitespace_is_normalised(db):
    _order(db, "Booster  Bundle", 5)
    _order(db, "Booster Bundle", 5)
    groups = _groups(db)
    assert len(groups) == 1, "the same name spaced differently is the same product"
    assert groups[0]["available"] == 10


def test_presold_units_come_off_what_is_ready(db):
    oid = _order(db, "Booster Bundle", 5)
    db.add_presale({"order_id": oid, "product_name": "Booster Bundle",
                    "customer": "Buyer", "quantity": 2, "sale_price": 40.0})
    g = _groups(db)[0]
    assert g["quantity"] == 5
    assert g["presold"] == 2
    assert g["available"] == 3, "presold units are not still sellable"


def test_the_soonest_arrival_leads_the_group(db):
    _order(db, "Booster Bundle", 5, arrival="2026-10-01")
    _order(db, "Booster Bundle", 5, arrival="2026-09-15")
    g = _groups(db)[0]
    assert g["earliest_arrival"] == "2026-09-15"


def test_the_most_sellable_product_comes_first(db):
    _order(db, "Small Pile", 2)
    _order(db, "Big Pile", 20)
    assert _groups(db)[0]["product_name"] == "Big Pile"


def test_merchants_are_listed_without_repeats(db):
    _order(db, "Booster Bundle", 5, merchant="Kmart")
    _order(db, "Booster Bundle", 5, merchant="Kmart")
    _order(db, "Booster Bundle", 5, merchant="Target")
    assert sorted(_groups(db)[0]["merchants"]) == ["Kmart", "Target"]


# ── every open order, labelled by window ─────────────────────────────────────
import datetime as _dt


def _open_order(db, name, arrival=None, status="confirmed", qty=2, tracking=None):
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO orders (merchant, order_number, status, item_description, quantity, amount, "
        "order_date, expected_arrival, tracking_number) VALUES ('Kmart', ?, ?, ?, ?, 100, '2026-10-01', ?, ?)",
        (f"N-{name}-{arrival}", status, name, qty, arrival, tracking))
    conn.commit()
    oid = cur.lastrowid
    conn.close()
    return oid


TODAY = _dt.date(2026, 10, 22)


def test_by_default_only_what_is_ready_is_listed(db):
    _open_order(db, "Soon", "2026-11-05")
    _open_order(db, "Later", "2027-03-01")
    _open_order(db, "Undated")
    names = [c["item_description"] for c in db.get_presale_candidates({}, TODAY)]
    assert names == ["Soon"]                     # Today and reminders see what they always did


def test_the_presales_page_gets_every_open_order_labelled(db):
    _open_order(db, "Soon", "2026-11-05")
    _open_order(db, "Later", "2027-03-01")
    _open_order(db, "Undated")
    _open_order(db, "Shipped undated", status="shipped", tracking="T1")
    _open_order(db, "Landed", "2026-10-01", status="delivered")
    got = {c["item_description"]: (c["window"], c["in_window"])
           for c in db.get_presale_candidates({}, TODAY, include_all=True)}
    assert got == {"Soon": ("within", True), "Later": ("outside", False),
                   "Undated": ("undated", False), "Shipped undated": ("undated", True)}


def test_one_product_is_one_card_carrying_each_window_it_falls_in(db):
    _open_order(db, "Booster Bundle", "2027-03-01", qty=6)
    _open_order(db, "Booster Bundle", "2026-11-05", qty=4)
    _open_order(db, "Mini Tin")
    groups = db.group_presale_candidates(db.get_presale_candidates({}, TODAY, include_all=True))
    assert [(g["product_name"], g["windows"], g["quantity"]) for g in groups] == [
        ("Booster Bundle", ["within", "outside"], 10), ("Mini Tin", ["undated"], 2)]


def test_a_product_with_several_orders_is_not_offered_as_a_duplicate(db):
    _open_order(db, "Booster Bundle", "2027-03-01")
    _open_order(db, "Booster Bundle", "2026-11-05")
    groups = db.group_presale_candidates(db.get_presale_candidates({}, TODAY, include_all=True))
    assert len(groups) == 1 and db.presale_duplicate_suggestions(groups) == []


def test_the_page_asks_for_every_order_and_labels_and_filters_them():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    js = (root / "static" / "js" / "app.js").read_text(encoding="utf-8")
    css = (root / "static" / "css" / "style.css").read_text(encoding="utf-8")
    assert 'api.get("/api/presales/candidates?all=1")' in js
    for w in ("within", "outside", "undated"):
        assert f".badge-win-{w}" in css
    assert "setPresaleFilter, searchPresales" in js
