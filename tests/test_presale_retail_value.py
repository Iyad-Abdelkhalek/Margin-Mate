"""What the stock you can still presell is worth, at what it cost.

This is a retail business — the goods are bought over the counter at Kmart, EB
Games, Toymate — so an order's own amount is their retail price. There is no RRP
column anywhere to read instead, and `unit_cost` is that amount divided by the
units on the order.

The figure has one way to go wrong and it is the expensive way: counting every
unit on a candidate order rather than the ones still free. Half of these orders
are partly presold already, so `quantity` reads $2,300 where `available_quantity`
reads $1,399 — a card telling you that you are holding $900 of stock you have in
fact already sold.
"""
import html as _html
import re

from jsdom import needs_node, run_app

pytestmark = needs_node

KEEP = ["presale-stats", "presale-candidates", "presale-list", "presale-sub"]


def _cand(unit_cost, quantity, presold=0, **kw):
    avail = max(0, quantity - presold)
    c = {"id": kw.pop("id", 1), "merchant": "Kmart",
         "item_description": kw.pop("name", "A product"),
         "quantity": quantity, "presold_quantity": presold,
         "available_quantity": avail, "unit_cost": unit_cost,
         "expected_arrival": "2026-09-16", "business_days_to_arrival": 8,
         "arrival_source": "preorder", "overdue": False, "shipped": False}
    c.update(kw)
    return c


def _grouped(cands):
    """The one-row-per-product roll-up the server sends alongside the items."""
    groups = {}
    for c in cands:
        g = groups.setdefault(c["item_description"], {
            "product_name": c["item_description"], "quantity": 0, "presold": 0,
            "available": 0, "orders": [], "merchants": ["Kmart"],
            "earliest_arrival": c["expected_arrival"], "soonest_business_days": 8,
            "overdue": False, "undated": False})
        g["quantity"] += c["quantity"]
        g["presold"] += c["presold_quantity"]
        g["available"] += c["available_quantity"]
        g["orders"].append({"id": c["id"], "merchant": "Kmart", "quantity": c["quantity"],
                            "available": c["available_quantity"],
                            "unit_cost": c["unit_cost"], "shipped": False})
    return list(groups.values())


def _stats(cands=(), presales=()):
    cands = list(cands)
    out = run_app("loadPresales", {
        "/api/presales/candidates": {"items": cands, "groups": _grouped(cands),
                                     "window_business_days": 40},
        "/api/presales": list(presales),
    }, KEEP)
    return out["presale-stats"]


def _card(markup, label):
    """The value and sub-line of the card with this label, as a reader sees it —
    entities decoded, so an assertion says "13 units · 2 products" rather than
    pinning the separator's spelling in the source."""
    block = markup[markup.index(f">{label}</div>"):]
    block = block[:block.index("</div></div>") + 12]
    value = re.search(r'class="stat-value[^"]*">([^<]*)<', block).group(1)
    sub = re.search(r'class="stat-sub[^"]*">(.*?)</div>', block, re.S).group(1)
    return _html.unescape(value), re.sub(r"\s+", " ", _html.unescape(sub)).strip()


def test_it_totals_the_retail_of_what_is_still_free_to_sell():
    value, sub = _card(_stats([
        _cand(20.00, 10, id=1, name="Mini Tin"),
        _cand(27.83, 3, id=2, name="Binder"),
    ]), "Retail value ready")
    assert value == "$283.49"          # 10 x 20.00 + 3 x 27.83
    assert sub == "13 units · 2 products"


def test_units_already_promised_to_a_buyer_are_not_ready_to_sell():
    """The failure this card exists to avoid: 24 bought, 6 already presold, and
    the headline claiming you are holding all 24 units' worth."""
    value, sub = _card(_stats([_cand(20.00, 24, presold=6)]), "Retail value ready")
    assert value == "$360.00"          # 18 free x 20.00, not 24 x 20.00
    assert sub == "18 units · 1 product"


def test_a_product_that_is_entirely_presold_counts_for_nothing():
    value, sub = _card(_stats([
        _cand(20.00, 5, presold=5, id=1, name="Sold out"),
        _cand(15.00, 4, id=2, name="Still free"),
    ]), "Retail value ready")
    assert value == "$60.00"
    assert sub == "4 units · 1 product"


def test_several_orders_of_one_product_are_one_product():
    """Six Kmart orders of the same bundle is one thing you can sell twelve of —
    the same roll-up the cards below this row already do."""
    value, sub = _card(_stats([
        _cand(10.00, 2, id=1, name="Same thing"),
        _cand(11.00, 3, id=2, name="Same thing"),
    ]), "Retail value ready")
    assert value == "$53.00"
    assert sub == "5 units · 1 product"


def test_nothing_ready_reads_as_zero_rather_than_breaking():
    value, sub = _card(_stats([]), "Retail value ready")
    assert value == "$0.00"
    assert sub == "0 units · 0 products"


def test_it_sits_next_to_projected_profit():
    """Where it was asked for, and the pair reads left to right: what the stock
    is worth, then what selling it is expected to make."""
    html = _stats([_cand(20.00, 2)])
    assert html.index("Retail value ready") < html.index("Projected profit")
    between = html[html.index("Retail value ready"):html.index("Projected profit")]
    assert between.count("stat-label") == 1, "another card slipped between them"
