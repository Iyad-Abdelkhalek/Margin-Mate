"""The ready-to-presell list, formatted for a Discord selling channel.

This is the one thing the app produces that leaves the building. It goes into a
group chat, in public, where it cannot be taken back — so what it must NOT
contain matters more than what it must. A presale candidate's only money is
`unit_cost`: the price paid at the counter at Kmart or EB Games. Posting that to
the people you are selling to hands them your margin. The merchant is nearly as
bad — it names the shop they could buy it from themselves.

So the post carries the product, how many are free, and when it lands. Nothing
else, and these tests are mostly about the "nothing else".
"""
import re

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
    post = _post([_group("Knock Out Collection", 18),
                  _group("Binder Collection", 3)])
    assert "**Knock Out Collection**" in post
    assert "18 available" in post
    assert "**Binder Collection**" in post
    assert "3 available" in post


def test_it_never_posts_what_you_paid():
    """The whole reason this is a purpose-built export and not a table dump."""
    post = _post([_group("Knock Out Collection", 18)])
    assert "20.86" not in post
    assert "$" not in post, "no money of any kind belongs in a selling post"


def test_it_does_not_name_the_shop_you_bought_it_from():
    post = _post([_group("Knock Out Collection", 18, merchants=["Kmart", "Toymate"])])
    assert "Kmart" not in post
    assert "Toymate" not in post


def test_a_product_with_nothing_free_is_not_advertised():
    """Taking an order you cannot fill is worse than posting a shorter list."""
    post = _post([_group("Still free", 4),
                  _group("All sold", 0, quantity=5, presold=5)])
    assert "Still free" in post
    assert "All sold" not in post


def test_markdown_in_a_product_name_cannot_break_the_message():
    """Discord reads * _ ~ ` | and a leading > as formatting. A name carrying
    one would swallow its own characters and italicise the rest of the post."""
    post = _post([_group("Charizard ex *Special Illustration* ~ V2", 2)])
    assert r"Charizard ex \*Special Illustration\* \~ V2" in post
    # the bold wrapping the name is still the only unescaped markup on the line
    line = next(l for l in post.split("\n") if "Charizard" in l)
    assert line.startswith("**") and line.endswith("**")


def test_an_item_with_no_arrival_date_says_so_rather_than_guessing():
    post = _post([_group("No date yet", 5, earliest_arrival=None, undated=True)])
    assert "date TBC" in post


def test_something_already_past_its_date_reads_as_imminent():
    post = _post([_group("Late one", 5, overdue=True, earliest_arrival="2026-01-01")])
    assert "arriving now" in post
    assert "1 Jan" not in post, "a date that has passed is not a promise to a buyer"


def test_the_footer_totals_what_is_above_it():
    post = _post([_group("A", 18), _group("B", 3), _group("C", 0, quantity=2, presold=2)])
    footer = post.strip().split("\n")[-1]
    assert footer.startswith("-#"), "Discord subtext, so it does not shout"
    assert "21 units" in footer          # 18 + 3, not 23
    assert "2 products" in footer        # the sold-out one is not a product on offer


def test_singulars_read_properly():
    post = _post([_group("Only one", 1)])
    assert "1 available" in post
    assert "1 unit across 1 product" in post


def test_nothing_ready_copies_nothing_at_all():
    """Rather than a header with an empty list under it, which would be posted
    once by accident."""
    assert _post([_group("All sold", 0, quantity=5, presold=5)]) is None
    assert _post([]) is None


def test_the_message_opens_with_a_heading_and_the_products_are_separated():
    post = _post([_group("A", 2), _group("B", 2)])
    assert post.startswith("## Presales open")
    # Name on its own line above its detail, and a blank line between entries —
    # Discord renders single newlines as a wall of text.
    assert re.search(r"\*\*A\*\*\n2 available[^\n]*\n\n\*\*B\*\*", post)
