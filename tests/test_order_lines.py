"""An order holding several products shows each one, with its own price.

EB Games puts everything with one release date on one invoice, so Adam's -A
order is an Ascended Heroes ETB ($120) and a Focused Fighters premium
collection ($199). The list showed it as "ETB; Focused Fighters ×2", one name
stitched from both, which read as two of one thing at a price nobody paid.
"""
import re

from tests.jsdom import needs_node, run_app


def _eb_order(db, number, lines, amount):
    conn = db.get_conn()
    c = conn.cursor()
    c.execute("INSERT INTO orders (merchant, order_number, status, item_description, quantity, "
              "amount, order_date) VALUES ('EB Games', ?, 'preorder', ?, ?, ?, '2026-10-23')",
              (number, "; ".join(n for n, _, _ in lines), sum(q for _, q, _ in lines), amount))
    oid = c.lastrowid
    for name, qty, price in lines:
        c.execute("INSERT INTO order_items (order_id, name, quantity, unit_price) VALUES (?,?,?,?)",
                  (oid, name, qty, price))
    conn.commit()
    conn.close()
    return oid


def test_an_order_with_several_products_carries_its_lines(db):
    _eb_order(db, "ADAM-A", [("Ascended Heroes ETB", 1, 120.0),
                             ("Focused Fighters Premium Collection", 1, 199.0)], 319.0)
    _eb_order(db, "MAIN-A", [("Ascended Heroes ETB", 1, 120.0)], 120.0)
    by_number = {o["order_number"]: o for o in db.get_orders()}
    assert [(l["name"], l["unit_price"]) for l in by_number["ADAM-A"]["lines"]] == [
        ("Ascended Heroes ETB", 120.0), ("Focused Fighters Premium Collection", 199.0)]
    assert "lines" not in by_number["MAIN-A"]          # one product: the title says it all


def _order_payload(**kw):
    o = {"id": 1, "merchant": "EB Games", "order_number": "10A9BB42521003FE-A",
         "status": "preorder", "order_date": "2026-10-23", "amount": 319.0, "quantity": 2,
         "item_description": "Ascended Heroes ETB; Focused Fighters Premium Collection",
         "lines": [{"name": "Ascended Heroes ETB", "quantity": 1, "unit_price": 120.0, "cancelled": 0},
                   {"name": "Focused Fighters Premium Collection", "quantity": 1,
                    "unit_price": 199.0, "cancelled": 0}]}
    o.update(kw)
    return o


@needs_node
def test_the_card_lists_each_product_with_its_price():
    html = run_app("loadOrders", {"/api/orders": [_order_payload()]}, ["orders-list"])["orders-list"]
    names = re.findall(r'class="order-line-name">([^<]*)<', html)
    assert names == ["Ascended Heroes ETB", "Focused Fighters Premium Collection"]
    assert "$120.00" in html and "$199.00" in html
    assert "ETB; Focused" not in html, "the stitched title is still drawn"
    assert "×2" not in html, "the lines already say how many of each"


@needs_node
def test_a_cancelled_line_is_marked_not_hidden():
    o = _order_payload()
    o["lines"][1]["cancelled"] = 1
    html = run_app("loadOrders", {"/api/orders": [o]}, ["orders-list"])["orders-list"]
    assert "order-line--cancelled" in html and "cancelled" in html


@needs_node
def test_a_single_product_order_is_drawn_as_before():
    o = _order_payload(item_description="Ascended Heroes ETB", quantity=1, amount=120.0)
    o.pop("lines")
    html = run_app("loadOrders", {"/api/orders": [o]}, ["orders-list"])["orders-list"]
    assert 'class="order-title"' in html and "order-lines" not in html
