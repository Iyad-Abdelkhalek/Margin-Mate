"""Matching a queued eBay line must actually send the match.

resolveReview referenced a bare `units` that was never declared in it — the name
existed only as a parameter of _reviewTotalText and a local of
_reviewUnitsChanged. app.js is "use strict", so building the request body threw
ReferenceError, and because that line sat OUTSIDE the try it escaped as an
unhandled rejection: no request, no toast, no error in the UI. Matching looked
like it did nothing, while "Not mine" kept working because the ignore branch
never reads units. The result was 42 dismissed review items, zero resolved ones,
and no presale or stock movement for anything the user thought they had matched.

`node --check` passes on that file — an undeclared identifier is a runtime
error, not a syntax error — and no regex over the source would catch it either,
because `units` IS declared elsewhere in the file. The only thing that catches
it is running the function, so that is what this does: load app.js under Node
with a stubbed DOM, call the handler, and inspect what it POSTs.
"""
import json
import pathlib
import shutil
import subprocess
import textwrap

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = ROOT / "static" / "js" / "app.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="node is needed to execute app.js")


def _run(pick, units_value, ignore="false"):
    """Call App.resolveReview under Node and return the captured fetch call."""
    harness = textwrap.dedent(f"""
        const fs = require('fs');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');

        const values = {{ 'rv-pick-7': {json.dumps(pick)},
                          'rv-units-7': {json.dumps(units_value)} }};
        const captured = [];
        const stub = new Proxy(function () {{}}, {{
          get: (t, p) => {{
            if (p === 'classList') return {{ add() {{}}, remove() {{}}, contains() {{ return false; }}, toggle() {{}} }};
            if (p === 'style' || p === 'dataset') return {{}};
            if (p === 'value' || p === 'textContent' || p === 'innerHTML') return '';
            if (p === 'length') return 0;
            return stub;
          }},
          set: () => true, apply: () => stub,
        }});
        global.document = {{
          getElementById: (id) => (id in values ? {{ value: values[id] }} : stub),
          querySelector: () => stub, querySelectorAll: () => [],
          createElement: () => stub, createTextNode: () => stub,
          addEventListener() {{}}, readyState: 'loading', body: stub,
          documentElement: stub, head: stub,
        }};
        global.window = new Proxy({{}}, {{ get: () => stub, set: () => true }});
        // defineProperty, not assignment: Node 22 ships `navigator` as a
        // GETTER-ONLY global, so `global.navigator = {{...}}` silently does
        // nothing and app.js goes on reading Node's real one.
        Object.defineProperty(globalThis, 'navigator', {{
          configurable: true,
          value: {{ serviceWorker: {{ register: () => Promise.resolve(), addEventListener() {{}} }} }},
        }});
        global.localStorage = {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }};
        global.location = {{ origin: 'http://localhost', href: 'http://localhost/', reload() {{}} }};
        global.setInterval = () => 0;
        global.Chart = function () {{}};
        global.confirm = () => true;
        global.alert = () => {{}};
        global.fetch = (url, opts) => {{
          const method = (opts && opts.method) || 'GET';
          if (method !== 'GET') {{
            captured.push({{ url, body: opts.body ? JSON.parse(opts.body) : null }});
          }}
          // GETs are the refresh calls resolveReview fires afterwards; hand them
          // an empty list so the render functions have something of the right
          // shape to walk.
          const payload = method === 'GET' ? [] : {{}};
          return Promise.resolve({{ ok: true, json: () => Promise.resolve(payload),
                                   text: () => Promise.resolve('') }});
        }};
        // Those refreshes are fired without await, so anything they throw arrives
        // as an unhandled rejection and would kill the process. They are not what
        // is under test -- the awaited call's own outcome is reported via `threw`,
        // and the assertions are on what was POSTed.
        process.on('unhandledRejection', () => {{}});
        process.on('uncaughtException', () => {{}});

        // eval is deliberate and safe here: app.js is a classic script whose
        // top-level `const App` never lands on window, so require/import cannot
        // reach it. The input is our own file read from disk, not user data.
        const App = eval(src + '\\n;App;');
        (async () => {{
          let threw = null;
          try {{ await App.resolveReview(7, {ignore}); }} catch (e) {{ threw = String(e); }}
          console.log(JSON.stringify({{ captured, threw }}));
          // toast() sets a 3200ms fade timer and node waits for pending timers
          // before exiting, so without this each test idled for 3.2 seconds
          // after its result was already printed.
          process.exit(0);
        }})();
    """)
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr[-1500:]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_matching_to_an_order_posts_the_order_and_units():
    """The bug: this posted nothing at all."""
    out = _run("order:42", "3")
    assert out["threw"] is None, f"resolveReview threw: {out['threw']}"
    assert len(out["captured"]) == 1, "no request was sent — the match was silently dropped"
    call = out["captured"][0]
    assert call["url"] == "/api/review-items/7"
    # shipping_cost rides along: the slab asks what posting it cost, and an
    # untouched field has to arrive as null. A 0 would read as free postage.
    assert call["body"] == {"order_id": 42, "units_per_sale": 3,
                            "shipping_cost": None}


def test_matching_to_inventory_posts_the_inventory_id_and_units():
    out = _run("inv:9", "5")
    assert out["threw"] is None, f"resolveReview threw: {out['threw']}"
    assert out["captured"], "no request was sent — the match was silently dropped"
    assert out["captured"][0]["body"] == {"inventory_id": 9, "units_per_sale": 5,
                                          "shipping_cost": None}


def test_units_defaults_to_one_when_the_input_is_blank():
    out = _run("order:42", "")
    assert out["captured"], "no request was sent — the match was silently dropped"
    assert out["captured"][0]["body"] == {"order_id": 42, "units_per_sale": 1,
                                          "shipping_cost": None}


def test_dismissing_still_works():
    """The ignore branch never read units, which is why dismissing kept working
    throughout and masked the fault."""
    out = _run("", "", ignore="true")
    assert out["threw"] is None
    assert out["captured"], "no request was sent"
    assert out["captured"][0]["body"] == {"ignore": True}


def test_nothing_is_sent_when_no_match_is_picked():
    """Guard rail: an empty pick must ask, not silently dismiss."""
    out = _run("", "2")
    assert out["captured"] == []
