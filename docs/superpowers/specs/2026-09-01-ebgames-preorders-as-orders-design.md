# EB Games pre-orders as orders

**Date:** 2026-09-01
**Status:** approved, not yet implemented
**Supersedes part of:** `2026-07-21-ebgames-preorder-sync-design.md` (sync itself is unchanged)

## Problem

EB Games pre-orders live in their own Pre-orders tab, isolated from everything
else. Three consequences:

1. They aren't visible where the rest of the pipeline is, in Orders.
2. They never reach Presales. That logic is order-driven — `get_presale_candidates`
   reads the `orders` table — so a pre-order sitting in `preorders` can never be
   presold, even though a pre-order is exactly the thing you most want to presell.
3. Settling one is manual and partial: marking it arrived lands stock, but the
   outstanding balance and any linked presales are separate steps.

Today there are 6 open EB Games pre-orders: **$2,651.35 committed, $476.00 paid
in deposits, $2,175.35 outstanding.**

## Approach

Represent each EB Games pre-order **twice, by design**: as an `orders` row (so it
appears in Orders and flows through the existing pipeline) and as its existing
`preorders` row (which stays the money ledger — deposit vs balance, and the
incremental payment history the `preorder_payments` feature depends on). The two
are linked by the `preorders.order_id` column that already exists.

The alternative — moving deposit tracking onto `orders` — was rejected: it is a
schema migration on financial data and it breaks incremental pay-offs, for no
gain that the link doesn't already provide.

## Design

### 1. Sync writes an order

`sync_ebgames_preorders` keeps its current contract (add-and-update only, never
marks arrived, never writes inventory, never deletes). It additionally ensures a
linked order exists for each pre-order:

| order field | value |
|---|---|
| `merchant` | `EB Games` |
| `order_number` | the pre-order's order number |
| `status` | `preorder` — a new status value |
| `item_description` | `product_name` |
| `quantity` | `quantity` |
| `amount` | `quantity × unit_cost` — the **full** commitment, not the deposit |

The release date is deliberately **not** written to the order. `expected_arrival`
is the user's own override — `resolve_expected_arrival` reports it as the
`manual` source and ranks it above everything — so filling it from sync would
outrank a courier ETA and silently overwrite a date the user had set by hand.
Nothing is needed: that function already has a `preorder` source which reads
`preorders.expected_date` by `order_number`, so the street date flows through on
its own and stays correctly labelled.

**Idempotency is the hard requirement.** Sync runs repeatedly, and a pre-order
that already has a live `order_id` must be updated, never duplicated. This reuses
the guard added after the spam-click incident: `_preorder_to_order` returns an
existing linked order instead of inserting. Sync must not be able to reintroduce
the 6×-stock failure.

Updates flow one way — pre-order → order — for the `_EBGAMES_SYNC_FIELDS` set
only, so a re-parse cannot rewrite fields the user has edited on the order.

### 2. Orders shows it as its own section

`preorder` joins the status vocabulary and the Orders filter pills, labelled
**"EB Games Pre-order"** rather than Confirmed.

Known limitation, accepted: `status` is merchant-agnostic, so if another retailer
ever gains pre-orders this label will be wrong for them. The honest alternative
is "Pre-order" plus the existing merchant badge. Revisit when a second retailer
appears; do not generalise pre-emptively.

### 3. Presales needs no new code

`get_presale_candidates` already reads orders, already computes the
40-business-day window, and `_PRESALE_EXCLUDED_ORDER_STATUS` is only
`delivered`/`cancelled`/`refunded`. Combined with the existing `preorder`
arrival source (above), a `preorder` row appears in Presales by itself once its
street date falls inside the window — matched on `order_number`, which is why
sync must keep writing that field.

This is the payoff of representing pre-orders as orders, and it is why the
display-only option was rejected: it would have needed a parallel presale path.

### 4. Delivery settles everything at once

Marking the order delivered does three things:

1. Settles the balance: `preorders.amount_paid` → `quantity × unit_cost`.
2. Lands the stock at **full unit cost** so FIFO and margin are right (the
   existing `_auto_add_inventory` path already derives this from
   `amount / quantity`, which is why `amount` is the full commitment).
3. Fulfils any linked presales — sale recorded, cost basis consumed.

Steps 1 and 2 share the order's transaction, so stock and balance move together
or not at all. Step 3 cannot join them: `mark_presale_arrived` opens its own
connection by design, precisely so that *it* is atomic — it runs landing the
stock and recording the sale as one unit, which is the failure that actually
costs money (stock with no sale, or a sale with no cost basis).

So the honest guarantee is: each step is atomic, and they run in an order where
an interruption is recoverable. If the process dies between steps 2 and 3 the
goods are in stock and paid for, with a presale still showing open — visible,
and fixed by pressing Fulfil. The reverse order would leave a sale with no cost
basis, which is not recoverable by hand. Do not "improve" this by fulfilling
presales first.

### 5. Money: deposits are cash, not expense

Deposits are recorded as **cash out**, not as a P&L expense.

This distinction is the whole point. Expensing a deposit *and* costing the goods
at full unit price on arrival counts the same money twice — once as an expense,
once inside COGS. `get_stats` ignores pre-orders today, which is correct: cost
reaches profit only through FIFO when a unit sells.

So: `get_preorder_stats` continues to report deposits paid and balance
outstanding as a cash/commitment view ($476.00 and $2,175.35 today), and neither
figure touches margin.

## Testing

- **Sync idempotency** — repeated syncs produce exactly one order per pre-order,
  and never a second FIFO lot. Directly guards the regression that caused 144
  units from a 24-unit pre-order.
- **Presale window** — a pre-order outside 40 business days is absent from
  candidates; inside, it appears. Boundary tested, not just the happy path.
- **Delivery** — balance settled, stock landed at full unit cost, linked presales
  fulfilled.
- **Atomicity** — a failure partway through delivery leaves nothing applied.
- **Accounting** — a paid deposit does not change reported profit.

## Out of scope

- Generalising pre-orders to other retailers.
- Moving deposit tracking onto `orders`.
- Changing how sync scrapes EB World; that spec stands unchanged.
