"""The match dropdown offers products, not purchase orders.

Nine Elite Trainer Boxes bought as three separate BigW orders came up as three
identical lines -- same name, same shop, same "3 left", same score, and nothing
on the row to tell them apart. Of 21 options only 16 were distinct products.
There was no wrong answer among the three and no way to tell that either, so it
read as a bug.

Grouped, they are one pile of nine, which is the question the screen asks: what
was this sale. The orders behind it stay inside the group, earliest-arriving
first, because a presale row still carries a single order_id -- that is what
holds the cost basis and the arrival date -- and the sale is allocated across
them in that order. The allocation is what makes the total on the label honest:
advertising nine that a pick could only ever draw three from would be worse than
the three lines it replaces.
"""
import app as app_module


def _order(db, name, qty, merchant="BigW", arrival="2026-09-20", cost=10.0, ref=None):
    conn = db.get_conn()
    conn.execute("INSERT INTO orders (merchant, order_number, status, item_description, "
                 "amount, quantity, expected_arrival) VALUES (?,?,'confirmed',?,?,?,?)",
                 (merchant, ref or f"{merchant}-{name}-{qty}-{arrival}", name,
                  cost * qty, qty, arrival))
    oid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit(); conn.close()
    return oid


def _incoming(db, title="Pokemon TCG: 30th Celebration Elite Trainer Box"):
    """What the match screen would actually offer, through the real route."""
    db.add_review_item("ebay", "03-1:L1", "no confident inventory match",
                       title=title, quantity=1, sale_price=100.0, payload="{}")
    rows = app_module.app.test_client().get("/api/review-items").get_json()
    assert rows, "no queued lines"
    return rows[0]["incoming"]


ETB = "Pokemon TCG: 30th Celebration Elite Trainer Box"


# ── One product, several orders ──────────────────────────────────────────────

def test_several_orders_of_one_product_are_one_option(db):
    """The three BigW orders that started this."""
    _order(db, ETB, 3, ref="AUBW620209893")
    _order(db, ETB, 3, ref="AUBW620216714")
    _order(db, ETB, 3, ref="AUBW620211013")
    inc = _incoming(db)
    assert len(inc) == 1, "three identical lines again"
    assert inc[0]["remaining"] == 9, "the pile is nine, not three"


def test_the_orders_behind_it_come_with_it(db):
    """They have to: the answer still resolves to real order ids."""
    _order(db, ETB, 3, ref="A")
    _order(db, ETB, 3, ref="B")
    inc = _incoming(db)
    assert [o["remaining"] for o in inc[0]["orders"]] == [3, 3]
    assert all(o["id"] for o in inc[0]["orders"])


def test_they_are_ordered_by_what_lands_first(db):
    """So the buyer gets the stock that arrives soonest -- the same rule the
    Presales tab commits by."""
    late = _order(db, ETB, 3, arrival="2026-12-01", ref="late")
    soon = _order(db, ETB, 3, arrival="2026-09-16", ref="soon")
    inc = _incoming(db)
    assert [o["id"] for o in inc[0]["orders"]] == [soon, late]


def test_an_undated_order_sinks_to_the_bottom(db):
    """An empty date sorts before every real one if nothing stops it, which
    would hand the sale to the order nobody can put a day on."""
    undated = _order(db, ETB, 3, arrival=None, ref="undated")
    dated = _order(db, ETB, 3, arrival="2026-12-01", ref="dated")
    inc = _incoming(db)
    assert [o["id"] for o in inc[0]["orders"]] == [dated, undated]


def test_the_option_itself_points_at_the_first_order(db):
    """A pick that fits inside one order takes the earliest-arriving one and
    never has to be split at all."""
    _order(db, ETB, 3, arrival="2026-12-01", ref="late")
    soon = _order(db, ETB, 3, arrival="2026-09-16", ref="soon")
    inc = _incoming(db)
    assert inc[0]["id"] == soon


# ── What must NOT be merged ──────────────────────────────────────────────────

def test_different_products_stay_apart(db):
    _order(db, ETB, 3)
    _order(db, "Pokemon TCG: 30th Celebration Binder Collection", 3)
    assert len(_incoming(db)) == 2


def test_different_shops_stay_apart(db):
    """A group spanning shops could not name one in its label without lying,
    and every repeat on this ledger is same-shop anyway."""
    _order(db, ETB, 3, merchant="BigW")
    _order(db, ETB, 3, merchant="Kmart")
    inc = _incoming(db)
    assert len(inc) == 2
    assert {g["merchant"] for g in inc} == {"BigW", "Kmart"}


def test_only_spacing_and_case_are_forgiven(db):
    """The same wording typed with a stray double space is the same product;
    nothing looser, because merging two different ones advertises stock that
    does not exist."""
    _order(db, ETB, 3, ref="a")
    _order(db, ETB.replace(": ", ":  ").upper(), 3, ref="b")
    assert len(_incoming(db)) == 1


# ── The count has to be sellable ─────────────────────────────────────────────

def test_a_fully_presold_order_adds_nothing_to_the_pile(db):
    """It is not offered on its own, so it must not pad the total either."""
    keep = _order(db, ETB, 3, ref="keep")
    gone = _order(db, ETB, 3, ref="gone")
    db.add_presale({"order_id": gone, "product_name": ETB, "customer": "someone",
                    "quantity": 3, "sale_price": 50.0, "status": "presold"})
    inc = _incoming(db)
    assert inc[0]["remaining"] == 3
    assert [o["id"] for o in inc[0]["orders"]] == [keep]


def test_a_partly_presold_order_contributes_what_is_left(db):
    _order(db, ETB, 3, ref="whole")
    part = _order(db, ETB, 3, ref="part")
    db.add_presale({"order_id": part, "product_name": ETB, "customer": "someone",
                    "quantity": 2, "sale_price": 50.0, "status": "presold"})
    inc = _incoming(db)
    assert inc[0]["remaining"] == 4
    assert sum(o["remaining"] for o in inc[0]["orders"]) == 4


def test_a_lone_order_still_works(db):
    """The common case, unchanged: one order, one option, one order inside it."""
    oid = _order(db, ETB, 3)
    inc = _incoming(db)
    assert inc[0]["id"] == oid
    assert inc[0]["remaining"] == 3
    assert len(inc[0]["orders"]) == 1
