"""Bot service income as a revenue stream separate from product margin.

The presale window and lifecycle moved to test_presales.py when Presales was
rebuilt around orders rather than inventory release dates.
"""
import pytest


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
    assert st["trading_profit"] == 223.20      # both streams, before expenses
    assert st["profit"] == 223.20              # no expenses recorded here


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

    from nav import assert_reachable
    for tab, section in (("presales", "stock"), ("botincome", "money")):
        assert_reachable(tab, section)               # pane + a section that routes to it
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


# ── "Profit" has to mean the same thing everywhere ──────────────────────────
# The dashboard counted service fees but ignored every expense; Reports did the
# opposite. On real data that was $570.18 vs -$583.24 under the same label.

def _mixed_books(db):
    """Product margin, a paid service fee, and a business expense."""
    inv = db.add_inventory_item({"product_name": "Box", "quantity": 5,
                                 "cost_price": 100, "sale_price": 0})
    db.record_sale({"inventory_id": inv, "quantity_sold": 1, "sale_price": 200,
                    "sale_date": "2026-07-21", "platform": "eBay", "fees": 26.80})
    db.add_bot_income({"client": "@jake", "fee": 150, "checkouts": 5,
                       "status": "paid", "income_date": "2026-07-21"})
    db.add_expense({"description": "Card sleeves", "amount": 40,
                    "category": "Supplies", "expense_date": "2026-07-10"})


def test_bot_income_counts_towards_the_months_net_profit(db):
    _mixed_books(db)
    s = db.get_summary(2026, 7)
    assert s["gross_profit"] == 73.20           # product only
    assert s["bot_income"] == 150.0             # reported on its own line
    assert s["net_profit"] == 183.20            # 73.20 + 150 - 40


def test_bot_income_counts_towards_the_financial_year(db):
    _mixed_books(db)
    fy = db.get_fy_summary(2026, 7)
    assert fy["bot_income"] == 150.0
    assert fy["net_profit"] == 183.20


def test_the_dashboard_and_reports_agree_on_net_profit(db):
    """The whole point: one number, one meaning."""
    _mixed_books(db)
    assert db.get_stats()["profit"] == db.get_fy_summary(2026, 7)["net_profit"]


def test_net_profit_is_net_of_expenses(db):
    """It used to report product margin plus service fees and ignore expenses
    entirely, so a loss-making month could read as a healthy profit."""
    _mixed_books(db)
    st = db.get_stats()
    assert st["expenses_total"] == 40.0
    assert st["trading_profit"] == 223.20        # before expenses
    assert st["profit"] == 183.20                # after


def test_unpaid_service_fees_stay_out_of_net_profit(db):
    db.add_bot_income({"client": "@sam", "fee": 80, "status": "unpaid",
                       "income_date": "2026-07-21"})
    assert db.get_summary(2026, 7)["bot_income"] == 0.0
    assert db.get_fy_summary(2026, 7)["bot_income"] == 0.0


def test_service_fees_are_counted_in_the_month_they_were_paid(db):
    db.add_bot_income({"client": "@jake", "fee": 150, "status": "paid",
                       "income_date": "2026-06-15"})
    assert db.get_summary(2026, 7)["bot_income"] == 0.0     # different month
    assert db.get_summary(2026, 6)["bot_income"] == 150.0
    # and June 2026 falls in the PREVIOUS financial year
    assert db.get_fy_summary(2026, 7)["bot_income"] == 0.0


def test_the_dashboard_shows_how_net_profit_was_reached():
    """A number that changed by the whole expense total needs to be explainable."""
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
          ).read_text(encoding="utf-8")
    assert 'fmtMoney(s.product_profit)} product' in js
    assert '" + fmtMoney(s.bot_income) + " bot"' in js
    assert '" − " + fmtMoney(s.expenses_total) + " expenses"' in js


# ── reports that price the whole cook once, not line by line ────────────────
# Real shape: each drop lists its checkout links, and one total sits at the
# bottom. Every section parses at $0 and the total looks unaccounted for.

LUMP_SUM = """ilovesample888
Pokemon TCG - First Partner Illustration Collection Series 2
  https://www.jbhifi.com.au/checkouts/c/a/thank_you
  https://www.jbhifi.com.au/checkouts/c/b/thank_you
  https://www.jbhifi.com.au/checkouts/c/c/thank_you
Pokemon TCG - Mega Evolutions 2.5: Ascended Heroes ETB
  https://www.jbhifi.com.au/checkouts/c/d/thank_you
Pokemon TCG - 30th Celebration: Booster Bundle
  https://www.jbhifi.com.au/checkouts/c/e/thank_you
  https://www.jbhifi.com.au/checkouts/c/f/thank_you
Total = $120
"""


def _lump():
    import bot_message
    return bot_message.parse_report(LUMP_SUM, use_ai=False)


def test_each_drop_becomes_its_own_section():
    """Names carry no 'x8' suffix here, so the whole report used to collapse
    into one section holding every link in the message."""
    r = _lump()
    assert [j["drop_name"] for j in r["jobs"]] == [
        "Pokemon TCG - First Partner Illustration Collection Series 2",
        "Pokemon TCG - Mega Evolutions 2.5: Ascended Heroes ETB",
        "Pokemon TCG - 30th Celebration: Booster Bundle",
    ]
    assert [j["checkouts"] for j in r["jobs"]] == [3, 1, 2]


def test_the_total_is_split_per_checkout_not_per_section():
    """The fee is charged per successful checkout, so a 3-checkout drop owes
    three times a 1-checkout drop. Splitting per section would imply two
    different rates from one flat price."""
    r = _lump()
    assert r["allocation_unit"] == "checkout"
    assert r["allocation_rate"] == 20.0                  # 120 over 6 checkouts
    assert [j["fee"] for j in r["jobs"]] == [60.0, 20.0, 40.0]


def test_the_split_sums_to_the_quoted_total_exactly():
    """Rounding must not lose or invent cents: 265 over 11 doesn't divide."""
    import bot_message
    r = bot_message.parse_report(LUMP_SUM.replace("$120", "$265"), use_ai=False)
    assert round(sum(j["fee"] for j in r["jobs"]), 2) == 265.0
    assert r["total"] == 265.0


def test_splitting_clears_the_unaccounted_total_warning():
    r = _lump()
    assert r["warnings"] == []
    assert r["total"] == r["stated_total"] == 120.0


def test_this_shape_never_pays_for_a_model_call(monkeypatch):
    """It's a normal report, just priced once — the rules read it fine."""
    calls = []
    bot_message = _stub(monkeypatch, _ai(), calls)
    r = bot_message.parse_report(LUMP_SUM, cfg={"anthropic": {"api_key": "k"}})
    assert r["source"] == "rules" and calls == []


def test_a_partly_priced_report_is_not_guessed_at():
    """If some sections carry a fee and others don't, which is real is
    ambiguous — inventing the rest is worse than flagging it."""
    import bot_message
    mixed = ("Client\n"
             "Priced drop x2\n  https://a/thank_you\n  https://b/thank_you\n"
             "$30 x 2 = $60\n"
             "Unpriced drop\n  https://c/thank_you\n"
             "Total = $200\n")
    r = bot_message.parse_report(mixed, use_ai=False)
    assert not r.get("allocated_from_total")
    assert any("Unpriced drop" in w for w in r["warnings"])


def test_a_report_with_no_total_is_left_alone():
    import bot_message
    r = bot_message.parse_report(LUMP_SUM.replace("Total = $120", ""), use_ai=False)
    assert not r.get("allocated_from_total")
    assert r["total"] == 0.0


def test_prose_lines_do_not_become_empty_sections():
    """A section needs checkouts to exist; without that, a chatty message
    turned every sentence into a $0 line."""
    import bot_message
    r = bot_message.parse_bot_message(
        "Client\nhad a rough night sorry\nnot much stock around\n")
    assert r["jobs"] == []


def test_the_better_read_is_the_one_that_accounts_for_the_money(monkeypatch):
    """Section count is a bad tiebreak: unpriced sections can outnumber a
    correct read and lose to it."""
    bot_message = _stub(monkeypatch, _ai())
    worse = {"jobs": [{"fee": 0.0}, {"fee": 0.0}], "warnings": ["a"]}
    better = {"jobs": [{"fee": 150.0}], "warnings": []}
    assert bot_message._quality(better) > bot_message._quality(worse)


# ── Per-checkout reports ────────────────────────────────────────────────────
# A second shape: one block per successful checkout, each with its OWN client,
# order code and fee. The drop-wide format has one client at the top and
# "$rate x qty = $total" lines; this has neither, and its bare "$100" is the
# fee where the other parser would call a lone price a stray figure.

PER_CHECKOUT = """Remy — TESTCODE1
2x Ferrari F40 + 1x RLC Membership
https://creations.mattel.com/checkouts/c/7df8/thank_you
$100

Kiri3 — TESTCODEB
2x Ferrari F40 + 1x RLC Membership
https://creations.mattel.com/checkouts/c/9500/thank_you
$70

sam 3 — TESTCODE3
2x Ferrari F40
https://creations.mattel.com/checkouts/c/154a/thank_you
$50

big.sandwiches — TESTCODE4
2x Ferrari F40 + 1x RLC Membership
https://creations.mattel.com/checkouts/c/f96a/thank_you
$100
"""


def _per():
    import bot_message
    return bot_message.parse_per_checkout(PER_CHECKOUT)


def test_each_block_becomes_its_own_charge():
    r = _per()
    assert len(r["jobs"]) == 4
    assert r["total"] == 320.0
    assert r["warnings"] == []


def test_every_block_keeps_its_own_client_and_fee():
    """Different clients pay different rates — $100 and $50 for the same goods
    in this very message — so the fee is read, never derived."""
    r = _per()
    got = {(j["client"], j["fee"]) for j in r["jobs"]}
    assert ("Remy", 100.0) in got
    assert ("sam 3", 50.0) in got
    assert ("big.sandwiches", 100.0) in got


def test_a_handle_with_a_dot_or_a_number_is_not_split():
    """'big.sandwiches' and 'sam 3' are whole names; only a padded dash
    separates the client from the order code."""
    clients = {j["client"] for j in _per()["jobs"]}
    assert "big.sandwiches" in clients and "sam 3" in clients


def test_the_order_code_is_kept():
    r = _per()
    assert {j["order_ref"] for j in r["jobs"]} == {
        "TESTCODE1", "TESTCODEB", "TESTCODE3", "TESTCODE4"}


def test_what_was_bought_becomes_the_drop_name():
    r = _per()
    assert r["jobs"][0]["drop_name"] == "2x Ferrari F40 + 1x RLC Membership"
    assert r["jobs"][2]["drop_name"] == "2x Ferrari F40"


def test_a_mixed_report_has_no_single_client():
    """The caller needs to tell a one-client report from a mixed one."""
    r = _per()
    assert r["client"] is None
    assert len(r["clients"]) == 4


def test_one_client_across_every_block_is_reported_as_that_client():
    import bot_message
    text = ("Remy — AAAAA1\nThing\n$10\n\nRemy — BBBBB2\nThing\n$20\n")
    r = bot_message.parse_per_checkout(text)
    assert r["client"] == "Remy" and r["total"] == 30.0


def test_a_block_with_no_fee_is_flagged_not_guessed():
    import bot_message
    r = bot_message.parse_per_checkout("Remy — AAAAA1\n2x Thing\nhttps://x/thank_you\n")
    assert r["jobs"] == []
    assert any("no fee" in w for w in r["warnings"])


def test_the_main_parser_recognises_this_shape_on_its_own():
    """A bare '$100' is a stray price to the drop-wide parser, so the format has
    to be detected up front rather than bent into it."""
    import bot_message
    r = bot_message.parse_bot_message(PER_CHECKOUT)
    assert r.get("per_checkout") is True
    assert len(r["jobs"]) == 4 and r["total"] == 320.0


def test_this_shape_never_pays_for_a_model_call(monkeypatch):
    calls = []
    bot_message = _stub(monkeypatch, _ai(), calls)
    r = bot_message.parse_report(PER_CHECKOUT, cfg={"anthropic": {"api_key": "k"}})
    assert r["source"] == "rules" and calls == []


def test_the_drop_wide_format_still_parses_the_old_way():
    """The two shapes must not fight — this one has no 'Client — CODE' headers."""
    import bot_message
    r = bot_message.parse_bot_message(REPORT)
    assert not r.get("per_checkout")
    assert r["client"] == "RedRobot" and len(r["jobs"]) == 2


def test_import_uses_each_rows_own_client(db):
    import app as flask_app
    import bot_message
    parsed = bot_message.parse_per_checkout(PER_CHECKOUT)
    res = flask_app.app.test_client().post("/api/bot-income/import", json={
        "client": "", "jobs": parsed["jobs"], "status": "unpaid",
    })
    assert res.status_code == 201 and res.get_json()["created"] == 4
    assert {r["client"] for r in db.get_bot_income()} == {
        "Remy", "Kiri3", "sam 3", "big.sandwiches"}


def test_import_still_demands_a_client_when_the_rows_have_none(db):
    import app as flask_app
    res = flask_app.app.test_client().post("/api/bot-income/import", json={
        "client": "", "jobs": [{"drop_name": "Thing", "fee": 10}],
    })
    assert res.status_code == 400 and "Client is required" in res.get_json()["error"]
