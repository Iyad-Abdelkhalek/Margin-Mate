# EB Games Preorder Sync — Design

**Date:** 2026-07-21
**Status:** Approved (Phase 1)
**Surfaces:** Desktop app only (Phase 1). Website/cloud port is Phase 2, after the
scraper has proven stable for a few weeks.

## Goal

Connect Margin Mate to the user's EB Games (ebgames.com.au / EB World) account and
inbox so that current open preorders appear in the Preorders tab automatically —
created and kept up to date without manual entry.

## Decisions made during brainstorming

| Question | Decision |
|---|---|
| Data source | **Both**: email capture (instant, per-preorder) + account sync (live state, backfill) |
| Audience | **Me now, customers later** — desktop app first; port to website once proven |
| Automation level | **Add + update only** — never marks Arrived, never touches inventory/cost basis |
| Credential handling | **Option A** — EB Games email+password in local `config.json` (same as Kmart), behind a `get_session()`-style interface so Phase 2 can swap to pasted-cookie for customers |

## Site reconnaissance (verified 2026-07-21)

- ebgames.com.au is a classic ASP.NET site. **No Cloudflare/DataDome bot wall**
  (unlike AusPost). Renders fully over plain HTTP.
- Login: `POST /account/sign-in` with fields `Username`, `Password`,
  `PersistentLogin`, `__RequestVerificationToken` (anti-forgery token present in
  the sign-in page HTML).
- Order history: `GET /order-history` ("Online Order History — EB World").
  Serves the sign-in form when unauthenticated — useful as a session-validity
  signal.
- Preorder is a first-class site concept (`/search?condition=preorder`).
- Conclusion: the **plain-HTTP session technique from `kmart_order.py`** works.
  No Playwright, no Chrome attach.

## Components

### 1. `ebgames_account.py` (new; mirrors `kmart_order.py`)

- `login(email, password) -> session` — curl_cffi session with Chrome
  impersonation. GET `/account/sign-in`, extract `__RequestVerificationToken`,
  POST credentials with `PersistentLogin=true`. Raises `EbGamesAuthError` with a
  user-displayable message on bad credentials.
- `fetch_order_history(session) -> html`
- `parse_preorders(html) -> list[dict]` — each record:
  `{order_number, product_name, quantity, unit_cost, amount_paid, expected_date, status}`
- `get_open_preorders(cfg) -> list[dict]` — convenience wrapper handling cached
  session, re-login, fetch, parse.
- Session cookies persisted to a file under `paths.py`'s data dir so routine
  syncs skip login. On a lapsed session: re-login **once**, then fail loudly.

### 2. `retailer_parsers.py` — `EbGamesParser`

- Registered via the existing `@register` decorator next to
  Amazon/Target/Kmart/BigW/JB.
- Matches `ebgames.com.au` sender domains.
- Parses order/preorder confirmation emails into the existing `OrderRecord`
  shape; feeds both the order pipeline and the existing
  `scan_emails_for_preorders` path so a new EB Games preorder appears as soon as
  its confirmation email arrives.

### 3. `database.py` — `sync_ebgames_preorders(records)`

Add-and-update-only merge into the `preorders` table:

- **Match key:** `order_number` first; fallback `(supplier='EB Games',
  product_name)` for rows created before order numbers were known.
- **New on EB Games → insert** (`status='pending'`, supplier `EB Games`).
- **Exists → update** changed fields only: `expected_date`, `unit_cost`,
  `amount_paid`, `quantity`, appends a note on status change seen upstream.
- Returns `{created: n, updated: n, unchanged: n, flagged: [...]}`.

### 4. `app.py` routes + config

- `POST /api/preorders/sync-ebgames` — runs the account sync, returns the merge
  summary.
- `GET /api/ebgames/status` — `{connected, last_sync, last_result}`.
- `POST /api/ebgames/save-settings` — stores `config.json["ebgames"] =
  {email, password}`; password masked (`••••••••`) on `GET /api/config`, mask
  never overwrites the stored value (same handling as the Kmart block).

### 5. UI

- **Preorders tab:** "Sync EB Games" button + "last synced …" label + result
  toast ("3 added, 1 updated").
- **Settings:** EB Games card (email, password, Test connection) beside the
  Kmart card.

## Safety rules (money-adjacent code)

1. Sync **never** marks a preorder Arrived and **never** creates inventory or
   cost-basis records. The user clicks Arrived themselves.
2. Sync **never deletes** local preorders — a preorder missing from EB Games is
   flagged in the sync result, not removed. A broken parse must not destroy data.
3. If `/order-history` returns the sign-in page (session lapsed): re-login once,
   retry once, then **fail loudly**. Never report "0 preorders found" from an
   unauthenticated page.
4. Login failure aborts with no partial writes.
5. Credentials live only in local `config.json` (gitignored, holds live secrets
   already); never logged, never echoed to the UI.

## Phase 2 (explicitly out of scope now)

- Website/cloud port with per-user Fernet-encrypted credentials
  (`ebgames:<uid>` in the settings table) — but using **pasted session cookie**,
  not stored passwords, so we never custody customers' retail passwords.
- The `get_session()` seam in `ebgames_account.py` is the swap point.

## Testing

- **Parser:** fixture of a real authenticated `/order-history` page (PII
  scrubbed) → assert extracted records. Second fixture: signed-out page →
  assert session-expired detection (not "0 preorders").
- **Email parser:** fixture EB Games confirmation email → `OrderRecord`.
- **Sync merge:** creates new / updates changed / no-ops identical / never
  deletes / **asserts inventory table untouched**.
- **Login:** mocked HTTP — token extraction, POST field shape, auth-failure path.

## Open dependency

Writing `parse_preorders` requires one real authenticated `/order-history` HTML
capture. The user enters credentials in Settings themselves; the fetch runs
locally to produce the fixture. The assistant never handles the password.
