"""Editing a presale, and splitting one eBay listing across several products.

Two gaps the synced rows exposed. A presale could not be corrected at all — no
update path existed — so a fee the ad rate had missed, or a postage cost that
only becomes known once the parcel is sent, was stuck. And a listing that sold a
bundle of DIFFERENT products could only be matched to one of them, which is not
the same problem as "units per listing": that covers the same thing several
times over, not two unlike things under one price.

A bundle is recorded as one presale per product sharing a bundle_id, with the
listing's takings split by what each product costs to supply. Splitting evenly
would flatter the cheap half and punish the expensive one, and both halves would
carry a cost basis that never existed.
"""


import ebay_sync


def _stocked(db, name="Boxed Thing", lots=((10, 10.0),)):
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, quantity, cost_price, sale_price) "
                 "VALUES (?, 0, 0, 0)", (name,))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    for qty, cost in lots:
        db._insert_inventory_batch(conn, inv_id, qty, cost)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


def _order(db, desc, qty=5, unit=40.0):
    return db.save_order_record(
        {"merchant": "Kmart", "order_number": desc[:9], "status": "confirmed",
         "item_description": desc, "amount": qty * unit, "currency": "AUD",
         "quantity": qty},
        [{"name": desc, "sku": None, "quantity": qty, "unit_price": unit}])


def _presale(db, **over):
    row = {"product_name": "Boxed Thing", "customer": "eBay buyer", "quantity": 2,
           "sale_price": 100.0, "cost_price": 40.0, "payment_type": "full",
           "deposit_amount": 200.0, "status": "presold"}
    row.update(over)
    return db.add_presale(row)


def _find(db, pid):
    return next(p for p in db.get_presales() if p["id"] == pid)


# ── Editing ───────────────────────────────────────────────────────────────────

def test_the_money_can_be_corrected(db):
    pid = _presale(db)
    row, err = db.update_presale(pid, {"sale_price": 120.0, "fees": 18.5})
    assert err is None, err
    p = _find(db, pid)
    assert p["sale_price"] == 120.0 and p["fees"] == 18.5
    assert p["profit"] == round(2 * 120.0 - 2 * 40.0 - 18.5, 2)


def test_postage_can_be_filled_in_once_it_is_known(db):
    """The thing a synced presale most needs: it is unknown until it is posted."""
    pid = _presale(db, shipping_cost=None)
    assert _find(db, pid)["shipping_unknown"] is True
    db.update_presale(pid, {"shipping_cost": 12.55})
    p = _find(db, pid)
    assert p["shipping_unknown"] is False and p["shipping_cost"] == 12.55


def test_postage_can_be_set_back_to_unknown(db):
    """Explicitly clearing it must mean unknown, not free."""
    pid = _presale(db, shipping_cost=9.0)
    db.update_presale(pid, {"shipping_cost": None})
    assert _find(db, pid)["shipping_unknown"] is True


def test_the_customer_name_can_be_corrected(db):
    pid = _presale(db)
    db.update_presale(pid, {"customer": "buyer.one"})
    assert _find(db, pid)["customer"] == "buyer.one"


def test_a_blank_customer_is_refused(db):
    pid = _presale(db)
    row, err = db.update_presale(pid, {"customer": "   "})
    assert err == "Customer is required"
    assert _find(db, pid)["customer"] == "eBay buyer"


def test_a_field_left_out_is_left_alone(db):
    """A partial edit must not blank everything it did not mention."""
    pid = _presale(db, notes="eBay 03-15012-73229")
    db.update_presale(pid, {"sale_price": 111.0})
    p = _find(db, pid)
    assert p["notes"] == "eBay 03-15012-73229" and p["customer"] == "eBay buyer"


def test_the_quantity_cannot_exceed_what_the_order_holds(db):
    """The same guard adding a presale applies, or an edit oversells the order."""
    oid = _order(db, "Ex Box order", qty=3)
    pid = _presale(db, order_id=oid, quantity=2)
    row, err = db.update_presale(pid, {"quantity": 5})
    assert err and "left to presell" in err
    assert _find(db, pid)["quantity"] == 2


def test_the_quantity_can_be_raised_within_the_order(db):
    oid = _order(db, "Ex Box order", qty=5)
    pid = _presale(db, order_id=oid, quantity=2)
    row, err = db.update_presale(pid, {"quantity": 4})
    assert err is None, err
    assert _find(db, pid)["quantity"] == 4


def test_an_arrived_presale_cannot_be_edited(db):
    """It already produced a sale with its own cost basis and consumed lots;
    editing the commitment behind it would leave the two disagreeing."""
    inv_id = _stocked(db)
    pid = _presale(db, inventory_id=inv_id, cost_price=10.0)
    result, err = db.mark_presale_arrived(pid)
    assert err is None, err
    row, err = db.update_presale(pid, {"sale_price": 999.0})
    assert err and "already arrived" in err


def test_a_missing_presale_reports_rather_than_raises(db):
    row, err = db.update_presale(99999, {"sale_price": 1.0})
    assert row is None and err == "Presale not found"


def test_a_non_numeric_amount_is_refused(db):
    pid = _presale(db)
    row, err = db.update_presale(pid, {"sale_price": "abc"})
    assert err and "must be a number" in err


def test_the_order_it_draws_on_cannot_be_repointed(db):
    """Not in the editable set on purpose: moving a presold row would oversell
    one order and quietly free another."""
    a = _order(db, "Order A")
    b = _order(db, "Order B")
    pid = _presale(db, order_id=a, quantity=1)
    db.update_presale(pid, {"order_id": b, "inventory_id": 12345})
    p = _find(db, pid)
    assert p["order_id"] == a and p["inventory_id"] is None


# ── One listing, several products ─────────────────────────────────────────────

class _BundleDB:
    """Routes the calls _apply_bundle makes at the real database module."""

    def __init__(self, real, item):
        self._real, self._item = real, item
        self.resolved, self.remembered = [], []

    def __getattr__(self, name):
        return getattr(self._real, name)

    def get_review_items(self, status="open"):
        return [self._item]

    def remember_ebay_match(self, key, **kw):
        self.remembered.append((key, kw))

    def resolve_review_item(self, item_id, status="resolved"):
        self.resolved.append((item_id, status))


def _bundle_item(db, sale_price=300.0, postage=20.0):
    import json
    return {"id": 1, "ref": "03-1:L1", "title": "Poster + Tech Sticker bundle",
            "sku": None, "listing_id": "L1", "quantity": 1, "sale_price": sale_price,
            "payload": json.dumps({
                "deliveryCost": {"shippingCost": {"value": str(postage)}},
                "properties": {"soldViaAdCampaign": False},
                "_order": {"totalMarketplaceFee": {"value": "40.00"},
                           "totalFeeBasisAmount": {"value": str(sale_price + postage)}}})}


def test_one_listing_becomes_one_presale_per_product(db):
    cheap = _order(db, "Poster", qty=5, unit=27.0)
    dear = _order(db, "Tech Sticker", qty=5, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db)), {}, 1,
        targets=[{"order_id": cheap, "quantity": 1}, {"order_id": dear, "quantity": 1}])
    assert out["bundle"] == 2 and out["presold"] == 2
    rows = [p for p in db.get_presales() if p.get("bundle_id") == out["bundle_id"]]
    assert len(rows) == 2


def test_the_takings_are_split_across_the_products_not_duplicated(db):
    """Each row carrying the whole $300 would treble the revenue of one sale."""
    cheap = _order(db, "Poster", qty=5, unit=27.0)
    dear = _order(db, "Tech Sticker", qty=5, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db, sale_price=300.0, postage=20.0)), {}, 1,
        targets=[{"order_id": cheap, "quantity": 1}, {"order_id": dear, "quantity": 1}])
    rows = [p for p in db.get_presales() if p.get("bundle_id") == out["bundle_id"]]
    assert round(sum(r["total_sale"] for r in rows), 2) == 300.0
    assert round(sum(r["shipping_charged"] for r in rows), 2) == 20.0
    assert round(sum(r["total_received"] for r in rows), 2) == 320.0


def test_the_split_follows_what_each_product_costs(db):
    """Splitting evenly would flatter the cheap half and punish the dear one."""
    cheap = _order(db, "Poster", qty=5, unit=20.0)
    dear = _order(db, "Tech Sticker", qty=5, unit=60.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db, sale_price=400.0, postage=0.0)), {}, 1,
        targets=[{"order_id": cheap, "quantity": 1}, {"order_id": dear, "quantity": 1}])
    rows = {r["product_name"]: r for r in db.get_presales()
            if r.get("bundle_id") == out["bundle_id"]}
    assert rows["Poster"]["total_sale"] == 100.0      # 20 of the 80 total cost
    assert rows["Tech Sticker"]["total_sale"] == 300.0


def test_a_bundle_leaves_its_postage_cost_unknown(db):
    """Splitting an unknown into zeroes would read as free postage on each line."""
    a = _order(db, "Poster", qty=5, unit=27.0)
    b = _order(db, "Tech Sticker", qty=5, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db)), {}, 1,
        targets=[{"order_id": a, "quantity": 1}, {"order_id": b, "quantity": 1}])
    rows = [p for p in db.get_presales() if p.get("bundle_id") == out["bundle_id"]]
    assert all(r["shipping_unknown"] for r in rows)


def test_the_buyer_owes_nothing_on_a_bundle_they_paid_for(db):
    a = _order(db, "Poster", qty=5, unit=27.0)
    b = _order(db, "Tech Sticker", qty=5, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db, sale_price=300.0, postage=20.0)), {}, 1,
        targets=[{"order_id": a, "quantity": 1}, {"order_id": b, "quantity": 1}])
    rows = [p for p in db.get_presales() if p.get("bundle_id") == out["bundle_id"]]
    assert round(sum(r["owed"] for r in rows), 2) == 0.0


def test_the_queued_line_is_resolved_once(db):
    a = _order(db, "Poster", qty=5, unit=27.0)
    b = _order(db, "Tech Sticker", qty=5, unit=30.0)
    fake = _BundleDB(db, _bundle_item(db))
    ebay_sync.apply_review_item(fake, {}, 1,
                                targets=[{"order_id": a, "quantity": 1},
                                         {"order_id": b, "quantity": 1}])
    assert fake.resolved == [(1, "resolved")]


def test_a_single_target_still_takes_the_ordinary_path(db):
    """One product is not a bundle and must not grow a bundle_id."""
    a = _order(db, "Poster", qty=5, unit=27.0)
    out = ebay_sync.apply_review_item(_BundleDB(db, _bundle_item(db)), {}, 1,
                                      targets=[{"order_id": a, "quantity": 1}])
    assert "bundle" not in out
    assert all(p.get("bundle_id") is None for p in db.get_presales())


def test_a_bundle_cannot_oversell_one_of_its_orders(db):
    a = _order(db, "Poster", qty=1, unit=27.0)
    b = _order(db, "Tech Sticker", qty=5, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db)), {}, 1,
        targets=[{"order_id": a, "quantity": 4}, {"order_id": b, "quantity": 1}])
    assert "error" in out
    assert db.get_presales() == []


def test_a_bundle_sold_twice_records_twice_as_much_of_each(db):
    """Two counts multiply: how many times the LISTING sold, and how many of
    each product sit inside one. A listing of 2xA + 1xB sold twice is 4 of A and
    2 of B — conflating them consumes the wrong stock."""
    a = _order(db, "Poster", qty=10, unit=27.0)
    b = _order(db, "Sticker", qty=10, unit=30.0)
    item = _bundle_item(db)
    item["quantity"] = 2                      # the listing sold twice
    out = ebay_sync.apply_review_item(
        _BundleDB(db, item), {}, 1,
        targets=[{"order_id": a, "units_per_sale": 2},
                 {"order_id": b, "units_per_sale": 1}])
    rows = {r["product_name"]: r for r in db.get_presales()
            if r.get("bundle_id") == out["bundle_id"]}
    assert rows["Poster"]["quantity"] == 4
    assert rows["Sticker"]["quantity"] == 2
    assert out["presold"] == 6


def test_different_quantities_of_each_product_in_one_bundle(db):
    """The plain case: two of one thing and one of another, sold once."""
    a = _order(db, "Poster", qty=10, unit=27.0)
    b = _order(db, "Sticker", qty=10, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db)), {}, 1,
        targets=[{"order_id": a, "units_per_sale": 2},
                 {"order_id": b, "units_per_sale": 1}])
    rows = {r["product_name"]: r for r in db.get_presales()
            if r.get("bundle_id") == out["bundle_id"]}
    assert rows["Poster"]["quantity"] == 2 and rows["Sticker"]["quantity"] == 1


def test_the_price_split_follows_total_cost_not_line_count(db):
    """Two of a $27 poster is more cost than one $30 sticker, so it takes the
    larger share of the takings — 54:30, not half each."""
    a = _order(db, "Poster", qty=10, unit=27.0)
    b = _order(db, "Sticker", qty=10, unit=30.0)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, _bundle_item(db, sale_price=840.0, postage=0.0)), {}, 1,
        targets=[{"order_id": a, "units_per_sale": 2},
                 {"order_id": b, "units_per_sale": 1}])
    rows = {r["product_name"]: r for r in db.get_presales()
            if r.get("bundle_id") == out["bundle_id"]}
    assert rows["Poster"]["total_sale"] == 540.0       # 54 of the 84 total cost
    assert rows["Sticker"]["total_sale"] == 300.0
    assert round(sum(r["total_sale"] for r in rows.values()), 2) == 840.0


# ── Ordered by when the buyer bought ──────────────────────────────────────────
# created_at is when the MATCH was made, and a queued line can sit for weeks, so
# it ordered a list of waiting customers by when someone got round to them.
# release_date is no better: it groups by product, since everyone who bought the
# same pre-order lands on the same day.

def test_presales_are_listed_newest_sale_first(db):
    for name, sold in (("first", "2026-07-22"), ("middle", "2026-08-02"),
                       ("latest", "2026-08-25")):
        _presale(db, product_name=name, sold_date=sold)
    assert [p["product_name"] for p in db.get_presales()] == ["latest", "middle", "first"]


def test_the_match_date_does_not_decide_the_order(db):
    """The row added last was the earliest sale, so it must sort last."""
    _presale(db, product_name="sold recently", sold_date="2026-08-25")
    _presale(db, product_name="sold long ago", sold_date="2026-07-01")
    assert [p["product_name"] for p in db.get_presales()] == ["sold recently", "sold long ago"]


def test_a_presale_with_no_sale_date_still_appears(db):
    """Hand-entered rows and anything predating the column have none, so they
    fall back to when they were added rather than dropping off the list."""
    _presale(db, product_name="dated", sold_date="2026-08-25")
    _presale(db, product_name="undated")
    names = [p["product_name"] for p in db.get_presales()]
    assert set(names) == {"dated", "undated"}


def test_the_sale_date_can_be_corrected(db):
    pid = _presale(db, sold_date="2026-08-01")
    db.update_presale(pid, {"sold_date": "2026-07-15"})
    assert _find(db, pid)["sold_date"] == "2026-07-15"


def test_an_ebay_match_is_dated_when_the_buyer_bought_it(db):
    """Not when the line was matched, which can be weeks later."""
    import json as _json
    a = _order(db, "Poster", qty=5, unit=27.0)
    item = _bundle_item(db)
    line = _json.loads(item["payload"])
    line["_order"]["creationDate"] = "2026-08-07T14:36:16.000Z"
    item["payload"] = _json.dumps(line)
    ebay_sync.apply_review_item(_BundleDB(db, item), {}, 1,
                                targets=[{"order_id": a, "units_per_sale": 1}])
    # 14:36 UTC on the 7th is 00:36 on the 8th in Melbourne: the seller's date.
    assert db.get_presales()[0]["sold_date"] == "2026-08-08"


def test_a_bundle_dates_every_line_from_the_one_sale(db):
    import json as _json
    a = _order(db, "Poster", qty=5, unit=27.0)
    b = _order(db, "Sticker", qty=5, unit=30.0)
    item = _bundle_item(db)
    line = _json.loads(item["payload"])
    line["_order"]["creationDate"] = "2026-08-13T01:02:03.000Z"
    item["payload"] = _json.dumps(line)
    out = ebay_sync.apply_review_item(
        _BundleDB(db, item), {}, 1,
        targets=[{"order_id": a, "units_per_sale": 1}, {"order_id": b, "units_per_sale": 1}])
    rows = [r for r in db.get_presales() if r.get("bundle_id") == out["bundle_id"]]
    assert {r["sold_date"] for r in rows} == {"2026-08-13"}
