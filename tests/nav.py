"""Shared check: is a page still reachable?

The sidebar used to list every page flat, so "there is a nav entry" was the
same question as "you can get there" and the tests asked it as
``data-tab="orders" in HTML``. The sidebar now holds five sections and the
pages inside one are reached from a rail built at runtime from the ``SECTIONS``
table in app.js, so that string is gone and asking for it would only prove the
old markup is still there.

Reachability is now two facts that have to agree, and checking both is
stricter than the string ever was: the pane has to exist on the page, and the
tab has to be listed in a section. A pane with no entry in the table renders
into a page nothing routes to; an entry with no pane renders a rail button that
throws the moment it is pressed. Either one on its own is the bug.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def sections_table() -> str:
    """The SECTIONS literal from app.js, as source text."""
    start = JS.index("const SECTIONS = [")
    end = JS.index("\n  ];", start)
    return JS[start:end]


def section_of(tab: str) -> str | None:
    """Which section a tab is filed under, or None if it is not filed at all."""
    table = sections_table()
    for block in re.finditer(r'id:\s*"([a-z]+)",\s*label:.*?tabs:\s*\[(.*?)\]\s*\}',
                             table, re.S):
        if f'["{tab}"' in block.group(2):
            return block.group(1)
    return None


def assert_reachable(tab: str, section: str | None = None) -> None:
    assert f'id="tab-{tab}"' in HTML, f"no pane for {tab}"
    found = section_of(tab)
    assert found, f"{tab} has a pane but is in no section, so nothing routes to it"
    if section:
        assert found == section, f"{tab} is filed under {found}, expected {section}"
