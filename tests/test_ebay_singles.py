"""eBay sales of single cards are skipped as they sync; sealed product is not."""
import ebay_singles as es
import ebay_sync


def test_the_category_decides():
    cat = "Toys & Hobbies|Collectable Card Games|CCG Individual Cards"
    assert es.is_single("Charizard ex 125/165 PSA 10", cat)
    assert not es.is_single("Pokemon 151 Booster Bundle", "Toys & Hobbies|Collectable Card Games|CCG Sealed Boxes")
    assert es.is_single("Kimi Antonelli Card", "Sporting Goods|Sports Trading Cards|Trading Card Singles")


def test_sealed_sets_filed_as_singles_are_not_singles():
    """The user's own call: these are sealed product, whatever eBay files them under."""
    cat = "Toys & Hobbies|Collectable Card Games|CCG Individual Cards"
    assert not es.is_single("Pokemon TCG First Partner Illustration Collection Series 2 Unova GEN 5 Set NM", cat)
    assert not es.is_single("Arsenal Topps 25/26 Winners Collection SHIPS IN AUGUST", cat)
    assert es.is_single("Some New Box", cat, {"ebay": {}})
    assert not es.is_single("Some New Box", cat, {"ebay": {"not_singles": ["new box"]}})


def test_without_a_category_the_title_decides():
    assert es.is_single("Dondozo ex 211/182 Ultra Rare Destined Rivals", None)
    assert es.is_single("Pokemon TCG White Flare Singles - Pick Your Card", None)
    assert not es.is_single("Steam Controller Black Bluetooth Gen 2", None)


def _order(title, line="L1"):
    return {"orderId": "O1", "creationDate": "2026-09-01T00:00:00Z", "lineItems": [{
        "lineItemId": line, "legacyItemId": "1", "title": title, "quantity": 1,
        "lineItemCost": {"value": "20.00", "currency": "AUD"}}]}


def test_a_single_is_skipped_and_never_asked_about_again(db):
    r = ebay_sync.apply_order(db, _order("Dondozo ex 211/182 Ultra Rare"), {})
    assert r.get("singles") == 1 and r["review"] == 0
    assert "O1:L1" in db.dismissed_refs()
    r = ebay_sync.apply_order(db, _order("Dondozo ex 211/182 Ultra Rare"), {})
    assert r.get("singles", 0) == 0 and r["review"] == 0


def test_sealed_product_still_goes_to_review(db):
    r = ebay_sync.apply_order(db, _order("Pokemon TCG 30th Celebration Elite Trainer Box"), {})
    assert r["review"] == 1 and not r.get("singles")


def test_the_rule_can_be_switched_off(db):
    r = ebay_sync.apply_order(db, _order("Dondozo ex 211/182"), {"ebay": {"skip_singles": False}})
    assert r["review"] == 1


def test_a_single_box_is_not_a_single_card():
    assert not es.is_single("Single Box Sealed", None)


def test_a_sale_from_before_the_ledger_began_is_skipped(db):
    order = {**_order("Pokemon TCG 30th Celebration Elite Trainer Box"), "creationDate": "2026-06-23T00:00:00Z"}
    r = ebay_sync.apply_order(db, order, {"ebay": {"ledger_start": "2026-07-01"}})
    assert r.get("before_start") == 1 and r["review"] == 0
    assert "O1:L1" in db.dismissed_refs()


def test_an_early_morning_sale_keeps_its_local_date():
    """4:12am on 5 Oct in Melbourne is 4 Oct in UTC."""
    assert ebay_sync.local_date("2026-10-04T17:12:00.000Z") == "2026-10-05"
    assert ebay_sync.local_date("2026-10-04T09:00:00.000Z") == "2026-10-04"
    assert ebay_sync.local_date(None) is None
