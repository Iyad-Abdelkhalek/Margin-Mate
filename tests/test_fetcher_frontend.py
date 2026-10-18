"""Fetcher tab wiring — nav item, pane, controls and JS controllers connected."""
import pathlib

from nav import assert_reachable

ROOT = pathlib.Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_index_has_fetcher_tab_and_controls():
    assert_reachable("fetcher", "buying")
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
    """Anything already imported, changing nothing, or flagged for review starts
    unticked, so a misparsed newsletter can't be imported by reflexively hitting
    Add -- and a row that changes nothing can't be ticked at all."""
    assert "c._selected = _fetchCanAdd(c) && !c.needs_review;" in JS
    assert "if (!_fetchCanAdd(c)) c._selected = false;" in JS
    # and "Only new" reapplies exactly that rule
    block = JS[JS.index("function _fetchSelectNew"):]
    assert "_fetchCanAdd(c) && !c.needs_review" in block[:400]
    # a row that would change nothing has its checkbox disabled
    assert '${can ? "" : "disabled"}' in JS


def test_commit_sends_only_selected_candidates():
    block = JS[JS.index("async function commitFetched"):]
    assert "_fetchCandidates.filter(c => c._selected)" in block[:600]
    # sends each row's plans, so the server does what the inbox scan would
    assert "plans: c.plans || []" in block[:600]


def test_each_row_says_what_importing_it_does():
    assert "fetch-row-note" in JS and "c.note" in JS
