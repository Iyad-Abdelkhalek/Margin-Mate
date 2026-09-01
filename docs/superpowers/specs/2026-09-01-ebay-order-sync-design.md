# Automatic eBay order sync

**Date:** 2026-09-01
**Status:** approved, not yet implemented

## Problem

Every eBay sale is entered by hand — 22 of them so far. The data to fill them in
already sits in eBay's Fulfillment API, and Margin Mate is already authorised to
read it.

## What already exists

Findings from reading the integration, which shape this materially:

- **`sell.fulfillment.readonly` is already granted.** It is in `_SCOPE`
  (`ebay_api.py`), so no new consent flow is needed. Two gaps: `_ensure_ebay_token`
  returns early when `token_expiry` is empty (never refreshing), and a *failed*
  refresh raises into a 500 rather than surfacing a reconnect state.
- **`/api/ebay/sync` already exists and is wrong.** It maps orders where the user
  is the **seller** through `map_order` into the `orders` (purchases) table, so
  sales would be recorded as things bought. It filters on `creationdate` and keeps
  no cursor. **Verified it never ran against live data: 0 eBay rows in `orders`.**
  It is deleted, along with `map_order`.
- **The fee model exists only in JavaScript.** `static/js/app.js` is the sole
  implementation; `tests/test_ebay_fee_promo.py` asserts against its source text.
  There is no callable Python fee calculator.
- **The review queue is email-shaped.** `parse_failures` is keyed on
  `email_uid / email_subject / email_from / email_received_date`.
- **"Presale" means two things.** `sales.status='presale'` is a sale awaiting
  fulfilment; the `presales` table is for goods that do not exist yet and is keyed
  to a **purchase** `order_id` that an eBay sale has no equivalent of.

## Decisions

| Question | Decision |
|---|---|
| Fees | Take eBay's actual figures when the payload has them; fall back to our model. The fallback is ported to Python (`ebay_fees.py`) with a test pinning it to the JS constants. |
| Existing `/api/ebay/sync` | Delete it and `map_order`. No data cleanup needed. |
| Unshipped orders | `sales.status='presale'` with `provisional=1`. Not the `presales` table — that models goods that don't exist yet and needs a purchase order. |
| Review queue | New `review_items` table, not an extension of `parse_failures`. |

### Why the fee model is ported rather than shared

The JS engine runs on every keystroke in the sale modal; routing that through the
server would add a round trip per character. So there will be two
implementations — the risk being drift, which is exactly how the Sales-card fee
bug happened (the card omitted fees while every other figure netted them). The
mitigation is a test that reads the constants out of `app.js` and asserts the
Python module agrees, so a change to one that isn't mirrored fails the suite.

The Python model is only reached when eBay does not supply fees, so in practice
it is the minority path — but it must still be right, because that is when it
silently becomes the number of record.

## Schema

```sql
ALTER TABLE sales ADD COLUMN source TEXT DEFAULT 'manual';   -- manual | ebay
ALTER TABLE sales ADD COLUMN ebay_order_id TEXT;
ALTER TABLE sales ADD COLUMN ebay_line_item_id TEXT;
ALTER TABLE sales ADD COLUMN ebay_listing_id TEXT;
ALTER TABLE sales ADD COLUMN buyer_state TEXT;
ALTER TABLE sales ADD COLUMN buyer_postcode TEXT;
ALTER TABLE sales ADD COLUMN fees_estimated INTEGER DEFAULT 0;
ALTER TABLE sales ADD COLUMN provisional INTEGER DEFAULT 0;
ALTER TABLE sales ADD COLUMN tracking_number TEXT;
ALTER TABLE sales ADD COLUMN carrier TEXT;

-- Partial index: manual sales have NULL here and must stay unconstrained,
-- and SQLite treats every NULL as distinct anyway.
CREATE UNIQUE INDEX ux_sales_ebay_line ON sales(ebay_order_id, ebay_line_item_id)
  WHERE ebay_order_id IS NOT NULL;

CREATE TABLE ebay_sync_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  cursor_modified_at TEXT,   -- lastmodifieddate watermark
  last_run_at TEXT,
  last_success_at TEXT,
  last_error TEXT
);

CREATE TABLE review_items (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,      -- 'ebay'
  ref TEXT NOT NULL,         -- "<orderId>:<lineItemId>"
  title TEXT,
  sku TEXT,
  listing_id TEXT,
  quantity INTEGER,
  sale_price REAL,
  payload TEXT,              -- the line item JSON, so it can be actioned later
  reason TEXT NOT NULL,
  status TEXT DEFAULT 'open',
  created_at TEXT
);
CREATE UNIQUE INDEX ux_review_items_ref ON review_items(source, ref);
```

Config lives in the existing `config.json["ebay"]` block: `sync_auto` (bool),
`sync_interval_minutes` (default 15). No new files or env vars.

## Behaviour

### Auth

Reuses the existing OAuth flow untouched. `_ensure_ebay_token` gains: refresh when
`token_expiry` is missing or within 5 minutes of expiry, and on refresh failure
record the reason and expose `needs_reconnect` rather than raising. The UI shows
"Reconnect eBay" in that state. Tokens stay in `config.json`.

### Sync

`getOrders` with `filter=lastmodifieddate:[<cursor>..]`, paginated. The cursor is
the highest `lastModifiedDate` seen in a **successful** run, persisted only on
success, and rewound by 2 minutes to cover clock skew and same-timestamp writes.
First run with no cursor reads back 30 days.

Rate limits: on HTTP 429 or 5xx, exponential backoff (1s, 2s, 4s, 8s, 16s) with
at most 5 attempts, then abort **without** advancing the cursor, so nothing is
skipped.

Idempotency: `(ebay_order_id, ebay_line_item_id)` is unique. Re-syncing updates.

Runs from a scheduled job (default every 15 min, configurable, off by default
until eBay is connected) and from a manual "Sync now".

### Mapping a line item to a sale

One `sales` row **per line item**, so a multi-line order maps to several sales and
each gets its own cost basis.

Captured: sale price, quantity, buyer-paid shipping, sale date, buyer
state/postcode, order id, line item id, SKU, listing id.

**Fees** — prefer eBay's own figures from the payload; when absent, compute with
`ebay_fees.py` and set `fees_estimated=1` so the UI can say the figure is ours.
Order-level fees are apportioned across line items by line total.

**Matching to inventory**, in order: SKU → listing id → exact title. Anything
less confident goes to `review_items` with the payload attached. **Never guess**:
a wrong match consumes the wrong cost batch, which corrupts both that sale's
profit and the remaining stock's cost basis.

On a confident match, FIFO batches are consumed exactly as a manual sale does, via
the existing `record_sale` path rather than a parallel one.

### Unshipped orders

No shipment or tracking → the sale is created with `status='presale'` and
`provisional=1`, and **`shipping_cost` stays NULL, not 0**. Zero would read as
"free postage" and quietly inflate profit; NULL means "not yet known".

Provisional sales are excluded from firm profit figures and badged in the UI. When
a later sync sees fulfilment, the sale flips to `completed`, tracking and carrier
are attached, and `provisional` clears — leaving the user to fill in the actual
outbound shipping cost.

### Cancellations and refunds

A cancelled or refunded order reverses its sale and returns the units to the lots
they came from.

Today that is impossible. `delete_sale` restores `inventory.quantity` but does
**not** return units to the FIFO lots, because nothing records which lots a sale
consumed — `sales` keeps only a blended `cost_price`. Every deleted sale therefore
leaves `quantity` and the lots permanently out of step; it has already done so
twice in this ledger.

Working around it was considered and rejected. A manual delete desyncs one item
and a human notices; sync cancels automatically, repeatedly, unattended. So this
adds the missing record:

```sql
CREATE TABLE sale_lot_consumption (
  id INTEGER PRIMARY KEY,
  sale_id INTEGER NOT NULL,
  batch_id INTEGER NOT NULL,
  quantity INTEGER NOT NULL,
  cost_per_unit REAL NOT NULL,
  created_at TEXT
);
CREATE INDEX ix_slc_sale ON sale_lot_consumption(sale_id);
```

`_consume_fifo_batches` returns what it took, `record_sale` writes those rows, and
reversal restores each lot exactly and rebuilds the inventory row from its lots.
`delete_sale` uses the same path, so manual deletes stop drifting too.

**Sales recorded before this table exists have no rows in it.** Their history
cannot be reconstructed — the lots they drew from are unknowable after the fact.
Reversing one falls back to today's behaviour (restore `quantity` only) and says
so, rather than inventing a lot. This is a deliberate limit, not an oversight.

## Testing

Fixture-driven, mirroring the email parsers: scrubbed eBay order JSON committed
under `tests/fixtures/ebay/`, covering single-item shipped, multi-line unshipped,
partial shipment, cancellation, refund, and promoted-listing fees. The eBay client
is mocked; no live calls.

Beyond the happy paths, tests pin: idempotency (re-sync updates, never
duplicates), the cursor not advancing on failure, `shipping_cost` staying NULL
rather than 0 for unshipped, provisional sales not counting toward firm profit,
and Python/JS fee parity.

## Out of scope

- Syncing eBay *purchases* (things bought on eBay).
- Auto-pulling actual outbound postage cost from a carrier.
- Repairing the stock drift that past deletes already caused. The consumption
  ledger makes future reversals exact; it cannot recover what was never recorded.
