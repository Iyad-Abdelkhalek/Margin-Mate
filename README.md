# Margin Mate

A personal profit and inventory tracker for reselling — *every sale, every cent, every margin.*

Margin Mate reads the order confirmation emails already sitting in your inbox, pulls your sold
listings straight from eBay, turns both into a structured ledger, costs your stock FIFO, and tells
you what you actually made after eBay's fees, postage and cost of goods.

It is a **single-user application built for one person**. There is no sign-up, no billing, no
multi-user mode. Your data lives in a SQLite file on your own machine.

---

## What it does

**Opens on the work, not on a summary.** The landing page is a queue of what is still outstanding,
in the order it has to be done: eBay lines nothing has been matched to yet, stock that has landed
close enough to presell, presales still owed to a buyer, and what is arriving next. Each lane is
actioned where it is listed — matching in particular happens on the page rather than behind a button
in Settings, which is where twenty sold listings once sat unrecorded for weeks. A lane with nothing
in it collapses to a tick rather than vanishing, so "done" never looks like "failed to load", and the
count beside **Today** in the sidebar deliberately counts only the lanes you can clear.

**Puts everything one hop away.** Five sections — Today, Money, Stock, Buying, Tools — and the pages
inside one are reached from a rail across the top of it. Every screen the app has ever had is still
there; what changed is that the top level answers "what am I doing" instead of listing fourteen
destinations at once. Rails are built from the panes that actually exist, so a screen switched off at
the server takes its own way in with it.

**Ingests orders automatically.** Connects to Gmail over IMAP and parses order emails from 12
retailers — Amazon AU, Target, Kmart, BIG W, JB Hi-Fi (AU and NZ), Bandai, EB Games, Toymate, Nike,
Mattel Creations, and any store on Shopify. It reads confirmations, dispatches, invoices and
cancellations, pulling out order numbers, line items, quantities, unit prices, tracking numbers and
carriers. Anything it can't parse confidently goes to a review queue rather than being guessed at.

**Syncs sold orders from eBay.** Polls the Sell Fulfillment API on a delta cursor and records each
line item as a sale, idempotent on the order and line id. A sale that matches your inventory by SKU,
listing id or exact title is recorded outright; anything less certain is queued for you to match by
hand, because a wrong match consumes the wrong FIFO lot and corrupts two numbers at once. Sold but
unshipped lines become presales, with postage cost left NULL rather than 0 — 0 would read as free
postage and overstate the profit. Cancellations and refunds reverse the sale and return the stock.

Running the sync sits on the **Match sold listings** lane in Today, next to what it produces, with a
line saying when it last succeeded and whether automatic checks are on. That line is there because a
cleared lane means one of two opposite things — everything is matched, or nothing has been fetched
since Tuesday — and a stale or disconnected feed says so in amber rather than looking like success.
Settings keeps the credentials and the schedule; it no longer keeps the button.

**Makes matching survivable.** The review queue offers rows or slabs. Rows clear a backlog fastest;
slabs give each line the seller's own eBay listing photo, its full untruncated title, and the fee
bite as a strip. That matters because a Pokémon set ships a dozen products whose titles differ by two
words, and at row height they are indistinguishable. One listing can be split across several products
— a bundle — with the takings divided by what each costs to supply.

**Uses eBay's real fees, not a guess.** `order.totalMarketplaceFee` is what eBay actually charged and
is preferred wherever it exists; the AU model (`$0.30` fixed, `13.4%` to $4,000, `2.5%` above) is
only the fallback, because the real rate varies by category — one order charged 14.5% where the model
said 13.4%. Promoted Listings is always added on top from your configured ad rate, since eBay bills
it separately and reports it in neither the fee nor the payout. The ad rate is **GST-exclusive**, so
it carries an extra 10% the final value fee does not.

**Keeps what postage cost you apart from what the buyer paid.** They are two different numbers and
only one is revenue. eBay reports what the buyer paid and cannot know what the satchel cost, so
`shipping_cost` stays NULL — not 0, which would read as free postage and overstate the profit by the
whole amount. You supply it at the point it becomes knowable: for stock in hand that is when you
match the sale, so the matching queue has a postage field; for a presale it cannot be, because the
goods have not arrived and so cannot have been posted, and marking one arrived asks for it then. A
blank stays unknown and a typed 0 is kept as a real 0, since a free satchel is an answer. Two items
in one order ship in one parcel, so the postage is written against the line you entered it on rather
than both.

**Costs inventory FIFO.** Stock is held as dated cost batches, so selling three units drains the
oldest lots first and the profit figure reflects what those specific units actually cost. Deleting a
sale returns the exact lots it consumed.

**Handles presales.** Anything shipped or due within 40 business days can be sold before it lands.
Mark it arrived and it flows into inventory and settles against the sale automatically. Presales
carry the buyer's eBay username, the date the buyer bought, the postage they paid, and can be edited
after the fact — which is what you need when a fee or a postage cost only becomes known later.

The Presales page totals what is still free to sell at what it cost — the goods are bought over the
counter, so the order's own amount is their retail price and there is no RRP column to read instead.
**Copy for Discord** puts that same list on the clipboard in the seller's own posting format — `WTS`,
then one line per product as `name xN`. No price: that is settled in DMs, and the only figure the
ledger holds is what *you* paid, which is the one number that must never reach a buyer. No merchant
either, since it names the shop they could buy it from themselves, and no arrival date, because a
date in writing is a promise the supplier has not made to you. Product names are escaped: a card
called *Charizard ex \*Special Illustration\** would otherwise eat its own asterisks and italicise
the rest of the post.

Two retailers word one product differently — Kmart's *30th Celebration Mini Tin - Assorted* and JB's
*30th Celebration: Mini Tin (Assorted Styles)* are fifteen units of one thing — and candidates come
from orders, which have no inventory row to key on. The app asks rather than guesses, because on real
data similarity gets this backwards: those two Mini Tins score **88**, while *Poster Collection*
against *Tech Sticker Collection* — genuinely different products — scores **93**. Any threshold that
catches the real pair merges the wrong one first, and on a selling post that advertises stock you do
not have. Confirmed pairs fold together everywhere; either answer is remembered, and it is the same
store the inventory de-duplicator uses, so a decision made once counts in both places.

**Lists on eBay.** Builds and publishes listings through the eBay Sell API — categories, item
aspects, photos, business policies, and optional AI-written descriptions via your own Claude key.
Also pulls sold comps so you can price against what things are really going for.

**Tracks everything else that moves the number.** Cook-group / bot income (including pasted reports,
which it splits per checkout or spreads a lump sum across items), expenses, recurring subscriptions,
and foreign-currency orders converted at the historical rate. Money leads with net profit and breaks
it into both income streams, because this is two businesses.

**Tells you whether a product is still worth buying.** The all-time table says which products made
money; it cannot say which still are, because a line that earned well in July and has been sliding
since reads exactly like a line that is climbing. Click any product — in Reports, or from its card in
Inventory — and you get its own history over 30 days, 90 days, a year or all of it: units and the
price it is actually fetching, week by week (or month by month once the window passes a quarter),
against the equally long window immediately before. Empty periods are drawn as empty rather than
skipped, since a month with no sales is the most useful thing that chart can tell you.

It is keyed on the stock row, not the product name. The same goods go out under several spellings —
this ledger holds *First Partners Illustration Collection Series 2 - Assorted* and *First Partner
Illustration Collection Series 2* as one product that sold 24 units — and grouping by name split one
history into two halves that each looked like a minor line.

**Nudges you.** Discord webhooks for presale lead times, preorder release dates and upcoming
subscription charges.

**Makes the graphic.** Renders a shareable drop recap PNG after a cook.

### Currently switched off

**Courier tracking.** The statuses it produced were not reliable enough to act on, so the page and
its six-hourly poll are both off behind `TRACKING_ENABLED` in `app.py`. The parsers, the routes and
the ledger's tracking columns are all intact — flipping that one flag restores the page, its entry on
the Buying rail and the poll together. It used to take three separate template gates to do that; the
rail is built from the panes that exist, so gating the page now takes its way in with it. An order's
own tracking number and carrier still show in the Orders detail panel; that is a different thing and
stays on.

---

## Running it

### Desktop app — the main way

```bash
pip install -r requirements.txt
```

```bash
python app.py
```

That opens a native desktop window. It prefers port 8770 and falls back to another free port, so the
eBay OAuth redirect keeps working across restarts. To run it in your browser instead — useful for
dev, or when the native window misbehaves:

```bash
python app.py --browser
```

On Windows you can double-click `start.bat`; on macOS, `start.command` (it needs `chmod +x` once).

On macOS, `bash install_mac_app.sh` puts a **Margin Mate** app in `/Applications` that opens it like
any other app -- from Launchpad, Spotlight or the Dock. It is only a launcher for this folder, so it
always runs the current code with this folder's ledger and settings, and needs no rebuilding when the
code changes; re-run the script only if the folder moves. Opening it while it is already open does not
start a second copy. Its output goes to `~/Library/Logs/Margin Mate.log` (Console.app reads it).
`build_mac.sh` is different: a self-contained PyInstaller app that keeps a separate ledger in
`~/Library/Application Support/MarginMate`.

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

> The cloud models have no `fees` column, so profit read from the web dashboard runs higher than the
> desktop's. Treat the desktop as the source of truth until that is closed.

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
| `ebay` | OAuth client id/secret, RuName, marketplace, selling plan, sync interval, and the fee-affecting settings — `ad_rate_pct`, `below_standard`, `abn_exempt` |
| `anthropic` | Claude API key + model, for AI listing descriptions, cook-report parsing and inventory dedupe |
| `kmart` | Catalogue sync settings |
| `tracking` | Courier polling interval — ignored while `TRACKING_ENABLED` is off |
| `discord` | Webhook URLs and the hour reminders fire |
| `recap` | Handle, tagline, footer and background for the drop recap card |
| `preferences` | Currency, locale, tax rate, theme |

Gmail requires 2FA enabled before it will issue an app password.

`ad_rate_pct` is worth setting correctly. It is the percentage on your Promoted Listings campaign,
and because eBay bills the ad fee separately from the transaction fee, it is the one part of the
total the API cannot tell us. At 3% it is roughly 3.3% of every promoted sale once GST is added.

### eBay connection

Sign in once through Settings → eBay. The callback runs over HTTPS on port 8771 with a self-signed
certificate, because eBay redirects to `https://` whatever you register; the app itself stays on HTTP
since the desktop window cannot click through a certificate warning.

### EB Games is different

EB Games preorder sync stores **no credentials at all**. It attaches to a dedicated Chrome profile
over CDP on port 9223; you sign in once and the session lives in that profile. Because of that it
only works on the desktop — it can't run from a server. It also cannot run headless: Cloudflare
detects `--headless=new` and parks on a challenge page forever. Use `background: true` instead,
which launches a real window off-screen.

### Kmart product names are truncated at source

Kmart cuts product names at 50 characters, and not just in email — `getOrderByHash` returns the same
49-character string behind the login, and the catalogue has no entry at all for a delisted pre-order.
So for those items no Kmart surface holds the full name and no amount of scraping recovers it.
`data/kmart_product_names.json` holds the names supplied by hand, re-appliable with
`database.apply_product_names()`. They are written to `product_cache`, which `kmart_lookup` consults
before any live lookup, so a future order of the same SKU arrives correctly named.

---

## Your data

| File | Contents |
|---|---|
| `orders.db` | The whole ledger — orders, inventory, batches, sales, presales, expenses, preorders |
| `config.json` | Credentials and settings |
| `chrome_ebgames/` | The EB World browser session |
| `product-images/` | Cached thumbnails, re-fetchable from source |
| `data/kmart_product_names.json` | Hand-supplied names that cannot be re-derived — committed on purpose |

Everything except the last is gitignored. Emails themselves are never stored — only the order data
extracted from them.

**Moving between machines:** `db_sync.py` syncs the SQLite file through Supabase Storage (or a plain
folder), with checksum verification, conflict detection and rolling backups. Pull before you work,
push when you're done. See `SYNC.md`.

**Before anything destructive,** take a copy of `orders.db`. The repo root accumulates
`orders.db.bak-*` files from exactly that habit; they are gitignored and safe to delete once you are
confident.

---

## Development

```bash
python -m pytest -q
```

1,284 tests. Parsers are fixture-driven — every retailer has real `.eml` samples under
`tests/fixtures/emails/`, scrubbed of personal details before being committed, and the eBay order
fixtures under `tests/fixtures/ebay/` are scrubbed API payloads.

A note on those fixtures: they must match what the API actually sends, not what seems reasonable.
`cancelled.json` once carried `cancelState: "COMPLETED"`, which eBay never sends — the real value is
`CANCELED`, and `COMPLETED` is a `cancelRequestState` one level down. The fixture agreed with the bug,
so the suite passed while five refunded orders were being queued as live sales.

Adding a retailer means writing a parser class in `retailer_parsers.py`, registering it (order
matters — the generic Shopify parser is deliberately last so store-specific parsers win), adding the
sender domain to `config.json`, and dropping a scrubbed fixture in with tests.

**The server is never asked about the sender.** The mailbox is searched by date, every message's
FROM and SUBJECT headers are fetched in batches, and the parsers decide locally which messages are
theirs — the body is downloaded only once one has been recognised.

That is not the obvious design, and the reason is iCloud Hide My Email. It does not forward from the
retailer's address; it mints one per sender and folds the original into the local part with the dots
turned into underscores, so `noreply_bigw@bigw.com.au` arrives as
`noreply_bigw_at_bigw_com_au_<hash>@icloud.com`. Gmail tokenises rather than substring-matching, and
matches *neither* spelling against that — measured on a real mailbox, `FROM "bigw.com.au"` returned
226 messages, every one a newsletter sent direct from the retailer, and none of the 11 actual orders
sitting in the same inbox. Only the display name matched, and display names are not something the
config knows. No server-side sender clause can be relied on, so none is used.

`sender_variants()` still adds the underscore spelling to each configured domain for `matches()`,
which is what recognises the relayed message once its headers are in hand.

**An email is remembered by its own Message-ID, not its place in the inbox.** It used to be keyed on
the IMAP sequence number, which is not permanent: archiving or deleting any earlier email moves every
later one down, so the next scan met emails it had already applied under new names and applied them
again -- harmless for a dispatch, but a refund was added to its order twice. Each inbox also numbers
its mail separately, so an email in one could be skipped because a different email sat at the same
position in the other. A ledger built before the change needs its emails carried over to their new
names once, with the app closed: `python migrate_email_keys.py` reports what it would do, and
`--apply` does it. Run it on any machine whose `orders.db` predates the change.

**The Fetcher and the scan make the same decision.** Every email is first turned into a plan --
`EmailChecker._plan` -- saying what it means for the ledger: a new or updated order, a courier's notice
updating the order its parcel belongs to, a membership or supplies booked as an expense, a personal
store kept out. The scan carries the plan out at once; the Fetcher shows it, and carries it out when
ticked. It used to save the email's raw order instead, so a courier's "delivered" notice could become
an order of its own and a membership could go into stock.

Bodies are pulled in batches, and on Gmail the window skips the Promotions category first. About half
of everything in a window is the retailers' own marketing, and their parsers claim it — those really
are from BIG W — so the body has to be read before it can be ruled out. Batching turned a real
three-day fetch from 224s into 31s (it is the round trip that costs, not the bytes), and letting
Gmail leave out what it has already filed as marketing took it to 13s, with all 11 orders still
found. That last one is Gmail's judgement rather than ours, so `imap.skip_promotions: false` turns it
off, and a server without the extension, a rejected query or an empty answer all fall back to the
plain date search — a filter that fails must not read as "no orders".

A retailer's markup is not a contract, and BIG W has two live item layouts — an older table row with
the product code in its first cell, and a current one that stacks everything into a single cell and
keeps the code only in the product URL. Both readers run and the fuller result wins. Replacing one
with the other only changes which orders import as a total with no line items, which is worse than a
failure because it looks like a success.

`docs/superpowers/` holds the design specs and implementation plans for the larger features.

### Layout

| Path | |
|---|---|
| `app.py` | Flask server, routes, scheduler, `TRACKING_ENABLED` |
| `database.py` | All SQLite access — ledger, FIFO lots, presales, review queue |
| `retailer_parsers.py` | The parser registry |
| `email_parser.py` | IMAP fetching and dispatch |
| `ebay_sync.py` | Sold-order sync, matching, bundles, reversals |
| `ebay_fees.py` | The AU fee model — fallback when eBay reports no fee |
| `ebay_api.py`, `ebay_listing.py`, `listing_ai.py` | eBay OAuth, Browse, listing and AI descriptions |
| `kmart_order.py`, `kmart_lookup.py`, `kmart_catalog.py` | Kmart order status and product names |
| `ebgames_account.py` | EB Games preorders over CDP |
| `tracking_providers.py`, `courier_tracker.py` | Courier polling (shelved) |
| `product_images.py`, `product_matcher.py`, `inventory_dedupe.py` | Thumbnails and product identity |
| `bot_message.py` | Cook-report parsing |
| `db_sync.py` | Cross-machine sync |
| `templates/`, `static/` | Desktop UI — five sections, the Today queue, vanilla JS, four themes |
| `cloud/` | FastAPI backend |
| `web/` | Next.js dashboard |

### Themes

Four: **Money & Ink** (default), **Daylight**, **Midnight**, and **Holo**. A theme is declared in
four places — the CSS block, the `THEMES` list in `app.js`, `_VALID_THEMES` in `app.py`, and a swatch
in the settings picker. Miss one and the theme either cannot be chosen or cannot be saved; a test
holds all four together.

Holo spends its iridescence only on identity — the wordmark and one 3px rule under the hero figure —
which is what leaves mint, amber and grey free to mean margin, fee and cost wherever they appear. An
accent that also encodes data has no scarcity left to signal with.
