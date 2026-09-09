"""The ready-to-presell list, formatted for a Discord selling channel.

This is the one thing the app produces that leaves the building. It goes into a
group chat, in public, where it cannot be taken back — so what it must NOT
contain matters more than what it must. A presale candidate's only money is
`unit_cost`: the price paid at the counter at Kmart or EB Games. Posting that to
the people you are selling to hands them your margin. The merchant is nearly as
bad — it names the shop they could buy it from themselves.

So the post carries the product and how many are free. Nothing else — not the
price, not the shop, and not when it lands, because a date in writing is a
promise the supplier has not made to you. These tests are mostly about the
"nothing else".
"""
from jsdom import needs_node, run_app

pytestmark = needs_node

KEEP = ["presale-stats", "presale-candidates", "presale-list", "presale-sub",
        "modal-body"]


def _group(name, available, **kw):
    g = {"product_name": name, "available": available,
         "quantity": kw.pop("quantity", available), "presold": kw.pop("presold", 0),
         "merchants": kw.pop("merchants", ["Kmart"]),
         "earliest_arrival": kw.pop("earliest_arrival", "2026-09-16"),
         "soonest_business_days": 8, "overdue": kw.pop("overdue", False),
         "undated": kw.pop("undated", False),
         "orders": [{"id": 1, "merchant": "Kmart", "quantity": available,
                     "available": available, "unit_cost": 20.86, "shipped": False}]}
    g.update(kw)
    return g


def _post(groups):
    """The text copied to the clipboard, or None if nothing was copied."""
    out = run_app(["loadPresales", "copyPresalesForDiscord"], {
        "/api/presales/candidates": {"items": [], "groups": list(groups),
                                     "window_business_days": 40},
        "/api/presales": [],
    }, KEEP)
    return out.get("clipboard")


def test_it_lists_every_product_that_has_units_free():
    post = _post([_group("Ascended Heroes ex Box", 1),
                  _group("Triple Whammy Collector Tin", 6)])
    assert "Ascended Heroes ex Box x1" in post
    assert "Triple Whammy Collector Tin x6" in post


def test_it_opens_with_wts_and_is_one_line_per_product():
    """The seller's own posting format, matched exactly: a WTS header, a blank
    line, then one product per line and nothing else."""
    post = _post([_group("A", 2), _group("B", 6)])
    assert post.splitlines() == ["WTS", "", "A x2", "B x6"]


def test_it_never_posts_when_something_lands():
    """A date in writing is a promise the supplier has not made to you."""
    post = _post([_group("Soon", 3, earliest_arrival="2026-09-16"),
                  _group("Undated", 2, earliest_arrival=None, undated=True),
                  _group("Late", 1, overdue=True, earliest_arrival="2026-01-01")])
    for leak in ("lands", "Sept", "Sep", "TBC", "arriving", "2026"):
        assert leak not in post, leak


def test_it_carries_no_running_total():
    """The count is on each line; a footer summing them is the app talking
    about itself in the middle of a sales post."""
    post = _post([_group("A", 2), _group("B", 6)])
    assert "-#" not in post
    assert "units" not in post
    assert "updated" not in post


def test_markdown_in_a_product_name_cannot_break_the_message():
    """Discord reads * _ ~ ` | and a leading > as formatting, and the post is
    plain text now, so an unescaped name has nothing to hide behind."""
    post = _post([_group("Charizard ex *Special Illustration* ~ V2", 2)])
    assert r"Charizard ex \*Special Illustration\* \~ V2 x2" in post


def test_a_product_with_nothing_free_is_not_advertised():
    """Taking an order you cannot fill is worse than posting a shorter list."""
    post = _post([_group("Still free", 4),
                  _group("All sold", 0, quantity=5, presold=5)])
    assert "Still free x4" in post
    assert "All sold" not in post


def test_it_never_posts_what_you_paid():
    """The whole reason this is a purpose-built export and not a table dump."""
    post = _post([_group("Knock Out Collection", 18)])
    assert "20.86" not in post
    assert "$" not in post, "no money of any kind belongs in a selling post"


def test_it_does_not_name_the_shop_you_bought_it_from():
    post = _post([_group("Knock Out Collection", 18, merchants=["Kmart", "Toymate"])])
    assert "Kmart" not in post
    assert "Toymate" not in post


def test_a_single_unit_still_reads_as_x1():
    """Their own format writes x1 rather than dropping it."""
    assert "Only one x1" in _post([_group("Only one", 1)])


def _names(post):
    """Just the product names, in the order they were posted."""
    return [ln.rsplit(" x", 1)[0] for ln in post.splitlines()[2:]]


def test_it_is_ordered_by_when_the_stock_lands():
    """Soonest first, so the post reads down as a release calendar. The screen
    orders these by how many are free -- the seller's question -- and the
    counts here run the opposite way to the dates to prove the post is not
    just echoing that order."""
    post = _post([_group("Third", 9, earliest_arrival="2026-11-02"),
                  _group("First", 1, earliest_arrival="2026-09-16"),
                  _group("Second", 5, earliest_arrival="2026-10-01")])
    assert _names(post) == ["First", "Second", "Third"]


def test_stock_that_is_already_late_leads_the_list():
    """An overdue order is the one closest to being in your hands, so sorting
    on the date it was due puts it where a buyer would expect it."""
    post = _post([_group("Due later", 2, earliest_arrival="2026-10-01"),
                  _group("Already late", 2, overdue=True, earliest_arrival="2026-01-01")])
    assert _names(post) == ["Already late", "Due later"]


def test_a_pile_with_no_date_sinks_to_the_bottom():
    """A missing date must not sort as though the stock landed in the year 0
    and lead the post -- it is the one pile nobody can be promised."""
    post = _post([_group("No date", 4, earliest_arrival=None, undated=True),
                  _group("Lands soon", 1, earliest_arrival="2026-09-16")])
    assert _names(post) == ["Lands soon", "No date"]


def test_products_landing_the_same_day_are_ordered_by_name():
    """So copying the list twice in a row gives the same post both times."""
    post = _post([_group("Zapdos Tin", 2, earliest_arrival="2026-09-16"),
                  _group("Articuno Tin", 2, earliest_arrival="2026-09-16")])
    assert _names(post) == ["Articuno Tin", "Zapdos Tin"]


def test_sorting_by_the_date_does_not_put_the_date_in_the_post():
    """It decides the sequence and gets no further than that."""
    post = _post([_group("A", 1, earliest_arrival="2026-09-16"),
                  _group("B", 1, earliest_arrival="2026-11-02")])
    assert post.splitlines() == ["WTS", "", "A x1", "B x1"]


def test_nothing_ready_copies_nothing_at_all():
    """Rather than a bare WTS with an empty list under it, which would be
    posted once by accident."""
    assert _post([_group("All sold", 0, quantity=5, presold=5)]) is None
    assert _post([]) is None
