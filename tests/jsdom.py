"""Run a function out of app.js under Node and read back what it rendered.

app.js is a classic script with no module boundary and no DOM-free layer, so
the only way to test what a renderer actually produces is to execute it. A
regex over the source proves the code was typed, not that the arithmetic in it
is right — and it is the arithmetic that quietly costs money here.

The DOM is stubbed rather than emulated: elements named in ``keep`` remember
what is written to them so the test can read the markup back, and everything
else app.js touches on the way through is absorbed by a Proxy. That is enough
for renderers, which only ever write strings into containers.
"""
import json
import pathlib
import shutil
import subprocess
import textwrap

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_JS = ROOT / "static" / "js" / "app.js"

needs_node = pytest.mark.skipif(shutil.which("node") is None,
                                reason="node is needed to execute app.js")


def run_app(call, payloads, keep, timeout=120):
    """Await ``App.<call>`` with fetch answering from ``payloads``.

    ``call`` is one function name, or several to await in order when the thing
    under test needs state a loader puts there first.

    ``payloads`` maps a request path (query string stripped) to the JSON it
    should return; an unlisted path answers with an empty list. Returns a dict
    of what was written to each id in ``keep`` — plus ``"<id>:hidden"`` for any
    element whose ``hidden`` was set, and ``"clipboard"`` for anything written
    to it.
    """
    calls = [call] if isinstance(call, str) else list(call)
    harness = textwrap.dedent(f"""
        const fs = require('fs');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const payloads = {json.dumps(payloads)};
        const KEEP = {json.dumps(list(keep))};

        const written = {{}};
        const real = {{}};
        function el(id) {{
          if (!real[id]) real[id] = new Proxy({{ _html: '', _text: '', hidden: false }}, {{
            get: (t, p) => {{
              if (p === 'innerHTML') return t._html;
              if (p === 'textContent') return t._text;
              if (p === 'hidden') return t.hidden;
              if (p === 'classList') return {{ add() {{}}, remove() {{}}, contains: () => false, toggle() {{}} }};
              if (p === 'style' || p === 'dataset') return {{}};
              if (p === 'value') return '';
              return undefined;
            }},
            set: (t, p, v) => {{
              if (p === 'innerHTML') {{ t._html = String(v); written[id] = t._html; }}
              else if (p === 'textContent') {{ t._text = String(v); written[id] = t._text; }}
              else if (p === 'hidden') {{ t.hidden = v; written[id + ':hidden'] = !!v; }}
              return true;
            }},
          }});
          return real[id];
        }}
        const stub = new Proxy(function () {{}}, {{
          get: (t, p) => {{
            if (p === 'classList') return {{ add() {{}}, remove() {{}}, contains: () => false, toggle() {{}} }};
            if (p === 'style' || p === 'dataset') return {{}};
            if (p === 'value' || p === 'textContent' || p === 'innerHTML') return '';
            if (p === 'length') return 0;
            return stub;
          }},
          set: () => true, apply: () => stub,
        }});
        global.document = {{
          getElementById: (id) => (KEEP.includes(id) ? el(id) : stub),
          querySelector: () => stub, querySelectorAll: () => [],
          createElement: () => stub, createTextNode: () => stub,
          addEventListener() {{}}, readyState: 'loading', body: stub,
          documentElement: stub, head: stub,
        }};
        global.window = new Proxy({{}}, {{ get: () => stub, set: () => true }});
        // defineProperty, not assignment: Node 22 ships its own `navigator` as a
        // GETTER-ONLY global, so `global.navigator = {{...}}` silently does
        // nothing and app.js goes on reading Node's real one. That is how a
        // clipboard stub can appear to be installed while every copy quietly
        // takes the "clipboard unavailable" branch instead.
        Object.defineProperty(globalThis, 'navigator', {{
          configurable: true,
          value: {{
            serviceWorker: {{ register: () => Promise.resolve(), addEventListener() {{}} }},
            clipboard: {{ writeText: (t) => {{ written['clipboard'] = String(t);
                                              return Promise.resolve(); }} }},
          }},
        }});
        global.localStorage = {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }};
        global.location = {{ origin: 'http://localhost', href: 'http://localhost/', reload() {{}} }};
        global.setInterval = () => 0;
        global.Chart = function () {{}};
        global.confirm = () => true;
        global.fetch = (url) => {{
          const path = String(url).split('?')[0];
          const body = path in payloads ? payloads[path] : [];
          return Promise.resolve({{ ok: true, json: () => Promise.resolve(body),
                                   text: () => Promise.resolve('') }});
        }};
        // Loaders fired without await by the function under test would otherwise
        // arrive as unhandled rejections and kill the process. What is being
        // tested is what the awaited call rendered.
        process.on('unhandledRejection', () => {{}});
        process.on('uncaughtException', () => {{}});

        // eval is deliberate: app.js is a classic script whose top-level
        // `const App` never lands on window, so require/import cannot reach it.
        // The input is our own file read from disk, never user data.
        const App = eval(src + '\\n;App;');
        (async () => {{
          let threw = null;
          try {{
            for (const name of {json.dumps(calls)}) await App[name]();
          }} catch (e) {{ threw = String(e); }}
          console.log(JSON.stringify({{ written, threw }}));
          // Exit rather than fall off the end. toast() schedules a 3200ms
          // setTimeout to fade itself out, and node keeps the event loop alive
          // for pending timers -- so every test whose code path raises a toast
          // sat there for 3.2 seconds after its result had already been
          // printed. Nothing is left to run once that line is out.
          process.exit(0);
        }})();
    """)
    # encoding is explicit because Node writes UTF-8 and text=True would
    # otherwise decode it with the Windows ANSI codepage — any rendered em dash
    # or middot then kills the reader thread rather than failing an assertion.
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr[-2000:]}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["threw"] is None, f"App.{'/'.join(calls)} threw: {out['threw']}"
    return out["written"]
