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


def test_nothing_ready_copies_nothing_at_all():
    """Rather than a bare WTS with an empty list under it, which would be
    posted once by accident."""
    assert _post([_group("All sold", 0, quantity=5, presold=5)]) is None
    assert _post([]) is None
