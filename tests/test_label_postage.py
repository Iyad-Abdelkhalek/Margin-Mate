"""Postage from labels bought through eBay, read from the seller's finances.

Almost every synced eBay sale had its postage blank, and a blank counts as $0
in profit -- so every one of them overstated what was made. eBay already knows
what each label cost: it is a SHIPPING_LABEL charge on the seller's account,
naming the order it was bought for.
"""
from datetime import datetime, timezone

import ebay_api
import ebay_sync

FIN = {"ebay": {"granted_scope": ebay_api._SCOPE, "access_token": "t"}}


def _label(order_id, value, entry="DEBIT", **extra):
    return {"transactionType": "SHIPPING_LABEL", "orderId": order_id, "bookingEntry": entry,
            "amount": {"value": str(value), "currency": "AUD"}, **extra}


def _sale(db, order_id=None, line="L1", price=100.0, qty=1, ship=None, notes=None, source=None):
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO sales (product_name, quantity_sold, sale_price, cost_price, sale_date, "
        "platform, ebay_order_id, ebay_line_item_id, shipping_cost, notes, postage_source) "
        "VALUES ('P', ?, ?, 10, '2026-09-01', 'eBay', ?, ?, ?, ?, ?)",
        (qty, price, order_id, line if order_id else None, ship, notes, source))
    conn.commit()
    sid = cur.lastrowid
    conn.close()
    return sid


def _postage(db, sid):
    conn = db.get_conn()
    row = conn.execute("SELECT shipping_cost, postage_source FROM sales WHERE id = ?", (sid,)).fetchone()
    conn.close()
    return row["shipping_cost"], row["postage_source"]


# ── reading the transactions ─────────────────────────────────────────────────

def test_a_voided_label_is_netted_off_the_one_that_replaced_it():
    out = ebay_sync.label_postage([_label("O1", 12.50), _label("O1", 12.50, "CREDIT"),
                                   _label("O1", 16.73)])
    assert out == {"O1": 16.73}


def test_the_order_can_come_from_the_references():
    t = _label(None, 9.95, references=[{"referenceType": "ITEM_ID", "referenceId": "123"},
                                       {"referenceType": "ORDER_ID", "referenceId": "O2"}])
    assert ebay_sync.label_postage([t]) == {"O2": 9.95}


def test_other_transactions_and_failed_labels_are_ignored():
    out = ebay_sync.label_postage([
        {"transactionType": "SALE", "orderId": "O1", "amount": {"value": "100"}},
        _label("O1", 5, transactionStatus="FAILED"),
        _label("O1", 7)])
    assert out == {"O1": 7.0}


# ── putting it on the sales ──────────────────────────────────────────────────

def test_a_label_fills_the_postage_its_order_was_missing(db):
    sid = _sale(db, "O1")
    out = db.apply_label_postage({"O1": 16.73})
    assert _postage(db, sid) == (16.73, "ebay_label")
    assert out["updated"] == 1


def test_one_label_for_a_several_line_order_is_split_by_value_to_the_cent(db):
    a = _sale(db, "O1", "L1", price=200.0)
    b = _sale(db, "O1", "L2", price=100.0)
    c = _sale(db, "O1", "L3", price=100.0)
    db.apply_label_postage({"O1": 10.01})
    got = [_postage(db, s)[0] for s in (a, b, c)]
    assert round(sum(got), 2) == 10.01
    assert got[0] > got[1] and got[1] == got[2]


def test_postage_the_seller_typed_is_never_overwritten(db):
    sid = _sale(db, "O1", ship=18.00)
    out = db.apply_label_postage({"O1": 16.73})
    assert _postage(db, sid) == (18.00, None)
    assert out["kept_yours"] == [{"order_id": "O1", "yours": 18.0, "ebay": 16.73}]


def test_a_sale_entered_by_hand_is_found_by_the_order_number_in_its_notes(db):
    sid = _sale(db, None, notes="eBay 23-11111-22222")
    db.apply_label_postage({"23-11111-22222": 11.30})
    assert _postage(db, sid) == (11.30, "ebay_label")


def test_a_label_voided_later_puts_the_postage_back_to_unknown(db):
    sid = _sale(db, "O1")
    db.apply_label_postage({"O1": 12.50})
    db.apply_label_postage({"O1": 0.0})
    assert _postage(db, sid) == (None, None)


def test_a_changed_label_updates_postage_that_came_from_eBay(db):
    sid = _sale(db, "O1")
    db.apply_label_postage({"O1": 12.50})
    db.apply_label_postage({"O1": 14.10})
    assert _postage(db, sid) == (14.10, "ebay_label")


def test_running_it_again_changes_nothing(db):
    _sale(db, "O1")
    db.apply_label_postage({"O1": 12.50})
    assert db.apply_label_postage({"O1": 12.50})["updated"] == 0


def test_a_label_for_an_order_with_no_sale_yet_is_reported_not_lost(db):
    assert db.apply_label_postage({"O9": 8.0})["unmatched"] == ["O9"]


def test_it_counts_in_profit(db):
    _sale(db, "O1", price=100.0)
    before = db.get_stats()["profit"]
    db.apply_label_postage({"O1": 12.50})
    assert round(before - db.get_stats()["profit"], 2) == 12.50


# ── the sync step ────────────────────────────────────────────────────────────

def test_without_the_finances_scope_it_asks_for_a_reconnect_and_reads_nothing(db):
    def boom(*a):
        raise AssertionError("read the finances API without the scope")
    out = ebay_sync.sync_label_postage(db, {"ebay": {"granted_scope": ebay_api.BASE_SCOPE}}, boom)
    assert "reconnect" in out["skipped"]


def test_it_reads_back_to_the_oldest_sale_still_missing_postage(db):
    _sale(db, "O1")                     # sold 2026-09-01, postage unknown
    seen = []
    now = datetime(2026, 10, 10, tzinfo=timezone.utc)
    ebay_sync.sync_label_postage(db, FIN, lambda e, s, u: (seen.append((s, u)), [])[1], now=now)
    since, until = seen[0]
    assert since.date().isoformat() == "2026-08-29" and until == now


def test_a_failure_is_recorded_and_never_raised(db):
    def down(*a):
        raise RuntimeError("eBay API 403: insufficient permissions")
    out = ebay_sync.sync_label_postage(db, FIN, down)
    assert "403" in out["error"]
    assert "403" in db.get_ebay_sync_state()["labels_error"]


def test_run_sync_fills_postage_for_the_sales_it_just_recorded(db):
    _sale(db, "O1")
    out = ebay_sync.run_sync(db, FIN, fetch=lambda e, s: [],
                             fetch_labels=lambda e, s, u: [_label("O1", 9.40)])
    assert out["postage"]["updated"] == 1


# ── the connection ───────────────────────────────────────────────────────────

def test_a_refresh_asks_for_no_more_than_was_granted(monkeypatch):
    """eBay refuses a refresh that asks for a scope the user never granted, and
    order sync stops with it -- so an old connection keeps refreshing on the
    scopes it has, and only a reconnect adds the finances one."""
    sent = []
    monkeypatch.setattr(ebay_api, "_post", lambda url, h, data: (sent.append(data), {"access_token": "x"})[1])
    ebay_api.refresh_access_token("c", "s", "r", "production")
    ebay_api.refresh_access_token("c", "s", "r", "production", scope=ebay_api._SCOPE)
    assert sent[0]["scope"] == ebay_api.BASE_SCOPE
    assert ebay_api.FINANCES_SCOPE in sent[1]["scope"]


def test_connecting_asks_for_the_finances_scope_and_remembers_it(monkeypatch):
    import app as mm
    from urllib.parse import parse_qs, urlparse
    asked = parse_qs(urlparse(ebay_api.get_auth_url("c", "ru", "production")).query)["scope"][0]
    assert ebay_api.has_scope(asked, ebay_api.FINANCES_SCOPE)
    saved = {}
    monkeypatch.setattr(mm.ebay_api, "exchange_code",
                        lambda *a, **k: {"access_token": "a", "refresh_token": "r", "expires_in": 7200})
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {"client_id": "c", "client_secret": "s",
                                                             "ru_name": "ru", "environment": "production"}})
    monkeypatch.setattr(mm, "save_config", lambda cfg: saved.update(cfg))
    r = mm.app.test_client().get("/api/ebay/callback?code=abc")
    assert r.status_code == 200
    assert ebay_api.has_scope(saved["ebay"]["granted_scope"], ebay_api.FINANCES_SCOPE)


def test_the_token_refresh_passes_the_saved_scope(monkeypatch):
    import app as mm
    got = {}
    monkeypatch.setattr(mm.ebay_api, "refresh_access_token",
                        lambda *a, **k: (got.update(k), {"access_token": "new", "expires_in": 7200})[1])
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {}})
    monkeypatch.setattr(mm, "save_config", lambda cfg: None)
    mm._ensure_ebay_token({"client_id": "c", "client_secret": "s", "refresh_token": "r",
                           "token_expiry": "", "granted_scope": ebay_api._SCOPE})
    assert got["scope"] == ebay_api._SCOPE


def test_connect_opens_eBay_in_the_system_browser(monkeypatch):
    """The app window cannot open pop-ups, so the button did nothing."""
    import webbrowser
    import app as mm
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: (opened.append(url), True)[1])
    monkeypatch.setattr(mm, "_ebay_cfg", lambda: {"client_id": "c", "ru_name": "ru",
                                                  "environment": "production"})
    r = mm.app.test_client().post("/api/ebay/open-login")
    assert r.get_json() == {"opened": True}
    assert opened and opened[0].startswith("https://auth.ebay.com/")


def test_a_fresh_sign_in_is_told_apart_from_an_old_one(monkeypatch):
    import app as mm
    saved = {}
    monkeypatch.setattr(mm.ebay_api, "exchange_code",
                        lambda *a, **k: {"access_token": "a", "refresh_token": "r", "expires_in": 7200})
    monkeypatch.setattr(mm, "load_config", lambda: {"ebay": {"client_id": "c", "client_secret": "s",
                                                             "ru_name": "ru"}})
    monkeypatch.setattr(mm, "save_config", lambda cfg: saved.update(cfg))
    mm.app.test_client().get("/api/ebay/callback?code=abc")
    assert saved["ebay"]["connected_at"]


# ── offered on the matching screen ───────────────────────────────────────────
# A line still waiting to be matched has no sale to put postage on, so the
# label's cost is remembered per order and offered in its postage field.
import json


def _waiting(db, oid, line, price, shipped=True):
    title = f"Booster Case {line}"
    db.add_review_item("ebay", f"{oid}:{line}", "no confident inventory match", title=title,
                       listing_id=f"L-{line}", quantity=1, sale_price=price,
                       payload=json.dumps({"title": title, "legacyItemId": f"L-{line}", "quantity": 1,
                                           "lineItemCost": {"value": str(price)},
                                           "lineItemFulfillmentStatus": "FULFILLED" if shipped else "NOT_STARTED"}))
    return next(r for r in db.get_review_items() if r["ref"] == f"{oid}:{line}")


def _stock(db):
    conn = db.get_conn()
    conn.execute("INSERT INTO inventory (product_name, quantity, cost_price, sale_price) VALUES ('Booster Case',0,0,0)")
    iid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db._insert_inventory_batch(conn, iid, 10, 10.0)
    db._recompute_inventory_from_batches(conn, iid)
    conn.commit(); conn.close()
    return iid


def _order(oid, line, price):
    return {"orderId": oid, "creationDate": "2026-10-01T04:11:02.000Z", "lastModifiedDate": "2026-10-02T09:30:00.000Z",
            "orderFulfillmentStatus": "FULFILLED", "cancelStatus": {"cancelState": "NONE_REQUESTED"},
            "pricingSummary": {"total": {"value": str(price), "currency": "AUD"}},
            "lineItems": [{"lineItemId": line, "legacyItemId": f"L-{line}", "title": f"Booster Case {line}",
                           "quantity": 1, "lineItemCost": {"value": str(price)},
                           "lineItemFulfillmentStatus": "FULFILLED"}]}


def test_the_sync_remembers_a_label_for_an_order_with_no_sale_yet(db):
    _waiting(db, "O7", "L1", 100.0)
    ebay_sync.sync_label_postage(db, FIN, lambda e, s, u: [_label("O7", 9.40)])
    assert db.label_postage_share("O7:L1") == 9.40


def test_no_label_offers_nothing(db):
    _waiting(db, "O7", "L1", 100.0)
    assert db.label_postage_share("O7:L1") is None


def test_a_waiting_line_is_offered_its_share_of_a_parcel(db):
    _sale(db, "O1", "L1", price=100.0)
    _waiting(db, "O1", "L2", 100.0)
    db.save_label_postage({"O1": 10.00})
    assert db.label_postage_share("O1:L2") == 5.00


def test_a_sale_matched_before_the_rest_of_its_parcel_takes_only_its_share(db):
    sid = _sale(db, "O1", "L1", price=100.0)
    _waiting(db, "O1", "L2", 100.0)
    db.apply_label_postage({"O1": 10.00})
    assert _postage(db, sid) == (5.00, "ebay_label")


def test_matching_with_the_offered_postage_keeps_it_correctable(db):
    """Left as offered, it is still the label's figure: a void later clears it."""
    iid = _stock(db)
    item = _waiting(db, "O5", "LI-1", 100.0)
    db.save_label_postage({"O5": 12.40})
    ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], inventory_id=iid, shipping_cost=12.40,
                                fetch_order=lambda e, oid: _order(oid, "LI-1", 100.0))
    sid = db.get_sales()[0]["id"]
    assert _postage(db, sid) == (12.40, "ebay_label")
    db.apply_label_postage({"O5": 0.0})
    assert _postage(db, sid) == (None, None)


def test_typing_over_the_offered_postage_makes_it_the_sellers(db):
    iid = _stock(db)
    item = _waiting(db, "O5", "LI-1", 100.0)
    db.save_label_postage({"O5": 12.40})
    ebay_sync.apply_review_item(db, {"ebay": {}}, item["id"], inventory_id=iid, shipping_cost=15.00,
                                fetch_order=lambda e, oid: _order(oid, "LI-1", 100.0))
    sid = db.get_sales()[0]["id"]
    assert _postage(db, sid) == (15.00, None)
    assert db.apply_label_postage({"O5": 12.40})["kept_yours"]


def test_the_matching_screen_is_sent_the_label_for_a_shipped_line(db):
    import app as mm
    _waiting(db, "O7", "L1", 100.0)
    _waiting(db, "O8", "L1", 100.0, shipped=False)
    db.save_label_postage({"O7": 9.40, "O8": 7.00})
    items = {r["ref"]: r for r in mm.app.test_client().get("/api/review-items").get_json()}
    assert items["O7:L1"]["label_postage"] == 9.40
    assert items["O8:L1"]["label_postage"] is None     # not posted, so no postage yet


def test_the_postage_field_is_filled_from_it():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js").read_text(encoding="utf-8")
    field = js[js.index('id="rv-ship-${r.id}"'):]
    field = field[:field.index("</div>")]
    assert 'value="${r.label_postage != null ? r.label_postage.toFixed(2) : ""}"' in field
    assert "From your eBay postage label" in field
