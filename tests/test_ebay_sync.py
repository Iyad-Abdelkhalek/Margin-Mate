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
