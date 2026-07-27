"""Fetcher tab wiring — nav item, pane, controls and JS controllers connected."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_index_has_fetcher_tab_and_controls():
    assert 'data-tab="fetcher"' in HTML
    assert 'id="tab-fetcher"' in HTML
    for control in ('id="fetch-from"', 'id="fetch-to"', 'id="fetch-merchant"',
                    'id="fetch-run-btn"', 'id="fetcher-results"'):
        assert control in HTML, control


def test_appjs_wires_fetcher_controllers():
    assert 'if (name === "fetcher")' in JS
    for fn in ("async function _initFetcher", "async function runFetcher",
               "function _renderFetcherResults", "async function commitFetched"):
        assert fn in JS, fn
    for exported in ("runFetcher,", "commitFetched,", "_onFetchSelect,",
                     "_fetchSelectAll,", "_fetchSelectNew,"):
        assert exported in JS, exported


def test_fetcher_uses_the_dry_run_then_commit_endpoints():
    assert "/api/fetcher/merchants" in JS
    assert "/api/fetcher/fetch" in JS
    assert "/api/fetcher/commit" in JS


def test_only_clean_new_candidates_are_preselected():
    """Anything already imported or flagged for review starts unticked, so a
    misparsed newsletter can't be imported by reflexively hitting Add."""
    assert "c._selected = !c.already_imported && !c.needs_review;" in JS
    # and "Only new" reapplies exactly that rule
    block = JS[JS.index("function _fetchSelectNew"):]
    assert "!c.already_imported && !c.needs_review" in block[:400]


def test_commit_sends_only_selected_candidates():
    block = JS[JS.index("async function commitFetched"):]
    assert "_fetchCandidates.filter(c => c._selected)" in block[:400]
    # posts the full payload captured at fetch time, so review == what's saved
    assert "order: c.order, items: c.items" in block[:500]
