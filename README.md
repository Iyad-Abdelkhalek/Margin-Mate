# Margin Mate

A personal profit and inventory tracker for reselling — *every sale, every cent, every margin.*

Margin Mate reads the order confirmation emails already sitting in your inbox, turns them into a
structured ledger, follows the parcels to your door, costs your stock FIFO, and tells you what you
actually made after eBay's fees, postage and cost of goods.

It is a **single-user application built for one person**. There is no sign-up, no billing, no
multi-user mode. Your data lives in a SQLite file on your own machine.

---

## What it does

**Ingests orders automatically.** Connects to Gmail over IMAP and parses order emails from 12
retailers — Amazon AU, Target, Kmart, BIG W, JB Hi-Fi (AU and NZ), Bandai, EB Games, Toymate, Nike,
Mattel Creations, and any store on Shopify. It reads confirmations, dispatches, invoices and
cancellations, pulling out order numbers, line items, quantities, unit prices, tracking numbers and
carriers. Anything it can't parse confidently goes to a review queue rather than being guessed at.

**Follows the parcels.** Tracking numbers are matched to a carrier by number format, then polled
against free public endpoints. Live event history works for GoPeople, Couriers Please and Shippit.
Australia Post is detected and labelled but not polled — their endpoints sit behind bot protection
(see the note in `tracking_providers.py`). Orders advance from shipped to delivered on their own.

**Costs inventory FIFO.** Stock is held as dated cost batches, so selling three units drains the
oldest lots first and the profit figure reflects what those specific units actually cost you.

**Models eBay AU fees properly.** `$0.30` fixed plus `13.4%` to $4,000 and `2.5%` above it, with
Promoted Listings on top — and the ad rate is **GST-exclusive**, so it carries an extra 10% that the
final value fee does not. Getting this wrong understates every promoted sale.

**Handles presales.** Anything shipped or due within 40 business days can be sold before it lands.
Mark it arrived and it flows into inventory and settles against the sale automatically. Bundles are
supported, with the sale price split across the items by cost.

**Lists on eBay.** Builds and publishes listings through the eBay Sell API — categories, item
aspects, photos, business policies, and optional AI-written descriptions via your own Claude key.
Also pulls sold comps so you can price against what things are really going for.

**Tracks everything else that moves the number.** Cook-group / bot income (including pasted reports,
which it splits per checkout or spreads a lump sum across items), expenses, recurring subscriptions,
and foreign-currency orders converted at the historical rate.

**Nudges you.** Discord webhooks for presale lead times, preorder release dates and upcoming
subscription charges.

**Makes the graphic.** Renders a shareable drop recap PNG after a cook.

---

## Running it

### Desktop app — the main way

```bash
pip install -r requirements.txt
```

```bash
python app.py
```

That opens a native desktop window. It binds to a free port automatically, so there's no fixed URL
to remember. To run it in your browser instead — useful for dev, or when the native window misbehaves:

```bash
python app.py --browser
```

On Windows you can double-click `start.bat`; on macOS, `start.command` (it needs `chmod +x` once).

### Web dashboard — optional

A FastAPI backend (`cloud/`) and Next.js dashboard (`web/`) provide the same ledger in a browser,
which is handy on a phone or a second machine.

```bash
pip install -r cloud/requirements.txt
```

```bash
uvicorn cloud.main:app --port 8098
```

```bash
cd web && npm install && npm run dev
```

> **Do not put this on the public internet.** There is deliberately no login — the dashboard talks to
> the API without a user id, which the API reads as "unscoped" and grants full owner rights
> (`cloud/auth.py`, `cloud/scoping.py`). That is the right shape for something running on localhost
> and the wrong shape for anything reachable from outside. Hosting it would mean adding real auth
> first, and leaving `MM_REQUIRE_USER` unset is what keeps the local path working.

---

## Configuration

Copy the example and fill it in:

```bash
cp config.example.json config.json
```

`config.json` is gitignored and holds live credentials — never commit it.

| Section | What it's for |
|---|---|
| `imap` | Gmail host, address, [app password](https://myaccount.google.com/apppasswords), scan window, poll interval |
| `merchants` | Per-retailer sender patterns and an on/off switch |
| `ebay` | OAuth client id/secret, RuName, marketplace, selling plan, and the fee-affecting flags (`below_standard`, `abn_exempt`) |
| `anthropic` | Claude API key + model, for AI listing descriptions, cook-report parsing and inventory dedupe |
| `kmart` | Account login for order status, plus catalogue sync settings |
| `tracking` | Courier polling on/off and interval |
| `discord` | Webhook URLs and the hour reminders fire |
| `recap` | Handle, tagline, footer and background for the drop recap card |
| `preferences` | Currency, locale, tax rate |

Gmail requires 2FA enabled before it will issue an app password.

### EB Games is different

EB Games preorder sync stores **no credentials at all**. It attaches to a dedicated Chrome profile
over CDP on port 9223; you sign in once and the session lives in that profile. Because of that it
only works on the desktop — it can't run from a server. It also cannot run headless: Cloudflare
detects `--headless=new` and parks on a challenge page forever. Use `background: true` instead,
which launches a real window off-screen.

---

## Your data

| File | Contents |
|---|---|
| `orders.db` | The whole ledger — orders, inventory, batches, sales, expenses, preorders |
| `config.json` | Credentials and settings |
| `chrome_ebgames/` | The EB World browser session |
| `product-images/` | Cached thumbnails, re-fetchable from source |

All gitignored. Emails themselves are never stored — only the order data extracted from them.

**Moving between machines:** `db_sync.py` syncs the SQLite file through Supabase Storage (or a plain
folder), with checksum verification, conflict detection and rolling backups. Pull before you work,
push when you're done. See `SYNC.md`.

---

## Development

```bash
python -m pytest -q
```

765 tests. Parsers are fixture-driven — every retailer has real `.eml` samples under
`tests/fixtures/emails/`, scrubbed of personal details before being committed.

Adding a retailer means writing a parser class in `retailer_parsers.py`, registering it (order
matters — the generic Shopify parser is deliberately last so store-specific parsers win), adding the
sender domain to `config.json`, and dropping a scrubbed fixture in with tests.

`docs/superpowers/` holds the design specs and implementation plans for the larger features.

### Layout

| Path | |
|---|---|
| `app.py` | Flask server, routes, scheduler |
| `database.py` | All SQLite access |
| `retailer_parsers.py` | The parser registry |
| `email_parser.py` | IMAP fetching and dispatch |
| `tracking_providers.py`, `courier_tracker.py` | Courier polling |
| `ebay_listing.py`, `ebay_api.py`, `listing_ai.py` | eBay integration |
| `bot_message.py` | Cook-report parsing |
| `db_sync.py` | Cross-machine sync |
| `templates/`, `static/` | Desktop UI (vanilla JS, three themes) |
| `cloud/` | FastAPI backend |
| `web/` | Next.js dashboard |
