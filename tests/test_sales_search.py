"""The sales search: a field above the sale cards that filters them as you type."""
import json
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_the_field_sits_above_the_cards_and_outside_the_list():
    """Outside #sales-list2, so a new sale redraws the cards and keeps what was typed."""
    pane = HTML[HTML.index('id="tab-sales"'):]
    pane = pane[:pane.index("<!-- ── eBay Listings")]
    assert pane.index('id="sales-search"') < pane.index('id="sales-list2"')
    assert 'oninput="App._salesSearch(this.value)"' in pane
    assert 'onkeydown="App._salesSearchKey(event)"' in pane


def test_the_list_is_filtered_by_the_search():
    render = JS[JS.index("function _renderSales"):]
    render = render[:render.index("function _salesSearch(")]
    assert "_sales.filter(s => _saleMatches(s, _salesQuery))" in render
    assert "_salesSearch, _salesSearchKey" in JS


def _matcher():
    return (JS[JS.index("  function _fold("):JS.index("  function _invMatches(")]
            + JS[JS.index("  function _saleMatches("):JS.index("  function _renderSales(")])


SALE = {"product_name": "Pokémon TCG - 30th Celebration Knock Out Collection", "platform": "eBay",
        "order_ref": "12-34567-89012", "ebay_order_id": "12-34567-89012", "notes": "",
        "tracking_number": "AP123456789AU"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("query,expected", [
    ("knock out", True),
    ("pokemon", True),                     # accents ignored
    ("koc", True),                         # initials, like ETB
    ("ebay knock", True),                  # platform and product together
    ("12-34567", True),                    # part of the order number
    ("ap1234", True),                      # tracking number
    ("facebook", False),
    ("knock etb", False),                  # every word has to match
    ("", True),
])
def test_matching(query, expected):
    script = _matcher() + f"console.log(JSON.stringify(_saleMatches({json.dumps(SALE)}, {json.dumps(query)})));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.strip()
    assert out == ("true" if expected else "false")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_sale_with_missing_fields_still_matches_on_what_it_has():
    sale = {"product_name": "Mini Tin", "platform": None, "order_ref": None, "notes": None}
    script = _matcher() + f"console.log(JSON.stringify(_saleMatches({json.dumps(sale)}, 'tin')));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "true"
