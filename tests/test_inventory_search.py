"""The inventory search: a field above the cards that filters them as you type."""
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_the_field_sits_above_the_cards_and_outside_the_list():
    """Outside #inventory-list, so redrawing the cards after a sale or a
    write-off keeps what was typed."""
    pane = HTML[HTML.index('id="tab-inventory"'):]
    pane = pane[:pane.index("<!-- ── Sales")]
    assert pane.index('id="inv-search"') < pane.index('id="inventory-list"')
    assert 'oninput="App._invSearch(this.value)"' in pane
    assert 'onkeydown="App._invSearchKey(event)"' in pane


def test_the_list_is_filtered_by_the_search():
    render = JS[JS.index("function _renderInventoryList"):]
    render = render[:render.index("async function loadInventory")]
    assert "_inventory.filter(i => _invMatches(i, _invQuery))" in render
    assert "_invSearch, _invSearchKey" in JS


def _matcher():
    start = JS.index("  function _fold(")
    end = JS.index("  function _invSearch(")
    return JS[start:end]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("query,name,retailer,expected", [
    ("etb", "Pokemon TCG: Mega Evolution Elite Trainer Box", "Kmart", True),
    ("mega etb", "Pokemon TCG: Mega Evolution Elite Trainer Box", "Kmart", True),
    ("upc", "Pokémon TCG: Ascended Heroes Ultra-Premium Collection", "BIG W", True),
    ("pokemon", "Pokémon TCG: Ascended Heroes Ultra-Premium Collection", "BIG W", True),
    ("kmart", "Mini Tin", "Kmart", True),
    ("mega booster", "Mega Evolution Booster Bundle", "JB Hi-Fi", True),
    ("mega etb", "Mega Evolution Booster Bundle", "JB Hi-Fi", False),
    ("zzz", "Mini Tin", "Kmart", False),
    ("", "Mini Tin", "Kmart", True),
])
def test_matching(query, name, retailer, expected):
    script = _matcher() + f"""
    console.log(JSON.stringify(_invMatches({{product_name: {name!r}, retailer: {retailer!r}}}, {query!r})));
    """
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.strip()
    assert out == ("true" if expected else "false")
