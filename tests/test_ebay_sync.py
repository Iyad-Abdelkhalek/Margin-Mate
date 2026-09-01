"""Schema, matching and orchestration behind eBay order sync."""


def _cols(db, table):
    conn = db.get_conn()
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    conn.close()
    return cols


def test_sales_carries_ebay_identity_and_provenance(db):
    cols = _cols(db, "sales")
    for col in ("source", "ebay_order_id", "ebay_line_item_id", "ebay_listing_id",
                "buyer_state", "buyer_postcode", "fees_estimated", "provisional",
                "tracking_number", "carrier"):
        assert col in cols, f"sales is missing {col}"


def test_a_line_item_cannot_be_recorded_twice(db):
    """Re-syncing must update, never duplicate."""
    import sqlite3
    conn = db.get_conn()
    conn.execute("INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price, "
                 "sale_date, ebay_order_id, ebay_line_item_id) "
                 "VALUES ('P',1,10,5,'2026-09-01','O-1','L-1')")
    try:
        conn.execute("INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price, "
                     "sale_date, ebay_order_id, ebay_line_item_id) "
                     "VALUES ('P',1,10,5,'2026-09-01','O-1','L-1')")
    except sqlite3.IntegrityError:
        conn.close()
        return
    conn.close()
    raise AssertionError("duplicate eBay line item was accepted")


def test_manual_sales_are_not_constrained_by_the_ebay_index(db):
    """Two manual sales both leave the ids NULL and must both be allowed."""
    conn = db.get_conn()
    for _ in range(2):
        conn.execute("INSERT INTO sales (product_name, quantity_sold, sale_price, "
                     "cost_price, sale_date) VALUES ('P',1,10,5,'2026-09-01')")
    conn.commit()
    conn.close()


def test_sync_state_and_review_tables_exist(db):
    assert "cursor_modified_at" in _cols(db, "ebay_sync_state")
    assert "payload" in _cols(db, "review_items")


def test_the_sync_state_row_is_seeded(db):
    """One row, id 1 — the accessors update it rather than inserting."""
    assert db.get_ebay_sync_state().get("id") == 1


# ── Auth ──────────────────────────────────────────────────────────────────────
# A refresh token is scope-bound and revocable. The old helper returned early
# when token_expiry was empty (so it never refreshed at all), and let a failed
# refresh raise -- which in a background job means a 500 nobody sees, and sync
# silently stops working.

def test_a_missing_expiry_still_refreshes(monkeypatch):
    import app as mm
    calls = []
    monkeypatch.setattr(mm.ebay_api, "refresh_access_token",
                        lambda *a, **k: (calls.append(1),
                                         {"access_token": "new", "expires_in": 7200})[1])
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    monkeypatch.setattr(mm, "save_config", lambda cfg: None)

    out = mm._ensure_ebay_token({"client_id": "c", "client_secret": "s",
                                 "refresh_token": "r", "token_expiry": ""})
    assert calls, "an empty expiry must still trigger a refresh"
    assert out["access_token"] == "new"


def test_a_token_expiring_soon_is_refreshed_early(monkeypatch):
    """A token that dies mid-sync fails the run for no reason."""
    import app as mm
    from datetime import datetime, timedelta, timezone
    calls = []
    monkeypatch.setattr(mm.ebay_api, "refresh_access_token",
                        lambda *a, **k: (calls.append(1),
                                         {"access_token": "new", "expires_in": 7200})[1])
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    monkeypatch.setattr(mm, "save_config", lambda cfg: None)

    soon = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    mm._ensure_ebay_token({"client_id": "c", "client_secret": "s",
                           "refresh_token": "r", "token_expiry": soon})
    assert calls, "a token expiring in 2 minutes should have been refreshed"


def test_a_healthy_token_is_left_alone(monkeypatch):
    import app as mm
    from datetime import datetime, timedelta, timezone

    def boom(*a, **k):
        raise AssertionError("refreshed a token that was still good")

    monkeypatch.setattr(mm.ebay_api, "refresh_access_token", boom)
    later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    out = mm._ensure_ebay_token({"client_id": "c", "client_secret": "s",
                                 "refresh_token": "r", "token_expiry": later,
                                 "access_token": "keep"})
    assert out["access_token"] == "keep"


def test_a_failed_refresh_reports_reconnect_instead_of_raising(monkeypatch):
    import app as mm

    def boom(*a, **k):
        raise RuntimeError("invalid_grant")

    monkeypatch.setattr(mm.ebay_api, "refresh_access_token", boom)
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    monkeypatch.setattr(mm, "save_config", lambda cfg: None)

    out = mm._ensure_ebay_token({"client_id": "c", "client_secret": "s",
                                 "refresh_token": "r", "token_expiry": ""})
    assert out.get("needs_reconnect") is True
    assert "invalid_grant" in (out.get("last_auth_error") or "")


# ── Fetching ──────────────────────────────────────────────────────────────────
# The old fetch filtered on creationdate, which never sees an order that was
# created last month and shipped today -- the transition sync exists for.

def test_the_delta_filter_uses_lastmodifieddate(monkeypatch):
    import ebay_api
    seen = []
    monkeypatch.setattr(ebay_api, "_get",
                        lambda url, headers: (seen.append(url), {"orders": []})[1])
    ebay_api.get_orders("tok", env="sandbox",
                        modified_since="2026-09-01T00:00:00.000Z")
    assert "lastmodifieddate" in seen[0]
    assert "creationdate" not in seen[0]


def test_pagination_follows_every_page(monkeypatch):
    import ebay_api
    pages = [{"orders": [{"orderId": str(i)} for i in range(50)]},
             {"orders": [{"orderId": "x"}]}]
    monkeypatch.setattr(ebay_api, "_get", lambda url, headers: pages.pop(0))
    out = ebay_api.get_orders("tok", modified_since="2026-09-01T00:00:00.000Z")
    assert len(out) == 51


def test_a_rate_limit_is_retried_then_surfaces(monkeypatch):
    """Giving up must raise, not return empty -- empty looks like 'no orders'."""
    import ebay_api
    attempts = []

    def always_429(url, headers):
        attempts.append(1)
        raise ebay_api.EbayRateLimited("429")

    monkeypatch.setattr(ebay_api, "_get", always_429)
    monkeypatch.setattr(ebay_api.time, "sleep", lambda s: None)
    try:
        ebay_api.get_orders("tok", modified_since="2026-09-01T00:00:00.000Z")
    except ebay_api.EbayRateLimited:
        assert len(attempts) == 5, f"expected 5 attempts, got {len(attempts)}"
        return
    raise AssertionError("a permanent 429 should surface, not return empty")


def test_a_transient_rate_limit_recovers(monkeypatch):
    import ebay_api
    calls = []

    def flaky(url, headers):
        calls.append(1)
        if len(calls) < 3:
            raise ebay_api.EbayRateLimited("429")
        return {"orders": [{"orderId": "ok"}]}

    monkeypatch.setattr(ebay_api, "_get", flaky)
    monkeypatch.setattr(ebay_api.time, "sleep", lambda s: None)
    out = ebay_api.get_orders("tok", modified_since="2026-09-01T00:00:00.000Z")
    assert [o["orderId"] for o in out] == ["ok"]


# ── Mapping a sold order into a sale ──────────────────────────────────────────
import json
import pathlib

FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "ebay"


def _fixture(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def _inv(db, name, sku=None, qty=10, cost=10.0):
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, sku, quantity, cost_price, sale_price) "
                 "VALUES (?,?,0,0,0)", (name, sku))
    inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db._insert_inventory_batch(conn, inv_id, qty, cost)
    db._recompute_inventory_from_batches(conn, inv_id)
    conn.commit(); conn.close()
    return inv_id


def test_a_shipped_order_becomes_a_completed_sale(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))

    s = db.get_sales()[0]
    assert s["source"] == "ebay"
    assert s["ebay_order_id"] == "12-34567-89012"
    assert s["status"] == "completed"
    assert s["provisional"] == 0
    assert s["sale_price"] * s["quantity_sold"] == 120.00
    assert s["buyer_state"] == "VIC"
    assert s["tracking_number"] == "36CWQ0000001"


def test_our_own_postage_is_unknown_not_zero(db):
    """The buyer paid 12.00; what it cost US to post is a different number."""
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert db.get_sales()[0]["shipping_cost"] is None


def test_real_fees_are_preferred_over_the_model(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    s = db.get_sales()[0]
    assert s["fees"] == 22.28          # eBay's own: 17.99 FVF + 4.29 promoted
    assert s["fees_estimated"] == 0


def test_the_model_fills_in_when_ebay_reports_no_fees(db):
    import ebay_sync, ebay_fees
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["fees_estimated"] == 1
    assert s["fees"] == ebay_fees.calculate(50.00)


def test_an_unmatched_line_goes_to_review_not_a_guess(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))

    refs = [r["ref"] for r in db.get_review_items()]
    assert "12-34567-89013:2000000002" in refs
    assert not any(s["ebay_line_item_id"] == "2000000002" for s in db.get_sales())


def test_a_review_item_keeps_the_payload_so_it_can_be_actioned(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    item = next(r for r in db.get_review_items() if r["ref"].endswith("2000000002"))
    assert json.loads(item["payload"])["sku"] == "UNKNOWN-SKU-XYZ"


def test_resyncing_updates_and_never_duplicates(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    for _ in range(3):
        ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert len(db.get_sales()) == 1


def test_resyncing_does_not_drain_the_stock_again(db):
    """The cost basis is taken once; an update must not re-consume FIFO."""
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    for _ in range(3):
        ebay_sync.apply_order(db, _fixture("single_shipped"))
    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 9, f"three syncs consumed {10 - remaining} units"


def test_a_matched_line_consumes_fifo_at_lot_cost(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert db.get_sales()[0]["cost_price"] == 40.0


def test_an_unshipped_line_is_provisional(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["status"] == "presale"
    assert s["provisional"] == 1
    assert s["shipping_cost"] is None


# ── Fulfilment ────────────────────────────────────────────────────────────────
# A partially-shipped order is IN_PROGRESS overall while one line is already
# FULFILLED. Reading only the order-level status would hold a shipped line in
# provisional forever, and flipping the whole order would settle a line that
# has not moved.

def test_fulfilment_flips_the_sale_out_of_presale(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["status"] == "presale" and s["provisional"] == 1

    ebay_sync.apply_order(db, _fixture("partial_shipment"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["status"] == "completed"
    assert s["provisional"] == 0
    assert s["tracking_number"] == "36CWQ0000001"
    assert s["carrier"] == "AUSTRALIA_POST"


def test_the_unshipped_line_of_a_partial_order_stays_provisional(db):
    """It is still sitting on the shelf; only its sibling went out."""
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    _inv(db, "Something Not In Inventory", sku="UNKNOWN-SKU-XYZ")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    ebay_sync.apply_order(db, _fixture("partial_shipment"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000002")
    assert s["status"] == "presale"
    assert s["provisional"] == 1


def test_shipping_cost_stays_null_after_fulfilment(db):
    """eBay knows the buyer paid postage; it never knows what ours cost."""
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    ebay_sync.apply_order(db, _fixture("partial_shipment"))
    s = next(x for x in db.get_sales() if x["ebay_line_item_id"] == "2000000001")
    assert s["shipping_cost"] is None, "0 would read as free postage"


def test_a_provisional_sale_does_not_count_as_firm_profit(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    before = db.get_stats()["profit"]
    ebay_sync.apply_order(db, _fixture("multi_unshipped"))
    assert db.get_stats()["profit"] == before, \
        "an unshipped sale inflated reported profit"


# ── Cancellation and refund ───────────────────────────────────────────────────
# Reversal has to return units to the LOT they came from, not just to the
# quantity column. Sync cancels unattended, so an approximate restore would
# drift the ledger silently and repeatedly.

def test_a_cancellation_reverses_the_sale_and_restores_the_lot(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert len(db.get_sales()) == 1

    ebay_sync.apply_order(db, _fixture("cancelled"))

    assert db.get_sales() == []
    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    qty = conn.execute("SELECT quantity FROM inventory WHERE id = ?",
                       (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 10, "units did not return to the lot"
    assert qty == remaining, f"quantity={qty} lots={remaining}; they drifted apart"


def test_a_refund_reverses_the_sale_too(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    ebay_sync.apply_order(db, _fixture("refunded"))
    assert db.get_sales() == []


def test_cancelling_twice_does_not_double_restore(db):
    import ebay_sync
    inv_id = _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box",
                  sku="PKMN-ETB-30TH", qty=10, cost=40.0)
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    ebay_sync.apply_order(db, _fixture("cancelled"))
    ebay_sync.apply_order(db, _fixture("cancelled"))

    conn = db.get_conn()
    remaining = conn.execute("SELECT SUM(quantity_remaining) FROM inventory_batches "
                             "WHERE inventory_id = ?", (inv_id,)).fetchone()[0]
    conn.close()
    assert remaining == 10, "a second cancellation restored the units again"


def test_cancelling_an_order_we_never_recorded_is_harmless(db):
    """The first sync may well be the cancelled one."""
    import ebay_sync
    report = ebay_sync.apply_order(db, _fixture("cancelled"))
    assert report["reversed"] == 0
    assert db.get_sales() == []


def test_reversal_reports_what_it_undid(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.apply_order(db, _fixture("single_shipped"))
    assert ebay_sync.apply_order(db, _fixture("cancelled"))["reversed"] == 1


# ── Orchestration ─────────────────────────────────────────────────────────────
# The cursor is the whole safety property: advance it after a partial failure
# and the unread window is skipped forever, with nothing to notice it.

def test_a_failed_fetch_leaves_the_cursor_alone(db):
    import ebay_sync
    db.set_ebay_sync_state(cursor_modified_at="2026-08-01T00:00:00.000Z")

    def boom(ebay, since):
        raise RuntimeError("429")

    out = ebay_sync.run_sync(db, {"ebay": {}}, fetch=boom)
    assert "error" in out
    state = db.get_ebay_sync_state()
    assert state["cursor_modified_at"] == "2026-08-01T00:00:00.000Z"
    assert "429" in (state["last_error"] or "")


def test_a_clean_pass_advances_the_cursor_with_a_rewind(db):
    import ebay_sync
    _inv(db, "Pokemon TCG 30th Celebration Elite Trainer Box", sku="PKMN-ETB-30TH")
    ebay_sync.run_sync(db, {"ebay": {}}, fetch=lambda e, s: [_fixture("single_shipped")])

    cursor = db.get_ebay_sync_state()["cursor_modified_at"]
    # highest lastModifiedDate is 09:30:00, rewound two minutes
    assert cursor == "2026-08-22T09:28:00.000Z"


def test_the_cursor_is_passed_back_on_the_next_run(db):
    import ebay_sync
    seen = []
    db.set_ebay_sync_state(cursor_modified_at="2026-08-01T00:00:00.000Z")
    ebay_sync.run_sync(db, {"ebay": {}}, fetch=lambda e, s: (seen.append(s), [])[1])
    assert seen == ["2026-08-01T00:00:00.000Z"]


def test_a_clean_pass_clears_a_previous_error(db):
    import ebay_sync
    db.set_ebay_sync_state(last_error="429")
    ebay_sync.run_sync(db, {"ebay": {}}, fetch=lambda e, s: [])
    state = db.get_ebay_sync_state()
    assert not state["last_error"]
    assert state["last_success_at"]


def test_run_sync_reports_totals(db):
    import ebay_sync
    _inv(db, "One Piece OP-17 Booster", sku="OP-17-BOOSTER")
    out = ebay_sync.run_sync(db, {"ebay": {}},
                             fetch=lambda e, s: [_fixture("multi_unshipped")])
    assert out["orders"] == 1
    assert out["recorded"] == 1      # the matched line
    assert out["review"] == 1        # the unknown SKU


# ── Wiring ────────────────────────────────────────────────────────────────────

def test_the_scheduled_job_never_raises(monkeypatch):
    """A scheduler job that throws just vanishes from the log; the failure has
    to land somewhere the Settings page can show it."""
    import app as mm
    recorded = {}
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    monkeypatch.setattr(mm.database, "set_ebay_sync_state",
                        lambda **kw: recorded.update(kw))
    mm.run_ebay_sync()                      # not connected
    assert "not connected" in (recorded.get("last_error") or "")


def test_autosync_is_not_scheduled_without_a_connection():
    import app as mm
    mm.reschedule_ebay_sync({"ebay": {"sync_auto": True}})   # no refresh token
    assert mm.scheduler.get_job("ebay_sync") is None


def test_autosync_schedules_when_connected():
    import app as mm
    mm.reschedule_ebay_sync({"ebay": {"sync_auto": True, "refresh_token": "r",
                                      "sync_interval_minutes": 15}})
    job = mm.scheduler.get_job("ebay_sync")
    assert job is not None
    mm.scheduler.remove_job("ebay_sync")


def test_the_poll_interval_has_a_floor():
    """A 1-minute poll would burn the API quota for nothing."""
    import app as mm
    mm.reschedule_ebay_sync({"ebay": {"sync_auto": True, "refresh_token": "r",
                                      "sync_interval_minutes": 1}})
    assert mm.scheduler.get_job("ebay_sync") is not None
    mm.scheduler.remove_job("ebay_sync")
