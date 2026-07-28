"""Merging inventory rows that are the same product under different wording.

The Claude call is mocked throughout — the suite must be offline, deterministic
and free. What's tested is the pairing, the verdict cache, and above all that a
merge moves stock, batches and sales rather than losing them.
"""
import inventory_dedupe as dd


REAL_PAIR = (
    "Pokemon TCG - First Partner Illustration Collection Series 2",
    "Pokemon TCG: First Partners Illustration Collection Series 2 - Assorted",
)


def _inv(**kw):
    base = {"id": 1, "product_name": "x", "quantity": 0, "cost_price": 0, "retailer": None}
    base.update(kw)
    return base


def test_the_users_real_split_pair_is_proposed():
    """These two rows sat in inventory as separate products; the scan has to
    put them in front of the user."""
    inventory = [_inv(id=7, product_name=REAL_PAIR[1]),
                 _inv(id=9, product_name=REAL_PAIR[0])]
    pairs = dd.candidate_pairs(inventory)
    assert len(pairs) == 1 and pairs[0]["fuzzy"] > 90


def test_unrelated_products_are_never_sent_to_the_model():
    inventory = [_inv(id=1, product_name="Pokemon TCG 30th Celebration Mini Tin"),
                 _inv(id=2, product_name="LEGO Star Wars Millennium Falcon")]
    assert dd.candidate_pairs(inventory) == []


def test_pair_key_is_order_independent():
    assert dd.pair_key(*REAL_PAIR) == dd.pair_key(*reversed(REAL_PAIR))


def test_fuzzy_alone_would_merge_two_different_products():
    """The reason Claude adjudicates rather than a score threshold: two products
    from the same range score as high as the genuine duplicate."""
    inventory = [_inv(id=1, product_name="Pokemon TCG - 30th Celebration: Mini Tin"),
                 _inv(id=2, product_name="Pokemon TCG - 30th Celebration: Booster Bundle")]
    assert dd.candidate_pairs(inventory)[0]["fuzzy"] >= dd.MIN_PAIR_SCORE


def test_only_pairs_claude_calls_the_same_are_returned(db, monkeypatch):
    monkeypatch.setattr(dd, "_ask_claude", lambda pairs, cfg: {
        i: {"same": "Assorted" in p["b"]["product_name"] or "Assorted" in p["a"]["product_name"],
            "confidence": 0.95, "reason": "shelf variant wording"}
        for i, p in enumerate(pairs)})

    inventory = [_inv(id=7, product_name=REAL_PAIR[1]),
                 _inv(id=9, product_name=REAL_PAIR[0]),
                 _inv(id=3, product_name="Pokemon TCG - 30th Celebration: Mini Tin"),
                 _inv(id=4, product_name="Pokemon TCG - 30th Celebration: Booster Bundle")]
    out = dd.find_duplicates(db, inventory=inventory)
    names = {(p["keep"]["id"], p["drop"]["id"]) for p in out["pairs"]}
    assert names == {(7, 9)} or names == {(9, 7)}


def test_a_verdict_is_cached_so_a_rescan_is_free(db, monkeypatch):
    calls = []
    monkeypatch.setattr(dd, "_ask_claude", lambda pairs, cfg: (
        calls.append(len(pairs)) or
        {i: {"same": True, "confidence": 0.9, "reason": "same"} for i in range(len(pairs))}))

    inventory = [_inv(id=7, product_name=REAL_PAIR[1]), _inv(id=9, product_name=REAL_PAIR[0])]
    dd.find_duplicates(db, inventory=inventory)
    second = dd.find_duplicates(db, inventory=inventory)
    assert calls == [1]                        # asked once, then served from cache
    assert len(second["pairs"]) == 1 and second["asked"] == 0


def test_a_pair_the_user_rejected_stops_being_suggested(db, monkeypatch):
    monkeypatch.setattr(dd, "_ask_claude", lambda pairs, cfg: {
        i: {"same": True, "confidence": 0.99, "reason": "same"} for i in range(len(pairs))})
    inventory = [_inv(id=7, product_name=REAL_PAIR[1]), _inv(id=9, product_name=REAL_PAIR[0])]
    assert dd.find_duplicates(db, inventory=inventory)["pairs"]

    db.reject_duplicate(*REAL_PAIR)
    assert dd.find_duplicates(db, inventory=inventory)["pairs"] == []


def test_a_hallucinated_index_is_discarded(db, monkeypatch):
    """A verdict pointing at a pair that wasn't asked about would attach the
    model's answer to the wrong two products."""
    monkeypatch.setattr(dd, "_ask_claude", lambda pairs, cfg: {
        99: {"same": True, "confidence": 1.0, "reason": "nope"}})
    inventory = [_inv(id=7, product_name=REAL_PAIR[1]), _inv(id=9, product_name=REAL_PAIR[0])]
    # _ask_claude is mocked past its own guard, so this proves find_duplicates
    # doesn't index blindly into the pair list either.
    out = dd.find_duplicates(db, inventory=inventory)
    assert out["pairs"] == []


def test_no_api_key_reports_instead_of_guessing(db, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MM_ANTHROPIC_KEY", raising=False)
    inventory = [_inv(id=7, product_name=REAL_PAIR[1]), _inv(id=9, product_name=REAL_PAIR[0])]
    out = dd.find_duplicates(db, cfg={}, inventory=inventory)
    assert out["pairs"] == [] and "API key" in out["error"]


# ── Merging ──────────────────────────────────────────────────────────────────

def _two_rows(db):
    keep = db.add_inventory_item({"product_name": REAL_PAIR[0], "retailer": "Discord",
                                  "quantity": 6, "cost_price": 67.5, "sale_price": 0})
    drop = db.add_inventory_item({"product_name": REAL_PAIR[1], "retailer": "Target",
                                  "quantity": 2, "cost_price": 30.0, "sale_price": 0})
    return keep, drop


def test_merge_sums_stock_and_weights_the_cost(db):
    keep, drop = _two_rows(db)
    out = db.merge_inventory_items(keep, drop)
    assert out["quantity"] == 8
    assert out["cost_price"] == round((67.5 * 6 + 30.0 * 2) / 8, 4)
    assert [i["id"] for i in db.get_inventory()] == [keep]


def test_merge_moves_batches_so_fifo_cost_survives(db):
    keep, drop = _two_rows(db)
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory_batches (inventory_id, quantity_remaining, "
                 "cost_per_unit, received_at, quantity_received) VALUES (?, 2, 30.0, ?, 2)",
                 (drop, "2026-07-01T00:00:00"))
    conn.commit(); conn.close()

    db.merge_inventory_items(keep, drop)
    conn = db.get_conn()
    rows = conn.execute("SELECT inventory_id FROM inventory_batches").fetchall()
    conn.close()
    assert [r["inventory_id"] for r in rows] == [keep]
    # oldest batch first: the 2 units at 30.00 are consumed before anything else
    assert db.get_fifo_cost(keep, 2) == 60.0


def test_merge_keeps_the_sales_history_of_both_rows(db):
    keep, drop = _two_rows(db)
    db.record_sale({"inventory_id": drop, "quantity_sold": 1, "sale_price": 80,
                    "sale_date": "2026-07-20", "platform": "eBay"})
    db.merge_inventory_items(keep, drop)
    sales = db.get_sales()
    assert len(sales) == 1 and sales[0]["inventory_id"] == keep


def test_merge_remembers_the_dropped_wording_so_it_does_not_re_split(db):
    """The next Target order says "…Series 2 - Assorted" again; it has to land
    on the surviving row instead of creating the duplicate back."""
    import product_matcher
    keep, drop = _two_rows(db)
    db.merge_inventory_items(keep, drop)

    cached = db.get_product_match(product_matcher.normalise(REAL_PAIR[1]), "Target")
    assert cached and cached["inventory_id"] == keep

    db.upsert_order_by_uid({"merchant": "Target", "order_number": "T-1", "email_uid": "t-1",
                            "item_description": REAL_PAIR[1], "quantity": 3, "amount": 90.0,
                            "status": "delivered", "order_date": "2026-07-28"})
    assert len(db.get_inventory()) == 1
    assert db.get_inventory()[0]["quantity"] == 11          # 6 + 2 + 3


def test_merge_records_what_was_folded_in(db):
    keep, drop = _two_rows(db)
    db.merge_inventory_items(keep, drop)
    notes = db.get_inventory()[0]["notes"] or ""
    assert "Assorted" in notes and "2 unit" in notes


def test_merging_an_item_into_itself_is_refused(db):
    keep, _ = _two_rows(db)
    try:
        db.merge_inventory_items(keep, keep)
    except ValueError:
        return
    raise AssertionError("merging a row into itself must be refused")


def test_merge_of_a_missing_row_changes_nothing(db):
    keep, _ = _two_rows(db)
    before = db.get_inventory()
    try:
        db.merge_inventory_items(keep, 9999)
    except ValueError:
        pass
    assert db.get_inventory() == before
