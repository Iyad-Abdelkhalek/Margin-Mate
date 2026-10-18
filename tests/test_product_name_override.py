"""Applying product names supplied by hand, because Kmart does not have them.

Verified live 2026-09-02 against the signed-in Kmart account: the 50-character
cut is in Kmart's OWN order record, not just the email. getOrderByHash returns
the identical 49-character "Pokemon Trading Card Game: 30th Celebration Pokemo"
behind the login, and getProductsDetails returns [] for every one of these
delisted pre-order keycodes even from inside the authenticated browser. So no
Kmart surface holds the full name and no amount of scraping will find it.

That makes a person the only source, and this is how their list is applied. The
product_cache write is the part that matters beyond today: kmart_lookup checks
the cache before any live lookup, so a future order of the same SKU comes in
correctly named at ingestion, with no network call and no repeat of this.
"""
FULL = "Pokemon Trading Card Game: 30th Celebration Pokemon Center Poster Collection"
TRUNCATED = "Pokemon Trading Card Game: 30th Celebration Pokemo"      # 49 — the cut


def _order(db, name, sku="43818549", order_number="642615466", merchant="Kmart"):
    return db.save_order_record(
        {"merchant": merchant, "order_number": order_number, "status": "confirmed",
         "item_description": name, "amount": 99.0, "currency": "AUD"},
        [{"name": name, "sku": sku, "quantity": 1, "unit_price": 99.0}])


def test_a_supplied_name_replaces_the_truncated_one(db):
    oid = _order(db, TRUNCATED)
    out = db.apply_product_names({"43818549": FULL})
    assert out["updated"] == 1
    assert db.get_order_items(oid)[0]["name"] == FULL


def test_every_order_holding_that_sku_is_updated(db):
    """The same product spans several separate orders; fixing only the first
    would leave the rest reading truncated."""
    _order(db, TRUNCATED, sku="43818563", order_number="642711901")
    _order(db, TRUNCATED, sku="43818563", order_number="642865203")
    assert db.apply_product_names({"43818563": FULL})["updated"] == 2
    assert db.all_truncated_kmart_items() == []


def test_the_name_is_cached_so_future_orders_come_in_correct(db):
    """The durable half. kmart_lookup.resolve_product_name checks the cache
    first, so the next order of this SKU is named right at ingestion."""
    _order(db, TRUNCATED)
    db.apply_product_names({"43818549": FULL})
    assert db.get_cached_product("Kmart", "43818549") == FULL


def test_a_sku_that_was_never_ordered_is_still_cached_and_reported(db):
    """A SKU not in any order is not an error — it is a name banked for a future
    order — but it must be reported so a typo in the list is visible."""
    _order(db, TRUNCATED, sku="43818549")
    out = db.apply_product_names({"99999999": "Some Other Product"})
    assert out["updated"] == 0
    assert out["unmatched"] == ["99999999"]
    assert db.get_cached_product("Kmart", "99999999") == "Some Other Product"


def test_re_applying_the_same_list_changes_nothing(db):
    """Running it twice must not report phantom updates."""
    _order(db, TRUNCATED)
    assert db.apply_product_names({"43818549": FULL})["updated"] == 1
    assert db.apply_product_names({"43818549": FULL})["updated"] == 0


def test_the_orders_summary_line_is_kept_in_step(db):
    """item_description is what the Orders list renders."""
    oid = _order(db, TRUNCATED)
    db.apply_product_names({"43818549": FULL})
    conn = db.get_conn()
    desc = conn.execute("SELECT item_description FROM orders WHERE id = ?", (oid,)).fetchone()[0]
    conn.close()
    assert desc == FULL


def test_another_merchants_item_with_the_same_sku_is_untouched(db):
    """SKUs are only unique within a retailer."""
    other = _order(db, "Amazon Thing", sku="43818549",
                   order_number="A-1", merchant="Amazon")
    _order(db, TRUNCATED, sku="43818549", order_number="642615466")
    db.apply_product_names({"43818549": FULL})
    assert db.get_order_items(other)[0]["name"] == "Amazon Thing"


def test_blank_entries_are_skipped_rather_than_wiping_a_name(db):
    """A stray empty line in a pasted list must never blank a product name."""
    oid = _order(db, TRUNCATED)
    out = db.apply_product_names({"43818549": "", "": FULL, "43818570": "   "})
    assert out["updated"] == 0 and out["cached"] == 0
    assert db.get_order_items(oid)[0]["name"] == TRUNCATED


def test_whitespace_in_a_supplied_name_is_normalised(db):
    oid = _order(db, TRUNCATED)
    db.apply_product_names({"43818549": "  Pokemon   TCG\n Poster  "})
    assert db.get_order_items(oid)[0]["name"] == "Pokemon TCG Poster"


def test_an_empty_mapping_is_a_no_op(db):
    oid = _order(db, TRUNCATED)
    assert db.apply_product_names({}) == {"updated": 0, "cached": 0, "unmatched": []}
    assert db.get_order_items(oid)[0]["name"] == TRUNCATED


def test_the_names_files_comment_block_is_not_cached_as_a_product(db):
    """The file opens with a "_comment" list; applying it at startup cached
    that list as the name of a Kmart product called "_comment"."""
    out = db.apply_product_names({"_comment": ["notes", "more notes"],
                                  "43834044": "Pokemon TCG: 30th Celebration Ultra-Premium Collection"})
    assert out["cached"] == 1
    conn = db.get_conn()
    skus = [r[0] for r in conn.execute("SELECT sku FROM product_cache WHERE retailer = 'Kmart'")]
    conn.close()
    assert skus == ["43834044"]


def test_the_shipped_names_file_is_valid_and_has_no_truncated_names():
    import json
    import pathlib
    names = json.loads((pathlib.Path(__file__).resolve().parent.parent
                        / "data" / "kmart_product_names.json").read_text(encoding="utf-8"))
    products = {k: v for k, v in names.items() if not k.startswith("_")}
    assert products["43834044"] == "Pokemon TCG: 30th Celebration Ultra-Premium Collection"
    assert all(len(v) > 50 or not v.endswith(("Collec", "Assor")) for v in products.values())
