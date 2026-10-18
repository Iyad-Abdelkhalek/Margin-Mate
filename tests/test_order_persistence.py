"""Persistence of parsed OrderRecords: order_items, new columns, review queue,
and the EmailChecker → retailer_parsers integration."""
import email
import pathlib

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "emails"


def load(name):
    return email.message_from_bytes((FIXTURES / name).read_bytes())


def _order_dict(**overrides):
    base = {
        "merchant": "Target",
        "order_number": "582131072",
        "status": "confirmed",
        "item_description": "Pokemon TCG: First Partners",
        "amount": 30.0,
        "currency": "AUD",
        "order_date": "2026-07-03",
        "email_uid": "Target:1",
        "quantity": 1,
        "delivery_method": "delivery",
        "estimated_delivery": None,
        "pickup_location": None,
        "tracking_number": None,
        "tracking_url": None,
        "carrier": None,
    }
    base.update(overrides)
    return base


ITEM = {"name": "Pokemon TCG: First Partners", "sku": "72979174", "quantity": 1, "unit_price": 30.0}


# ── Schema ───────────────────────────────────────────────────────────────────

def test_schema_has_order_items_and_new_order_columns(db):
    conn = db.get_conn()
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(order_items)").fetchall()}
    assert {"id", "order_id", "name", "sku", "quantity", "unit_price"} <= cols
    ocols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
    assert {"delivery_method", "estimated_delivery", "pickup_location"} <= ocols
    fcols = {r["name"] for r in conn.execute("PRAGMA table_info(parse_failures)").fetchall()}
    assert {"email_uid", "merchant_guess", "email_subject", "reasons", "status"} <= fcols
    conn.close()


# ── save_order_record ────────────────────────────────────────────────────────

def test_save_inserts_order_with_items(db):
    order_id = db.save_order_record(_order_dict(), [ITEM])
    assert order_id is not None
    conn = db.get_conn()
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
    conn.close()
    assert order["delivery_method"] == "delivery"
    assert len(items) == 1
    assert items[0]["sku"] == "72979174"
    assert items[0]["unit_price"] == 30.0


def test_same_email_uid_is_deduplicated(db):
    db.save_order_record(_order_dict(), [ITEM])
    result = db.save_order_record(_order_dict(), [ITEM])
    assert result is None
    conn = db.get_conn()
    n = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    conn.close()
    assert n == 1


def test_status_upgrade_merges_into_same_order_and_keeps_items(db):
    db.save_order_record(_order_dict(), [ITEM])
    # Delivered notice: new email_uid, same order number, no items in the email
    upd = _order_dict(status="delivered", email_uid="Target:2", amount=None, item_description=None)
    db.save_order_record(upd, [])
    conn = db.get_conn()
    orders = conn.execute("SELECT * FROM orders").fetchall()
    items = conn.execute("SELECT * FROM order_items").fetchall()
    conn.close()
    assert len(orders) == 1
    assert orders[0]["status"] == "delivered"
    assert len(items) == 1                     # items from the confirmation survive


def test_shipped_update_adds_tracking_and_replaces_items_without_duplicating(db):
    db.save_order_record(_order_dict(), [ITEM])
    upd = _order_dict(status="shipped", email_uid="Target:2",
                      tracking_number="GPM00000001", carrier="GoPeople",
                      estimated_delivery="2026-07-10")
    db.save_order_record(upd, [ITEM])
    conn = db.get_conn()
    order = conn.execute("SELECT * FROM orders").fetchone()
    n_items = conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0]
    conn.close()
    assert order["status"] == "shipped"
    assert order["tracking_number"] == "GPM00000001"
    assert order["estimated_delivery"] == "2026-07-10"
    assert n_items == 1


def test_downgrade_status_is_ignored(db):
    db.save_order_record(_order_dict(status="shipped"), [ITEM])
    db.save_order_record(_order_dict(status="confirmed", email_uid="Target:2"), [ITEM])
    conn = db.get_conn()
    order = conn.execute("SELECT * FROM orders").fetchone()
    conn.close()
    assert order["status"] == "shipped"


def test_delete_order_removes_its_items(db):
    order_id = db.save_order_record(_order_dict(), [ITEM])
    db.delete_order(order_id)
    conn = db.get_conn()
    n = conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0]
    conn.close()
    assert n == 0


# ── Review queue ─────────────────────────────────────────────────────────────

def test_parse_failure_recorded_once_and_listed(db):
    db.record_parse_failure("Target:99", "Target", "Weird subject", "t@t.com",
                            "Mon, 06 Jul 2026", ["could not determine status"])
    db.record_parse_failure("Target:99", "Target", "Weird subject", "t@t.com",
                            "Mon, 06 Jul 2026", ["could not determine status"])
    failures = db.get_parse_failures()
    assert len(failures) == 1
    assert failures[0]["email_uid"] == "Target:99"
    assert "could not determine status" in failures[0]["reasons"]


def test_review_api_routes(db):
    import app as app_module
    client = app_module.app.test_client()
    db.record_parse_failure("Target:99", "Target", "Weird subject", "t@t.com",
                            "Mon, 06 Jul 2026", ["could not determine status"])
    r = client.get("/api/review")
    assert r.status_code == 200
    failures = r.get_json()
    assert len(failures) == 1
    assert client.post(f"/api/review/{failures[0]['id']}/resolve").status_code == 200
    assert client.get("/api/review").get_json() == []


# ── EmailChecker integration ─────────────────────────────────────────────────

def test_process_message_uses_registry_and_persists_items(db):
    import email_parser as ep
    checker = ep.EmailChecker({"merchants": {}})
    added = checker._process(load("target/confirmed.eml"), "101", "Target", ep.PARSERS["target"])
    assert added
    conn = db.get_conn()
    order = conn.execute("SELECT * FROM orders").fetchone()
    items = conn.execute("SELECT * FROM order_items").fetchall()
    conn.close()
    assert order["order_number"] == "582131072"
    assert order["order_date"] == "2026-07-03"
    assert order["delivery_method"] == "delivery"
    assert len(items) == 1 and items[0]["sku"] == "72979174"


def test_unmatched_email_is_flagged_for_review_not_dropped(db):
    import email_parser as ep
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"] = "orders@unknownstore.example"
    msg["Subject"] = "Some unrecognisable email"
    msg["Date"] = "Mon, 06 Jul 2026 04:08:22 +0000"
    msg.set_content("Nothing order-like here at all.")
    checker = ep.EmailChecker({"merchants": {}})
    added = checker._process(msg, "202", "Target", ep.PARSERS["target"])
    assert not added
    failures = db.get_parse_failures()
    assert len(failures) == 1
    assert failures[0]["email_uid"] == f"Target:{ep.email_key(msg, '202')}"
