# Margin Mate — Full App Overview (written for an AI assistant)

Paste or upload this file to ChatGPT (or any LLM) as context before asking questions about, or requesting changes to, this codebase. It is a map of what the app is, how it is built, where things live, and the rules that must not be broken.

---

## 1. What it is

**Margin Mate** is a **single-user** profit and inventory tracker for a reseller (eBay AU, trading cards / toys / collectibles, plus "cook group" bot income). Tagline: *every sale, every cent, every margin.*

It:
1. Reads order-confirmation emails from the user's Gmail (IMAP) and parses them into a structured ledger (12 retailers).
2. Pulls sold orders from eBay (Sell Fulfillment API) and records them as sales.
3. Costs stock using **FIFO** batches so profit reflects what the specific units cost.
4. Computes true profit after eBay fees, postage, ad fees and cost of goods.
5. Manages **presales** (selling stock before it arrives), preorders, expenses, subscriptions, bot income, eBay listing creation, and Discord reminders.

There is **no sign-up, billing or multi-user mode**. Data is a local SQLite file. Never host it publicly (the optional cloud API has no real auth).

## 2. Tech stack

| Layer | Tech |
|---|---|
| Desktop app (main) | Python 3, **Flask** server (`app.py`) shown in a native **pywebview** window; `python app.py --browser` runs in a browser. Default port 8770. |
| Database | **SQLite** (`orders.db`) via raw `sqlite3` in `database.py` (no ORM). Schema + migrations are inline in `init_db()` (`CREATE TABLE IF NOT EXISTS` + `ALTER TABLE ... try/except`). |
| Frontend | Server-rendered shell `templates/index.html` + **vanilla JS** `static/js/app.js` (~7.3k lines) + `static/css/style.css` (~3.7k lines). No framework. PWA bits: `sw.js`, `manifest.webmanifest`. |
| Scheduler | APScheduler `BackgroundScheduler` (email check, Kmart check, eBay sync, reminders). |
| Email | IMAP (Gmail app password) → `email_parser.py` + `retailer_parsers.py`. |
| eBay | OAuth + Sell Fulfillment/Inventory APIs (`ebay_api.py`, `ebay_sync.py`, `ebay_listing.py`). OAuth callback on HTTPS port 8771 (self-signed cert). |
| AI | Anthropic API (user's own key): listing descriptions, cook-report parsing, inventory dedupe. |
| Scraping | `curl_cffi` (browser impersonation), `playwright` (EB Games via Chrome CDP on port 9223). |
| Imaging / matching | `pillow` (recap card + animated GIF backgrounds), `rapidfuzz` (fuzzy product matching). |
| Optional cloud | `cloud/` **FastAPI + SQLAlchemy** (SQLite or Supabase Postgres), `web/` **Next.js** dashboard. Deployed via Dockerfile (Koyeb; `fly.toml` is reference only). |
| Sync between machines | `db_sync.py` copies the SQLite file through Supabase Storage with checksums/conflict detection (see `SYNC.md`). |
| Tests | `pytest` (~1,284 tests in `tests/`, `cloud/tests/`), fixture-driven; some JS tested through a jsdom helper (`tests/jsdom.py`). |
| Packaging | PyInstaller (`margin_mate.spec`, `build_windows.bat`, `build_mac.sh`), GitHub Actions `build.yml`. |

## 3. UI structure

Five top-level sections; pages inside each are reached via a rail across the top. Rails are built from panes that actually exist, so disabling a pane server-side removes its entry point automatically.

- **Today** — a work queue, in order: unmatched eBay lines, stock close enough to presell, presales owed to buyers, what's arriving next. Empty lanes collapse to a tick. The sidebar count counts only clearable lanes. The eBay sync button + "last synced" status lives in the *Match sold listings* lane.
- **Money** — net profit, split into both income streams (reselling + bot income); reports, FY summary, per-product history (30d/90d/1y/all vs the previous equal window), expenses, subscriptions.
- **Stock** — inventory, FIFO lots, presales, dedupe/merge.
- **Buying** — orders, preorders, review queue (unparseable emails), fetcher, (tracking — currently off).
- **Tools** — eBay listing builder, research/comps, drop recap (PNG or animated GIF, with built-in animated backgrounds and user-added GIFs; can save, reveal in folder, or upload for a public Discord link), settings, sync, demo data.

**Themes (4):** Money & Ink (default), Daylight, Midnight, Holo. A theme must be declared in four places: the CSS block, `THEMES` in `app.js`, `_VALID_THEMES` in `app.py`, and a swatch in the settings picker (a test enforces this).

## 4. Repository map

```
app.py                 Flask server: ~133 routes, scheduler wiring, TRACKING_ENABLED flag
database.py            ALL SQLite access (~5.4k lines): ledger, FIFO, presales, review queue, analytics queries
email_parser.py        IMAP fetch + dispatch to parsers
retailer_parsers.py    Parser registry (one class per retailer; Shopify generic parser LAST)
ebay_sync.py           Sold-order sync, matching, bundles, reversals
ebay_fees.py           AU fee model (fallback only)
ebay_api.py            OAuth, Browse API
ebay_listing.py        Build/publish listings
listing_ai.py          AI listing descriptions
kmart_order.py / kmart_lookup.py / kmart_catalog.py / kmart_stock.py / kmart_tracker.py   Kmart status & product names
ebgames_account.py     EB Games preorder sync over Chrome CDP
product_matcher.py / inventory_dedupe.py / product_images.py   Product identity & thumbnails
bot_message.py         Cook-report (bot income) parsing
courier_tracker.py     Courier polling: polls open orders with tracking numbers (incl. Kmart order status), records delivered/first-moving times
tracking_providers.py  Per-courier scrapers (AusPost, CouriersPlease, Shippit, GoPeople, Global-e/epgtrack for Mattel Creations, ...)
ledger_rules.py        Classifies a bought line as stock / expense / personal (defaults + config.json `ledger_rules`)
ebay_singles.py        Detects eBay sales of single cards (not tracked) by category/title; `ebay.not_singles` overrides
recap_backgrounds.py   Built-in looping animated recap backgrounds (inferno, plasma, warp, money rain, synthwave) + user GIFs
gif_host.py            Uploads a recap GIF to catbox.moe / litterbox (72h) for a public link
migrate_email_keys.py  One-off: move emails from IMAP-position keys to Message-ID keys (`--apply`)
install_mac_app.sh     Installs a launcher .app in /Applications that runs this folder's code
currency_convert.py    Historical FX conversion for foreign orders
reminders.py / discord_notify.py   Discord webhook nudges
drop_recap.py          Shareable recap PNG/GIF renderer
db_sync.py             Cross-machine DB sync
paths.py               Data-dir resolution
seed_demo.py           Demo data loader
config.example.json    Config template (config.json is gitignored; holds live credentials)
templates/index.html   UI shell
static/                css/js/PWA files
data/kmart_product_names.json   Hand-supplied names, committed on purpose
tests/                 Desktop test suite + fixtures (emails/, ebay/, ebgames/, kmart/, tracking/)
cloud/                 FastAPI backend (routers/, models.py, schemas.py, importer.py, email_ingest.py, tests/)
web/                   Next.js dashboard
docs/superpowers/      Design specs & implementation plans for larger features
```

## 5. Data model (SQLite tables, `database.py::init_db`)

Core ledger: `orders` (+ `order_items`), `inventory`, `inventory_batches` (FIFO lots: `quantity_remaining`, `cost_per_unit`, `received_at`), `sales` (qty, price, cost, fees, `shipping_cost`, `shipping_charged`, platform, status), `sale_lot_consumption` (which lots each sale drained — lets deletes/reversals restore exact lots), `presales`, `preorders` (+ `preorder_payments`), `expenses`, `subscriptions`, `bot_income`.

Newer tables: `order_emails` (which emails have been applied, keyed by Message-ID), `skipped_orders` (orders deliberately kept out), `ebay_label_postage` (postage from eBay-bought labels).

Pipeline/support: `parse_failures` (email review queue), `review_items` & `match_queue` (eBay lines needing manual match), `ebay_match_map`, `ebay_sync_state` (delta cursor), `ebay_listings`, `listing_templates`, `product_cache` (retailer SKU→name), `product_images`, `product_matches`, `dedupe_verdicts`, `fx_rates`, `tracking_snapshots`, `notifications`.

## 6. Key flows

**Email ingestion.** Search the mailbox by *date only*; fetch FROM/SUBJECT headers in batches; parsers decide locally whether a message is theirs; download the body only after recognition. (Server-side sender filters are avoided because iCloud Hide My Email rewrites senders like `noreply_bigw_at_bigw_com_au_<hash>@icloud.com`; `sender_variants()` handles that.) Gmail Promotions category is skipped first (`imap.skip_promotions`), with fallback to plain search. Unparseable mail → `parse_failures` review queue, never guessed.

**Emails are keyed by Message-ID**, not IMAP sequence number (sequence numbers shift when mail is archived/deleted, which once double-applied refunds; each inbox also numbers separately). Ledgers built before this change need `python migrate_email_keys.py --apply` once, with the app closed.

**Plan, then apply.** Every email is first turned into a plan (`EmailChecker._plan`): new/updated order, a courier notice updating the order its parcel belongs to, an expense (membership, supplies), or a personal store kept out. The scheduled scan applies the plan immediately; the Fetcher shows it and applies when ticked — both make the same decision.

**Ledger rules** (`ledger_rules.py`): personal stores/items are kept out, packaging/equipment/memberships become expenses rather than stock. Extend via `config.json` → `ledger_rules`.

Refund and partial-cancel emails (Amazon, JB Hi-Fi, Kmart, Mattel, Target "not processed", etc.) adjust order lines; refunds are applied once.

**eBay sync.** Delta-cursor poll of Sell Fulfillment API; each line item → a sale, idempotent on (order id, line id). Match by SKU, listing id or exact title → recorded outright; otherwise queued for manual match. Sold-but-unshipped → presale. Cancellations/refunds reverse the sale and restore stock. **Singles** (single cards, detected by eBay category/title via `ebay_singles.py`) are skipped, since only sealed product is tracked. **Postage from eBay-bought labels** is synced (`sync_label_postage`) and fills `shipping_cost` where known (stored in `ebay_label_postage`). eBay timestamps are converted to the seller's local calendar date. Sales are matched to a *product*, not to a particular purchase order. Bundles: one listing can be split across several products, takings divided by supply cost.

**FIFO costing.** Selling N units drains oldest `inventory_batches` first; the consumed lots are recorded in `sale_lot_consumption`; deleting a sale returns those exact lots.

**Presales.** Stock shipped/due within 40 business days can be sold before arrival. Marking arrived moves it into inventory and settles against the sale. "Copy for Discord" produces `WTS` + `name xN` lines (markdown-escaped; never includes cost price, merchant or dates).

**Write-offs.** `POST /api/inventory/<id>/write-off` removes lost/damaged stock (FIFO-costed, supports `preview`), and books the cost as a "Stock write-off" expense.

**EB Games.** Supports multiple accounts (`account_configs`), reads the order-history cards, invoices and transaction pages (`apply_ebgames_history`), and takes open preorders from the *union* of the "Open Preorders" and default views (each misses some; names matched on prefix, not substring). Sync takes ~13s; it avoids reporting zero on a transient blip.

**Presale payments.** A presale can record a partial payment on any platform. The open presale shows amount received and the remaining balance; the Today queue flags the balance due. Full-payment presales do not show rounding differences as customer debt. When a presell is split across multiple purchase orders, the recorded payment is split across those rows instead of duplicated.

**Product dedupe.** Different retailers word the same product differently. Candidate discovery canonicalizes common retailer aliases (for example ETB/Elite Trainer Box and Booster Display/Booster Box), ignores a small set of shelf-description terms, and tolerates truncated final title words. These rules only find candidates; Claude or the user still decides product identity, and a clear product-type conflict cannot be auto-linked. A retailer name can also reuse a user-confirmed equivalence from inventory dedupe when it resolves unambiguously to one inventory row. Duplicate inventory rows still require user confirmation to merge. Verdicts are stored and shared between presale candidate matching and the inventory dedupe tool.

## 7. Business rules / invariants (do not violate)

1. **`shipping_cost` NULL ≠ 0.** NULL = unknown postage cost; 0 = genuinely free. Never default to 0 (overstates profit). Blank stays NULL, typed 0 is kept. Two items in one parcel: write postage against only one line.
2. **`shipping_charged` (buyer paid) is revenue; `shipping_cost` (what posting cost) is expense.** Keep them separate.
3. **Use eBay's real `order.totalMarketplaceFee` when present**; the AU model ($0.30 fixed + 13.4% to $4,000, 2.5% above) is fallback only. Promoted Listings fee is always added on top from `ebay.ad_rate_pct`, which is **GST-exclusive** (so ×1.10).
4. **Never guess a match** on eBay lines — a wrong match consumes the wrong FIFO lot and corrupts two numbers. Queue it.
5. **Never show buyers cost price** (Discord/WTS output).
6. **Fixtures must match what APIs really send** (e.g. eBay `cancelState` is `CANCELED`, not `COMPLETED`).
7. **Parser registry order matters** — generic Shopify parser stays last.
8. BIG W has two live item layouts; both readers run and the fuller result wins.
9. Kmart truncates product names at 50 chars at source; real names are in `data/kmart_product_names.json` (applied via `database.apply_product_names()`), written to `product_cache`.
10. **Courier tracking** is gated by `TRACKING_ENABLED` in `app.py` (now `True`); the one flag controls the page, its rail entry and the 6-hourly poll. Check the current value before assuming.
11. EB Games sync stores **no credentials** — attaches to a dedicated Chrome profile via CDP (port 9223), desktop only, cannot run headless (Cloudflare); use `background: true` (off-screen real window).
12. A stale/disconnected eBay feed must show amber, not look like success ("cleared lane" is ambiguous otherwise).
13. Desktop is the source of truth; cloud models lack a `fees` column so web profit reads higher.
14. `config.json`, `orders.db*`, `chrome_ebgames/` are gitignored — never commit credentials.

## 8. Supported retailers (email parsers)

Amazon AU, Target, Kmart, BIG W, JB Hi-Fi (AU & NZ), Bandai, EB Games, Toymate, Nike, Mattel Creations (incl. Mattel AU Shopify), Secret Lair, any Shopify store (generic, last). JB Hi-Fi orders split across shipments are read line by line (each shipment's `x qty` block counts). Handles confirmations, dispatch, invoices, cancellations → order number, items, qty, unit price, tracking, carrier.

## 9. API surface (Flask, `app.py`)

All JSON under `/api/...`. Main groups: `orders` (CRUD, bulk, duplicate, expected-arrival), `inventory` (CRUD, suggestions, duplicates/merge/not-duplicate, fifo-cost, write-off), `sales` (CRUD, fulfill), `presales` (CRUD, candidates, same-product, bundle, status, arrived), `matching` (queue, resolve, test), `review` / `review-items`, `preorders` (+ payments, scan-emails, sync-ebgames, ebgames status/connect), `expenses`, `subscriptions` (+ advance), `bot-income` (parse/import/stats), `recap/*` (gif, save, reveal, link, backgrounds), `ebay/*` (status, open-login, auth-url, callback, sync-now, sync-status, sync-settings, research, disconnect, category/aspects/policies, listing-image), `listings` (CRUD, from-inventory, images, generate-description, publish, bulk-publish, end), `listing-templates`, `analytics/*` (profit, product, inventory), `summary` (+ `/fy`), `dashboard`, `stats`, `config` (GET/PUT), `email/check|status`, `fetcher/*`, `sync/*` (DB sync), `discord/*`, `reminders/run`, `recap/stats`, `recap.png`, `demo/*`, `dev/*`, `utilities/kmart-stock`.

Cloud FastAPI (`cloud/`, header `X-API-Key`): `/health`, orders, tracking, product-cache, listings, jobs, plus routers for analytics, expenses, inventory, preorders, reports, research, review, sales, settings, users, utilities. Docs at `/docs`.

## 10. Configuration (`config.json`, copy from `config.example.json`)

Sections: `imap`, `merchants`, `ebay` (client id/secret, RuName, marketplace, `ad_rate_pct`, `below_standard`, `abn_exempt`, sync interval), `anthropic`, `kmart`, `tracking`, `discord`, `recap`, `preferences` (currency, locale, tax rate, theme), `sync` (Supabase).

## 11. Running & testing

```bash
pip install -r requirements.txt
python app.py              # native window
python app.py --browser    # browser
bash install_mac_app.sh    # macOS: /Applications launcher (runs this folder's code and ledger)
python -m pytest -q        # test suite
uvicorn cloud.main:app --port 8098   # optional cloud API
cd web && npm install && npm run dev # optional Next.js dashboard
```

## 12. Conventions for making changes

- Add a retailer: write a parser class in `retailer_parsers.py`, register it (before the generic Shopify one), add the sender domain to `config.json`, add a scrubbed `.eml` fixture under `tests/fixtures/emails/<retailer>/` and tests.
- Schema changes: add to `init_db()` as `CREATE TABLE IF NOT EXISTS` or an `ALTER TABLE` inside try/except `sqlite3.OperationalError`.
- All DB access goes through `database.py`; routes in `app.py` stay thin.
- Frontend is vanilla JS in one file; there are export/structure tests (`tests/test_app_js_exports.py`) — run the suite after touching `app.js`.
- Scrub personal details from any fixture before committing.
- Take a backup of `orders.db` before anything destructive.
- Specs/plans for large features live in `docs/superpowers/specs|plans/`.

## 13. Known gaps / caveats

- Courier tracking was shelved for unreliable statuses and has since been re-enabled (`TRACKING_ENABLED = True`); statuses may still need verification.
- Cloud/web profit overstated (no `fees` column).
- Cloud API has no login — local only.
- EB Games sync is desktop-only and needs a visible (off-screen) Chrome.
- Only open the app on one machine at a time when using `db_sync`.
