"""Presales window/lifecycle and bot service income as a separate stream."""
import datetime

import pytest

TODAY = datetime.date(2026, 7, 27)


def _stock(db, name, release, **kw):
    inv_id = db.add_inventory_item({"product_name": name, "quantity": 10,
                                    "cost_price": 50, "sale_price": 0, **kw})
    conn = db.get_conn()
    conn.execute("UPDATE inventory SET release_date = ? WHERE id = ?", (release, inv_id))
    conn.commit()
    conn.close()
    return inv_id


def _in_days(n):
    return (TODAY + datetime.timedelta(days=n)).isoformat()


# ── the presale window ───────────────────────────────────────────────────────

def test_only_releases_inside_the_window_surface(db):
    near = _stock(db, "Near release", _in_days(42))     # ~30 business days
    _stock(db, "Far release", _in_days(120))            # well outside
    ids = [i["id"] for i in db.get_presale_candidates(today=TODAY)]
    assert near in ids and len(ids) == 1


def test_window_counts_business_days_not_calendar_days(db):
    """40 business days is ~56 calendar days — a calendar-day window would pull
    in releases that are still two weeks further out than intended."""
    _stock(db, "Fifty calendar days out", _in_days(50))
    got = db.get_presale_candidates(today=TODAY)
    assert len(got) == 1
    assert got[0]["business_days_to_release"] < 50      # weekends skipped


def test_window_is_configurable(db):
    _stock(db, "Item", _in_days(42))
    assert db.get_presale_candidates(today=TODAY) != []
    tight = {"preferences": {"presale_window_business_days": 5}}
    assert db.get_presale_candidates(cfg=tight, today=TODAY) == []


# ── the lifecycle: what removes an item from the view ───────────────────────

def test_marking_presold_keeps_the_item_visible(db):
    """A presold release still needs watching until the goods actually move."""
    inv = _stock(db, "Item", _in_days(42))
    db.add_presale({"inventory_id": inv, "customer": "Jake", "quantity": 1,
                    "sale_price": 120, "cost_price": 50})
    got = db.get_presale_candidates(today=TODAY)
    assert [i["id"] for i in got] == [inv]
    assert got[0]["presold"] is True                    # flagged, not hidden


@pytest.mark.parametrize("status", ["received", "shipped"])
def test_received_or_shipped_drops_the_item_out(db, status):
    inv = _stock(db, "Item", _in_days(42))
    pid = db.add_presale({"inventory_id": inv, "customer": "Jake", "quantity": 1,
                          "sale_price": 120, "cost_price": 50})
    db.set_presale_status(pid, status)
    assert db.get_presale_candidates(today=TODAY) == []


def test_a_passed_release_stays_visible_and_is_flagged(db):
    """Vanishing on the release date would hide an unfinished job."""
    _stock(db, "Released last week", _in_days(-7))
    got = db.get_presale_candidates(today=TODAY)
    assert len(got) == 1
    assert got[0]["overdue"] is True
    assert got[0]["business_days_to_release"] < 0


def test_deleting_a_presale_returns_the_stock_to_the_view(db):
    inv = _stock(db, "Item", _in_days(42))
    pid = db.add_presale({"inventory_id": inv, "customer": "Jake", "quantity": 1})
    db.set_presale_status(pid, "shipped")
    assert db.get_presale_candidates(today=TODAY) == []
    db.delete_presale(pid)
    assert [i["id"] for i in db.get_presale_candidates(today=TODAY)] == [inv]


# ── marking presold changes the ORDER status, not just a tag ────────────────

def test_presold_sets_the_linked_order_status(db):
    db.upsert_order_by_uid({"merchant": "EB Games", "order_number": "EB1",
                            "status": "confirmed", "item_description": "Item",
                            "amount": 100, "quantity": 1, "email_uid": "u1"})
    inv = _stock(db, "Item", _in_days(42), order_number="EB1")
    db.add_presale({"inventory_id": inv, "customer": "Jake", "quantity": 1})

    order = next(o for o in db.get_orders() if o["order_number"] == "EB1")
    assert order["status"] == "presold"        # a real status, so Orders filters on it


def test_presold_does_not_reopen_a_finished_order(db):
    db.upsert_order_by_uid({"merchant": "EB Games", "order_number": "EB2",
                            "status": "cancelled", "item_description": "Item",
                            "amount": 100, "quantity": 1, "email_uid": "u2"})
    inv = _stock(db, "Item", _in_days(42), order_number="EB2")
    db.add_presale({"inventory_id": inv, "customer": "Jake", "quantity": 1})
    order = next(o for o in db.get_orders() if o["order_number"] == "EB2")
    assert order["status"] == "cancelled"


def test_presale_requires_a_customer(db):
    with pytest.raises(ValueError):
        db.add_presale({"quantity": 1})


def test_presale_totals(db):
    db.add_presale({"customer": "Jake", "quantity": 2, "sale_price": 120,
                    "cost_price": 50, "deposit_amount": 40})
    p = db.get_presales()[0]
    assert p["total_sale"] == 240 and p["total_cost"] == 100
    assert p["profit"] == 140
    assert p["owed"] == 200                    # 240 sale less the 40 deposit


# ── bot service income ──────────────────────────────────────────────────────

def test_bot_income_is_a_separate_stream_from_product_margin(db):
    inv = db.add_inventory_item({"product_name": "Box", "quantity": 5,
                                 "cost_price": 100, "sale_price": 0})
    db.record_sale({"inventory_id": inv, "quantity_sold": 1, "sale_price": 200,
                    "sale_date": "2026-07-21", "platform": "eBay", "fees": 26.80})
    db.add_bot_income({"client": "@jake", "fee": 150, "checkouts": 5, "status": "paid"})

    st = db.get_stats()
    assert st["product_profit"] == 73.20       # 200 - 100 - 26.80
    assert st["bot_income"] == 150.0
    assert st["profit"] == 223.20              # both streams


def test_margin_percent_stays_a_product_metric(db):
    """A service fee has no cost of goods — folding it in would flatter the
    resale margin and make sourcing decisions look better than they are."""
    inv = db.add_inventory_item({"product_name": "Box", "quantity": 5,
                                 "cost_price": 100, "sale_price": 0})
    db.record_sale({"inventory_id": inv, "quantity_sold": 1, "sale_price": 200,
                    "sale_date": "2026-07-21", "platform": "eBay"})
    before = db.get_stats()["margin_pct"]
    db.add_bot_income({"client": "@jake", "fee": 5000, "checkouts": 1, "status": "paid"})
    assert db.get_stats()["margin_pct"] == before


def test_unpaid_fees_are_outstanding_not_revenue(db):
    db.add_bot_income({"client": "@sam", "fee": 80, "status": "unpaid"})
    st = db.get_stats()
    assert st["bot_income"] == 0.0             # not counted until paid
    assert st["bot_income_unpaid"] == 80.0


def test_bot_income_stats(db):
    db.add_bot_income({"client": "@jake", "fee": 150, "checkouts": 5, "status": "paid"})
    db.add_bot_income({"client": "@sam", "fee": 80, "checkouts": 2, "status": "unpaid"})
    s = db.get_bot_income_stats()
    assert s["paid"] == 150 and s["unpaid"] == 80 and s["total"] == 230
    assert s["checkouts"] == 7 and s["clients"] == 2
    # the rate charged: all fees over all checkouts (230/7), not paid/all
    assert s["avg_per_checkout"] == 32.86


def test_bot_income_validation(db):
    with pytest.raises(ValueError):
        db.add_bot_income({"fee": 10})                        # no client
    with pytest.raises(ValueError):
        db.add_bot_income({"client": "x", "fee": "abc"})
    with pytest.raises(ValueError):
        db.add_bot_income({"client": "x", "fee": -5})


def test_bot_income_update_and_delete(db):
    bid = db.add_bot_income({"client": "@jake", "fee": 150, "status": "unpaid"})
    assert db.update_bot_income(bid, {"status": "paid"}) is True
    assert db.get_bot_income()[0]["status"] == "paid"
    assert db.delete_bot_income(bid) is True
    assert db.get_bot_income() == []


# ── UI wiring ────────────────────────────────────────────────────────────────

def test_presales_and_bot_income_tabs_are_wired():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    html = (root / "templates" / "index.html").read_text(encoding="utf-8")
    js = (root / "static" / "js" / "app.js").read_text(encoding="utf-8")

    for tab in ("presales", "botincome"):
        assert f'data-tab="{tab}"' in html, tab      # nav entry
        assert f'id="tab-{tab}"' in html, tab        # pane
        assert f'if (name === "{tab}")' in js, tab   # loads on tab switch

    # the containers each renderer writes into
    for el in ("presale-stats", "presale-candidates", "presale-list",
               "bot-stats", "bot-list"):
        assert f'id="{el}"' in html, el

    # handlers referenced by onclick must be exported or the buttons are dead
    for fn in ("loadPresales", "openPresellModal", "_presellCalc", "setPresaleStatus",
               "deletePresale", "loadBotIncome", "openBotIncomeModal",
               "toggleBotPaid", "deleteBotIncome"):
        assert f"function {fn}" in js, f"{fn} missing"
        assert f"{fn}," in js, f"{fn} not exported"


# ── pasting a cook report ────────────────────────────────────────────────────

REPORT = """RedRobot
Hot Wheels KPop Demon Hunters Porsche 911 GT3 R x8 (2 per order)
  https://creations.mattel.com/checkouts/c/aaa/thank_you
  https://creations.mattel.com/checkouts/c/bbb/thank_you
  https://creations.mattel.com/checkouts/c/ccc/thank_you
  https://creations.mattel.com/checkouts/c/ddd/thank_you
  https://creations.mattel.com/checkouts/c/eee/thank_you
  https://creations.mattel.com/checkouts/c/fff/thank_you
  https://creations.mattel.com/checkouts/c/ggg/thank_you
  https://creations.mattel.com/checkouts/c/hhh/thank_you
$30 x 8 x 0.9 (Bulk Discount) = $216

  Pokemon TCG - Mega Evolutions 2.5 x2
  https://www.jbhifi.com.au/checkouts/c/iii/thank_you
  https://www.jbhifi.com.au/checkouts/c/jjj/thank_you
$25 x 2 = $50

Total = $216 + $50
= $266"""


def test_report_parses_into_one_job_per_fee_line():
    import bot_message
    r = bot_message.parse_bot_message(REPORT)
    assert r["client"] == "RedRobot"
    assert len(r["jobs"]) == 2
    assert r["total"] == 266.0 and r["stated_total"] == 266.0
    assert r["checkouts"] == 10
    assert r["warnings"] == []


def test_bulk_discount_multiplier_is_applied():
    import bot_message
    job = bot_message.parse_bot_message(REPORT)["jobs"][0]
    assert job["rate"] == 30.0
    assert job["multiplier"] == 0.9
    assert job["multiplier_label"] == "Bulk Discount"
    assert job["fee"] == 216.0            # 30 x 8 x 0.9
    assert len(job["urls"]) == 8


def test_units_per_order_note_does_not_inflate_the_checkout_count():
    """'(2 per order)' describes units inside each order — the fee is per
    successful checkout, so 8 links is 8 checkouts, not 16."""
    import bot_message
    job = bot_message.parse_bot_message(REPORT)["jobs"][0]
    assert job["checkouts"] == 8
    assert "2 per order" in job["drop_name"]


def test_arithmetic_that_does_not_multiply_out_is_flagged():
    import bot_message
    r = bot_message.parse_bot_message("Client\nThing x8\n$30 x 8 = $200\n")
    assert any("$240.00" in w and "$200.00" in w for w in r["warnings"])


def test_link_count_disagreeing_with_the_fee_is_flagged():
    import bot_message
    r = bot_message.parse_bot_message(
        "Client\nThing x8\n  https://a/thank_you\n  https://b/thank_you\n$30 x 8 = $240\n")
    assert any("2 checkout link" in w for w in r["warnings"])


def test_grand_total_mismatch_is_flagged():
    import bot_message
    r = bot_message.parse_bot_message(
        "Client\nA x2\n$10 x 2 = $20\nB x3\n$10 x 3 = $30\nTotal = $99\n")
    assert any("add to $50.00" in w and "$99.00" in w for w in r["warnings"])


def test_a_product_with_no_fee_line_is_reported_not_dropped(db):
    import bot_message
    r = bot_message.parse_bot_message("Client\nOrphan x3\n  https://a/thank_you\n")
    assert any("Orphan" in w for w in r["warnings"])


def test_import_creates_one_entry_per_job_and_keeps_the_links(db):
    import bot_message
    import app as flask_app

    parsed = bot_message.parse_bot_message(REPORT)
    client = flask_app.app.test_client()
    res = client.post("/api/bot-income/import", json={
        "client": parsed["client"], "jobs": parsed["jobs"],
        "income_date": "2026-07-28", "status": "unpaid"})
    assert res.status_code == 201 and res.get_json()["created"] == 2

    rows = db.get_bot_income()
    assert len(rows) == 2
    assert sum(r["fee"] for r in rows) == 266.0
    assert sum(r["checkouts"] for r in rows) == 10
    # links are used to verify the count at parse time but never stored — a
    # checkout URL is dead once the drop is over
    assert all(not (r["notes"] or "").startswith("http") for r in rows)


def test_importing_a_subset_only_creates_those_entries(db):
    """Sections can be removed in the preview before importing."""
    import bot_message
    import app as flask_app

    parsed = bot_message.parse_bot_message(REPORT)
    keep = [parsed["jobs"][1]]                      # drop the first section
    res = flask_app.app.test_client().post("/api/bot-income/import", json={
        "client": parsed["client"], "jobs": keep, "status": "unpaid"})
    assert res.get_json()["created"] == 1
    rows = db.get_bot_income()
    assert len(rows) == 1 and rows[0]["fee"] == 50.0


def test_import_rejects_a_report_with_no_client(db):
    import app as flask_app
    r = flask_app.app.test_client().post("/api/bot-income/import",
                                         json={"jobs": [{"fee": 10}]})
    assert r.status_code == 400


def test_a_stray_price_line_is_not_used_as_a_product_name():
    """A real report produced an entry named "$25": a bare price line was being
    treated as the product. It's flagged and ignored instead."""
    import bot_message
    r = bot_message.parse_bot_message(
        "Client\n$25\n  https://a/thank_you\n  https://b/thank_you\n$55 x 2 = $110\n")
    assert r["jobs"][0]["drop_name"] != "$25"
    assert any("stray price" in w for w in r["warnings"])


def test_links_are_parsed_for_the_count_but_not_returned_for_storage(db):
    """The count check still needs the links; the entries just don't keep them."""
    import bot_message
    import app as flask_app
    parsed = bot_message.parse_bot_message(REPORT)
    assert len(parsed["jobs"][0]["urls"]) == 8          # still used to verify

    flask_app.app.test_client().post("/api/bot-income/import", json={
        "client": parsed["client"], "jobs": parsed["jobs"], "status": "unpaid"})
    assert all(not (r["notes"] or "") for r in db.get_bot_income())


# ── Reading a report that doesn't follow the shape ───────────────────────────

MESSY = """yo mate — heres the run for tonight
got you 6x of the mega evo etb, links below
https://a/thank_you https://b/thank_you https://c/thank_you
https://d/thank_you https://e/thank_you https://f/thank_you
charging the usual 25 a checkout so 150 all up
"""


def _ai(**over):
    """A stand-in for the model's JSON, so the suite stays offline and free."""
    data = {"client": "Mate", "stated_total": 150.0,
            "jobs": [{"drop_name": "Mega Evolution ETB", "checkouts": 6, "rate": 25.0,
                      "multiplier": 1, "multiplier_label": None, "fee": 150.0,
                      "link_count": 6}]}
    data.update(over)
    return data


def _stub(monkeypatch, payload, calls=None):
    import bot_message

    class _Block:
        type = "text"
        def __init__(self, t): self.text = t

    class _Resp:
        def __init__(self, t): self.content = [_Block(t)]

    class _Messages:
        def create(self, **kw):
            if calls is not None:
                calls.append(kw)
            import json as _j
            return _Resp("```json\n" + _j.dumps(payload) + "\n```")

    class _Client:
        def __init__(self, **kw): self.messages = _Messages()

    import sys, types
    fake = types.ModuleType("anthropic")
    fake.Anthropic = _Client
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    return bot_message


def test_a_clean_report_never_pays_for_a_model_call(monkeypatch):
    calls = []
    bot_message = _stub(monkeypatch, _ai(), calls)
    r = bot_message.parse_report(REPORT, cfg={"anthropic": {"api_key": "k"}})
    assert r["source"] == "rules" and calls == []


def test_a_message_the_rules_cannot_read_falls_through_to_claude(monkeypatch):
    bot_message = _stub(monkeypatch, _ai())
    rules_only = bot_message.parse_bot_message(MESSY)
    assert rules_only["warnings"]                     # the rules can't read it

    r = bot_message.parse_report(MESSY, cfg={"anthropic": {"api_key": "k"}})
    assert r["source"] == "claude"
    assert r["client"] == "Mate" and r["total"] == 150.0
    assert r["jobs"][0]["drop_name"] == "Mega Evolution ETB"
    assert r["warnings"] == []


def test_claudes_arithmetic_is_checked_like_everything_else(monkeypatch):
    """The model is trusted to read, never to compute: 25 x 6 is not 200."""
    bot_message = _stub(monkeypatch, _ai(
        jobs=[{"drop_name": "X", "checkouts": 6, "rate": 25.0, "multiplier": 1,
               "fee": 200.0, "link_count": 6}], stated_total=200.0))
    r = bot_message.parse_report(MESSY, cfg={"anthropic": {"api_key": "k"}}, use_ai=True)
    assert any("$150.00" in w and "$200.00" in w for w in r["warnings"])


def test_a_link_count_disagreeing_with_claudes_checkouts_is_flagged(monkeypatch):
    bot_message = _stub(monkeypatch, _ai(
        jobs=[{"drop_name": "X", "checkouts": 6, "rate": 25.0, "multiplier": 1,
               "fee": 150.0, "link_count": 4}]))
    r = bot_message.parse_report(MESSY, cfg={"anthropic": {"api_key": "k"}}, use_ai=True)
    assert any("4 checkout link" in w for w in r["warnings"])


def test_the_ai_read_is_only_taken_when_it_explains_more(monkeypatch):
    """A model rewrite of a report the rules already read is a downgrade."""
    bot_message = _stub(monkeypatch, _ai(jobs=[]))
    r = bot_message.parse_report("Client\nThing x8\n$30 x 8 = $200\n",
                                 cfg={"anthropic": {"api_key": "k"}})
    assert r["source"] == "rules" and r["jobs"][0]["fee"] == 200.0


def test_no_api_key_keeps_the_rules_result_and_says_why(monkeypatch):
    import bot_message
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MM_ANTHROPIC_KEY", raising=False)
    r = bot_message.parse_report(MESSY, cfg={})
    assert r["source"] == "rules" and "API key" in r["ai_error"]


def test_forcing_an_ai_read_from_the_route(db, monkeypatch):
    import app as flask_app
    _stub(monkeypatch, _ai())
    monkeypatch.setattr(flask_app, "load_config", lambda: {"anthropic": {"api_key": "k"}})
    r = flask_app.app.test_client().post("/api/bot-income/parse",
                                         json={"text": MESSY, "use_ai": True})
    body = r.get_json()
    assert body["source"] == "claude" and body["jobs"][0]["checkouts"] == 6
