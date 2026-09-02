"""Repairing Kmart names that were truncated at ingestion.

Kmart cuts product names at 50 characters in its emails, and the invoice is the
only Kmart mail that carries line items at all. So the one email enrichment can
run on arrives while the order is still unshipped -- which is exactly when
Kmart's guest order route returns no line items to resolve names against. By the
time the order ships and the names do exist, no email carries items, the
`rec.items` guard is false, and enrichment never runs again.

The result is a name that is stuck truncated forever: eleven of the user's Kmart
orders sat at 49-50 characters ("...30th Celebration Pokemo", "...Tech S"),
which then has to be matched against eBay titles.

So later Kmart emails repair what is already stored, rather than only enriching
what they happen to carry.
"""
import email
import pathlib

import pytest

import database as db
import email_parser

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "emails" / "kmart"


def _msg(name):
    return email.message_from_bytes((FIXTURES / name).read_bytes())


def _order_with(db_, name, sku="43818549", order_number="642615466"):
    oid = db_.save_order_record(
        {"merchant": "Kmart", "order_number": order_number, "status": "confirmed",
         "item_description": name, "amount": 99.0, "currency": "AUD"},
        [{"name": name, "sku": sku, "quantity": 1, "unit_price": 99.0}])
    return oid


TRUNCATED = "Pokemon Trading Card Game: 30th Celebration Pokemo"   # 49 chars, mid-word
FULL = "Pokemon Trading Card Game: 30th Celebration Pokemon Center Poster Collection"


# ── Spotting a truncated name ─────────────────────────────────────────────────

def test_a_name_at_the_cut_length_is_flagged(db):
    _order_with(db, TRUNCATED)
    pending = db.order_items_needing_names("642615466")
    assert [p["sku"] for p in pending] == ["43818549"]


def test_a_short_name_is_left_alone(db):
    """No network call for an order whose names are already complete."""
    _order_with(db, "Pokemon TCG: 30th Celebration Booster Bundle")   # 43 chars
    assert db.order_items_needing_names("642615466") == []


def test_an_item_with_no_sku_cannot_be_resolved(db):
    """The SKU is the only key back to the real product, so no SKU means skip."""
    db.save_order_record(
        {"merchant": "Kmart", "order_number": "642615466", "status": "confirmed",
         "amount": 99.0, "currency": "AUD"},
        [{"name": TRUNCATED, "sku": None, "quantity": 1, "unit_price": 99.0}])
    assert db.order_items_needing_names("642615466") == []


def test_another_merchants_long_name_is_not_touched(db):
    db.save_order_record(
        {"merchant": "Amazon", "order_number": "642615466", "status": "confirmed",
         "amount": 99.0, "currency": "AUD"},
        [{"name": TRUNCATED, "sku": "43818549", "quantity": 1, "unit_price": 99.0}])
    assert db.order_items_needing_names("642615466") == []


# ── Writing the repaired name back ────────────────────────────────────────────

def test_the_full_name_replaces_the_truncated_one(db):
    oid = _order_with(db, TRUNCATED)
    item = db.order_items_needing_names("642615466")[0]
    assert db.set_order_item_name(item["id"], FULL) is True
    assert db.get_order_items(oid)[0]["name"] == FULL


def test_the_orders_summary_line_is_kept_in_step(db):
    """item_description is what the Orders list renders, so a repaired line item
    that left the summary stale would look like nothing had been fixed."""
    oid = _order_with(db, TRUNCATED)
    item = db.order_items_needing_names("642615466")[0]
    db.set_order_item_name(item["id"], FULL)
    conn = db.get_conn()
    desc = conn.execute("SELECT item_description FROM orders WHERE id = ?", (oid,)).fetchone()[0]
    conn.close()
    assert desc == FULL


def test_an_empty_name_is_refused(db):
    """A failed lookup must never blank out the name we already had."""
    oid = _order_with(db, TRUNCATED)
    item = db.order_items_needing_names("642615466")[0]
    assert db.set_order_item_name(item["id"], "") is False
    assert db.get_order_items(oid)[0]["name"] == TRUNCATED


# ── The repair pass ───────────────────────────────────────────────────────────

def test_a_dispatch_email_repairs_the_stored_name(db, monkeypatch):
    _order_with(db, TRUNCATED)
    monkeypatch.setattr(email_parser.database, "order_items_needing_names",
                        db.order_items_needing_names, raising=False)
    import kmart_order
    monkeypatch.setattr(kmart_order, "extract_order_hash", lambda *a, **k: "HASH")
    monkeypatch.setattr(kmart_order, "fetch_order_by_hash",
                        lambda *a, **k: {"items": [{"sku": "43818549", "name": FULL}]})

    fixed = email_parser._repair_truncated_kmart_names(_msg("shipped.eml"), "642615466",
                                                       database_mod=db)
    assert fixed == 1
    assert db.order_items_needing_names("642615466") == []


def test_an_unshipped_order_makes_no_change(db, monkeypatch):
    """Kmart exposes no line items before dispatch -- that must be a quiet
    no-op, not a name blanked out or an exception."""
    oid = _order_with(db, TRUNCATED)
    import kmart_order
    monkeypatch.setattr(kmart_order, "extract_order_hash", lambda *a, **k: "HASH")
    monkeypatch.setattr(kmart_order, "fetch_order_by_hash", lambda *a, **k: {"items": []})

    assert email_parser._repair_truncated_kmart_names(_msg("shipped.eml"), "642615466",
                                                      database_mod=db) == 0
    assert db.get_order_items(oid)[0]["name"] == TRUNCATED


def test_a_healthy_order_never_calls_kmart(db, monkeypatch):
    """The guard has to be the cheap query, not the network round-trip."""
    _order_with(db, "Pokemon TCG: 30th Celebration Booster Bundle")
    import kmart_order

    def _boom(*a, **k):
        pytest.fail("Kmart was contacted for an order with no truncated names")

    monkeypatch.setattr(kmart_order, "extract_order_hash", _boom)
    monkeypatch.setattr(kmart_order, "fetch_order_by_hash", _boom)
    assert email_parser._repair_truncated_kmart_names(_msg("shipped.eml"), "642615466",
                                                      database_mod=db) == 0


def test_a_sku_the_order_does_not_mention_is_left_alone(db):
    oid = _order_with(db, TRUNCATED)
    import kmart_order
    from unittest.mock import patch
    with patch.object(kmart_order, "extract_order_hash", return_value="H"), \
         patch.object(kmart_order, "fetch_order_by_hash",
                      return_value={"items": [{"sku": "99999999", "name": "Something Else"}]}):
        assert email_parser._repair_truncated_kmart_names(_msg("shipped.eml"), "642615466",
                                                          database_mod=db) == 0
    assert db.get_order_items(oid)[0]["name"] == TRUNCATED


def test_a_name_longer_than_the_cut_is_never_flagged(db):
    """The repaired name is itself long. A `LENGTH >= 49` test would flag it
    again and re-query Kmart on every later email for that order, forever."""
    _order_with(db, FULL)                    # 76 chars
    assert db.order_items_needing_names("642615466") == []
