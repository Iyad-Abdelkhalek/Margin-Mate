"""Emptying the review queue: match once, remembered forever.

The first real sync queued 49 lines and matched none. Inventory carried no
SKUs at all and neither did most eBay listings, so the only rule left was exact
title -- and eBay titles are keyword-stuffed versions of the inventory name,
never equal to it.

The fix is not looser matching. A wrong match consumes the wrong FIFO lot and
corrupts the sale's profit and the remaining stock's basis together. The fix is
to ask once and remember the answer.
"""
import json


def _queued(db, title, sku=None, listing_id=None, qty=1, price=10.0, shipped=False):
    payload = {"title": title, "sku": sku, "legacyItemId": listing_id,
               "quantity": qty, "lineItemCost": {"value": str(price)},
               "lineItemFulfillmentStatus": "FULFILLED" if shipped else "NOT_STARTED"}
    db.add_review_item("ebay", f"O-{title}:{listing_id or title}", "no confident match",
                       title=title, sku=sku, listing_id=listing_id, quantity=qty,
                       sale_price=price, payload=json.dumps(payload))
    return next(r for r in db.get_review_items() if r["title"] == title)


def _inv(db, name, sku=None):
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, sku, quantity, cost_price, sale_price) "
                 "VALUES (?,?,0,0,0)", (name, sku))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db._insert_inventory_batch(conn, inv_id, 10, 10.0)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


# ── Remembering a decision ────────────────────────────────────────────────────

def test_a_remembered_match_is_applied_next_time(db):
    inv_id = _inv(db, "Pokemon TCG - First Partner Illustration Collection")
    ebay_title = "Pokemon TCG First Partner Illustration Collection Series 2 Sealed"

    assert db.find_inventory_for_ebay(title=ebay_title) is None, "should not guess"

    db.remember_ebay_match(db.ebay_match_key(title=ebay_title), inventory_id=inv_id)
    assert db.find_inventory_for_ebay(title=ebay_title) == inv_id


def test_a_remembered_decision_beats_a_wrong_exact_title(db):
    """The user's answer is the point; heuristics must not override it."""
    right = _inv(db, "Right Item")
    _inv(db, "Decoy")
    db.remember_ebay_match(db.ebay_match_key(title="Decoy"), inventory_id=right)
    assert db.find_inventory_for_ebay(title="Decoy") == right


def test_a_dismissal_no_longer_hides_a_whole_listing(db):
    """Dismissing used to be remembered against the LISTING, which meant turning
    down one buyer's order silently blocked every later order of the same item.
    One poster listing sold to several different people and five real unshipped
    sales went missing. A dismissal is per line now (review_items.status), so
    the listing itself stays matchable."""
    inv_id = _inv(db, "Some Single Card")
    item = _queued(db, "Some Single Card")
    db.dismiss_review_items(ids=[item["id"]])
    assert db.find_inventory_for_ebay(title="Some Single Card") == inv_id


def test_the_key_survives_whitespace_edits_on_ebay(db):
    inv_id = _inv(db, "Thing")
    db.remember_ebay_match(db.ebay_match_key(title="Big  Long   Title"), inventory_id=inv_id)
    assert db.find_inventory_for_ebay(title="  Big Long Title  ") == inv_id


def test_a_listing_id_is_preferred_over_the_title(db):
    """Titles get edited on eBay; the listing id does not."""
    inv_id = _inv(db, "Thing")
    db.remember_ebay_match(db.ebay_match_key(listing_id="2250001"), inventory_id=inv_id)
    assert db.find_inventory_for_ebay(listing_id="2250001", title="a totally new title") == inv_id


# ── Dismissing the backlog ────────────────────────────────────────────────────

def test_dismissing_shipped_items_leaves_the_unshipped_alone(db):
    _queued(db, "Already Posted", shipped=True)
    _queued(db, "Still On The Shelf", shipped=False)

    n = db.dismiss_review_items(shipped_only=True)

    assert n == 1
    open_titles = [r["title"] for r in db.get_review_items()]
    assert open_titles == ["Still On The Shelf"]


def test_a_part_shipped_order_is_judged_per_line(db):
    """One line out the door, one still here -- the second must survive."""
    _queued(db, "Line A shipped", listing_id="A", shipped=True)
    _queued(db, "Line B waiting", listing_id="B", shipped=False)
    db.dismiss_review_items(shipped_only=True)
    assert [r["title"] for r in db.get_review_items()] == ["Line B waiting"]


def test_a_dismissed_line_stays_dismissed(db):
    """It still does not come back — the line's own status is what remembers it,
    and add_review_item is idempotent on the ref, so a later sync cannot reopen
    it. Nothing is recorded about the listing."""
    item = _queued(db, "Card Single I Do Not Track", shipped=True)
    db.dismiss_review_items(ids=[item["id"]])
    assert db.get_review_items("open") == []
    assert item["ref"] in db.dismissed_refs()
    assert db.get_ebay_match(db.ebay_match_key(title="Card Single I Do Not Track")) is None


def test_dismissing_records_no_sale(db):
    """Not in inventory and not arriving later means it is not added at all."""
    item = _queued(db, "Something Else", shipped=True)
    db.dismiss_review_items(ids=[item["id"]])
    assert db.get_sales() == []


# ── Acting on a queued line ───────────────────────────────────────────────────

def _order_payload(order_id, line_id, title, qty=1, price=100.0, shipped=False,
                   listing_id="225000999"):
    """Mirrors a real order: the review item's listing id came FROM this line,
    so the two must agree or the remembered key looks up nothing."""
    return {
        "orderId": order_id,
        "creationDate": "2026-08-20T04:11:02.000Z",
        "lastModifiedDate": "2026-08-22T09:30:00.000Z",
        "orderFulfillmentStatus": "FULFILLED" if shipped else "NOT_STARTED",
        "cancelStatus": {"cancelState": "NONE_REQUESTED"},
        "pricingSummary": {"total": {"value": str(price), "currency": "AUD"}},
        "fulfillmentStartInstructions": [{"shippingStep": {"shipTo": {
            "contactAddress": {"stateOrProvince": "VIC", "postalCode": "3000"}}}}],
        "lineItems": [{
            "lineItemId": line_id, "legacyItemId": listing_id, "title": title,
            "quantity": qty, "lineItemCost": {"value": str(price)},
            "lineItemFulfillmentStatus": "FULFILLED" if shipped else "NOT_STARTED",
        }],
    }


def test_matching_a_queued_line_records_the_sale(db):
    import ebay_sync
    inv_id = _inv(db, "Booster Case")
    title = "Booster Case 2026 Sealed English"
    item = _queued(db, title, listing_id="L1", qty=1, price=100.0)

    out = ebay_sync.apply_review_item(
        db, {"ebay": {}}, item["id"], inventory_id=inv_id,
        fetch_order=lambda e, oid: _order_payload(oid, "LI-1", title, price=100.0,
                                                  listing_id="L1"))

    assert out.get("recorded") == 1, out
    sale = db.get_sales()[0]
    assert sale["source"] == "ebay"
    assert sale["cost_price"] == 10.0          # the FIFO lot, not a guess
    assert db.get_review_items() == []          # no longer queued


def test_matching_remembers_so_the_next_sync_is_automatic(db):
    import ebay_sync
    inv_id = _inv(db, "Booster Case")
    title = "Booster Case 2026 Sealed English"
    item = _queued(db, title, listing_id="L1")
    ebay_sync.apply_review_item(
        db, {"ebay": {}}, item["id"], inventory_id=inv_id,
        fetch_order=lambda e, oid: _order_payload(oid, "LI-1", title, listing_id="L1"))

    assert db.find_inventory_for_ebay(listing_id="L1", title=title) == inv_id


def test_dismissing_from_review_records_nothing_and_stays_dismissed(db):
    import ebay_sync
    _inv(db, "Something")
    item = _queued(db, "A Single I Do Not Track")

    out = ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], ignore=True)

    assert out == {"dismissed": 1}
    assert db.get_sales() == []
    assert db.get_review_items() == []
    # Only this line is settled. Nothing is remembered about the listing, so
    # another buyer's order for the same item still comes up to be matched.
    assert db.get_ebay_match(db.ebay_match_key(title="A Single I Do Not Track")) is None
    assert item["ref"] in db.dismissed_refs()


def test_a_failed_refetch_leaves_the_item_queued(db):
    """Losing the order is recoverable; silently closing the item is not."""
    import ebay_sync
    inv_id = _inv(db, "Booster Case")
    item = _queued(db, "Booster Case 2026")

    def boom(ebay, order_id):
        raise RuntimeError("429")

    out = ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"],
                                      inventory_id=inv_id, fetch_order=boom)

    assert "error" in out
    assert len(db.get_review_items()) == 1, "the item was closed despite failing"


# ── Bundle listings ───────────────────────────────────────────────────────────
# "5x *PREORDER* ..." sells as eBay quantity 1. Recording that as one unit
# consumes one FIFO lot unit for five goods -- understating cost of goods and
# leaving four phantom units in stock.

def test_a_pack_size_is_suggested_from_the_title():
    import ebay_sync
    assert ebay_sync.pack_size_hint("5x *PREORDER* Pokemon TCG 30th") == 5
    assert ebay_sync.pack_size_hint("3X CONFIRMED PRESALE POKEMON") == 3


def test_an_implausible_or_absent_pack_size_is_not_guessed():
    import ebay_sync
    assert ebay_sync.pack_size_hint("1xPokemon TCG") is None      # not a bundle
    assert ebay_sync.pack_size_hint("200x Cards Bulk") is None    # not believable
    assert ebay_sync.pack_size_hint("XBOX Series X 25th") is None  # no leading count
    assert ebay_sync.pack_size_hint("Pokemon First Partner") is None


def test_a_bundle_consumes_every_unit_it_contains(db):
    import ebay_sync
    inv_id = _inv(db, "Knock Out Collection")
    title = "5x *PREORDER* Pokemon TCG: 30th Anniversary Knock Out Collections"
    item = _queued(db, title, listing_id="L5", qty=1, price=225.0)

    ebay_sync.apply_review_item(
        db, {"ebay": {}}, item["id"], inventory_id=inv_id, units_per_sale=5,
        # shipped: an unshipped sale is a provisional presale and deliberately
        # does not touch FIFO, so it could not show the multiplier's effect.
        fetch_order=lambda e, oid: _order_payload(oid, "LI-5", title, qty=1,
                                                  price=225.0, listing_id="L5",
                                                  shipped=True))

    sale = db.get_sales()[0]
    assert sale["quantity_sold"] == 5, "a 5-pack was recorded as one unit"
    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 5, f"{10 - remaining} units left the lot, expected 5"


def test_a_bundle_splits_its_price_across_the_units(db):
    """$225 for five is $45 each, not $225 each."""
    import ebay_sync
    inv_id = _inv(db, "Knock Out Collection")
    title = "5x Knock Out Collections"
    item = _queued(db, title, listing_id="L6", qty=1, price=225.0)
    ebay_sync.apply_review_item(
        db, {"ebay": {}}, item["id"], inventory_id=inv_id, units_per_sale=5,
        fetch_order=lambda e, oid: _order_payload(oid, "LI-6", title, qty=1,
                                                  price=225.0, listing_id="L6"))
    sale = db.get_sales()[0]
    assert sale["sale_price"] == 45.0
    assert sale["sale_price"] * sale["quantity_sold"] == 225.0


def test_the_multiplier_is_remembered_for_later_syncs(db):
    import ebay_sync
    inv_id = _inv(db, "Knock Out Collection")
    title = "5x Knock Out Collections"
    item = _queued(db, title, listing_id="L7", qty=1, price=225.0)
    ebay_sync.apply_review_item(
        db, {"ebay": {}}, item["id"], inventory_id=inv_id, units_per_sale=5,
        fetch_order=lambda e, oid: _order_payload(oid, "LI-7", title, qty=1,
                                                  price=225.0, listing_id="L7"))
    assert db.get_ebay_match(db.ebay_match_key(listing_id="L7"))["units_per_sale"] == 5


def test_an_ordinary_listing_is_unaffected(db):
    import ebay_sync
    inv_id = _inv(db, "Single Box")
    title = "Single Box Sealed"
    item = _queued(db, title, listing_id="L8", qty=2, price=100.0)
    ebay_sync.apply_review_item(
        db, {"ebay": {}}, item["id"], inventory_id=inv_id,
        fetch_order=lambda e, oid: _order_payload(oid, "LI-8", title, qty=2,
                                                  price=100.0, listing_id="L8"))
    assert db.get_sales()[0]["quantity_sold"] == 2


def test_decoration_before_the_count_does_not_hide_it():
    """Real titles open with a fire emoji, a tick, an asterisk. The count is
    rarely at position 0, and anchoring there missed a 3X bundle outright."""
    import ebay_sync
    assert ebay_sync.pack_size_hint("\U0001f525 3X CONFIRMED PRESALE POKEMON") == 3
    assert ebay_sync.pack_size_hint("✅ 2x Booster Box") == 2
    assert ebay_sync.pack_size_hint("*** 4X Elite Trainer Box") == 4


def test_stripping_decoration_does_not_invent_a_count():
    """Only a count at the START counts -- a number later in the title is
    describing the product, not how many are in the box."""
    import ebay_sync
    assert ebay_sync.pack_size_hint("\U0001f525 Pokemon TCG 30th Anniversary") is None
    assert ebay_sync.pack_size_hint("Hot Wheels 2026 RLC Ferrari F40") is None
    assert ebay_sync.pack_size_hint("✅PRESALE✅Pokemon 30th") is None


# ── Sold, but still arriving ──────────────────────────────────────────────────
# Picking an incoming order used to send ignore:true, which marked the listing
# permanently ignored -- the sale was silently thrown away and could never
# appear anywhere. Selling goods that have not landed is a PRESALE, and the
# presales machinery already turns one into a real sale on arrival.

def _incoming_order(db, name="Booster Case", qty=10, amount=100.0):
    conn = db.get_conn()
    conn.execute("INSERT INTO orders (merchant, order_number, status, item_description, "
                 "amount, quantity) VALUES ('Kmart','K-1','confirmed',?,?,?)", (name, amount, qty))
    oid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit(); conn.close()
    return oid


def test_matching_an_incoming_order_records_a_presale(db):
    import ebay_sync
    oid = _incoming_order(db)
    item = _queued(db, "Booster Case PRESALE", listing_id="L9", qty=2, price=200.0)

    out = ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], order_id=oid)

    assert out.get("presold") == 2, out
    rows = [p for p in db.get_presales() if p["order_id"] == oid]
    assert len(rows) == 1
    assert rows[0]["quantity"] == 2
    assert rows[0]["platform"] == "eBay"


def test_a_presale_records_no_sale_and_moves_no_stock(db):
    """The goods are not yours yet -- that is the user's rule."""
    import ebay_sync
    oid = _incoming_order(db)
    item = _queued(db, "Booster Case PRESALE", listing_id="L10", qty=1, price=100.0)
    ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], order_id=oid)
    assert db.get_sales() == []


def test_a_bundle_presale_commits_every_unit(db):
    import ebay_sync
    oid = _incoming_order(db)
    item = _queued(db, "3x Booster Case", listing_id="L11", qty=1, price=300.0)
    out = ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], order_id=oid,
                                      units_per_sale=3)
    assert out["presold"] == 3


def test_an_order_match_is_not_marked_ignored(db):
    """Ignoring it is what made the sale vanish for good."""
    import ebay_sync
    oid = _incoming_order(db)
    item = _queued(db, "Booster Case PRESALE", listing_id="L12")
    ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], order_id=oid)
    m = db.get_ebay_match(db.ebay_match_key(listing_id="L12"))
    assert not m["ignored"]
    assert m["order_id"] == oid
