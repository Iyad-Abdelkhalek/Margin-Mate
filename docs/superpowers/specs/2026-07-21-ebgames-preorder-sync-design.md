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
| Credential handling | ~~Option A — email+password in `config.json`~~ **superseded 2026-07-21**: Cloudflare forces a real browser, and the browser holds the session itself. **No credentials are stored at all.** The user signs in once in a dedicated Chrome profile (`chrome_ebgames`, CDP port 9223 — deliberately separate from fb-auction-watcher's 9222) and the cookies persist there. Strictly better than the original plan. |
| Phase 2 (cloud) | **Now impossible for account sync.** You cannot attach to a customer's Chrome from a server, so account sync is desktop-only permanently. The *email* half remains fully portable to the cloud. |

## Site reconnaissance

### ⚠ Initial finding was WRONG — corrected 2026-07-21 after live testing

The first pass concluded "no bot wall, plain HTTP works". That was **wrong**: it
was based on loading the site in a *browser*, which silently executes the
challenge. Against a real HTTP client, **every** ebgames.com.au path — including
the homepage — returns `403 "Just a moment..."` from **Cloudflare**. curl_cffi
with Chrome impersonation does not get through.

**Lesson: verify scrapeability with the actual HTTP client, never with a browser.**

### Verified behaviour (live, 2026-07-21)

- Transport must be a **real Chrome driven over CDP** (the fb-auction-watcher
  technique), not the `kmart_order.py` plain-session technique.
- Order history: `GET /order-history` ("EB World - Order History"). Serves the
  sign-in form when unauthenticated — our session-validity signal.
- **Status lives on each `.product`, not on the order.** Vocabulary observed:
  `Purchase`, `Processed`, `Shipped`, `Preorder cancelled`, `Pending Release`.
  An **open preorder is `Pending Release`**. The literal word "preorder" appears
  *only* in `Preorder cancelled`, so matching on it selects exactly the cancelled
  ones and misses every live preorder.
- Listing structure: `.order > .date`, then `a.shipment[href]` →
  `.shipment-details > .total|.location` and `.order-product-list > .product >
  .description|.status`. Order number comes from the shipment href
  (`/ebworld/transaction/<id>` or `/ebworld/invoice/<id>`).
- **The listing page has no quantity, unit price or release date.** Those live
  only on the invoice/transaction detail page, as a table:
  `Estimated release: <date> | SKU | Qty | Deposit`, plus a
  `Total (inc.GST): $X` summary line. Note the SKU cell is also bare digits, so
  a naive "first numeric cell" read returns the SKU as the quantity.
- Consequence: syncing does two passes — listing to find `Pending Release` lines,
  then each invoice for qty / unit cost / deposit / release date. Without the
  second pass a 12-unit order records as qty 1 at 12× the true unit cost.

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
