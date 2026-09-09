"""Choosing one product that sits across several orders.

The dropdown now offers a product rather than a purchase order, so one option
can stand for three BigW orders holding three Elite Trainer Boxes each. The
presale rows underneath are still per order -- that is what carries the cost
basis and the arrival date -- so picking that option has to allocate the sale
across the real orders behind it.

The rule: earliest-arriving first, spilling into the next order only when the
first cannot cover the sale. That is what makes "9 left" an honest label. If the
allocation were missing, the option would advertise nine while a pick could only
ever draw three, and the tenth unit would be refused after the sale was made --
worse than the three identical lines this replaced.

Running it is the only way to test it: `node --check` proves nothing about
arithmetic, and the allocation is arithmetic.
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

ETB = "Pokemon TCG: 30th Celebration Elite Trainer Box"


def _group(orders, name=ETB, merchant="BigW", score=0.661):
    """One incoming option, as /api/review-items now shapes it."""
    return {"id": orders[0]["id"], "name": name, "merchant": merchant,
            "status": "confirmed", "score": score,
            "remaining": sum(o["remaining"] for o in orders),
            "orders": list(orders)}


def _o(oid, remaining, arrival="2026-09-20"):
    return {"id": oid, "remaining": remaining, "expected_arrival": arrival}


def _item(incoming, quantity=1, item_id=7):
    return {"id": item_id, "title": ETB, "quantity": quantity, "sale_price": 100.0,
            "sku": None, "listing_id": "198589309078", "payload": "{}",
            "shipped": False, "pack_hint": 0, "suggestions": [], "incoming": incoming}


def _run(rows, pick, units="1", item_id=7):
    """Render the queue, choose `pick` in its dropdown, and match it."""
    harness = textwrap.dedent("""
        const fs = require('fs');
        const src = fs.readFileSync(__APP_JS__, 'utf8');
        const ROWS = __ROWS__;
        const values = { '__PICK_ID__': __PICK__, '__UNITS_ID__': __UNITS__ };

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
        const seen = {};
        global.document = {
          getElementById: (id) => {
            if (id in values) return { value: values[id] };
            if (!seen[id]) seen[id] = new Proxy({ _html: '' }, {
              get: (t, p) => (p === 'innerHTML' ? t._html : (p === 'value' ? '' : stub)),
              set: (t, p, v) => { if (p === 'innerHTML') t._html = String(v); return true; },
            });
            return seen[id];
          },
          querySelector: () => stub, querySelectorAll: () => [],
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
        let rendered = '';
        global.fetch = (url, opts) => {
          const method = (opts && opts.method) || 'GET';
          if (method !== 'GET') {
            captured.push({ url, body: opts.body ? JSON.parse(opts.body) : null });
            return Promise.resolve({ ok: true, json: () => Promise.resolve({ presold: 1 }),
                                     text: () => Promise.resolve('') });
          }
          const path = String(url).split('?')[0];
          const payload = path === '/api/review-items' ? ROWS : [];
          return Promise.resolve({ ok: true, json: () => Promise.resolve(payload),
                                   text: () => Promise.resolve('') });
        };
        process.on('unhandledRejection', () => {});
        process.on('uncaughtException', () => {});

        // eval is deliberate and safe here, as in test_review_resolve_js.py:
        // app.js is a classic script whose top-level `const App` never lands
        // on window, so require/import cannot reach it. The input is our own
        // file read from disk, never user data.
        const App = eval(src + '\\n;App;');
        (async () => {
          let threw = null;
          try {
            await App.openReviewQueue();
            rendered = seen['modal-body'] ? seen['modal-body'].innerHTML : '';
            await App.resolveReview(__ITEM_ID__, false);
          } catch (e) { threw = String(e); }
          console.log(JSON.stringify({ captured, threw, rendered }));
          process.exit(0);
        })();
    """)
    harness = (harness
               .replace("__APP_JS__", json.dumps(str(APP_JS)))
               .replace("__ROWS__", json.dumps(rows))
               .replace("__PICK_ID__", f"rv-pick-{item_id}")
               .replace("__UNITS_ID__", f"rv-units-{item_id}")
               .replace("__PICK__", json.dumps(pick))
               .replace("__UNITS__", json.dumps(units))
               .replace("__ITEM_ID__", str(item_id)))
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                          timeout=120, encoding="utf-8")
    assert proc.returncode == 0, f"node failed:\n{proc.stderr[-1500:]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _body(out):
    assert out["threw"] is None, f"resolveReview threw: {out['threw']}"
    assert out["captured"], "no request was sent — the match was silently dropped"
    return out["captured"][0]["body"]


# ── It fits in one order ─────────────────────────────────────────────────────

def test_a_sale_that_fits_goes_to_the_earliest_order_alone():
    """Most sales are one or two units against a pile of nine, so the common
    path stays exactly what it was: one order, no splitting."""
    rows = [_item([_group([_o(367, 3, "2026-09-16"), _o(368, 3, "2026-10-01")])])]
    assert _body(_run(rows, "order:367")) == {
        "order_id": 367, "units_per_sale": 1, "shipping_cost": None}


def test_a_lone_order_is_never_treated_as_a_group():
    rows = [_item([_group([_o(367, 3)])])]
    assert _body(_run(rows, "order:367")) == {
        "order_id": 367, "units_per_sale": 1, "shipping_cost": None}


# ── It spills ────────────────────────────────────────────────────────────────

def test_a_sale_bigger_than_one_order_spills_into_the_next():
    """Five units against three orders of three: three from the first, two from
    the second, and the third untouched."""
    rows = [_item([_group([_o(367, 3, "2026-09-16"), _o(368, 3, "2026-10-01"),
                           _o(369, 3, "2026-11-01")])], quantity=5)]
    body = _body(_run(rows, "order:367"))
    assert body["targets"] == [
        {"order_id": 367, "quantity": 3, "units_per_sale": 1},
        {"order_id": 368, "quantity": 2, "units_per_sale": 1},
    ]


def test_it_takes_from_what_lands_soonest_first():
    """The order the backend put them in is the order they are drawn in, so the
    buyer gets the stock that arrives first."""
    rows = [_item([_group([_o(369, 2, "2026-09-16"), _o(367, 2, "2026-12-01")])],
                  quantity=3)]
    body = _body(_run(rows, "order:369"))
    assert [t["order_id"] for t in body["targets"]] == [369, 367]
    assert [t["quantity"] for t in body["targets"]] == [2, 1]


def test_units_per_listing_multiplies_before_the_split():
    """A 5-pack sold once is five of your units, and it is those five that have
    to be found among the orders."""
    rows = [_item([_group([_o(367, 3), _o(368, 3)])], quantity=1)]
    body = _body(_run(rows, "order:367", units="5"))
    assert [t["quantity"] for t in body["targets"]] == [3, 2]
    assert all(t["units_per_sale"] == 5 for t in body["targets"])


def test_an_order_with_nothing_left_is_skipped_not_sent():
    """A zero-unit target would be a presale for nothing at all."""
    rows = [_item([_group([_o(367, 0), _o(368, 3), _o(369, 3)])], quantity=4)]
    body = _body(_run(rows, "order:367"))
    assert [t["order_id"] for t in body["targets"]] == [368, 369]
    assert [t["quantity"] for t in body["targets"]] == [3, 1]


def test_more_units_than_the_pile_holds_is_still_sent_in_full():
    """The server refuses an oversell and says so. Quietly recording fewer
    units than eBay sold would be a silent loss, which is worse."""
    rows = [_item([_group([_o(367, 2), _o(368, 2)])], quantity=6)]
    body = _body(_run(rows, "order:367"))
    assert sum(t["quantity"] for t in body["targets"]) == 6


# ── What the option says ─────────────────────────────────────────────────────

def test_the_option_says_how_many_orders_it_covers():
    """So one line is never mistaken for one order."""
    rows = [_item([_group([_o(367, 3), _o(368, 3), _o(369, 3)])])]
    out = _run(rows, "order:367")
    assert "9 left across 3 orders" in out["rendered"]


def test_a_single_order_option_says_nothing_extra():
    rows = [_item([_group([_o(367, 3)])])]
    out = _run(rows, "order:367")
    assert "3 left ·" in out["rendered"]
    assert "across" not in out["rendered"]
