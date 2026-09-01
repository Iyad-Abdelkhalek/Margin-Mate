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
