"""Every open preorder from either EB Games view, because neither is complete.

The "Open Preorders" radio was adopted as the source of truth for a good
reason: it listed 7 open preorders where matching on status found 2, and 5 of
those 7 never appeared in the default listing at all.

It is not exhaustive either. Three orders placed on 9 September 2026 -- Pokemon
GO Plus +, a Switch 2 Zelda Pro Controller and a Switch 2 Zelda 40th
Anniversary console, $1,014.85 between them -- sat in the default listing marked
"Pending Release" and were absent from the filtered view completely. Not merely
unparsed: their names were nowhere in that page's HTML. All three were Click &
Collect and a day old.

So each view loses real preorders the other holds, and only the union is safe.
A preorder seen twice is a duplicate to fold. One seen nowhere is money the
ledger never hears about.
"""
import ebgames_account as eb

GO_PLUS = "Pokemon GO Plus +"
CONSOLE = "Nintendo Switch 2 The Legend of Zelda 40th Anniversary Edition Console"
XBOX = "XBOX Series X 25th Anniversary Limited Edition Console"
XBOX_SUFFIXED = XBOX + " - Xbox Series X"
OP19 = "One Piece - TCG - [OP-19] Booster"
OP19_HANG = "One Piece - TCG - [OP-19] Hangsell Booster"


def _open(name, date="2026-11-13"):
    return {"product_name": name, "expected_date": date, "unit_cost": 799.95,
            "amount_paid": 50.0, "quantity": None, "supplier": "EB Games",
            "status": "pending"}


def _listed(name, href="/ebworld/invoice/ABC-A"):
    return {"product_name": name, "status": "pending", "supplier": "EB Games",
            "quantity": None, "_href": href}


# ── The union ────────────────────────────────────────────────────────────────

def test_a_preorder_only_the_default_listing_shows_is_kept():
    """The three from 9 September. Without this they are simply not tracked."""
    rows = eb._merge_views([_open(OP19)], [_listed(GO_PLUS), _listed(CONSOLE)])
    names = [r["product_name"] for r in rows]
    assert GO_PLUS in names and CONSOLE in names


def test_a_preorder_only_the_filtered_view_shows_is_kept():
    """The original reason that view is trusted -- 5 of 7 were only there."""
    rows = eb._merge_views([_open("Mini Case Set Vol.3 [TS-03]")], [])
    assert [r["product_name"] for r in rows] == ["Mini Case Set Vol.3 [TS-03]"]


def test_a_preorder_in_both_views_appears_once():
    rows = eb._merge_views([_open(OP19)], [_listed(OP19)])
    assert len(rows) == 1


def test_the_filtered_view_wins_on_the_fields_it_carries():
    """It is the only one with a release date, an RRP and a deposit."""
    rows = eb._merge_views([_open(OP19, date="2027-03-05")], [_listed(OP19)])
    assert rows[0]["expected_date"] == "2027-03-05"
    assert rows[0]["unit_cost"] == 799.95


def test_the_href_never_leaks_into_a_record():
    """_href is internal plumbing; sync_ebgames_preorders writes fields."""
    rows = eb._merge_views([], [_listed(GO_PLUS)])
    assert "_href" not in rows[0]


def test_an_empty_filtered_view_falls_back_to_the_listing_alone():
    """When the radio is unavailable the old behaviour has to survive intact."""
    rows = eb._merge_views([], [_listed(GO_PLUS), _listed(CONSOLE)])
    assert [r["product_name"] for r in rows] == [GO_PLUS, CONSOLE]


# ── Matching the two wordings ────────────────────────────────────────────────

def test_the_platform_suffix_does_not_split_one_product_in_two():
    """The views disagree: the filtered one appends " - Xbox Series X"."""
    rows = eb._merge_views([_open(XBOX_SUFFIXED)], [_listed(XBOX)])
    assert len(rows) == 1, "the same console was recorded twice"


def test_the_suffixed_name_still_finds_its_invoice():
    """An exact-match lookup lost this one's invoice, and with it the only
    place the real quantity is written down."""
    invoices = {eb._norm_name(XBOX): "/ebworld/invoice/10230F6B4E92330D-A"}
    assert eb._invoice_for(XBOX_SUFFIXED, invoices) == "/ebworld/invoice/10230F6B4E92330D-A"


def test_two_products_on_one_order_are_never_merged():
    """A substring rule would fold these -- [OP-19] Booster IS inside [OP-19]
    Hangsell Booster -- and drop 24 units. A prefix rule does not."""
    assert not eb._same_product(OP19, OP19_HANG)
    rows = eb._merge_views([_open(OP19), _open(OP19_HANG)], [])
    assert len(rows) == 2


def test_case_and_spacing_are_forgiven():
    assert eb._same_product("Pokemon GO Plus +", "pokemon  go   plus +")


def test_an_empty_name_matches_nothing():
    """Otherwise a blank row would swallow the first real product it met."""
    assert not eb._same_product("", GO_PLUS)
    assert not eb._same_product(GO_PLUS, None)


def test_a_dash_between_words_does_not_make_a_second_product():
    """One view writes "Switch 2 - The Legend of Zelda", the other leaves the
    dash out, and the console was recorded twice."""
    a = "Nintendo Switch 2 - The Legend of Zelda 40th Anniversary Edition Console - Nintendo Switch 2"
    b = "Nintendo Switch 2 The Legend of Zelda 40th Anniversary Edition Console"
    assert eb._same_product(a, b)
    assert not eb._same_product("One Piece - TCG - [OP-19] Booster", "One Piece - TCG - [OP18] Booster")
