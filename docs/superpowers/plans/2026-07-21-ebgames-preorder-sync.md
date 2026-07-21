# EB Games Preorder Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pull the user's open EB Games preorders into Margin Mate's Preorders tab automatically — from confirmation emails and from their EB World account — creating and updating rows without ever touching inventory or cost basis.

**Architecture:** A new `ebgames_account.py` holds a curl_cffi Chrome-impersonation session against ebgames.com.au (ASP.NET form login → `/order-history` → HTML parse), mirroring the existing `kmart_order.py`. A new `EbGamesParser` joins the `retailer_parsers.py` registry so confirmation emails create preorders through the existing email pipeline. A `sync_ebgames_preorders()` merge function in `database.py` applies add-and-update-only semantics, matching on order number. Flask routes and UI expose a manual "Sync EB Games" action plus a Settings card.

**Tech Stack:** Python 3, Flask, SQLite, curl_cffi (Chrome impersonation), BeautifulSoup/lxml, pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-ebgames-preorder-sync-design.md`

---

## File Structure

| File | Responsibility |
|---|---|
| `ebgames_account.py` *(create)* | Session/login, fetch `/order-history`, parse preorders. No DB access. |
| `retailer_parsers.py` *(modify)* | Add `EbGamesParser` to the registry. Email → `OrderRecord`. |
| `database.py` *(modify)* | `sync_ebgames_preorders(records)` merge. Add/update only. |
| `app.py` *(modify)* | Routes + config masking for the `ebgames` block. |
| `templates/index.html` *(modify)* | Settings card + Preorders "Sync EB Games" button. |
| `static/js/app.js` *(modify)* | `saveEbGamesSettings()`, `syncEbGames()`. |
| `tests/test_ebgames_account.py` *(create)* | Login/parse/session-expiry unit tests. |
| `tests/test_ebgames_sync.py` *(create)* | Merge semantics + inventory-untouched guarantee. |
| `tests/fixtures/ebgames/` *(create)* | HTML + email fixtures. |

**Ordering note:** Task 1 (fixtures) must come first — later tasks parse them. Task 5 (real capture) requires the user and can slot in any time after Task 4.

---

### Task 1: Fixtures + package scaffolding

**Files:**
- Create: `tests/fixtures/ebgames/signed_out.html`
- Create: `tests/fixtures/ebgames/order_history_sample.html`

These are hand-built stand-ins so parsing logic can be developed test-first. Task 5 replaces `order_history_sample.html` with a real capture and re-runs the tests.

- [ ] **Step 1: Create the signed-out fixture**

Create `tests/fixtures/ebgames/signed_out.html`:

```html
<!DOCTYPE html>
<html><head><title>Online Order History - EB World - EB Games Australia</title></head>
<body>
  <div class="sign-in-panel">
    <h1>EBWorld Customers</h1>
    <form action="/account/sign-in" method="post">
      <input name="Username" type="text" />
      <input name="Password" type="password" />
      <input name="PersistentLogin" type="checkbox" value="true" />
      <input name="__RequestVerificationToken" type="hidden" value="TOKEN123" />
      <button type="submit">SIGN IN</button>
    </form>
  </div>
</body></html>
```

- [ ] **Step 2: Create the order-history fixture**

Create `tests/fixtures/ebgames/order_history_sample.html`. Two preorders (one with a
partial deposit) and one shipped normal order that must be ignored:

```html
<!DOCTYPE html>
<html><head><title>Online Order History - EB World - EB Games Australia</title></head>
<body>
  <div class="order-history">

    <div class="order" data-order-number="EB123456789">
      <div class="order-number">Order #EB123456789</div>
      <div class="order-date">12 Jul 2026</div>
      <div class="order-status">Preorder</div>
      <div class="order-line">
        <span class="product-name">Pokemon TCG Prismatic Evolutions Elite Trainer Box</span>
        <span class="qty">Qty: 2</span>
        <span class="unit-price">$59.95</span>
        <span class="release-date">Release date: 15 Sep 2026</span>
      </div>
      <div class="order-total">Total: $119.90</div>
      <div class="amount-paid">Paid: $20.00</div>
    </div>

    <div class="order" data-order-number="EB987654321">
      <div class="order-number">Order #EB987654321</div>
      <div class="order-date">01 Jul 2026</div>
      <div class="order-status">Preorder</div>
      <div class="order-line">
        <span class="product-name">Nintendo Switch 2 Pro Controller</span>
        <span class="qty">Qty: 1</span>
        <span class="unit-price">$109.00</span>
        <span class="release-date">Release date: 03 Aug 2026</span>
      </div>
      <div class="order-total">Total: $109.00</div>
      <div class="amount-paid">Paid: $109.00</div>
    </div>

    <div class="order" data-order-number="EB555000111">
      <div class="order-number">Order #EB555000111</div>
      <div class="order-date">20 Jun 2026</div>
      <div class="order-status">Shipped</div>
      <div class="order-line">
        <span class="product-name">Elden Ring Nightreign PS5</span>
        <span class="qty">Qty: 1</span>
        <span class="unit-price">$79.00</span>
      </div>
      <div class="order-total">Total: $79.00</div>
      <div class="amount-paid">Paid: $79.00</div>
    </div>

  </div>
</body></html>
```

- [ ] **Step 3: Commit**

```bash
git add tests/fixtures/ebgames/
git commit -m "test: add EB Games order-history and signed-out fixtures"
```

---

### Task 2: `parse_preorders` — extract preorders from order-history HTML

**Files:**
- Create: `ebgames_account.py`
- Create: `tests/test_ebgames_account.py`

- [ ] **Step 1: Write the failing test**

Create `tests/test_ebgames_account.py`:

```python
import os

import pytest

import ebgames_account as eb

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def test_parse_preorders_extracts_only_preorders():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    assert len(rows) == 2
    numbers = {r["order_number"] for r in rows}
    assert numbers == {"EB123456789", "EB987654321"}
    # the Shipped order must not be treated as a preorder
    assert "EB555000111" not in numbers


def test_parse_preorders_fields():
    rows = eb.parse_preorders(_fixture("order_history_sample.html"))
    row = next(r for r in rows if r["order_number"] == "EB123456789")
    assert row["product_name"] == "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
    assert row["quantity"] == 2
    assert row["unit_cost"] == 59.95
    assert row["amount_paid"] == 20.00
    assert row["expected_date"] == "2026-09-15"
    assert row["supplier"] == "EB Games"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_ebgames_account.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ebgames_account'`

- [ ] **Step 3: Write minimal implementation**

Create `ebgames_account.py`:

```python
"""EB Games (ebgames.com.au / EB World) account access — open preorders.

ebgames.com.au is a server-rendered ASP.NET site with a plain form login and no
bot wall, so a curl_cffi Chrome-impersonation session is enough — no browser.
Flow: GET /account/sign-in to collect cookies + the __RequestVerificationToken,
POST credentials to the same URL with PersistentLogin, then GET /order-history.

The signed-out /order-history page renders the sign-in form, which is our
session-validity signal: it must NEVER be parsed as "zero preorders".
"""
import logging
import re

logger = logging.getLogger("margin_mate.ebgames")

BASE = "https://www.ebgames.com.au"
SIGN_IN_URL = BASE + "/account/sign-in"
ORDER_HISTORY_URL = BASE + "/order-history"

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})")
_MONEY_RE = re.compile(r"\$\s*([\d,]+\.\d{2})")
_QTY_RE = re.compile(r"(\d+)")


class EbGamesError(Exception):
    """Base for user-displayable EB Games failures."""


class EbGamesAuthError(EbGamesError):
    """Login rejected, or the session is not valid."""


def _iso_date(text):
    m = _DATE_RE.search(text or "")
    if not m:
        return None
    mo = _MONTHS.get(m.group(2).lower())
    if not mo:
        return None
    return f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"


def _money(text):
    m = _MONEY_RE.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


def _text(node, selector):
    el = node.select_one(selector)
    return el.get_text(" ", strip=True) if el else ""


def is_signed_out(html: str) -> bool:
    """True when the page served is the sign-in form rather than real content."""
    return 'action="/account/sign-in"' in (html or "") or "__RequestVerificationToken" in (html or "")


def parse_preorders(html: str) -> list:
    """Open preorders from an authenticated /order-history page.

    Raises EbGamesAuthError if handed a signed-out page — reporting an empty
    list there would look like the user's preorders had vanished.
    """
    from bs4 import BeautifulSoup

    if is_signed_out(html):
        raise EbGamesAuthError("Not signed in to EB Games (session expired)")

    soup = BeautifulSoup(html, "html.parser")
    out = []
    for order in soup.select(".order"):
        status = _text(order, ".order-status").lower()
        if "preorder" not in status and "pre-order" not in status:
            continue

        number = order.get("data-order-number") or None
        if not number:
            m = re.search(r"#\s*([A-Za-z0-9-]+)", _text(order, ".order-number"))
            number = m.group(1) if m else None

        line = order.select_one(".order-line")
        if line is None:
            continue

        qty_m = _QTY_RE.search(_text(line, ".qty"))
        out.append({
            "order_number": number,
            "supplier": "EB Games",
            "product_name": _text(line, ".product-name") or None,
            "quantity": int(qty_m.group(1)) if qty_m else 1,
            "unit_cost": _money(_text(line, ".unit-price")),
            "amount_paid": _money(_text(order, ".amount-paid")) or 0.0,
            "expected_date": _iso_date(_text(line, ".release-date")),
            "status": "pending",
        })
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_ebgames_account.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add ebgames_account.py tests/test_ebgames_account.py
git commit -m "feat: parse EB Games open preorders from order-history HTML"
```

---

### Task 3: Session-expiry detection must fail loudly

**Files:**
- Modify: `tests/test_ebgames_account.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_ebgames_account.py`:

```python
def test_signed_out_page_raises_not_empty_list():
    html = _fixture("signed_out.html")
    assert eb.is_signed_out(html) is True
    with pytest.raises(eb.EbGamesAuthError):
        eb.parse_preorders(html)


def test_authenticated_page_is_not_flagged_signed_out():
    assert eb.is_signed_out(_fixture("order_history_sample.html")) is False
```

- [ ] **Step 2: Run tests**

Run: `python -m pytest tests/test_ebgames_account.py -v`
Expected: PASS (4 passed) — implemented in Task 2, these lock the behaviour in.

- [ ] **Step 3: Commit**

```bash
git add tests/test_ebgames_account.py
git commit -m "test: signed-out order-history raises instead of reporting zero preorders"
```

---

### Task 4: Login + fetch with cached session

**Files:**
- Modify: `ebgames_account.py`
- Modify: `tests/test_ebgames_account.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_ebgames_account.py`:

```python
class _FakeResp:
    def __init__(self, text="", status_code=200, url=eb.ORDER_HISTORY_URL):
        self.text = text
        self.status_code = status_code
        self.url = url


class _FakeSession:
    """Records requests so we can assert the login POST shape."""

    def __init__(self, get_pages, post_result):
        self._get_pages = list(get_pages)
        self._post_result = post_result
        self.posts = []
        self.gets = []

    def get(self, url, **kw):
        self.gets.append(url)
        return self._get_pages.pop(0)

    def post(self, url, data=None, **kw):
        self.posts.append((url, data))
        return self._post_result


def test_login_posts_token_and_credentials(monkeypatch):
    signin_page = _fixture("signed_out.html")
    fake = _FakeSession(
        get_pages=[_FakeResp(signin_page)],
        post_result=_FakeResp(_fixture("order_history_sample.html")),
    )
    monkeypatch.setattr(eb, "_new_session", lambda: fake)

    session = eb.login("me@example.com", "hunter2")

    assert session is fake
    url, data = fake.posts[0]
    assert url == eb.SIGN_IN_URL
    assert data["Username"] == "me@example.com"
    assert data["Password"] == "hunter2"
    assert data["__RequestVerificationToken"] == "TOKEN123"
    assert data["PersistentLogin"] == "true"


def test_login_rejects_bad_credentials(monkeypatch):
    signin_page = _fixture("signed_out.html")
    fake = _FakeSession(
        get_pages=[_FakeResp(signin_page)],
        post_result=_FakeResp(signin_page),   # still the sign-in form => rejected
    )
    monkeypatch.setattr(eb, "_new_session", lambda: fake)

    with pytest.raises(eb.EbGamesAuthError):
        eb.login("me@example.com", "wrong")


def test_get_open_preorders_end_to_end(monkeypatch):
    fake = _FakeSession(
        get_pages=[_FakeResp(_fixture("signed_out.html")),
                   _FakeResp(_fixture("order_history_sample.html"))],
        post_result=_FakeResp(_fixture("order_history_sample.html")),
    )
    monkeypatch.setattr(eb, "_new_session", lambda: fake)
    eb.clear_cached_session()

    rows = eb.get_open_preorders({"ebgames": {"email": "me@example.com", "password": "pw"}})
    assert len(rows) == 2


def test_get_open_preorders_requires_credentials():
    eb.clear_cached_session()
    with pytest.raises(eb.EbGamesError):
        eb.get_open_preorders({"ebgames": {"email": "", "password": ""}})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_ebgames_account.py -v`
Expected: FAIL — `AttributeError: module 'ebgames_account' has no attribute '_new_session'`

- [ ] **Step 3: Write the implementation**

Append to `ebgames_account.py`:

```python
_TOKEN_RE = re.compile(
    r'name="__RequestVerificationToken"[^>]*value="([^"]+)"'
)

_cached_session = None


def _new_session():
    """curl_cffi Chrome-impersonation session (EB Games is plain HTTPS, no bot wall)."""
    from curl_cffi import requests as creq
    return creq.Session(impersonate="chrome")


def clear_cached_session():
    """Drop the module-level session (used by tests and after an auth failure)."""
    global _cached_session
    _cached_session = None


def _extract_token(html: str):
    m = _TOKEN_RE.search(html or "")
    return m.group(1) if m else None


def login(email: str, password: str):
    """Authenticate and return a session. Raises EbGamesAuthError if rejected."""
    if not email or not password:
        raise EbGamesError("EB Games email and password are required — add them in Settings.")

    session = _new_session()
    page = session.get(SIGN_IN_URL, timeout=30)
    token = _extract_token(page.text)
    if not token:
        raise EbGamesError("Could not read the EB Games sign-in form (site may have changed).")

    resp = session.post(
        SIGN_IN_URL,
        data={
            "Username": email,
            "Password": password,
            "PersistentLogin": "true",
            "__RequestVerificationToken": token,
        },
        timeout=30,
    )
    # A successful login redirects away from the form; a failure re-renders it.
    if is_signed_out(resp.text):
        raise EbGamesAuthError("EB Games rejected those credentials.")
    return session


def fetch_order_history(session) -> str:
    return session.get(ORDER_HISTORY_URL, timeout=30).text


def get_open_preorders(cfg: dict) -> list:
    """Open preorders for the configured account.

    Reuses a cached session; on a lapsed session logs in again ONCE and retries.
    """
    global _cached_session

    creds = (cfg or {}).get("ebgames", {}) or {}
    email = (creds.get("email") or "").strip()
    password = creds.get("password") or ""

    if _cached_session is not None:
        try:
            html = fetch_order_history(_cached_session)
            if not is_signed_out(html):
                return parse_preorders(html)
        except Exception:
            pass
        _cached_session = None

    session = login(email, password)      # raises if creds missing/rejected
    html = fetch_order_history(session)
    rows = parse_preorders(html)          # raises EbGamesAuthError if still signed out
    _cached_session = session
    return rows
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_ebgames_account.py -v`
Expected: PASS (8 passed)

- [ ] **Step 5: Commit**

```bash
git add ebgames_account.py tests/test_ebgames_account.py
git commit -m "feat: EB Games login, cached session and order-history fetch"
```

---

### Task 5: Replace the fixture with a real capture *(requires the user)*

**Files:**
- Modify: `tests/fixtures/ebgames/order_history_sample.html`
- Modify: `ebgames_account.py` (selectors only, if the real markup differs)

The Task 1 fixture is invented. The real page's class names will differ, and
`parse_preorders` must be adjusted to match. **The assistant never handles the
password** — the user enters it in Settings (Task 8) or directly into
`config.json`, and the capture script reads it from there.

- [ ] **Step 1: Capture the real page**

Run this from the repo root once credentials are in `config.json`:

```bash
python -c "
import json, ebgames_account as eb
cfg = json.load(open('config.json'))
s = eb.login(cfg['ebgames']['email'], cfg['ebgames']['password'])
html = eb.fetch_order_history(s)
open('tests/fixtures/ebgames/order_history_sample.html','w',encoding='utf-8').write(html)
print('captured', len(html), 'bytes')
"
```

Expected: `captured NNNNN bytes`

- [ ] **Step 2: Scrub the fixture**

Open `tests/fixtures/ebgames/order_history_sample.html` and replace any real
name, email address, postal address, phone number or payment detail with
placeholder text. Keep the order/product structure intact. This file is
committed to git — it must contain no personal data.

- [ ] **Step 3: Update selectors and expected values**

Adjust the CSS selectors in `parse_preorders` (`.order`, `.order-status`,
`.product-name`, `.qty`, `.unit-price`, `.release-date`, `.amount-paid`,
`data-order-number`) to match the real markup, and update the expected values in
`test_parse_preorders_extracts_only_preorders` / `test_parse_preorders_fields`
to match the scrubbed fixture's real contents.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_ebgames_account.py -v`
Expected: PASS — all tests green against the real markup.

- [ ] **Step 5: Commit**

```bash
git add tests/fixtures/ebgames/order_history_sample.html ebgames_account.py tests/test_ebgames_account.py
git commit -m "feat: parse real EB Games order-history markup"
```

---

### Task 6: `sync_ebgames_preorders` merge — add and update only

**Files:**
- Modify: `database.py`
- Create: `tests/test_ebgames_sync.py`

- [ ] **Step 1: Write the failing test**

Create `tests/test_ebgames_sync.py`:

```python
def _rec(**kw):
    base = {
        "order_number": "EB123456789",
        "supplier": "EB Games",
        "product_name": "Prismatic Evolutions ETB",
        "quantity": 2,
        "unit_cost": 59.95,
        "amount_paid": 20.00,
        "expected_date": "2026-09-15",
        "status": "pending",
    }
    base.update(kw)
    return base


def test_creates_new_preorders(db):
    result = db.sync_ebgames_preorders([_rec()])
    assert result["created"] == 1
    assert result["updated"] == 0
    rows = db.get_preorders()
    assert len(rows) == 1
    assert rows[0]["order_number"] == "EB123456789"
    assert rows[0]["supplier"] == "EB Games"


def test_updates_changed_fields_only(db):
    db.sync_ebgames_preorders([_rec()])
    result = db.sync_ebgames_preorders([_rec(expected_date="2026-10-01", unit_cost=64.95)])
    assert result["created"] == 0
    assert result["updated"] == 1
    row = db.get_preorders()[0]
    assert row["expected_date"] == "2026-10-01"
    assert row["unit_cost"] == 64.95


def test_unchanged_record_is_a_noop(db):
    db.sync_ebgames_preorders([_rec()])
    result = db.sync_ebgames_preorders([_rec()])
    assert result["created"] == 0
    assert result["updated"] == 0
    assert result["unchanged"] == 1


def test_never_deletes_missing_preorders(db):
    db.sync_ebgames_preorders([_rec(), _rec(order_number="EB999", product_name="Switch 2 Controller")])
    result = db.sync_ebgames_preorders([_rec()])       # EB999 gone from EB Games
    assert len(db.get_preorders()) == 2                # still there
    assert "EB999" in result["flagged"]


def test_sync_never_touches_inventory(db):
    before = len(db.get_inventory())
    db.sync_ebgames_preorders([_rec()])
    db.sync_ebgames_preorders([_rec(status="fulfilled")])
    assert len(db.get_inventory()) == before
    assert db.get_preorders()[0]["status"] == "pending"   # never auto-arrived


def test_matches_existing_manual_preorder_by_order_number(db):
    db.add_preorder({
        "product_name": "Prismatic Evolutions ETB", "supplier": "EB Games",
        "order_number": "EB123456789", "quantity": 1, "unit_cost": 0,
        "amount_paid": 0, "expected_date": None, "status": "pending",
    })
    result = db.sync_ebgames_preorders([_rec()])
    assert result["created"] == 0                       # merged, not duplicated
    assert len(db.get_preorders()) == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_ebgames_sync.py -v`
Expected: FAIL — `AttributeError: module 'database' has no attribute 'sync_ebgames_preorders'`

- [ ] **Step 3: Write the implementation**

Add to `database.py`, immediately after `get_preorder_stats()`:

```python
# Fields the EB Games sync is allowed to refresh on an existing preorder.
_EBGAMES_SYNC_FIELDS = ("product_name", "quantity", "unit_cost", "amount_paid", "expected_date")


def sync_ebgames_preorders(records: list):
    """Merge EB Games account preorders into the preorders table.

    Add-and-update only, by design (see the spec): this never marks a preorder
    arrived, never writes inventory or cost basis, and never deletes a local row
    that has disappeared upstream — a broken parse must not destroy data. Rows
    seen locally but missing from `records` are returned in `flagged`.
    """
    conn = get_conn()
    existing = [dict(r) for r in conn.execute(
        "SELECT * FROM preorders WHERE supplier = 'EB Games'"
    ).fetchall()]

    by_number = {r["order_number"]: r for r in existing if r.get("order_number")}
    by_name = {(r.get("product_name") or "").strip().lower(): r for r in existing}

    created = updated = unchanged = 0
    seen_numbers = set()

    for rec in records:
        number = rec.get("order_number")
        if number:
            seen_numbers.add(number)
        match = by_number.get(number) if number else None
        if match is None:
            match = by_name.get((rec.get("product_name") or "").strip().lower())

        if match is None:
            c = conn.cursor()
            cols = ["product_name", "supplier", "order_number", "quantity",
                    "unit_cost", "amount_paid", "expected_date", "status", "notes"]
            vals = [rec.get("product_name"), "EB Games", number,
                    rec.get("quantity") or 1, rec.get("unit_cost") or 0,
                    rec.get("amount_paid") or 0, rec.get("expected_date"),
                    "pending", "Added by EB Games sync"]
            c.execute(
                f"INSERT INTO preorders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                vals,
            )
            created += 1
            continue

        changes = {}
        for field in _EBGAMES_SYNC_FIELDS:
            new = rec.get(field)
            if new in (None, ""):
                continue
            if match.get(field) != new:
                changes[field] = new
        # Backfill the order number if the local row was created without one.
        if number and not match.get("order_number"):
            changes["order_number"] = number

        if changes:
            changes["updated_at"] = _now()
            sets = ", ".join(f"{k} = ?" for k in changes)
            conn.execute(
                f"UPDATE preorders SET {sets} WHERE id = ?",
                list(changes.values()) + [match["id"]],
            )
            updated += 1
        else:
            unchanged += 1

    flagged = [n for n in by_number if n not in seen_numbers]

    conn.commit()
    conn.close()
    return {"created": created, "updated": updated,
            "unchanged": unchanged, "flagged": flagged}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_ebgames_sync.py -v`
Expected: PASS (6 passed)

- [ ] **Step 5: Commit**

```bash
git add database.py tests/test_ebgames_sync.py
git commit -m "feat: EB Games preorder merge (add/update only, never deletes or touches inventory)"
```

---

### Task 7: `EbGamesParser` for confirmation emails

**Files:**
- Modify: `retailer_parsers.py`
- Create: `tests/fixtures/ebgames/preorder_email.txt`
- Create: `tests/test_ebgames_email.py`

- [ ] **Step 1: Create the email fixture**

Create `tests/fixtures/ebgames/preorder_email.txt`:

```
From: EB Games <noreply@ebgames.com.au>
Subject: Your EB Games pre-order confirmation EB123456789
Content-Type: text/plain

Thanks for your pre-order!

Order number: EB123456789
Placed on 12 Jul 2026

Pokemon TCG Prismatic Evolutions Elite Trainer Box
x 2
$59.95 each

Release date: 15 Sep 2026

Order total (inc GST) $119.90
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_ebgames_email.py`:

```python
import email
import os

import retailer_parsers as rp

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ebgames")


def _msg(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return email.message_from_string(f.read())


def test_parser_matches_ebgames_sender():
    msg = _msg("preorder_email.txt")
    parser = rp.find_parser(msg)
    assert parser is not None
    assert parser.merchant == "EB Games"


def test_parses_preorder_email():
    rec = rp.parse_order_email(_msg("preorder_email.txt"))
    assert rec.merchant == "EB Games"
    assert rec.order_number == "EB123456789"
    assert rec.order_date == "2026-07-12"
    assert rec.estimated_delivery == "2026-09-15"
    assert rec.total == 119.90
    assert len(rec.items) == 1
    assert rec.items[0].name == "Pokemon TCG Prismatic Evolutions Elite Trainer Box"
    assert rec.items[0].quantity == 2
    assert rec.items[0].unit_price == 59.95
    assert rec.needs_review is False
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `python -m pytest tests/test_ebgames_email.py -v`
Expected: FAIL — `find_parser` returns `None` (no EB Games parser registered)

- [ ] **Step 4: Write the implementation**

Append to `retailer_parsers.py`, after `JBHifiParser`:

```python
# ── EB Games AU ───────────────────────────────────────────────────────────────


@register
class EbGamesParser(BaseRetailerParser):
    merchant = "EB Games"
    sender_domains = ("ebgames.com.au", "ebworld.com.au")

    _ORDER_RE   = re.compile(r"\b(EB\d{6,})\b", re.IGNORECASE)
    _PLACED_RE  = re.compile(r"placed on\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", re.IGNORECASE)
    _RELEASE_RE = re.compile(r"release date:?\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", re.IGNORECASE)
    _TOTAL_RE   = re.compile(r"Order total \(inc GST\)\s*\$([\d,]+\.\d{2})", re.IGNORECASE)
    _ITEM_RE    = re.compile(r"\n([^\n$]{6,160}?)\s*\n\s*x\s*(\d+)\b")
    _EACH_RE    = re.compile(r"\$([\d,]+\.\d{2})\s*each", re.IGNORECASE)

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        text, html = _get_bodies(msg)
        if not text and html:
            text = _clean(_html_to_text(html))

        sl = subject.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif "shipped" in sl or "dispatched" in sl or "on its way" in sl:
            rec.status = "shipped"
        else:
            rec.status = "confirmed"

        # Pre-order emails carry a release date; that's what makes it a preorder.
        rec.is_preorder = bool(self._RELEASE_RE.search(text)) or "pre-order" in sl or "preorder" in sl

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._PLACED_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.order_date = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        m = self._RELEASE_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.estimated_delivery = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        im = self._ITEM_RE.search(text)
        if im and rec.status != "cancelled":
            name = re.sub(r"\s+", " ", im.group(1)).strip()
            each = self._EACH_RE.search(text[im.end():])
            rec.items = [OrderItem(
                name=name,
                quantity=int(im.group(2)),
                unit_price=float(each.group(1).replace(",", "")) if each else None,
            )]

        if not rec.order_number:
            rec.flag("no order number found")
        return rec
```

Then add the `is_preorder` field to `OrderRecord` so the flag has a home. In
`retailer_parsers.py`, inside the `OrderRecord` dataclass, add this line
immediately after `pickup_location: str | None = None`:

```python
    is_preorder: bool = False
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m pytest tests/test_ebgames_email.py -v`
Expected: PASS (2 passed)

- [ ] **Step 6: Run the full suite for regressions**

Run: `python -m pytest -q`
Expected: PASS — no existing test broken by the new registry entry or dataclass field.

- [ ] **Step 7: Commit**

```bash
git add retailer_parsers.py tests/test_ebgames_email.py tests/fixtures/ebgames/preorder_email.txt
git commit -m "feat: EB Games email parser with preorder detection"
```

---

### Task 8: Flask routes + config

**Files:**
- Modify: `app.py`

- [ ] **Step 1: Add the sync + status routes**

In `app.py`, immediately after the `api_scan_emails_for_preorders` route
(around line 466), add:

```python
@app.route("/api/preorders/sync-ebgames", methods=["POST"])
def api_sync_ebgames_preorders():
    import ebgames_account as ebg
    try:
        records = ebg.get_open_preorders(load_config())
    except ebg.EbGamesError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"EB Games sync failed: {e}"}), 502
    result = database.sync_ebgames_preorders(records)
    result["fetched"] = len(records)
    return jsonify(result)


@app.route("/api/ebgames/status", methods=["GET"])
def api_ebgames_status():
    creds = load_config().get("ebgames", {})
    return jsonify({"configured": bool(creds.get("email") and creds.get("password"))})
```

- [ ] **Step 2: Mask the password on config read**

In `api_get_config` (around line 655, beside the Kmart masking), add:

```python
    if masked.get("ebgames", {}).get("password"):
        masked["ebgames"]["password"] = "••••••••"
```

- [ ] **Step 3: Accept the block on config write**

In `api_update_config`, after the existing `if "kmart" in data:` block, add:

```python
    if "ebgames" in data:
        incoming = data["ebgames"] or {}
        ebg = cfg.setdefault("ebgames", {})
        if "email" in incoming:
            ebg["email"] = incoming["email"] or ""
        # The masked placeholder from GET must never clobber the stored password
        if "password" in incoming and incoming["password"] != "••••••••":
            ebg["password"] = incoming["password"] or ""
```

- [ ] **Step 4: Verify the routes load**

Run: `python -c "import app; print([r.rule for r in app.app.url_map.iter_rules() if 'ebgames' in r.rule])"`
Expected: `['/api/preorders/sync-ebgames', '/api/ebgames/status']`

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add app.py
git commit -m "feat: EB Games sync route, status route and masked config block"
```

---

### Task 9: UI — Settings card + Sync button

**Files:**
- Modify: `templates/index.html`
- Modify: `static/js/app.js`

- [ ] **Step 1: Add the Settings card**

In `templates/index.html`, immediately after the closing `</div>` of the
"AI Descriptions" card (the one containing `anth-api-key`), add:

```html
        <div class="card">
          <h3 class="card-title">EB Games Account</h3>
          <p style="font-size:12px;color:var(--t3);margin:-6px 0 14px">Syncs your open EB Games pre-orders into the Pre-orders tab. Stored locally in config.json and only ever sent to ebgames.com.au. Sync never marks anything arrived and never changes inventory.</p>
          <label class="label" for="ebg-email">EB Games email</label>
          <input id="ebg-email" class="input input-full" placeholder="you@example.com" autocomplete="off" />
          <label class="label" for="ebg-password" style="margin-top:12px;display:block">Password</label>
          <input id="ebg-password" class="input input-full" type="password" placeholder="••••••••" autocomplete="new-password" />
          <button class="btn btn-primary" onclick="App.saveEbGamesSettings()" style="margin-top:14px">Save EB Games Login</button>
        </div>
```

- [ ] **Step 2: Add the Sync button to the Preorders tab**

In `templates/index.html`, on the Preorders toolbar (line ~280), add a button
before the "Scan Emails" button:

```html
          <button class="btn btn-ghost" onclick="App.syncEbGames()">🎮 Sync EB Games</button>
```

- [ ] **Step 3: Add the JS handlers**

In `static/js/app.js`, immediately after `saveAnthropicSettings()` (around line 3222), add:

```js
  async function saveEbGamesSettings() {
    const email = document.getElementById("ebg-email").value.trim();
    const password = document.getElementById("ebg-password").value;
    const ebgames = {};
    if (email) ebgames.email = email;
    if (password) ebgames.password = password;
    if (!Object.keys(ebgames).length) { toast("Nothing to save", "info"); return; }
    try {
      await api.put("/api/config", { ebgames });
      toast("EB Games login saved", "success");
      document.getElementById("ebg-password").value = "";
    } catch (e) { toast(e.message, "error"); }
  }

  async function syncEbGames() {
    toast("Syncing EB Games pre-orders…", "info");
    try {
      const r = await api.post("/api/preorders/sync-ebgames", {});
      const bits = [];
      if (r.created) bits.push(`${r.created} added`);
      if (r.updated) bits.push(`${r.updated} updated`);
      if (!bits.length) bits.push("already up to date");
      if (r.flagged && r.flagged.length) bits.push(`${r.flagged.length} no longer listed`);
      toast(`EB Games: ${bits.join(", ")}`, "success");
      loadPreorders();
    } catch (e) { toast(e.message, "error"); }
  }
```

- [ ] **Step 4: Export both from the App object**

In `static/js/app.js`, in the returned object (around line 3777), change:

```js
    _lstCatInput, _pickCategory, _lstFilesSelected, saveAnthropicSettings,
```

to:

```js
    _lstCatInput, _pickCategory, _lstFilesSelected, saveAnthropicSettings,
    saveEbGamesSettings, syncEbGames,
```

- [ ] **Step 5: Verify in the running app**

Run the app, open Settings — the "EB Games Account" card is present. Open
Pre-orders — the "🎮 Sync EB Games" button is present. With no credentials saved,
clicking Sync shows the error toast "EB Games email and password are required —
add them in Settings." (not a silent failure).

- [ ] **Step 6: Commit**

```bash
git add templates/index.html static/js/app.js
git commit -m "feat: EB Games settings card and Pre-orders sync button"
```

---

### Task 10: End-to-end verification against the real account

**Files:** none (verification only)

- [ ] **Step 1: Save real credentials**

In the running app: Settings → EB Games Account → enter email + password → Save.
The user does this themselves; the assistant never types the password.

- [ ] **Step 2: Run a real sync**

Pre-orders tab → "🎮 Sync EB Games".
Expected: a toast such as "EB Games: 3 added" and the rows appearing in the list
with correct product names, quantities, unit costs and release dates.

- [ ] **Step 3: Verify idempotency**

Click Sync a second time.
Expected: "EB Games: already up to date" — `created` and `updated` both 0, and no
duplicate rows in the list.

- [ ] **Step 4: Verify the inventory guarantee**

Check the Inventory tab item count before and after a sync.
Expected: unchanged. No preorder was auto-marked arrived.

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest -q`
Expected: PASS — all tests green.

- [ ] **Step 6: Commit any selector fixes**

```bash
git add -u ebgames_account.py tests/
git commit -m "fix: EB Games selectors after live verification"
```

---

## Out of scope (Phase 2)

Per the spec, these are deliberately **not** in this plan: the website/cloud
port, per-user Fernet-encrypted credentials (`ebgames:<uid>`), pasted-cookie auth
for customers, and automatic background sync on a timer. The `get_open_preorders(cfg)`
seam is the swap point when Phase 2 begins.
