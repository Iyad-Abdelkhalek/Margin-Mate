"""Courier polling: snapshot storage, trackable-order selection, poll+merge
(shipped → delivered), change reporting, and the unified timeline query."""
import courier_tracker as ct
import tracking_providers as tp


def _shipped_order(db, order_number, tracking, carrier, uid):
    return db.save_order_record({
        "merchant": "Target", "order_number": order_number, "status": "shipped",
        "tracking_number": tracking, "carrier": carrier,
        "email_uid": uid, "item_description": "Thing", "amount": 10,
    }, [])


# ── Snapshot storage ─────────────────────────────────────────────────────────

def test_schema_has_tracking_snapshots(db):
    conn = db.get_conn()
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(tracking_snapshots)").fetchall()}
    conn.close()
    assert {"order_id", "tracking_number", "carrier", "status", "last_location",
            "estimated_delivery", "events", "checked_at"} <= cols


def test_upsert_and_get_snapshot_roundtrip(db):
    oid = _shipped_order(db, "T1", "GPM00000001", "GoPeople", "Target:1")
    db.upsert_tracking_snapshot(oid, {
        "tracking_number": "GPM00000001", "carrier": "GoPeople", "status": "in_transit",
        "last_location": "Melbourne", "estimated_delivery": "2026-07-10",
        "events": [{"date": "2026-07-08", "description": "Picked up", "location": "Melbourne"}],
    })
    snap = db.get_tracking_snapshot(oid)
    assert snap["status"] == "in_transit"
    assert snap["events"][0]["description"] == "Picked up"     # JSON round-trips to a list
    # upsert again updates in place (one row per order)
    db.upsert_tracking_snapshot(oid, {"status": "delivered", "events": []})
    assert db.get_tracking_snapshot(oid)["status"] == "delivered"


# ── Trackable-order selection ────────────────────────────────────────────────

def test_get_trackable_orders_excludes_terminal_and_untracked(db):
    _shipped_order(db, "T1", "GPM00000001", "GoPeople", "Target:1")
    db.save_order_record({"merchant": "Target", "order_number": "T2", "status": "delivered",
                          "tracking_number": "GPM99", "carrier": "GoPeople", "email_uid": "Target:2"}, [])
    db.save_order_record({"merchant": "Target", "order_number": "T3", "status": "shipped",
                          "email_uid": "Target:3"}, [])   # no tracking number
    trackable = ct.get_trackable_orders(db)
    assert [o["order_number"] for o in trackable] == ["T1"]
    assert trackable[0]["carrier"] == "GoPeople"


# ── Poll + merge ─────────────────────────────────────────────────────────────

def test_poll_marks_order_delivered_and_reports_change(db, monkeypatch):
    oid = _shipped_order(db, "T1", "GPM00000001", "GoPeople", "Target:1")
    monkeypatch.setattr(tp, "track", lambda number, carrier_hint=None, verify=None: tp.TrackingStatus(
        carrier="GoPeople", tracking_number=number, status="delivered", delivered=True,
        last_location="Springfield",
        events=[tp.TrackingEvent("2026-07-10", "Delivered", "Springfield")]))
    report = ct.poll_open_trackings(db)
    assert report["checked"] == 1
    assert "T1" in [d["order_number"] for d in report["delivered"]]
    # the order itself is now delivered, and a snapshot exists
    orders = db.get_orders(merchant="Target")
    assert orders[0]["status"] == "delivered"
    assert db.get_tracking_snapshot(oid)["status"] == "delivered"


def test_poll_in_transit_updates_snapshot_without_touching_order_status(db):
    oid = _shipped_order(db, "T1", "GPM00000001", "GoPeople", "Target:1")
    import tracking_providers as _tp
    orig = _tp.track
    try:
        _tp.track = lambda number, carrier_hint=None, verify=None: _tp.TrackingStatus(
            carrier="GoPeople", tracking_number=number, status="in_transit",
            last_location="Sydney", events=[_tp.TrackingEvent("2026-07-08", "In transit", "Sydney")])
        report = ct.poll_open_trackings(db)
    finally:
        _tp.track = orig
    assert report["delivered"] == []
    assert db.get_orders(merchant="Target")[0]["status"] == "shipped"  # unchanged
    assert db.get_tracking_snapshot(oid)["last_location"] == "Sydney"


def test_poll_captures_provider_errors(db, monkeypatch):
    _shipped_order(db, "T1", "CPAB12345678", "Couriers Please", "Target:1")
    monkeypatch.setattr(tp, "track", lambda number, carrier_hint=None, verify=None: tp.TrackingStatus(
        carrier="Couriers Please", tracking_number=number, error="bot protection"))
    report = ct.poll_open_trackings(db, kmart=False)
    assert any("bot protection" in e["error"] for e in report["errors"])


def test_australia_post_is_left_to_its_emails(db, monkeypatch):
    """Its site turns automated lookups away; its emails say when it lands."""
    _shipped_order(db, "J1", "36CWQ0000003", "Australia Post", "JBHiFi:1")
    called = []
    monkeypatch.setattr(tp, "track", lambda *a, **k: called.append(a))
    report = ct.poll_open_trackings(db, kmart=False)
    assert called == [] and report["skipped"] == 1


def test_kmart_gives_the_parcel_code_and_shipping(db):
    db.save_order_record({"merchant": "Kmart", "order_number": "642103981", "status": "confirmed",
                          "email_uid": "k1", "amount": 162.0},
                         [{"name": "Booster Bundle", "quantity": 3, "unit_price": 54.0}])
    db.set_track_ref("Kmart", "642103981", "abc123")
    fake = lambda ref: {"raw_status": "Fully shipped", "items": [],
                        "tracking": [{"tracking_number": "PPAaaaaAA0AAC", "carrier": "Shippit",
                                      "tracking_link": None}]}
    report = ct.refresh_kmart(db, fetch=fake)
    assert report["shipped"] == ["642103981"]
    [o] = [o for o in db.get_orders() if o["order_number"] == "642103981"]
    assert o["status"] == "shipped" and o["tracking_number"] == "PPAaaaaAA0AAC" and o["carrier"] == "Shippit"


def test_kmart_saying_collected_lands_the_stock(db):
    db.save_order_record({"merchant": "Kmart", "order_number": "1", "status": "confirmed",
                          "email_uid": "k1", "amount": 72.0},
                         [{"name": "Ditto Premium Collection", "quantity": 1, "unit_price": 72.0}])
    db.set_track_ref("Kmart", "1", "ref")
    ct.refresh_kmart(db, fetch=lambda ref: {"raw_status": "Collected", "items": [], "tracking": []})
    assert [(i["product_name"], i["quantity"]) for i in db.get_inventory()] == [("Ditto Premium Collection", 1)]


# ── Unified timeline ─────────────────────────────────────────────────────────

def test_tracking_routes(db, tmp_path, monkeypatch):
    import json
    import app as app_module
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    _shipped_order(db, "T1", "GPM00000001", "GoPeople", "Target:1")
    monkeypatch.setattr(ct, "poll_open_trackings",
                        lambda database, verify=None: {"checked": 1, "updated": [], "delivered": [
                            {"order_number": "T1"}], "errors": []})
    client = app_module.app.test_client()
    r = client.post("/api/tracking/check")
    assert r.status_code == 200
    assert r.get_json()["delivered"] == [{"order_number": "T1"}]

    t = client.get("/api/tracking")
    assert t.status_code == 200
    assert any(row["order_number"] == "T1" for row in t.get_json())


def test_get_order_timeline_merges_order_and_snapshot(db):
    oid = _shipped_order(db, "T1", "GPM00000001", "GoPeople", "Target:1")
    db.upsert_tracking_snapshot(oid, {"status": "out_for_delivery", "last_location": "Local depot",
                                      "events": [{"date": "2026-07-10", "description": "Out for delivery"}]})
    timeline = ct.get_order_timeline(db)
    row = next(r for r in timeline if r["order_number"] == "T1")
    assert row["merchant"] == "Target"
    assert row["tracking"]["status"] == "out_for_delivery"
    assert row["tracking"]["events"][0]["description"] == "Out for delivery"


def test_gopeople_is_given_the_address_the_order_was_placed_with(db, monkeypatch):
    """GoPeople asks for the delivery email as proof of recipient; the order's
    own emails were sent to exactly that address."""
    db.save_order_record({"merchant": "Target", "order_number": "628487165", "status": "shipped",
                          "email_uid": "t1", "tracking_number": "GPM00000002", "carrier": "GoPeople",
                          "contact_email": "buyer@example.com"}, [])
    seen = []
    monkeypatch.setattr(tp, "track", lambda number, carrier_hint=None, verify=None: seen.append(verify) or
                        tp.TrackingStatus(carrier="GoPeople", tracking_number=number, status="in_transit"))
    ct.poll_open_trackings(db, verify="fallback", kmart=False)
    assert seen == ["buyer@example.com"]


def test_the_order_address_is_who_the_retailer_wrote_to():
    import email
    import email_parser
    msg = email.message_from_string("From: Target <donotreply@targetnewsletter.com.au>\n"
                                    "To: Buyer <Buyer@Example.com>\nSubject: Your order is now complete\n\nhi")
    assert email_parser._order_address(msg) == "buyer@example.com"
    fwd = email.message_from_string("From: me@example.com\nTo: me@example.com\nSubject: Fwd: Order 1\n\nhi")
    assert email_parser._order_address(fwd) is None


def test_courier_event_stamps_are_read_whatever_the_courier():
    assert ct.event_time("2026-09-21T10:46:37.000+10:00").startswith("2026-09-21T10:46:37")
    assert ct.event_time("22 Sep 2026 01:22 PM") == "2026-09-22T13:22:00"
    assert ct.event_time("2026-08-21T14:13:00") == "2026-08-21T14:13:00"
    assert ct.event_time("nonsense") is None
    assert ct.event_time("03/10 10:51 AM").endswith("-10-03T10:51:00")     # GoPeople: no year


def test_stock_is_dated_by_the_couriers_delivered_event(db, monkeypatch):
    db.save_order_record({"merchant": "BigW", "order_number": "B1", "status": "shipped", "email_uid": "b1",
                          "tracking_number": "ppabcdefghijk", "carrier": "Shippit", "amount": 100.0},
                         [{"name": "ETB", "quantity": 1, "unit_price": 100.0}])
    monkeypatch.setattr(tp, "track", lambda number, carrier_hint=None, verify=None: tp.TrackingStatus(
        carrier="Shippit", tracking_number=number, status="delivered", delivered=True,
        events=[tp.TrackingEvent(date="2026-09-17T16:08:43.000+10:00", description="Delivered - Left in a safe place")]))
    ct.poll_open_trackings(db, kmart=False)
    conn = db.get_conn()
    assert conn.execute("SELECT received_at FROM inventory_batches").fetchone()[0].startswith("2026-09-17")
    conn.close()
