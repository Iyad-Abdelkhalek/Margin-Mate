"""One EB Games sync at a time.

The sync drives a real Chrome through Cloudflare, so it takes seconds. Nothing
marked the button busy while it ran, so a sync that looked frozen invited a
second click -- and two Playwright sessions then drove the same page at once.
That is how "it isn't working" gets built out of something that was only slow.

Testing it needs the function actually running: the guard is a race, and a race
is exactly what a regex over the source cannot see.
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


def _run(script):
    """Run `script` against a loaded App and return what it POSTed."""
    harness = textwrap.dedent("""
        const fs = require('fs');
        const src = fs.readFileSync(__APP_JS__, 'utf8');
        const captured = [];
        const stub = new Proxy(function () {}, {
          get: (t, p) => {
            if (p === 'classList') return { add() {}, remove() {}, contains() { return false; }, toggle() {} };
            if (p === 'style' || p === 'dataset') return {};
            if (p === 'value' || p === 'textContent' || p === 'innerHTML') return '';
            if (p === 'length') return 0;
            return stub;
          },
          set: () => true, apply: () => stub,
        });
        global.document = {
          getElementById: () => stub, querySelector: () => stub, querySelectorAll: () => [],
          createElement: () => stub, createTextNode: () => stub,
          addEventListener() {}, readyState: 'loading', body: stub,
          documentElement: stub, head: stub,
        };
        global.window = new Proxy({}, { get: () => stub, set: () => true });
        Object.defineProperty(globalThis, 'navigator', {
          configurable: true,
          value: { serviceWorker: { register: () => Promise.resolve(), addEventListener() {} } },
        });
        global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
        global.location = { origin: 'http://localhost', href: 'http://localhost/', reload() {} };
        global.setInterval = () => 0;
        global.Chart = function () {};
        global.confirm = () => true;
        global.alert = () => {};
        global.fetch = (url, opts) => {
          const method = (opts && opts.method) || 'GET';
          if (method === 'GET') {
            return Promise.resolve({ ok: true, json: () => Promise.resolve([]),
                                     text: () => Promise.resolve('') });
          }
          captured.push(String(url));
          // A real sync takes seconds. Answering instantly would let the second
          // call start after the first had already finished, and the race the
          // guard exists for would never happen.
          return new Promise(res => setTimeout(() => res({
            ok: true, json: () => Promise.resolve({ created: 1 }),
            text: () => Promise.resolve(''),
          }), 40));
        };
        process.on('unhandledRejection', () => {});
        process.on('uncaughtException', () => {});

        // eval is deliberate and safe here, as in test_review_resolve_js.py:
        // app.js is a classic script whose top-level `const App` never lands on
        // window, so require/import cannot reach it. Our own file, not user data.
        const App = eval(src + '\\n;App;');
        (async () => {
          let threw = null;
          try { __SCRIPT__ } catch (e) { threw = String(e); }
          console.log(JSON.stringify({ captured, threw }));
          process.exit(0);
        })();
    """).replace("__APP_JS__", json.dumps(str(APP_JS))).replace("__SCRIPT__", script)
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                          timeout=120, encoding="utf-8")
    assert proc.returncode == 0, f"node failed:\n{proc.stderr[-1500:]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _syncs(out):
    return [u for u in out["captured"] if "sync-ebgames" in u]


def test_a_second_click_while_it_runs_does_not_start_another_sync():
    out = _run("const a = App.syncEbGames(); const b = App.syncEbGames(); await a; await b;")
    assert out["threw"] is None, out["threw"]
    assert len(_syncs(out)) == 1, "a second click launched an overlapping sync"


def test_the_next_sync_after_it_finishes_still_runs():
    """The guard has to clear, or one sync per app launch is all you get."""
    out = _run("await App.syncEbGames(); await App.syncEbGames();")
    assert out["threw"] is None, out["threw"]
    assert len(_syncs(out)) == 2


def test_the_guard_clears_even_when_the_sync_fails():
    """A failed sync that left the button stuck would need an app restart to
    try again -- and failing is exactly when you want to retry."""
    out = _run("global.fetch = () => Promise.reject(new Error('Chrome not found'));"
               " await App.syncEbGames();"
               " global.fetch = (url, opts) => { if ((opts && opts.method) || 'GET' !== 'GET') {} "
               " captured.push(String(url));"
               " return Promise.resolve({ ok: true, json: () => Promise.resolve({created: 1}),"
               " text: () => Promise.resolve('') }); };"
               " await App.syncEbGames();")
    assert out["threw"] is None, out["threw"]
    assert _syncs(out), "the guard stayed on after a failure and blocked the retry"
