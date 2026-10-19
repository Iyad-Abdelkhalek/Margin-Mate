"""What the match screen offers, and when a balance is worth naming.

Two things that only became obvious with real synced rows.

The match dropdown listed everything, including inventory at zero and orders
already fully presold. Picking one of those cannot work: there is no FIFO lot to
consume, and _prepare_presale_line refuses the oversell the moment it is chosen.
Offering a choice that can only fail is worse than not offering it.

And every presale reported an amount owed, when only an EB Games pre-order is
actually bought on a deposit. Elsewhere it was either zero or a rounding crumb —
three units of a $380.00 line at $126.67 each came to $380.01 and announced a
cent outstanding in red.
"""


def _order(db, desc, qty=5, unit=40.0, merchant="Kmart", status="confirmed"):
    return db.save_order_record(
        {"merchant": merchant, "order_number": desc[:9], "status": status,
         "item_description": desc, "amount": qty * unit, "currency": "AUD",
         "quantity": qty},
        [{"name": desc, "sku": None, "quantity": qty, "unit_price": unit}])


def _stock(db, name, qty, cost=10.0):
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, quantity, cost_price, sale_price) "
                 "VALUES (?, 0, 0, 0)", (name,))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    if qty:
        db._insert_inventory_batch(conn, inv_id, qty, cost)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


def _queue(db, title="Booster Bundle"):
    db.add_review_item("ebay", "03-1:L1", "no confident inventory match",
                       title=title, quantity=1, sale_price=100.0, payload="{}")
    return db.get_review_items("open")[0]["id"]


def _options():
    """Whatever the match screen would actually offer, via the real route."""
    import app as app_module
    rows = app_module.app.test_client().get("/api/review-items").get_json()
    assert rows, "no queued lines"
    return rows[0]


# ── Units still available on an order ─────────────────────────────────────────

def test_an_untouched_order_offers_everything_it_holds(db):
    oid = _order(db, "Booster Bundle", qty=5)
    assert db.presellable_remaining()[oid] == 5


def test_presold_units_come_off_what_is_left(db):
    oid = _order(db, "Booster Bundle", qty=5)
    db.add_presale({"order_id": oid, "customer": "a", "quantity": 2, "sale_price": 10.0})
    assert db.presellable_remaining()[oid] == 3


def test_a_fully_presold_order_has_nothing_left(db):
    oid = _order(db, "Booster Bundle", qty=5)
    db.add_presale({"order_id": oid, "customer": "a", "quantity": 5, "sale_price": 10.0})
    assert db.presellable_remaining()[oid] == 0


def test_an_order_with_no_quantity_counts_as_one(db):
    """_prepare_presale_line treats a missing quantity as 1, so this must too or
    the two disagree about whether anything is left."""
    oid = db.save_order_record(
        {"merchant": "Kmart", "order_number": "X1", "status": "confirmed",
         "item_description": "Single thing", "amount": 40.0, "currency": "AUD"}, [])
    assert db.presellable_remaining()[oid] == 1


def test_a_cancelled_presale_frees_its_units_again(db):
    oid = _order(db, "Booster Bundle", qty=5)
    pid = db.add_presale({"order_id": oid, "customer": "a", "quantity": 5, "sale_price": 10.0})
    assert db.presellable_remaining()[oid] == 0
    db.delete_presale(pid)
    assert db.presellable_remaining()[oid] == 5


# ── What the match screen offers ──────────────────────────────────────────────

def test_stock_you_have_none_of_is_not_offered(db):
    _stock(db, "Sold Out Box", 0)
    _stock(db, "In Stock Box", 4)
    _queue(db)
    names = [s["name"] for s in _options()["suggestions"]]
    assert "In Stock Box" in names
    assert "Sold Out Box" not in names, "offered something with no lot to consume"


def test_a_fully_presold_order_is_not_offered(db):
    spent = _order(db, "All Committed", qty=2)
    db.add_presale({"order_id": spent, "customer": "a", "quantity": 2, "sale_price": 10.0})
    _order(db, "Still Available", qty=5)
    _queue(db)
    names = [i["name"] for i in _options()["incoming"]]
    assert "Still Available" in names
    assert "All Committed" not in names, "offered an order that would be refused"


def test_a_partly_presold_order_is_still_offered(db):
    oid = _order(db, "Half Committed", qty=5)
    db.add_presale({"order_id": oid, "customer": "a", "quantity": 2, "sale_price": 10.0})
    _queue(db)
    row = next(i for i in _options()["incoming"] if i["name"] == "Half Committed")
    assert row["remaining"] == 3


def test_each_offered_order_says_how_many_are_left(db):
    """The count is what makes the choice safe — picking 5 from an order with 3
    left is the failure this list exists to prevent."""
    _order(db, "Booster Bundle", qty=5)
    _queue(db)
    assert all("remaining" in i and i["remaining"] > 0
               for i in _options()["incoming"])


# ── When an amount owed means anything ────────────────────────────────────────

def test_an_eb_games_presale_reports_its_balance(db):
    oid = _order(db, "One Piece Booster", qty=5, merchant="EB Games", status="preorder")
    db.add_presale({"order_id": oid, "customer": "a", "quantity": 2, "sale_price": 100.0,
                    "payment_type": "deposit", "deposit_amount": 50.0})
    row = db.get_presales()[0]
    assert row["owed_applies"] is True
    assert row["owed"] == 150.0


def test_every_other_supplier_does_not(db):
    """Bought outright, so there is no balance to settle."""
    for merchant in ("Kmart", "Mattel Creations", "Topps UK", "Toymate"):
        oid = _order(db, f"{merchant} thing", qty=5, merchant=merchant)
        db.add_presale({"order_id": oid, "customer": "a", "quantity": 1,
                        "sale_price": 100.0, "payment_type": "deposit",
                        "deposit_amount": 0.0})
    assert all(r["owed_applies"] is False for r in db.get_presales())


def test_a_part_payment_on_any_platform_leaves_a_balance_owed(db):
    """Presales record what was actually received on any platform now, so $50
    of $200 on a Kmart presale is $150 still to come -- and it says so."""
    oid = _order(db, "Kmart thing", qty=5, merchant="Kmart")
    db.add_presale({"order_id": oid, "customer": "a", "quantity": 2, "sale_price": 100.0,
                    "payment_type": "deposit", "deposit_amount": 50.0})
    row = db.get_presales()[0]
    assert row["owed"] == 150.0 and row["owed_applies"] is True


def test_a_presale_with_no_order_behind_it_names_no_balance(db):
    """Nothing says where it came from, so it cannot be an EB Games pre-order."""
    db.add_presale({"customer": "a", "product_name": "Loose thing", "quantity": 1,
                    "sale_price": 100.0, "payment_type": "deposit", "deposit_amount": 0.0})
    assert db.get_presales()[0]["owed_applies"] is False
