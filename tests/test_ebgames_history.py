"""EB Games order history: every card, its invoice or transaction, reconciled.

Shapes copied from real pages (scrubbed). The rules under test are the ones the
account itself implies: a counter purchase that redeems a deposit is that
preorder being collected, not a second purchase; a counter cancellation closes
the online order it names; a membership and its free gift are not stock.
"""
import ebgames_account as eb

HISTORY = """
<div class="order"><div class="date">Fri, 2nd October 2026</div><div>
 <a class="shipment" href="/ebworld/transaction/358622081"><div class="shipment-details">
  <div class="total">$115.00</div><div class="location">EB Games - Sunshine Marketplace</div></div>
  <div class="order-product-list"><div class="product"><div class="description">Mini Tin</div>
  <div class="status">Purchase</div></div></div></a>
 <a class="shipment" href="/ebworld/invoice/10230F6B50C00361-A"><div class="shipment-details">
  <div class="total">$199.00</div><div class="location">EB Games - Click &amp; Collect</div></div>
  <div class="order-product-list"><div class="product"><div class="description">Focused Fighters</div>
  <div class="status">Pending Release</div></div></div></a>
</div></div>"""


def _table(head, column, rows):
    body = "".join(f"<tr><td>{n}<div class='hidden-sm small'>Sku: {s}</div></td>"
                   f"<td class='hidden-xs'>{s}</td><td>{q}</td><td>${e:.2f} ea</td></tr>"
                   for n, s, q, e in rows)
    return (f"<table class='table'><thead><tr><th>{head}</th><th class='hidden-xs'>SKU</th>"
            f"<th>Qty</th><th>{column}</th></tr></thead><tbody>{body}</tbody></table>")


def _page(tables, total, tenders=(), shipping=None, order_id=None, release=None):
    summary = ("<div class='summary-line'><span>Sub total:</span><span>$1.00</span></div>"
               + (f"<div class='summary-line'><span>Shipping (Aus Post):</span><span>${shipping:.2f}</span></div>" if shipping else "")
               + f"<div class='summary-line'><span>Total (inc.GST):</span><span><strong>${total:.2f}</strong></span></div>"
               + "<div class='summary-line'><strong>Payment Tender</strong></div>"
               + "".join(f"<div class='summary-line'><span>{t}</span><span>${a:.2f}</span></div>" for t, a in tenders))
    head = f"Order ID: #{order_id}" if order_id else ""
    rel = f"Estimated Release: {release}" if release else ""
    return (f"<html><body>{head} {rel}<div class='panel'><div class='location'><div class='field'><div>Store:</div>"
            f"<div>EB Games Sunshine Marketplace</div></div></div><div class='items'>{''.join(tables)}</div>"
            f"<div class='summary'>{summary}</div></div></body></html>")


def test_history_cards_are_read_with_their_lines():
    cards = eb.parse_history_cards(HISTORY)
    assert [(c["kind"], c["id"], c["total"]) for c in cards] == [
        ("transaction", "358622081", 115.0), ("invoice", "10230F6B50C00361-A", 199.0)]
    assert cards[0]["date"] == "2026-10-02"
    assert cards[1]["lines"] == [("Focused Fighters", "Pending Release")]


def test_a_transaction_page_keeps_its_sections_apart():
    d = eb.parse_detail(_page([_table("Purchase", "Price", [("OP-17 Booster", "340173", 24, 9.95)]),
                               _table("Preorder cancelled", "Price", [("Kakawow", "380305", 1, 0)])],
                              total=238.80, tenders=[("Preorder redemption", 108.0)]))
    assert [(s["kind"], [(l["sku"], l["qty"], l["each"]) for l in s["lines"]]) for s in d["sections"]] == [
        ("purchase", [("340173", 24, 9.95)]), ("cancelled", [("380305", 1, 0.0)])]
    assert d["tenders"] == [("Preorder redemption", 108.0)]
    assert d["total"] == 238.80


def test_a_delivery_invoice_gives_its_release_date_and_shipping():
    d = eb.parse_detail(_page([_table("SKU Qty", "Deposit", [("OP-19 Booster", "381002", 24, 3.0)])],
                              total=630.55, shipping=8.14, order_id="10230F6B4D4003B1-A",
                              release="Fri, 05 Mar 2027"))
    assert d["order_id"] == "10230F6B4D4003B1-A"
    assert d["shipping"] == 8.14 and d["release"] == "Fri, 05 Mar 2027"
    assert d["sections"][0]["kind"] == "deposit"


# ── Reconciliation ───────────────────────────────────────────────────────────

def _card(kind, cid, date, lines, detail, location="EB Games - Sunshine Marketplace"):
    return {"kind": kind, "id": cid, "href": f"/ebworld/{kind}/{cid}", "date": date,
            "total": detail.get("total"), "location": location, "lines": lines, "detail": detail}


def _detail(sections, total, tenders=(), shipping=None, release=None, order_id=None):
    return {"sections": [{"kind": k, "column": c, "lines": [
                {"name": n, "sku": s, "qty": q, "each": e} for n, s, q, e in rows]}
                for k, c, rows in sections],
            "total": total, "tenders": list(tenders), "shipping": shipping, "release": release,
            "order_id": order_id, "fields": {"Store": "EB Games Sunshine Marketplace"},
            "steps": [], "tracking": None, "remaining": None, "subtotal": None, "gst": None}


def _orders(db):
    conn = db.get_conn()
    rows = conn.execute("SELECT order_number, status, amount FROM orders ORDER BY order_number").fetchall()
    conn.close()
    return {r["order_number"]: (r["status"], r["amount"]) for r in rows}


def _stock(db):
    return sorted((r["product_name"], r["quantity"], round(r["cost_price"], 2)) for r in db.get_inventory())


DEPOSIT = _card("transaction", "1", "2026-09-14", [("Mini Tin", "Preorder deposit")],
                _detail([("deposit", "deposit", [("Mini Tin", "378909", 5, 10.0)])], 50.0))
PICKUP = _card("transaction", "2", "2026-10-02", [("Mini Tin", "Purchase")],
               _detail([("purchase", "price", [("Mini Tin", "378909", 5, 23.0)])], 115.0,
                       tenders=[("Preorder redemption", 115.0)]))


def test_a_pickup_fulfils_its_deposit_rather_than_buying_twice(db):
    db.apply_ebgames_history("Main", [PICKUP, DEPOSIT])
    assert _orders(db) == {"T1-378909": ("delivered", 115.0)}
    assert _stock(db) == [("Mini Tin", 5, 23.0)]
    conn = db.get_conn()
    [pre] = conn.execute("SELECT status, amount_paid FROM preorders").fetchall()
    conn.close()
    assert pre["status"] == "arrived" and pre["amount_paid"] == 115.0


def test_a_purchase_with_no_deposit_behind_it_is_new_stock(db):
    db.apply_ebgames_history("Main", [PICKUP])
    assert _orders(db) == {"T2": ("delivered", 115.0)}
    assert _stock(db) == [("Mini Tin", 5, 23.0)]


def test_a_counter_cancellation_closes_the_online_order(db):
    online = _card("invoice", "10230F6B4CC3E93D-A", "2026-07-30", [("Kakawow", "Processed")],
                   _detail([("deposit", "deposit", [("Kakawow", "380305", 1, 100.0)])], 1799.0),
                   location="EB Games - Click & Collect")
    counter = _card("transaction", "3", "2026-08-28", [("Kakawow", "Preorder cancelled")],
                    _detail([("cancelled", "price", [("Kakawow", "380305", 1, 0.0)])], 0.0))
    for _ in range(2):          # and a re-sync must not bring it back
        db.apply_ebgames_history("Main", [online, counter])
    assert _orders(db)["10230F6B4CC3E93D-A"][0] == "cancelled"
    conn = db.get_conn()
    [pre] = conn.execute("SELECT status, amount_paid FROM preorders").fetchall()
    conn.close()
    assert pre["status"] == "cancelled" and pre["amount_paid"] == 0


def test_an_online_preorder_is_costed_from_its_total(db):
    card = _card("invoice", "10230F6B4D4003B1-A", "2026-08-07",
                 [("OP-19 Booster", "Pending Release"), ("OP-19 Hangsell Booster", "Pending Release")],
                 _detail([("deposit", "deposit", [("OP-19 Booster", "381002", 24, 3.0),
                                                  ("OP-19 Hangsell Booster", "381003", 24, 3.0)])],
                         630.55, shipping=8.14, release="Fri, 05 Mar 2027"),
                 location="EB Games - Delivery")
    db.apply_ebgames_history("Main", [card])
    assert _orders(db) == {"10230F6B4D4003B1-A": ("preorder", 630.55)}
    pres = sorted((p["product_name"], p["quantity"], p["unit_cost"], p["amount_paid"], p["expected_date"])
                  for p in db.get_preorders())
    assert pres == [("OP-19 Booster", 24, 12.95, 72.0, "2027-03-05"),
                    ("OP-19 Hangsell Booster", 24, 12.95, 72.0, "2027-03-05")]


def test_a_membership_and_its_free_gift_are_not_stock(db):
    membership = _card("invoice", "10A9BB4250B2BA78-A", "2026-10-01", [("EB World PLUS - 12-Month Membership", "Available")],
                       _detail([("purchase", "price", [("EB World PLUS - 12-Month Membership", "1", 1, 49.0)])], 49.0),
                       location="EB Games - Download")
    gift = _card("transaction", "4", "2026-10-01", [("Shaker Bottle", "Purchase")],
                 _detail([("purchase", "price", [("Shaker Bottle", "2", 1, 0.01)])], 0.01))
    db.apply_ebgames_history("Adam", [membership, gift])
    db.apply_ebgames_history("Adam", [membership, gift])
    assert _orders(db) == {}
    # The membership is a subscription the business pays for -- once.
    assert [(e["category"], e["amount"]) for e in db.get_expenses()] == [("Subscriptions", 49.0)]


def test_a_rerun_changes_nothing(db):
    db.apply_ebgames_history("Main", [DEPOSIT, PICKUP])
    before = (_orders(db), _stock(db))
    db.apply_ebgames_history("Main", [DEPOSIT, PICKUP])
    assert (_orders(db), _stock(db)) == before


def test_accounts_never_fulfil_each_others_preorders(db):
    db.apply_ebgames_history("Main", [DEPOSIT])
    db.apply_ebgames_history("Adam", [{**PICKUP, "id": "9"}])
    assert _orders(db)["T1-378909"][0] == "preorder"
    assert _orders(db)["T9"] == ("delivered", 115.0)


# ── A preorder invoice holding several products ──────────────────────────────
# EB's deposit is a flat $20 whatever the product costs, so splitting a mixed
# invoice by deposit split it evenly: on 23 Oct an Ascended Heroes ETB ($120)
# and a Focused Fighters premium collection ($199) on one $319 invoice came out
# at $159.50 each. The ETB's real price is on the invoice where it was bought
# on its own.

ETB, FF = ("Ascended Heroes Elite Trainer Box", "338826"), ("Focused Fighters Premium Collection", "385398")


def _preorder_invoice(cid, rows, total):
    return _card("invoice", cid, "2026-10-23", [(n, "Pending Release") for n, *_ in rows],
                 _detail([("deposit", "deposit", [(n, s, q, 20.0) for n, s, q in rows])], total,
                         release="December 2026"),
                 location="EB Games - Click & Collect")


def _line_prices(db, number):
    conn = db.get_conn()
    rows = conn.execute("SELECT oi.name, oi.unit_price FROM order_items oi JOIN orders o "
                        "ON o.id = oi.order_id WHERE o.order_number = ? ORDER BY oi.name",
                        (number,)).fetchall()
    conn.close()
    return {r["name"]: r["unit_price"] for r in rows}


def test_a_mixed_preorder_takes_each_products_real_price(db):
    db.apply_ebgames_history("Main", [_preorder_invoice("MAIN-A", [(*ETB, 1)], 120.0)])
    db.apply_ebgames_history("Adam", [_preorder_invoice("ADAM-A", [(*ETB, 1), (*FF, 1)], 319.0)])
    assert _line_prices(db, "ADAM-A") == {ETB[0]: 120.0, FF[0]: 199.0}
    costs = {p["product_name"]: p["unit_cost"] for p in db.get_preorders()
             if p["order_number"] == "ADAM-A"}
    assert costs == {ETB[0]: 120.0, FF[0]: 199.0}


def test_the_next_sync_corrects_one_imported_before_the_price_was_known(db):
    """Accounts sync in turn, so the mixed invoice can land first."""
    mixed = _preorder_invoice("ADAM-A", [(*ETB, 1), (*FF, 1)], 319.0)
    db.apply_ebgames_history("Adam", [mixed])
    assert _line_prices(db, "ADAM-A") == {ETB[0]: 159.5, FF[0]: 159.5}
    db.apply_ebgames_history("Main", [_preorder_invoice("MAIN-A", [(*ETB, 1)], 120.0)])
    db.apply_ebgames_history("Adam", [mixed])
    assert _line_prices(db, "ADAM-A") == {ETB[0]: 120.0, FF[0]: 199.0}


def test_with_too_little_known_it_still_splits_as_before(db):
    db.apply_ebgames_history("Adam", [_preorder_invoice("ADAM-A", [(*ETB, 1), (*FF, 1)], 319.0)])
    assert _line_prices(db, "ADAM-A") == {ETB[0]: 159.5, FF[0]: 159.5}


def test_a_price_taken_from_another_split_is_not_trusted(db):
    """Only an invoice holding that one product shows what it costs."""
    db.apply_ebgames_history("Lial", [_preorder_invoice("LIAL-A", [(*ETB, 1), (*FF, 1)], 319.0)])
    db.apply_ebgames_history("Adam", [_preorder_invoice("ADAM-A", [(*ETB, 1), (*FF, 1)], 319.0)])
    assert _line_prices(db, "ADAM-A") == {ETB[0]: 159.5, FF[0]: 159.5}
