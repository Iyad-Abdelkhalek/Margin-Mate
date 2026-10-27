import os
import re
import sqlite3
import json
import logging
import sys
import logging
from datetime import datetime, timezone, timedelta, date

import paths


def _now():
    return datetime.now(timezone.utc).isoformat()


def _today():
    return datetime.now(timezone.utc).date().isoformat()

DB_PATH = os.path.join(paths.get_data_dir(), "orders.db")


logger = logging.getLogger("margin_mate.database")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    c = conn.cursor()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            merchant TEXT NOT NULL,
            order_number TEXT,
            status TEXT DEFAULT 'confirmed',
            item_description TEXT,
            amount REAL,
            currency TEXT DEFAULT 'AUD',
            order_date TEXT,
            shipped_date TEXT,
            tracking_number TEXT,
            tracking_url TEXT,
            carrier TEXT,
            email_subject TEXT,
            email_from TEXT,
            email_received_date TEXT,
            email_uid TEXT UNIQUE,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS inventory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_name TEXT NOT NULL,
            sku TEXT,
            category TEXT,
            quantity INTEGER DEFAULT 0,
            cost_price REAL DEFAULT 0,
            sale_price REAL DEFAULT 0,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_id INTEGER,
            product_name TEXT,
            quantity_sold INTEGER DEFAULT 1,
            sale_price REAL,
            cost_price REAL,
            sale_date TEXT,
            order_ref TEXT,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id)
        );

        CREATE TABLE IF NOT EXISTS preorders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_name TEXT NOT NULL,
            supplier TEXT,
            order_number TEXT,
            quantity INTEGER DEFAULT 1,
            unit_cost REAL DEFAULT 0,
            amount_paid REAL DEFAULT 0,
            expected_date TEXT,
            status TEXT DEFAULT 'pending',
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            description TEXT NOT NULL,
            amount REAL DEFAULT 0,
            category TEXT DEFAULT 'Other',
            expense_date TEXT,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS inventory_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_id INTEGER NOT NULL,
            quantity_remaining INTEGER NOT NULL,
            cost_per_unit REAL NOT NULL DEFAULT 0,
            received_at TEXT NOT NULL,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id)
        );
    """)
    # Migrate: add columns to sales if this is an existing install
    for col_def in (
        "status TEXT DEFAULT 'completed'",
        "platform TEXT",
        "preorder_id INTEGER",
        "shipping_cost REAL DEFAULT 0",
        # Marketplace commission (eBay et al). Recorded per sale and deducted
        # from profit — without it an eBay sale overstates profit by ~13%.
        "fees REAL DEFAULT 0",
        # Postage the BUYER paid, which is revenue — the opposite of
        # shipping_cost above, which is what posting it cost us. eBay reports it
        # per line and it is often the difference between a thin margin and a
        # loss on a small item: a $1.50 card with $1.20 postage is nearly half
        # its takings. Without it that money simply vanished from the ledger.
        "shipping_charged REAL DEFAULT 0",
        # JSON object of eBay-synced fields the user explicitly corrected. A
        # later order sync must not silently replace an intentional edit.
        "sync_overrides TEXT DEFAULT '{}'",
    ):
        try:
            conn.execute(f"ALTER TABLE sales ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    # Migrate: add order_number column to preorders if this is an existing install
    try:
        conn.execute("ALTER TABLE preorders ADD COLUMN order_number TEXT")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # column already exists

    # An arrived pre-order becomes a real order; this links the two so the
    # pre-order can drop out of the Pre-orders list without losing its history.
    try:
        conn.execute("ALTER TABLE preorders ADD COLUMN order_id INTEGER")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    # Anything that arrived before this existed has no order behind it and
    # would vanish from both tabs, so give it one. add_stock=False: those goods
    # already went into inventory the old way, and writing them again would
    # double the stock. Runs on every start rather than only alongside the
    # column, so an arrival that failed to link is repaired rather than stuck —
    # idempotent, since linking is what takes a row out of the query.
    for row in conn.execute(
            "SELECT * FROM preorders WHERE status = 'arrived' AND order_id IS NULL"
    ).fetchall():
        oid = _preorder_to_order(conn, dict(row), add_stock=False)
        if oid:
            conn.execute("UPDATE preorders SET order_id = ? WHERE id = ?", (oid, row["id"]))
    conn.commit()

    # Migrate: add arrived_at column to preorders
    try:
        conn.execute("ALTER TABLE preorders ADD COLUMN arrived_at TEXT")
        conn.commit()
        # Backfill arrived preorders using updated_at as best estimate
        conn.execute(
            "UPDATE preorders SET arrived_at = updated_at WHERE status = 'arrived' AND arrived_at IS NULL"
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass  # column already exists

    # Migrate: add quantity column to orders
    try:
        conn.execute("ALTER TABLE orders ADD COLUMN quantity INTEGER DEFAULT 1")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # column already exists

    # Migrate: add retailer and order_number columns to inventory
    for col_def in ("retailer TEXT", "order_number TEXT"):
        try:
            conn.execute(f"ALTER TABLE inventory ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    # Migrate: add is_demo flag for taggable sample data (0c-a)
    for tbl in ("orders", "inventory", "sales", "preorders", "expenses", "inventory_batches"):
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN is_demo INTEGER DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    # Phase 1 parser registry: line items + manual-review queue + richer order fields
    c.executescript("""
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            sku TEXT,
            quantity INTEGER DEFAULT 1,
            unit_price REAL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES orders(id)
        );

        CREATE TABLE IF NOT EXISTS parse_failures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email_uid TEXT UNIQUE,
            merchant_guess TEXT,
            email_subject TEXT,
            email_from TEXT,
            email_received_date TEXT,
            reasons TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    for col_def in ("delivery_method TEXT", "estimated_delivery TEXT", "pickup_location TEXT"):
        try:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists
    # Orders the ledger keeps out on purpose: all expenses (a mailer order) or
    # personal (hot sauce). Remembered so the dispatch and delivery emails that
    # follow do not open them again as empty orders.
    c.execute("""CREATE TABLE IF NOT EXISTS skipped_orders (
        merchant TEXT NOT NULL,
        order_number TEXT NOT NULL,
        reason TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (merchant, order_number))""")
    # Every email applied to an order, not just the latest. orders.email_uid only
    # remembers the last one, so a re-scan re-applied the earlier ones -- harmless
    # while a cancellation just set a status, double-counting once it subtracts
    # cancelled units.
    c.execute("""CREATE TABLE IF NOT EXISTS order_emails (
        email_uid TEXT PRIMARY KEY,
        order_id INTEGER,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    # Cancellations are per line and refunds per dollar, not per order: one
    # cancelled line out of three must leave the other two to arrive, and a
    # partial refund must not read as the whole order coming back.
    for tbl, col_def in (("order_items", "quantity_cancelled INTEGER DEFAULT 0"),
                         ("orders", "amount_refunded REAL"),
                         # A retailer's own handle on the order for status
                         # lookups -- Kmart's guest-tracking hash.
                         ("orders", "track_ref TEXT"),
                         # The address the order was placed with -- what a
                         # courier asks for as proof (GoPeople: "your delivery
                         # email or your mobile's last 4").
                         ("orders", "contact_email TEXT"),
                         # When the goods actually arrived -- the courier's
                         # delivered event, the delivered email, the pickup. Stock
                         # lots are dated by it, so FIFO sells what came first.
                         ("orders", "delivered_at TEXT")):
        try:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    # eBay listing pipeline (Phase: automated listing)
    c.executescript("""
        CREATE TABLE IF NOT EXISTS ebay_listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku TEXT UNIQUE NOT NULL,
            inventory_id INTEGER,
            title TEXT,
            description TEXT,
            condition TEXT DEFAULT 'NEW',
            category_id TEXT,
            price REAL,
            quantity INTEGER DEFAULT 1,
            currency TEXT DEFAULT 'AUD',
            marketplace TEXT DEFAULT 'EBAY_AU',
            image_urls TEXT DEFAULT '[]',
            aspects TEXT DEFAULT '{}',
            template_id INTEGER,
            fulfillment_policy_id TEXT,
            payment_policy_id TEXT,
            return_policy_id TEXT,
            offer_id TEXT,
            ebay_listing_id TEXT,
            status TEXT DEFAULT 'draft',
            error TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS tracking_snapshots (
            order_id INTEGER PRIMARY KEY,
            tracking_number TEXT,
            carrier TEXT,
            status TEXT,
            last_location TEXT,
            estimated_delivery TEXT,
            events TEXT DEFAULT '[]',
            checked_at TEXT,
            FOREIGN KEY (order_id) REFERENCES orders(id)
        );

        CREATE TABLE IF NOT EXISTS product_cache (
            retailer TEXT NOT NULL,
            sku TEXT NOT NULL,
            product_name TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (retailer, sku)
        );

        CREATE TABLE IF NOT EXISTS listing_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            category_id TEXT,
            condition TEXT DEFAULT 'NEW',
            aspects TEXT DEFAULT '{}',
            description_template TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    _seed_listing_templates(conn)

    # Backfill inventory_batches for existing inventory items that predate this feature
    conn.execute("""
        INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, received_at)
        SELECT id, quantity, cost_price,
               COALESCE(updated_at, created_at, CURRENT_TIMESTAMP)
        FROM inventory
        WHERE quantity > 0
          AND id NOT IN (SELECT DISTINCT inventory_id FROM inventory_batches)
    """)

    # Migrate: tie each FIFO lot back to the order that produced it, so editing
    # a delivered order can correct the stock it created. quantity_received is
    # the lot's original size — comparing it to quantity_remaining is how we
    # detect that units have already been sold and must not be rewritten.
    for col_def in ("order_id INTEGER", "quantity_received INTEGER"):
        try:
            conn.execute(f"ALTER TABLE inventory_batches ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists
    conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_batches_order "
                 "ON inventory_batches(order_id)")
    # Existing lots predate the column: assume nothing has been sold from them.
    conn.execute("UPDATE inventory_batches SET quantity_received = quantity_remaining "
                 "WHERE quantity_received IS NULL")

    # Presales: a release date on the stock itself, plus where it sits in the
    # presale lifecycle. An item leaves the Presales view when the goods
    # actually move (received/shipped) — being presold isn't enough, since a
    # presold item still needs watching until it arrives.
    for col_def in ("release_date TEXT", "presale_status TEXT", "retailer_presale TEXT"):
        try:
            conn.execute(f"ALTER TABLE inventory ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists
    conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_release ON inventory(release_date)")

    # When the goods are expected to land. Presales are driven off orders, and
    # this is the user's own answer for the orders where no email or courier
    # supplied one — it always wins over a parsed or estimated date.
    try:
        conn.execute("ALTER TABLE orders ADD COLUMN expected_arrival TEXT")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    c.executescript("""
        -- One row per presale commitment, so a single release can be presold to
        -- several customers without overwriting the last.
        CREATE TABLE IF NOT EXISTS presales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_id INTEGER,
            order_id INTEGER,
            customer TEXT,
            product_name TEXT,
            quantity INTEGER DEFAULT 1,
            release_date TEXT,
            retailer TEXT,
            payment_type TEXT DEFAULT 'deposit',   -- deposit | full
            deposit_amount REAL DEFAULT 0,
            cost_price REAL DEFAULT 0,
            sale_price REAL DEFAULT 0,
            expected_dispatch TEXT,
            status TEXT DEFAULT 'presold',         -- presold | arrived | cancelled
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id)
        );
        -- Where each product's picture lives, taken from the retailer's own
        -- confirmation email. `file` is filled in on first use; source_url is
        -- kept so a lost file can be re-fetched.
        CREATE TABLE IF NOT EXISTS product_images (
            key TEXT PRIMARY KEY,
            product_name TEXT,
            retailer TEXT,
            sku TEXT,
            source_url TEXT,
            file TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS ix_presales_status ON presales(status);
        CREATE INDEX IF NOT EXISTS ix_presales_order ON presales(order_id);
    """)

    # Where a product's picture came from (its order email, or a web search
    # when the email had none) and when it was last looked for, so a product
    # nobody sells a photo of isn't searched for on every render.
    for col_def in ("source TEXT", "searched_at TEXT"):
        try:
            conn.execute(f"ALTER TABLE product_images ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass

    # Where it sold and what that cost, so arrival can write a real sale rather
    # than a bare price; sale_id/arrived_at record what fulfilment produced.
    for col_def in ("platform TEXT", "fees REAL DEFAULT 0", "shipping_cost REAL DEFAULT 0",
                    "sale_id INTEGER", "arrived_at TEXT", "bundle_id TEXT",
                    # Postage the buyer paid: revenue, not the cost of posting.
                    "shipping_charged REAL DEFAULT 0",
                    # When the BUYER bought it. created_at is when the match was
                    # made, which for a synced sale can be weeks later, so it
                    # cannot stand in for the sale's own date.
                    "sold_date TEXT"):
        try:
            conn.execute(f"ALTER TABLE presales ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass

    c.executescript("""

        -- Bot/cook service income: a separate revenue stream from item resale,
        -- kept in its own table so the dashboard can show the two distinctly
        -- rather than blending a service fee into product margin.
        CREATE TABLE IF NOT EXISTS bot_income (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client TEXT NOT NULL,
            drop_name TEXT,
            income_date TEXT,
            fee REAL DEFAULT 0,
            checkouts INTEGER DEFAULT 1,
            status TEXT DEFAULT 'unpaid',      -- paid | unpaid
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS ix_bot_income_date ON bot_income(income_date);
    """)

    # ── eBay order sync ───────────────────────────────────────────────────────
    # Identity and provenance on a synced sale. fees_estimated marks a fee our
    # own model produced rather than one eBay reported; provisional marks a sale
    # whose postage is not yet known, so it must not read as settled margin.
    for col_def in ("source TEXT DEFAULT 'manual'", "ebay_order_id TEXT",
                    "ebay_line_item_id TEXT", "ebay_listing_id TEXT",
                    "buyer_state TEXT", "buyer_postcode TEXT",
                    "fees_estimated INTEGER DEFAULT 0",
                    "provisional INTEGER DEFAULT 0",
                    "tracking_number TEXT", "carrier TEXT",
                    # 'ebay_label' when the postage came from a label bought
                    # through eBay, so a later sync may correct it (a voided
                    # label) while postage the seller typed is never touched.
                    "postage_source TEXT"):
        try:
            conn.execute(f"ALTER TABLE sales ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    # Partial index: a manual sale leaves both ids NULL and must stay
    # unconstrained, and SQLite treats every NULL as distinct in any case.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_sales_ebay_line "
                 "ON sales(ebay_order_id, ebay_line_item_id) "
                 "WHERE ebay_order_id IS NOT NULL")

    conn.execute("""CREATE TABLE IF NOT EXISTS ebay_sync_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        cursor_modified_at TEXT, last_run_at TEXT,
        last_success_at TEXT, last_error TEXT
    )""")
    conn.execute("INSERT OR IGNORE INTO ebay_sync_state (id) VALUES (1)")
    # What eBay's postage labels cost per order, kept even for an order with no
    # sale yet: the matching screen offers it for a line still waiting there.
    conn.execute("""CREATE TABLE IF NOT EXISTS ebay_label_postage (
        order_id TEXT PRIMARY KEY, amount REAL, updated_at TEXT
    )""")
    for col_def in ("labels_checked_at TEXT", "labels_error TEXT"):
        try:
            conn.execute(f"ALTER TABLE ebay_sync_state ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    # A line we will not guess at. Keeping the payload means it can be actioned
    # later without re-fetching the order.
    # A decision the user made about an eBay listing, so the next sync matches it
    # without asking again. Keyed on the listing id where eBay gives one and the
    # title otherwise -- titles are what these listings actually have.
    conn.execute("""CREATE TABLE IF NOT EXISTS ebay_match_map (
        id INTEGER PRIMARY KEY,
        match_key TEXT NOT NULL UNIQUE,
        inventory_id INTEGER,
        order_id INTEGER,
        ignored INTEGER DEFAULT 0,
        -- One sold eBay unit can be several of yours: a "5x ..." bundle
        -- listing reports quantity 1. Consuming 1 lot unit for 5 goods
        -- understates cost and leaves phantom stock behind.
        units_per_sale INTEGER DEFAULT 1,
        note TEXT,
        created_at TEXT
    )""")
    try:
        conn.execute("ALTER TABLE ebay_match_map ADD COLUMN units_per_sale INTEGER DEFAULT 1")
    except sqlite3.OperationalError:
        pass  # already migrated

    conn.execute("""CREATE TABLE IF NOT EXISTS review_items (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL, ref TEXT NOT NULL,
        title TEXT, sku TEXT, listing_id TEXT,
        quantity INTEGER, sale_price REAL,
        payload TEXT, reason TEXT NOT NULL,
        status TEXT DEFAULT 'open', created_at TEXT
    )""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_review_items_ref "
                 "ON review_items(source, ref)")
    conn.commit()

    # Foreign-currency orders: keep the original figure alongside the converted
    # one so the conversion is auditable and the source amount is never lost.
    for col_def in ("original_amount REAL", "original_currency TEXT", "fx_rate REAL",
                "fx_mid_rate REAL", "fx_margin_pct REAL"):
        try:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col_def}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

    c.executescript("""
        -- Historical ECB rates are immutable, so this is a permanent cache:
        -- one network call per (date, pair), ever.
        CREATE TABLE IF NOT EXISTS fx_rates (
            rate_date TEXT NOT NULL,
            base TEXT NOT NULL,
            quote TEXT NOT NULL,
            rate REAL NOT NULL,
            fetched_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (rate_date, base, quote)
        );
    """)

    # Product-name matching: a permanent decision cache plus a review queue for
    # anything the matcher wasn't confident enough to link on its own.
    c.executescript("""
        CREATE TABLE IF NOT EXISTS product_matches (
            source_name TEXT NOT NULL,      -- normalised retailer name
            retailer TEXT NOT NULL DEFAULT '',
            inventory_id INTEGER,           -- NULL = confirmed "no match"
            confidence REAL,
            decided_by TEXT,                -- exact | claude | user | no-candidates
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (source_name, retailer)
        );

        CREATE TABLE IF NOT EXISTS match_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_name TEXT NOT NULL,
            retailer TEXT,
            order_id INTEGER,
            candidates TEXT,                -- JSON shortlist shown to the user
            suggested_inventory_id INTEGER,
            confidence REAL,
            status TEXT DEFAULT 'pending',  -- pending | resolved | dismissed
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS ix_match_queue_status ON match_queue(status);

        -- Whether two inventory rows are the same product. Cached both ways
        -- (the key is the two normalised names sorted) so a rescan never
        -- re-asks about a pair already judged different.
        CREATE TABLE IF NOT EXISTS dedupe_verdicts (
            pair_key TEXT PRIMARY KEY,
            same INTEGER NOT NULL,
            confidence REAL,
            decided_by TEXT,                -- claude | user
            reason TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)

    # Reminders + subscriptions + the preorder payment ledger
    c.executescript("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            amount REAL DEFAULT 0,
            category TEXT DEFAULT 'Subscription',
            cycle TEXT DEFAULT 'monthly',      -- monthly | yearly | weekly | 30 days
            next_charge_date TEXT,
            active INTEGER DEFAULT 1,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        -- Individual payments against a preorder: a paper trail, not just a
        -- running total. preorders.amount_paid stays the denormalised sum.
        CREATE TABLE IF NOT EXISTS preorder_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            preorder_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            paid_date TEXT,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (preorder_id) REFERENCES preorders(id)
        );
        CREATE INDEX IF NOT EXISTS ix_preorder_payments_preorder
            ON preorder_payments(preorder_id);

        -- One row per alert actually delivered. The UNIQUE key is what stops the
        -- daily job re-sending the same reminder on every subsequent run.
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,               -- preorder_presell | subscription_due
            ref_id INTEGER NOT NULL,
            dedupe_key TEXT NOT NULL,         -- release date, or charge_date:days
            sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (kind, ref_id, dedupe_key)
        );
    """)

    c.execute("""CREATE TABLE IF NOT EXISTS sale_lot_consumption (
        id INTEGER PRIMARY KEY,
        sale_id INTEGER NOT NULL,
        batch_id INTEGER NOT NULL,
        quantity INTEGER NOT NULL,
        cost_per_unit REAL NOT NULL,
        created_at TEXT
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_slc_sale ON sale_lot_consumption(sale_id)")

    conn.commit()
    conn.close()


_DEFAULT_LISTING_TEMPLATES = [
    {
        "name": "TCG Sealed",
        "category_id": None,   # user picks via taxonomy suggestions
        "condition": "NEW",
        "aspects": {"Game": "Pokémon TCG", "Language": "English",
                    "Set": "", "Features": "Factory Sealed"},
        "description_template":
            "<p>{title}</p><p>Brand new, factory sealed. Stored smoke-free. "
            "Ships securely with tracking.</p>",
    },
    {
        "name": "TCG Single",
        "category_id": None,
        "condition": "USED_EXCELLENT",
        "aspects": {"Game": "Pokémon TCG", "Language": "English",
                    "Card Name": "", "Set": "", "Rarity": "", "Grade": ""},
        "description_template":
            "<p>{title}</p><p>Card pictured is the exact card you will receive. "
            "Shipped in a penny sleeve + toploader with tracking.</p>",
    },
]


def _seed_listing_templates(conn):
    import json as _json
    for tpl in _DEFAULT_LISTING_TEMPLATES:
        conn.execute(
            "INSERT OR IGNORE INTO listing_templates (name, category_id, condition, aspects, description_template) "
            "VALUES (?,?,?,?,?)",
            (tpl["name"], tpl["category_id"], tpl["condition"],
             _json.dumps(tpl["aspects"], ensure_ascii=False), tpl["description_template"]),
        )
    conn.commit()


# ── FIFO helpers ──────────────────────────────────────────────────────────────

def _insert_inventory_batch(conn, inventory_id, qty, cost_per_unit, order_id=None, received_at=None):
    """Record a FIFO lot. `order_id` ties the lot back to the order that created
    it, so editing that order later can correct the stock it produced.

    Dated by when the goods arrived, not when the app heard: importing a
    season of emails at once made every lot "today", in import order, and a
    sale took the $141.57 Amazon box ahead of the $100 BIG W ones that had
    landed a week earlier."""
    conn.execute(
        "INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, "
        "received_at, quantity_received, order_id) VALUES (?, ?, ?, ?, ?, ?)",
        (inventory_id, qty, cost_per_unit, received_at or _now(), qty, order_id),
    )


def _recompute_inventory_from_batches(conn, inv_id):
    """Reset an inventory row's on-hand quantity and weighted-average cost from
    its remaining FIFO lots — the lots are the source of truth."""
    rows = conn.execute(
        "SELECT quantity_remaining, cost_per_unit FROM inventory_batches "
        "WHERE inventory_id = ? AND quantity_remaining > 0", (inv_id,)
    ).fetchall()
    qty = sum(int(r["quantity_remaining"] or 0) for r in rows)
    if qty:
        total = sum(int(r["quantity_remaining"] or 0) * float(r["cost_per_unit"] or 0)
                    for r in rows)
        cost = round(total / qty, 4)
    else:
        cost = conn.execute("SELECT cost_price FROM inventory WHERE id = ?",
                            (inv_id,)).fetchone()["cost_price"] or 0
    conn.execute("UPDATE inventory SET quantity = ?, cost_price = ?, updated_at = ? WHERE id = ?",
                 (qty, cost, _now(), inv_id))


def _revert_order_inventory(conn, order_id):
    """Undo the stock an order previously added.

    Returns (True, None) when reverted, or (False, reason) when it must not be
    touched — chiefly when units from that lot have already been sold, since
    rewriting them would corrupt the cost basis of completed sales.
    """
    batches = conn.execute(
        "SELECT * FROM inventory_batches WHERE order_id = ?", (order_id,)
    ).fetchall()
    if not batches:
        return False, "no linked stock"

    for b in batches:
        received = b["quantity_received"]
        if received is not None and int(b["quantity_remaining"] or 0) < int(received):
            return False, "some of this stock has already been sold"

    for b in batches:
        inv_id = b["inventory_id"]
        conn.execute("DELETE FROM inventory_batches WHERE id = ?", (b["id"],))
        _recompute_inventory_from_batches(conn, inv_id)

        # If that emptied the row completely and nothing else references it,
        # drop it — otherwise renaming a product leaves an empty ghost behind.
        left = conn.execute("SELECT COUNT(*) FROM inventory_batches WHERE inventory_id = ?",
                            (inv_id,)).fetchone()[0]
        sold = conn.execute("SELECT COUNT(*) FROM sales WHERE inventory_id = ?",
                            (inv_id,)).fetchone()[0]
        qty = conn.execute("SELECT quantity FROM inventory WHERE id = ?",
                           (inv_id,)).fetchone()["quantity"]
        if not left and not sold and not (qty or 0):
            conn.execute("DELETE FROM inventory WHERE id = ?", (inv_id,))
    return True, None


def _fifo_cost(conn, inventory_id, qty):
    """Read-only: return total cost for qty units using FIFO order."""
    batches = conn.execute(
        "SELECT quantity_remaining, cost_per_unit FROM inventory_batches "
        "WHERE inventory_id = ? AND quantity_remaining > 0 ORDER BY received_at ASC, id ASC",
        (inventory_id,),
    ).fetchall()
    remaining = qty
    total = 0.0
    for b in batches:
        take = min(remaining, b["quantity_remaining"])
        total += take * b["cost_per_unit"]
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        inv = conn.execute("SELECT cost_price FROM inventory WHERE id = ?", (inventory_id,)).fetchone()
        total += remaining * float(inv["cost_price"] or 0)
    return round(total, 4)


def _consume_fifo_batches(conn, inventory_id, qty):
    """Consume qty units from FIFO batches oldest-first.

    Returns (total_cost_consumed, taken_lots), where taken_lots is a list of
    {"batch_id", "quantity", "cost_per_unit"} dicts recording exactly which
    lots were drawn from and how much -- the record a later reversal needs to
    put the units back where they came from. Any shortfall consumed at the
    inventory item's blended cost_price (no lot covers it) is reflected only
    in the total, not in taken_lots -- there is no lot to return those units to.
    """
    batches = conn.execute(
        "SELECT id, quantity_remaining, cost_per_unit FROM inventory_batches "
        "WHERE inventory_id = ? AND quantity_remaining > 0 ORDER BY received_at ASC, id ASC",
        (inventory_id,),
    ).fetchall()
    remaining = qty
    total = 0.0
    taken_lots = []
    for b in batches:
        take = min(remaining, b["quantity_remaining"])
        total += take * b["cost_per_unit"]
        conn.execute(
            "UPDATE inventory_batches SET quantity_remaining = quantity_remaining - ? WHERE id = ?",
            (take, b["id"]),
        )
        taken_lots.append({"batch_id": b["id"], "quantity": take, "cost_per_unit": b["cost_per_unit"]})
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        inv = conn.execute("SELECT cost_price FROM inventory WHERE id = ?", (inventory_id,)).fetchone()
        total += remaining * float(inv["cost_price"] or 0)
    return round(total, 4), taken_lots


def get_fifo_cost(inventory_id, qty):
    """Public: total FIFO cost for qty units of an inventory item (read-only)."""
    conn = get_conn()
    cost = _fifo_cost(conn, inventory_id, qty)
    conn.close()
    return cost


# ── Orders ────────────────────────────────────────────────────────────────────

def _matched_inventory_id(conn, product_name, order):
    """Inventory id this product name refers to, or None.

    Uses the cached decision when there is one; otherwise asks the matcher and,
    when it isn't confident, queues the name for review and returns None — an
    uncertain auto-link would silently merge two products' stock.
    Never raises: matching must not be able to break order ingestion.
    """
    try:
        import product_matcher
        key = product_matcher.normalise(product_name)
        retailer = order.get("merchant")

        mdb = _MatchDB(conn)
        cached = mdb.get_product_match(key, retailer)
        if cached is not None:
            return cached["inventory_id"]

        inventory = mdb.get_inventory()
        if not inventory:
            return None

        result = product_matcher.match_product(
            mdb, product_name, retailer=retailer,
            cfg=_load_app_config(), inventory=inventory)
        if result["auto"]:
            return result["inventory_id"]

        # Uncertain: queue it on this same connection and leave it unlinked.
        _queue_match_review(conn, key, retailer, order.get("id"),
                            result["candidates"], result["inventory_id"],
                            result["confidence"])
        return None
    except Exception as e:
        logging.getLogger("margin_mate").warning("product matching skipped: %s", e)
        return None


class _MatchDB:
    """product_matcher's DB surface, bound to the caller's LIVE connection.

    Opening a second connection here deadlocks: ingestion already holds a write
    transaction, so the matcher's cache write hits "database is locked". Sharing
    the connection keeps the cache write inside the same transaction, which is
    also what we want — the decision commits atomically with the order.
    """

    def __init__(self, conn):
        self._conn = conn

    def get_product_match(self, source_name, retailer=None):
        row = self._conn.execute(
            "SELECT * FROM product_matches WHERE source_name = ? AND retailer = ?",
            (source_name, retailer or ""),
        ).fetchone()
        return dict(row) if row else None

    def save_product_match(self, source_name, retailer, inventory_id, confidence, decided_by):
        self._conn.execute(
            "INSERT OR REPLACE INTO product_matches "
            "(source_name, retailer, inventory_id, confidence, decided_by) VALUES (?, ?, ?, ?, ?)",
            (source_name, retailer or "", inventory_id, confidence, decided_by),
        )

    def get_inventory(self):
        return [dict(r) for r in self._conn.execute(
            "SELECT id, product_name FROM inventory").fetchall()]

    def get_dedupe_verdicts(self):
        rows = self._conn.execute("SELECT * FROM dedupe_verdicts").fetchall()
        return {r["pair_key"]: {"same": bool(r["same"]),
                                "confidence": r["confidence"],
                                "decided_by": r["decided_by"],
                                "reason": r["reason"]} for r in rows}


def _queue_match_review(conn, source_name, retailer, order_id, candidates,
                        suggested_id, confidence):
    """queue_match_review on an existing connection (see _MatchDB)."""
    existing = conn.execute(
        "SELECT id FROM match_queue WHERE source_name = ? AND IFNULL(retailer,'') = ? "
        "AND status = 'pending'", (source_name, retailer or ""),
    ).fetchone()
    if existing:
        return existing["id"]
    cur = conn.execute(
        """INSERT INTO match_queue
           (source_name, retailer, order_id, candidates, suggested_inventory_id, confidence)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (source_name, retailer, order_id, json.dumps(candidates or []),
         suggested_id, confidence),
    )
    return cur.lastrowid


def _load_app_config():
    """The user's config.json, for the matcher's API key. Imported lazily so
    database.py keeps no hard dependency on the Flask app."""
    import json
    import paths
    try:
        with open(os.path.join(paths.get_data_dir(), "config.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def _auto_add_inventory(conn, data: dict):
    """Create or update inventory for a delivered order — one stock line per item.

    Idempotent per order: an order that already produced a FIFO lot is skipped.
    Eleven call sites can reach this (a delivery email, a status upgrade, the
    courier tracker, an edit, a re-scan), and several can fire for the same
    order. Without this guard the second pass stocks the goods again and leaves
    a phantom lot in the FIFO queue, which a later sale then consumes — costing
    that sale at a price for stock the user never bought.

    Per item, not per order: an order of a Black and a White controller is two
    products, and stocking it as one row called "Black; White" at the averaged
    price left nothing a sale could be matched to. Cancelled units never land.
    """
    if (data.get("status") or "") != "delivered":
        return
    order_id = data.get("id")
    if order_id is not None and conn.execute(
        "SELECT 1 FROM inventory_batches WHERE order_id = ? LIMIT 1", (order_id,)
    ).fetchone():
        return

    lines = []
    if order_id is not None:
        lines = [dict(r) for r in conn.execute(
            "SELECT name, sku, quantity, unit_price, COALESCE(quantity_cancelled, 0) AS gone "
            "FROM order_items WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()]
    live = [l for l in lines if (l["name"] or "").strip()
            and int(l["quantity"] or 1) - int(l["gone"] or 0) > 0]
    amount = float(data.get("amount") or 0)

    if not live:
        if lines:
            return          # every line was cancelled: nothing arrived
        product_name = (data.get("item_description") or "").strip()
        if not product_name:
            return
        qty = int(data.get("quantity") or 1)
        _stock_line(conn, product_name, qty, round(amount / qty, 2) if qty > 0 else 0, data)
        return

    for l in live:
        l["live"] = int(l["quantity"] or 1) - int(l["gone"] or 0)
    priced = all(l["unit_price"] and float(l["unit_price"]) > 0 for l in lines)
    if priced:
        # What was paid for the lines that arrived: the total, less what the
        # cancelled lines cost. Spread over the live lines by their price, so
        # shipping lands in the cost of the goods it carried.
        live_value = sum(float(l["unit_price"]) * l["live"] for l in live)
        gone_value = sum(float(l["unit_price"]) * int(l["gone"] or 0) for l in lines)
        paid = amount - gone_value if amount else live_value
        factor = paid / live_value if live_value and paid > 0 else 1.0
        # A total that disagrees wildly with its own lines is a parse problem,
        # not a shipping charge; trust the line prices instead.
        if not 0.8 <= factor <= 1.5:
            factor = 1.0
        for l in live:
            _stock_line(conn, l["name"].strip(), l["live"],
                        round(float(l["unit_price"]) * factor, 2), data)
    else:
        units = sum(l["live"] for l in live)
        each = round(amount / units, 2) if units and amount else 0
        for l in live:
            _stock_line(conn, l["name"].strip(), l["live"], each, data)


def _stock_line(conn, product_name, qty, cost_per_unit, data):
    """Add `qty` units of one product at `cost_per_unit`, as a FIFO lot."""
    existing = conn.execute(
        "SELECT id, quantity, cost_price FROM inventory WHERE product_name = ? LIMIT 1", (product_name,)
    ).fetchone()

    # Exact name miss: the same product from a different retailer is usually
    # worded differently, so consult the matcher before creating a duplicate
    # row that would split this product's stock and cost basis.
    if not existing:
        matched_id = _matched_inventory_id(conn, product_name, {**data, "item_description": product_name})
        if matched_id:
            existing = conn.execute(
                "SELECT id, quantity, cost_price FROM inventory WHERE id = ?", (matched_id,)
            ).fetchone()

    if existing:
        old_qty = int(existing["quantity"] or 0)
        old_cost = float(existing["cost_price"] or 0)
        new_qty = old_qty + qty
        avg_cost = round((old_cost * old_qty + cost_per_unit * qty) / new_qty, 4) if new_qty else 0
        conn.execute(
            "UPDATE inventory SET quantity = ?, cost_price = ?, updated_at = ? WHERE id = ?",
            (new_qty, avg_cost, _now(), existing["id"]),
        )
        _insert_inventory_batch(conn, existing["id"], qty, cost_per_unit, data.get("id"),
                                data.get("delivered_at"))
    else:
        conn.execute(
            """INSERT INTO inventory (product_name, retailer, order_number, quantity, cost_price, sale_price)
               VALUES (?, ?, ?, ?, ?, 0)""",
            (product_name, data.get("merchant"), data.get("order_number"), qty, cost_per_unit),
        )
        inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        _insert_inventory_batch(conn, inv_id, qty, cost_per_unit, data.get("id"),
                                data.get("delivered_at"))


def get_orders(status=None, merchant=None, search=None):
    conn = get_conn()
    c = conn.cursor()
    # release_date comes from the linked preorder rather than the order itself,
    # which carries no such date. A correlated subquery rather than a JOIN so an
    # order with several preorder lines stays ONE row; MIN picks the soonest,
    # which is the one that decides when the order starts landing.
    # release_date comes from the linked preorder; presold is what has already
    # been committed to a customer against this order. Both are subqueries
    # rather than joins so an order with several preorder lines or several
    # presales stays ONE row.
    sql = ("SELECT o.*, "
           "  (SELECT MIN(p.expected_date) FROM preorders p "
           "     WHERE p.order_id = o.id) AS release_date, "
           "  (SELECT COALESCE(SUM(ps.quantity), 0) FROM presales ps "
           "     WHERE ps.order_id = o.id AND ps.status = 'presold') AS presold "
           "FROM orders o WHERE 1=1")
    params = []
    if status and status != "all":
        sql += " AND o.status = ?"
        params.append(status)
    if merchant and merchant != "all":
        sql += " AND o.merchant = ?"
        params.append(merchant)
    if search:
        sql += (" AND (o.order_number LIKE ? OR o.item_description LIKE ? "
                "OR o.tracking_number LIKE ?)")
        like = f"%{search}%"
        params.extend([like, like, like])

    if status == "preorder":
        # Pre-orders are a queue of things still to come, so what matters is
        # what lands next, not when it was bought. Undated ones sort last
        # rather than jumping the queue on a NULL.
        sql += (" ORDER BY release_date IS NULL, DATE(release_date) ASC,"
                " DATE(o.order_date) DESC, o.item_description COLLATE NOCASE ASC")
    else:
        sql += (" ORDER BY DATE(o.order_date) DESC,"
                " o.item_description COLLATE NOCASE ASC, o.created_at DESC")
    rows = [dict(r) for r in c.execute(sql, params).fetchall()]
    # An order holding several products (an EB invoice puts everything with
    # one release date together) carries its lines, so the list can show each
    # product and its price instead of one name stitched from all of them.
    lines = {}
    for r in c.execute(
            "SELECT order_id, name, quantity, unit_price, "
            "COALESCE(quantity_cancelled, 0) AS cancelled FROM order_items "
            "WHERE order_id IN (SELECT order_id FROM order_items "
            "                   GROUP BY order_id HAVING COUNT(*) > 1) ORDER BY id"):
        lines.setdefault(r["order_id"], []).append(
            {"name": r["name"], "quantity": r["quantity"],
             "unit_price": r["unit_price"], "cancelled": r["cancelled"]})
    conn.close()
    for r in rows:
        if r["id"] in lines:
            r["lines"] = lines[r["id"]]
    return rows


def get_order(order_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


# ── Bot service income ───────────────────────────────────────────────────────

_BOT_FIELDS = ("client", "drop_name", "income_date", "fee", "checkouts", "status", "notes")


def _validate_bot_income(data, partial=False):
    out = {}
    if not partial or "client" in data:
        client = str(data.get("client") or "").strip()
        if not client:
            raise ValueError("Client is required")
        out["client"] = client[:120]
    if not partial or "fee" in data:
        try:
            fee = float(data.get("fee") or 0)
        except (TypeError, ValueError):
            raise ValueError("Fee must be a number")
        if fee < 0:
            raise ValueError("Fee cannot be negative")
        out["fee"] = round(fee, 2)
    if not partial or "checkouts" in data:
        try:
            out["checkouts"] = max(0, int(data.get("checkouts") or 1))
        except (TypeError, ValueError):
            raise ValueError("Checkouts must be a whole number")
    if not partial or "status" in data:
        out["status"] = "paid" if str(data.get("status")) == "paid" else "unpaid"
    if not partial or "income_date" in data:
        d = (data.get("income_date") or "").strip()
        if d:
            try:
                datetime.strptime(d[:10], "%Y-%m-%d")
            except ValueError:
                raise ValueError("Date must be YYYY-MM-DD")
            out["income_date"] = d[:10]
        elif not partial:
            out["income_date"] = datetime.now(timezone.utc).date().isoformat()
    for f in ("drop_name", "notes"):
        if not partial or f in data:
            out[f] = data.get(f)
    return out


def get_bot_income(status=None):
    conn = get_conn()
    sql = "SELECT * FROM bot_income"
    params = ()
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY income_date DESC, id DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_bot_income(data: dict):
    fields = _validate_bot_income(data)
    conn = get_conn()
    c = conn.cursor()
    cols = [k for k in _BOT_FIELDS if k in fields]
    c.execute(f"INSERT INTO bot_income ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
              [fields[k] for k in cols])
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    return new_id


def update_bot_income(income_id, data: dict):
    fields = _validate_bot_income(data, partial=True)
    if not fields:
        return False
    fields["updated_at"] = _now()
    conn = get_conn()
    sets = ", ".join(f"{k} = ?" for k in fields)
    cur = conn.execute(f"UPDATE bot_income SET {sets} WHERE id = ?",
                       list(fields.values()) + [income_id])
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def delete_bot_income(income_id):
    conn = get_conn()
    cur = conn.execute("DELETE FROM bot_income WHERE id = ?", (income_id,))
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    return deleted


def get_bot_income_stats(start=None, end=None):
    """Totals for the bot service, reported separately from product margin.

    Unpaid fees are counted as outstanding, not revenue — a service invoiced
    isn't money received.
    """
    conn = get_conn()
    where, params = "", []
    if start and end:
        where = " WHERE income_date BETWEEN ? AND ?"
        params = [start, end]
    row = conn.execute(
        f"""SELECT COALESCE(SUM(CASE WHEN status='paid'   THEN fee ELSE 0 END), 0) AS paid,
                   COALESCE(SUM(CASE WHEN status='unpaid' THEN fee ELSE 0 END), 0) AS unpaid,
                   COALESCE(SUM(checkouts), 0) AS checkouts,
                   COUNT(*) AS jobs,
                   COUNT(DISTINCT client) AS clients
            FROM bot_income{where}""", params).fetchone()
    conn.close()
    paid = round(float(row["paid"] or 0), 2)
    unpaid = round(float(row["unpaid"] or 0), 2)
    return {
        "paid": paid, "unpaid": unpaid, "total": round(paid + unpaid, 2),
        "checkouts": row["checkouts"], "jobs": row["jobs"], "clients": row["clients"],
        # Effective rate charged per checkout — total fees over total checkouts.
        # Dividing PAID fees by ALL checkouts would mix a numerator and
        # denominator from different sets and understate the rate.
        "avg_per_checkout": round((paid + unpaid) / row["checkouts"], 2) if row["checkouts"] else 0,
    }


# ── Presales ─────────────────────────────────────────────────────────────────

# Configurable (preferences.presale_window_business_days) so the lead time can
# change without a code edit.
DEFAULT_PRESALE_WINDOW_DAYS = 40

def presale_window_days(cfg=None) -> int:
    try:
        return max(1, min(365, int(
            (cfg or {}).get("preferences", {}).get("presale_window_business_days",
                                                  DEFAULT_PRESALE_WINDOW_DAYS))))
    except (TypeError, ValueError):
        return DEFAULT_PRESALE_WINDOW_DAYS


def _business_days_until(target, today):
    """Mon-Fri days from today to target; negative once the date has passed."""
    import reminders
    return reminders.business_days_between(today, target)


# An order in one of these states is finished with — the goods have landed or
# the order is dead, so there's nothing left to presell against.
_PRESALE_EXCLUDED_ORDER_STATUS = ("delivered", "cancelled", "refunded")

# Where an expected arrival date can come from, best first. The user's own
# answer always wins; below that, a courier's live ETA beats the estimate the
# retailer emailed at order time, which beats a preorder's release date.
ARRIVAL_SOURCES = ("manual", "courier", "email", "preorder")


def _clean_date(value):
    """An ISO yyyy-mm-dd prefix, or None. Dates arrive from parsers, couriers
    and hand entry, so anything unreadable is treated as absent."""
    import datetime as _dt
    if not value:
        return None
    text = str(value)[:10]
    try:
        _dt.date.fromisoformat(text)
    except ValueError:
        return None
    return text


def resolve_expected_arrival(conn, order: dict):
    """(date, source) for when this order's goods are expected to land.

    Returns (None, None) when nothing knows. Deliberately does not guess: an
    invented date would drive the 40-business-day window and quietly put the
    wrong things in front of the user.
    """
    manual = _clean_date(order.get("expected_arrival"))
    if manual:
        return manual, "manual"

    # A courier ETA only means anything once the parcel is actually moving.
    if order.get("tracking_number"):
        row = conn.execute(
            "SELECT estimated_delivery FROM tracking_snapshots WHERE order_id = ?",
            (order.get("id"),)).fetchone()
        courier = _clean_date(row["estimated_delivery"]) if row else None
        if courier:
            return courier, "courier"

    emailed = _clean_date(order.get("estimated_delivery"))
    if emailed:
        return emailed, "email"

    # Preorders carry the street date, which is the arrival date for a preorder.
    if order.get("order_number"):
        row = conn.execute(
            # IFNULL, not a bare !=: in SQL a NULL status compares to NULL,
            # not true, so an unstatused preorder would be skipped silently.
            "SELECT expected_date FROM preorders WHERE order_number = ? "
            "AND IFNULL(status, '') != 'arrived' ORDER BY id DESC LIMIT 1",
            (order["order_number"],)).fetchone()
        pre = _clean_date(row["expected_date"]) if row else None
        if pre:
            return pre, "preorder"

    return None, None


def _presold_by_order(conn):
    """Open presold units per order id."""
    rows = conn.execute(
        "SELECT order_id, SUM(quantity) AS qty FROM presales "
        "WHERE status = 'presold' AND order_id IS NOT NULL GROUP BY order_id").fetchall()
    return {r["order_id"]: int(r["qty"] or 0) for r in rows}


def group_presale_candidates(items):
    """Roll the candidate ORDERS up into one row per product.

    What you can presell is a property of the product, not of the purchase
    order it happens to have arrived on -- six Kmart orders of the same booster
    bundle is one thing you can sell twelve of, and listing them separately
    makes you add up your own stock before you can list.

    Grouped on a squashed lower-cased name: the same product is worded
    identically across orders from one retailer, and anything looser risks
    merging two different products into one sellable pile.
    """
    import re as _re

    groups = {}
    for c in items:
        name = (c.get("item_description") or "").strip()
        window = c.get("window") or "within"
        key = _re.sub(r"\s+", " ", name.lower())
        qty = int(c.get("quantity") or 0)
        presold = int(c.get("presold_quantity") or 0)
        avail = c.get("available_quantity")
        avail = int(avail) if avail is not None else max(0, qty - presold)

        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "product_name": name, "quantity": 0, "presold": 0, "available": 0,
                "orders": [], "merchants": [], "earliest_arrival": None,
                "soonest_business_days": None, "overdue": False, "undated": False,
                "window": window, "windows": [], "in_window": False,
            }
        g["quantity"] += qty
        g["presold"] += presold
        g["available"] += avail
        g["orders"].append({
            "id": c.get("id"), "merchant": c.get("merchant"),
            "order_number": c.get("order_number"), "quantity": qty,
            "available": avail, "expected_arrival": c.get("expected_arrival"),
            "business_days": c.get("business_days_to_arrival"),
            "unit_cost": c.get("unit_cost"), "shipped": bool(c.get("shipped")),
        })
        if c.get("merchant") and c["merchant"] not in g["merchants"]:
            g["merchants"].append(c["merchant"])
        arrival = c.get("expected_arrival")
        if arrival and (g["earliest_arrival"] is None or arrival < g["earliest_arrival"]):
            g["earliest_arrival"] = arrival
        bd = c.get("business_days_to_arrival")
        if bd is not None and (g["soonest_business_days"] is None
                               or bd < g["soonest_business_days"]):
            g["soonest_business_days"] = bd
        g["overdue"] = g["overdue"] or bool(c.get("overdue"))
        g["undated"] = g["undated"] or not arrival
        g["in_window"] = g["in_window"] or c.get("in_window", True)
        if window not in g["windows"]:
            g["windows"].append(window)

    for g in groups.values():
        _settle_windows(g)
    out = list(groups.values())
    # Then fold together the wordings the user has confirmed are one product.
    out = _fold_confirmed_duplicates(out)
    out.sort(key=_presale_group_order)
    return out


_WINDOW_ORDER = {"within": 0, "undated": 1, "outside": 2}


def _settle_windows(g):
    """One card per product, so it carries every window its orders fall in --
    soonest first -- and sorts by the soonest of them."""
    g["windows"] = sorted(set(g.get("windows") or [g.get("window") or "within"]),
                          key=lambda w: _WINDOW_ORDER.get(w, 0))
    g["window"] = g["windows"][0]


def _presale_group_order(g):
    """Ready now first, then the undated, then what lands later; within each,
    most sellable first."""
    return (_WINDOW_ORDER.get(g.get("window"), 0), -g["available"], g["product_name"].lower())



def _fold_confirmed_duplicates(groups):
    """Merge groups the user has already said are the same product.

    Candidates are built from ORDERS, which have no inventory row to key on --
    that is the whole point of preselling, the stock does not exist yet -- so
    the only identity available is the wording each retailer used. Kmart's
    "30th Celebration Mini Tin - Assorted" and JB's "30th Celebration: Mini Tin
    (Assorted Styles)" are one thing you can sell fifteen of, and as two rows
    they read as two minor lines.

    Only CONFIRMED pairs are folded. Similarity cannot decide this and it is not
    close: on this ledger the two Mini Tin wordings score 88, while "Poster
    Collection" against "Tech Sticker Collection" -- genuinely different
    products -- scores 93. Folding on a score would merge the wrong pair and
    advertise stock that does not exist, which on a selling post means taking an
    order you cannot fill.
    """
    from inventory_dedupe import pair_key

    verdicts = get_dedupe_verdicts()
    same = {k for k, v in verdicts.items() if v.get("same") and _settled(v)}
    if not same or len(groups) < 2:
        return groups

    # Union-find over the groups, so A=B and B=C puts all three together.
    parent = list(range(len(groups)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a in range(len(groups)):
        for b in range(a + 1, len(groups)):
            if pair_key(groups[a]["product_name"], groups[b]["product_name"]) in same:
                parent[find(b)] = find(a)

    merged = {}
    for i, g in enumerate(groups):
        root = find(i)
        keep = merged.get(root)
        if keep is None:
            merged[root] = dict(g)
            continue
        keep["quantity"] += g["quantity"]
        keep["presold"] += g["presold"]
        keep["available"] += g["available"]
        keep["orders"].extend(g["orders"])
        for m in g["merchants"]:
            if m not in keep["merchants"]:
                keep["merchants"].append(m)
        if g["earliest_arrival"] and (keep["earliest_arrival"] is None
                                      or g["earliest_arrival"] < keep["earliest_arrival"]):
            keep["earliest_arrival"] = g["earliest_arrival"]
        if g["soonest_business_days"] is not None and (
                keep["soonest_business_days"] is None
                or g["soonest_business_days"] < keep["soonest_business_days"]):
            keep["soonest_business_days"] = g["soonest_business_days"]
        keep["overdue"] = keep["overdue"] or g["overdue"]
        keep["undated"] = keep["undated"] or g["undated"]
        keep["in_window"] = keep.get("in_window", False) or g.get("in_window", False)
        keep["windows"] = list(keep.get("windows") or []) + list(g.get("windows") or [])
        _settle_windows(keep)
        # The wording carrying the most units wins the label: it is the one the
        # seller sees most of, and picking by name length would hand the title
        # to whichever retailer is wordiest.
        if g["available"] > keep["available"] - g["available"]:
            keep["product_name"] = g["product_name"]

    out = list(merged.values())
    out.sort(key=_presale_group_order)
    return out


# How sure Claude must be before its answer stands without asking: a "same"
# combines two products' cards, a "different" stops the question. Below it the
# question still comes to the user, with Claude's lean shown beside it.
AUTO_SAME_CONFIDENCE = 0.85


def _settled(verdict):
    """A user's answer always stands; Claude's only when it was sure."""
    return verdict.get("decided_by") != "claude" or (verdict.get("confidence") or 0) >= AUTO_SAME_CONFIDENCE


def _presale_name_pairs(groups):
    """Every pair of differently worded cards similar enough to maybe be one product."""
    try:
        from inventory_dedupe import MIN_PAIR_SCORE, pair_key
        from product_matcher import name_similarity
    except ImportError:                       # rapidfuzz is optional at runtime
        return []
    out, seen = [], set()
    for a in range(len(groups)):
        for b in range(a + 1, len(groups)):
            na, nb = groups[a]["product_name"], groups[b]["product_name"]
            key = pair_key(na, nb)
            if na.strip().lower() == nb.strip().lower() or key in seen:
                continue
            seen.add(key)
            score = name_similarity(na, nb)
            if score >= MIN_PAIR_SCORE:
                out.append({"a": na, "b": nb, "key": key, "score": int(score),
                            "a_available": groups[a]["available"],
                            "b_available": groups[b]["available"]})
    out.sort(key=lambda p: -p["score"])
    return out


def auto_judge_presale_pairs(groups, cfg, judge=None):
    """Let Claude answer the "same product?" questions nobody has answered yet.

    One call covers every new pair, and every answer is stored, so a pair is
    only ever asked about once. Returns how many pairs were judged; raises
    MatcherUnavailable when there's no API key.
    """
    import inventory_dedupe
    verdicts = get_dedupe_verdicts()
    new = [p for p in _presale_name_pairs(groups) if p["key"] not in verdicts]
    if not new:
        return 0
    new = new[:inventory_dedupe.MAX_PAIRS]
    asked = [{"a": {"product_name": p["a"]}, "b": {"product_name": p["b"]}} for p in new]
    answers = (judge or inventory_dedupe._ask_claude)(asked, cfg)
    for idx, v in answers.items():
        if isinstance(idx, int) and 0 <= idx < len(new):
            save_dedupe_verdict(new[idx]["key"], v["same"], v["confidence"], "claude", v.get("reason"))
    return len(answers)


def presale_duplicate_suggestions(groups, limit=3):
    """Pairs of candidate groups that MIGHT be one product, for the user to
    settle -- those nobody has answered, or Claude answered without being sure.
    Suggestions only -- see _fold_confirmed_duplicates for why a guess must
    never act on its own.

    Capped low on purpose. Ten products make forty-five pairs and a third of
    them score over the threshold, which would bury the page it sits on under
    questions. The best few are asked, and answering one brings up the next.
    """
    verdicts = get_dedupe_verdicts()
    out = []
    for p in _presale_name_pairs(groups):
        v = verdicts.get(p["key"])
        if v and _settled(v):
            continue
        item = {k: p[k] for k in ("a", "b", "score", "a_available", "b_available")}
        if v:                                 # Claude's unsure lean, shown beside the question
            item["claude"] = {"same": v["same"], "confidence": v["confidence"], "reason": v.get("reason") or ""}
        out.append(item)
    return out[:limit]


def presale_window_label(arrival_bdays, window):
    """Which of the three piles an order sits in: "within" the presell window,
    "outside" it, or "undated" when nothing knows when it lands."""
    if arrival_bdays is None:
        return "undated"
    return "within" if arrival_bdays <= window else "outside"


def get_presale_candidates(cfg=None, today=None, include_all=False):
    """Orders you could presell against: already shipped, or landing soon.

    With `include_all`, every open order instead -- the Presales page lists the
    lot, labelled -- each still marked `in_window` for what counts as ready now.

    Driven off orders rather than inventory — the whole point is to sell before
    the goods exist as stock, so waiting for an inventory row would be too late.
    An order with no known arrival date is still listed once it has shipped, and
    is otherwise held back rather than guessed at; the UI offers a date field.

    A date that has already passed stays visible (flagged overdue) rather than
    silently vanishing with the job unfinished.
    """
    import datetime as _dt
    today = today or _dt.date.today()
    window = presale_window_days(cfg)

    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM orders WHERE status NOT IN (?, ?, ?)",
        _PRESALE_EXCLUDED_ORDER_STATUS).fetchall()
    presold = _presold_by_order(conn)

    out = []
    for r in rows:
        order = dict(r)
        arrival, source = resolve_expected_arrival(conn, order)
        shipped = (order.get("status") == "shipped") or bool(order.get("tracking_number"))

        bdays = cal_days = None
        if arrival:
            release = _dt.date.fromisoformat(arrival)
            bdays = _business_days_until(release, today)
            cal_days = (release - today).days

        # Shipped goods are imminent by definition, so they're ready whatever
        # the date says -- including when there is no date at all. Anything
        # else is ready once it lands inside the window.
        in_window = shipped or (bdays is not None and bdays <= window)
        if not in_window and not include_all:
            continue

        qty = int(order.get("quantity") or 1)
        sold = presold.get(order["id"], 0)
        order.update({
            "expected_arrival": arrival,
            "arrival_source": source,
            "business_days_to_arrival": bdays,
            "calendar_days_to_arrival": cal_days,
            "overdue": bool(arrival) and _dt.date.fromisoformat(arrival) < today,
            "shipped": shipped,
            "quantity": qty,
            "presold_quantity": sold,
            "available_quantity": max(0, qty - sold),
            "unit_cost": round(float(order.get("amount") or 0) / qty, 2) if qty else 0,
            "window": presale_window_label(bdays, window),
            "in_window": in_window,
        })
        out.append(order)

    conn.close()
    # Undated shipped orders last: everything with a date is more actionable.
    out.sort(key=lambda o: (o["expected_arrival"] is None, o["expected_arrival"] or ""))
    return out


_PRESALE_FIELDS = ("inventory_id", "order_id", "customer", "product_name", "quantity",
                   "release_date", "retailer", "payment_type", "deposit_amount",
                   "cost_price", "sale_price", "expected_dispatch", "status", "notes",
                   "platform", "fees", "shipping_cost", "shipping_charged", "sold_date",
                   "bundle_id")


def _prepare_presale_line(conn, payload: dict, claimed=None):
    """Validate one line against its order and fill in what the order knows.

    `claimed` accumulates units already promised earlier in this same call, so
    two bundle lines drawing on one order can't jointly oversell it — each would
    otherwise look fine on its own.
    """
    qty = payload["quantity"]
    order_id = payload.get("order_id")
    if not order_id:
        return payload

    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        raise ValueError("Order not found")
    order = dict(order)

    ordered = int(order.get("quantity") or 1)
    already = int(conn.execute(
        "SELECT IFNULL(SUM(quantity), 0) AS q FROM presales "
        "WHERE order_id = ? AND status = 'presold'", (order_id,)).fetchone()["q"])
    already += (claimed or {}).get(order_id, 0)
    if qty + already > ordered:
        raise ValueError(
            f"Only {ordered - already} of {ordered} left to presell on "
            f"{order.get('item_description') or 'this order'}")
    if claimed is not None:
        claimed[order_id] = claimed.get(order_id, 0) + qty

    # Fill in from the order rather than trusting the client to echo it.
    payload["product_name"] = payload.get("product_name") or order.get("item_description")
    payload["retailer"] = payload.get("retailer") or order.get("merchant")
    if not payload.get("cost_price"):
        payload["cost_price"] = round(
            float(order.get("amount") or 0) / ordered, 2) if ordered else 0
    if not payload.get("release_date"):
        arrival, _src = resolve_expected_arrival(conn, order)
        payload["release_date"] = arrival
    return payload


def _split_by_cost(total: float, weights: list) -> list:
    """Divide a bundle-wide figure across its lines in proportion to cost.

    Cost, not line count: a $200 box and a $20 pack in one $250 bundle have not
    each earned $125, and splitting evenly would report the cheap line as
    hugely profitable and the expensive one as a loss. Falls back to an even
    split only when nothing has a cost to weight by. The residue lands on the
    last line so the parts add up to the total exactly.
    """
    total = round(float(total or 0), 2)
    if not weights:
        return []
    denom = sum(weights)
    if denom <= 0:
        weights = [1] * len(weights)
        denom = len(weights)
    out, running = [], 0.0
    for i, w in enumerate(weights):
        if i == len(weights) - 1:
            out.append(round(total - running, 2))
        else:
            part = round(total * w / denom, 2)
            running += part
            out.append(part)
    return out


def add_presale_bundle(data: dict):
    """Sell several lines to one customer for one price.

    Stored as ordinary presale rows sharing a `bundle_id` rather than as a new
    kind of thing, so everything downstream — arrival, FIFO, profit — keeps
    working per product. The bundle's price, fees and postage are split across
    the lines by cost so each one remains a coherent little sale.
    """
    lines = data.get("lines") or []
    if not lines:
        raise ValueError("A bundle needs at least one item")
    customer = str(data.get("customer") or "").strip()
    if not customer:
        raise ValueError("Customer is required")

    import uuid
    bundle_id = uuid.uuid4().hex[:12]

    conn = get_conn()
    try:
        prepared, claimed = [], {}
        for line in lines:
            try:
                qty = int(line.get("quantity") or 1)
            except (TypeError, ValueError):
                raise ValueError("Quantity must be a whole number")
            if qty < 1:
                raise ValueError("Quantity must be at least 1")
            payload = {k: line.get(k) for k in _PRESALE_FIELDS}
            payload.update({
                "customer": customer, "quantity": qty, "status": "presold",
                "bundle_id": bundle_id,
                "payment_type": data.get("payment_type") or "deposit",
                "platform": data.get("platform"),
                "notes": data.get("notes"),
                # One sale, so every line of it shares the sale's date.
                "sold_date": data.get("sold_date") or line.get("sold_date"),
                "cost_price": round(float(line.get("cost_price") or 0), 2),
            })
            prepared.append(_prepare_presale_line(conn, payload, claimed))

        # Weight by what each line actually costs to supply.
        weights = [(p["cost_price"] or 0) * p["quantity"] for p in prepared]
        for key in ("sale_price", "fees", "shipping_cost", "deposit_amount",
                    "shipping_charged"):
            # An explicitly unknown postage COST stays unknown on every line
            # rather than being split into zeroes, which would read as free
            # postage and overstate each line's profit.
            if key == "shipping_cost" and key in data and data[key] is None:
                for p in prepared:
                    p[key] = None
                continue
            try:
                total = round(float(data.get(key) or 0), 2)
            except (TypeError, ValueError):
                raise ValueError(f"{key.replace('_', ' ').title()} must be a number")
            if key == "deposit_amount" and total < 0:
                raise ValueError("Amount received cannot be negative")
            for p, part in zip(prepared, _split_by_cost(total, weights)):
                # sale_price is per unit everywhere else, so keep it that way.
                p[key] = round(part / p["quantity"], 4) if key == "sale_price" else part

        cols = list(_PRESALE_FIELDS)
        c = conn.cursor()
        ids = []
        for p in prepared:
            c.execute(
                f"INSERT INTO presales ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                [p.get(col) for col in cols])
            ids.append(c.lastrowid)
        conn.commit()
    finally:
        conn.close()
    return {"bundle_id": bundle_id, "ids": ids}


def add_presale(data: dict):
    """Commit units of an order to a customer before the goods exist.

    Nothing is written to inventory or sales here — there is no stock yet. The
    commitment is held against the ORDER, and only becomes a real sale when the
    goods arrive and `mark_presale_arrived` runs.
    """
    customer = str(data.get("customer") or "").strip()
    if not customer:
        raise ValueError("Customer is required")
    try:
        qty = int(data.get("quantity") or 1)
    except (TypeError, ValueError):
        raise ValueError("Quantity must be a whole number")
    if qty < 1:
        raise ValueError("Quantity must be at least 1")

    payload = {k: data.get(k) for k in _PRESALE_FIELDS}
    payload["customer"] = customer
    payload["quantity"] = qty
    payload["status"] = data.get("status") or "presold"
    payload["payment_type"] = data.get("payment_type") or "deposit"
    for money in ("deposit_amount", "cost_price", "sale_price", "fees",
                  "shipping_cost", "shipping_charged"):
        # An explicit None for shipping_cost means "not known yet", and is kept
        # as NULL. What it costs to post something cannot be known before it is
        # posted, and 0 does not mean that -- it means posting was free, which
        # silently inflates the profit by the whole postage. upsert_ebay_sale
        # already takes this care for sales; presales were coercing it to 0.
        if money == "shipping_cost" and money in data and data[money] is None:
            payload[money] = None
            continue
        try:
            payload[money] = round(float(data.get(money) or 0), 2)
        except (TypeError, ValueError):
            raise ValueError(f"{money.replace('_', ' ').title()} must be a number")
        if money == "deposit_amount" and payload[money] < 0:
            raise ValueError("Amount received cannot be negative")

    conn = get_conn()
    try:
        _prepare_presale_line(conn, payload)

        cols = list(_PRESALE_FIELDS)
        c = conn.cursor()
        c.execute(
            f"INSERT INTO presales ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            [payload.get(col) for col in cols],
        )
        presale_id = c.lastrowid
        conn.commit()
    finally:
        conn.close()
    return presale_id


def presellable_remaining():
    """{order_id: units still uncommitted} — what each order was bought for,
    less what has already been presold against it.

    The same arithmetic _prepare_presale_line rejects an oversell with, lifted
    out so the match screen can stop OFFERING an order it would then refuse. An
    order with nothing left is not a candidate; showing it invites a choice that
    can only fail.
    """
    conn = get_conn()
    rows = conn.execute("""
        SELECT o.id,
               COALESCE(NULLIF(o.quantity, 0), 1) AS ordered,
               COALESCE((SELECT SUM(p.quantity) FROM presales p
                         WHERE p.order_id = o.id AND p.status = 'presold'), 0) AS taken
        FROM orders o
    """).fetchall()
    conn.close()
    return {r["id"]: max(0, int(r["ordered"]) - int(r["taken"])) for r in rows}


# Keep recognising EB Games' older deposit presales even if they predate the
# explicit amount-received field being used for other platforms.
_DEPOSIT_RETAILER = "EB Games"


def get_presales(status=None):
    conn = get_conn()
    sql = ("SELECT p.*, o.merchant AS order_merchant, o.order_number AS order_ref, "
           "       o.status AS order_status, o.expected_arrival AS order_expected_arrival "
           "FROM presales p LEFT JOIN orders o ON o.id = p.order_id")
    params = ()
    if status:
        sql += " WHERE p.status = ?"
        params = (status,)
    # By when the buyer actually bought it, newest first. Ordering by
    # release_date sorted a list of people waiting by when their goods land,
    # which groups by product rather than by sale. sold_date is NULL on rows
    # predating the column and on hand-entered ones, so created_at stands in.
    sql += " ORDER BY COALESCE(p.sold_date, p.created_at) DESC, p.id DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        qty = d.get("quantity") or 0
        d["total_sale"] = round(qty * (d.get("sale_price") or 0), 2)
        d["total_cost"] = round(qty * (d.get("cost_price") or 0), 2)
        # Postage the buyer paid is money received, so it belongs on the revenue
        # side — the opposite of shipping_cost, which is what posting it costs
        # us. Keeping them as separate figures rather than netting them off
        # keeps the unit price matching the listing.
        charged = d.get("shipping_charged") or 0
        d["total_received"] = round(d["total_sale"] + charged, 2)
        # NULL postage cost means "not posted yet, so not known" -- distinct
        # from a real 0. The profit is still shown, because a figure with one
        # unknown beats no figure, but it is flagged so it never reads as
        # settled: it can only ever come DOWN once postage is paid.
        d["shipping_unknown"] = d.get("shipping_cost") is None
        # Track partial payments on any platform. Ignore the old default
        # `deposit` label when there is no recorded payment, except for EB Games
        # rows which historically used that label to mean a real deposit.
        is_eb_deposit = _DEPOSIT_RETAILER in (
            (d.get("retailer") or ""), (d.get("order_merchant") or ""))
        d["owed_applies"] = (d.get("payment_type") == "partial" or
                             (d.get("payment_type") != "full" and
                              ((d.get("deposit_amount") or 0) > 0 or is_eb_deposit)))
        # Fees and postage are for the whole commitment, not per unit.
        d["profit"] = round(d["total_received"] - d["total_cost"]
                            - (d.get("fees") or 0) - (d.get("shipping_cost") or 0), 2)
        d["provisional"] = bool(d["shipping_unknown"])
        amount_paid = (d["total_received"] if d.get("payment_type") == "full"
                       else (d.get("deposit_amount") or 0))
        d["amount_paid"] = round(min(max(float(amount_paid), 0), d["total_received"]), 2)
        d["owed"] = round(max(d["total_received"] - d["amount_paid"], 0), 2)
        out.append(d)
    return out


def _postage_on_arrival(given, held):
    """The postage a landing presale should carry. None stays None."""
    if given is not None:
        return float(given)
    return None if held is None else float(held)


def mark_presale_arrived(presale_id, sale_date=None, shipping_cost=None):
    """The goods landed: bring them into stock, then sell the presold units.

    A bundled presale fulfils as a whole — you ship a bundle as one thing, so
    arriving one line of it and leaving the rest open would misrepresent both
    the stock and what the customer is owed.

    Both halves run on one connection so a presale can never end up half
    fulfilled — stock in with no sale recorded, or a sale with no cost basis.

    The whole ordered quantity lands, not just the presold part, so a 12-unit
    order presold 5 leaves 7 in stock afterwards. The sale then consumes FIFO
    like any other, which is what makes the profit come out right.
    """
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM presales WHERE id = ?", (presale_id,)).fetchone()
        if not row:
            return None, "Presale not found"
        presale = dict(row)
        if presale["status"] == "arrived":
            return None, "This presale has already arrived"
        siblings = []
        if presale.get("bundle_id"):
            siblings = [r["id"] for r in conn.execute(
                "SELECT id FROM presales WHERE bundle_id = ? AND status = 'presold' "
                "AND id != ? ORDER BY id", (presale["bundle_id"], presale_id)).fetchall()]

        qty = int(presale.get("quantity") or 1)
        inventory_id = presale.get("inventory_id")
        order = None
        if presale.get("order_id"):
            o = conn.execute("SELECT * FROM orders WHERE id = ?",
                             (presale["order_id"],)).fetchone()
            order = dict(o) if o else None

        # 1. Land the stock. _auto_add_inventory is idempotent per delivery, so
        #    an order already marked delivered isn't counted in twice.
        if order and (order.get("status") or "") != "delivered":
            merged = dict(order)
            merged["status"] = "delivered"
            conn.execute("UPDATE orders SET status = 'delivered', updated_at = ? WHERE id = ?",
                         (_now(), order["id"]))
            _auto_add_inventory(conn, merged)

        # 2. Find the stock the order produced.
        if not inventory_id and order:
            # An order now stocks one line per product, so take the batch for
            # the product that was presold -- the order's last batch is only
            # right when the order held one thing.
            lots = conn.execute(
                "SELECT b.inventory_id, i.product_name FROM inventory_batches b "
                "JOIN inventory i ON i.id = b.inventory_id WHERE b.order_id = ? "
                "ORDER BY b.id DESC", (order["id"],)).fetchall()
            want = {"name": presale.get("product_name")}
            b = next((l for l in lots if _same_line({"name": l["product_name"]}, want)),
                     lots[0] if lots else None)
            if b:
                inventory_id = b["inventory_id"]
            else:
                inv = conn.execute(
                    "SELECT id FROM inventory WHERE product_name = ? LIMIT 1",
                    (order.get("item_description"),)).fetchone()
                inventory_id = inv["id"] if inv else None

        # 3. Sell the presold units at the agreed price.
        taken_lots = []          # stays empty when there is no stock row to draw from
        if inventory_id:
            fifo_total, taken_lots = _consume_fifo_batches(conn, inventory_id, qty)
            unit_cost = round(fifo_total / qty, 4) if qty else 0
            conn.execute(
                "UPDATE inventory SET quantity = MAX(0, quantity - ?), updated_at = ? WHERE id = ?",
                (qty, _now(), inventory_id))
            product_name = conn.execute(
                "SELECT product_name FROM inventory WHERE id = ?",
                (inventory_id,)).fetchone()["product_name"]
        else:
            # No stock row (a presale entered by hand): fall back to the agreed
            # cost so the sale still carries a cost basis.
            unit_cost = float(presale.get("cost_price") or 0)
            product_name = presale.get("product_name")

        c = conn.cursor()
        c.execute(
            """INSERT INTO sales
               (inventory_id, product_name, quantity_sold, sale_price, cost_price,
                sale_date, order_ref, notes, status, platform, shipping_cost, fees,
                shipping_charged)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?)""",
            (inventory_id, product_name, qty,
             round(float(presale.get("sale_price") or 0), 4), unit_cost,
             sale_date or _today(),
             presale.get("customer"), presale.get("notes"),
             presale.get("platform"),
             # What posting it cost, said now if the caller knows and otherwise
             # whatever the presale already held. `or 0` used to sit here, which
             # turned the presale's deliberate "not known yet" into a confident
             # zero at the exact moment the goods became a sale -- free postage,
             # and profit overstated by the whole amount, on every presale that
             # ever landed.
             _postage_on_arrival(shipping_cost, presale.get("shipping_cost")),
             float(presale.get("fees") or 0),
             # Carried across, or the postage the buyer paid would be revenue
             # the presale knew about and the sale silently dropped.
             float(presale.get("shipping_charged") or 0)),
        )
        sale_id = c.lastrowid

        # This path inserts its sale directly rather than through record_sale,
        # so it has to record the FIFO draw itself -- otherwise reversing this
        # sale falls back to the quantity-only restore that drifts stock.
        if taken_lots:
            c.executemany(
                "INSERT INTO sale_lot_consumption "
                "(sale_id, batch_id, quantity, cost_per_unit, created_at) VALUES (?,?,?,?,?)",
                [(sale_id, t["batch_id"], t["quantity"], t["cost_per_unit"], _now())
                 for t in taken_lots])

        now = _now()
        conn.execute(
            "UPDATE presales SET status = 'arrived', sale_id = ?, inventory_id = ?, "
            "arrived_at = ?, updated_at = ? WHERE id = ?",
            (sale_id, inventory_id, now, now, presale_id))
        conn.commit()
    finally:
        conn.close()

    result = {"sale_id": sale_id, "inventory_id": inventory_id,
              "quantity": qty, "unit_cost": round(unit_cost, 2), "lines": 1}
    for sib in siblings:
        more, err = mark_presale_arrived(sib, sale_date)
        if err:
            return result, err
        result["quantity"] += more["quantity"]
        result["lines"] += more["lines"]
    return result, None


_EBAY_ORDER_IN_NOTES = re.compile(r"\beBay (\d{2}-\d{5}-\d{5})\b")


def arrive_presales_with_labels(order_id=None, shipped=()):
    """Turn eBay presales into sales once their postage is paid for on eBay.

    A presale moves on its own only when both are true: its goods have landed
    (its order is delivered, or it isn't tied to one), and a postage label
    has been bought through eBay for its eBay order. Delivery alone used to
    move it, which booked the sale with no postage as if its profit were
    settled. Discord and Facebook presales have no eBay label to wait for, so
    they only ever move by hand.

    The label is known two ways. Its charge, once eBay posts it (the morning
    after, in a daily batch), carries the cost. Before that, `shipped` names
    the eBay orders sent with an eBay label (see ebay_sync.sync_presale_shipments):
    those move straight away with their postage marked provisional, and the
    cost fills in when the charge posts.

    `order_id` limits the check to presales held against that order. Returns
    the ids of the presales moved.
    """
    shipped = set(shipped or ())
    conn = get_conn()
    try:
        labels = {r["order_id"]: r["amount"] for r in conn.execute(
            "SELECT order_id, amount FROM ebay_label_postage WHERE amount > 0")}
        sql = ("SELECT p.id, p.notes, p.bundle_id, p.order_id, o.status AS order_status "
               "FROM presales p LEFT JOIN orders o ON o.id = p.order_id "
               "WHERE p.status = 'presold' AND p.platform = 'eBay'")
        rows = [dict(r) for r in conn.execute(
            sql + (" AND p.order_id = ?" if order_id else ""),
            (order_id,) if order_id else ()).fetchall()]
        landed = {r["id"]: not r["order_id"] or r["order_status"] == "delivered"
                  for r in conn.execute(
                      "SELECT p.id, p.order_id, o.status AS order_status FROM presales p "
                      "LEFT JOIN orders o ON o.id = p.order_id WHERE p.status = 'presold'")}
        bundles = {}
        for r in conn.execute("SELECT id, bundle_id FROM presales "
                              "WHERE status = 'presold' AND bundle_id IS NOT NULL"):
            bundles.setdefault(r["bundle_id"], []).append(r["id"])
    finally:
        conn.close()

    moved, paid, pending = [], {}, []
    for r in rows:
        m = _EBAY_ORDER_IN_NOTES.search(r["notes"] or "")
        if not m or r["id"] in moved or (m.group(1) not in labels
                                        and m.group(1) not in shipped):
            continue
        # A bundle ships as one parcel and arrives as a whole, so every line
        # of it has to have landed, not just this one.
        group = bundles.get(r["bundle_id"], [r["id"]]) if r["bundle_id"] else [r["id"]]
        if not all(landed.get(pid) for pid in group):
            continue
        _, err = mark_presale_arrived(r["id"])
        if err:
            logging.getLogger("margin_mate").warning(
                "presale %s not moved on its eBay label: %s", r["id"], err)
            continue
        moved.extend(group)
        if m.group(1) in labels:
            paid[m.group(1)] = labels[m.group(1)]
        else:
            pending.extend(group)
    if moved:
        # A presale holds $0 postage when none was entered, which the label
        # step would keep as if typed. The label is the real cost, so $0 is
        # cleared to "not known" for it to fill; a figure actually entered on
        # the presale is kept, and reported beside eBay's.
        conn = get_conn()
        marks = ",".join("?" for _ in moved)
        conn.execute(
            f"UPDATE sales SET shipping_cost = NULL WHERE COALESCE(shipping_cost, 0) = 0 "
            f"AND postage_source IS NULL AND id IN "
            f"(SELECT sale_id FROM presales WHERE id IN ({marks}))", moved)
        if pending:
            # Sent on an eBay label whose charge hasn't posted: the cost is
            # coming, so the margin reads as provisional until it does.
            marks = ",".join("?" for _ in pending)
            conn.execute(
                f"UPDATE sales SET provisional = 1 WHERE shipping_cost IS NULL AND id IN "
                f"(SELECT sale_id FROM presales WHERE id IN ({marks}))", pending)
        conn.commit()
        conn.close()
    if paid:
        # The new sales carry the eBay order in their notes, which is how the
        # label finds them: this puts its cost on them, split by sale value.
        apply_label_postage(paid)
    return moved


def landed_ebay_presale_orders():
    """eBay orders whose presale has landed and is still waiting on a label
    charge: the ones worth asking eBay whether they've been sent."""
    conn = get_conn()
    try:
        labelled = {r["order_id"] for r in conn.execute(
            "SELECT order_id FROM ebay_label_postage WHERE amount > 0")}
        rows = conn.execute(
            "SELECT p.notes FROM presales p LEFT JOIN orders o ON o.id = p.order_id "
            "WHERE p.status = 'presold' AND p.platform = 'eBay' "
            "AND (p.order_id IS NULL OR o.status = 'delivered')").fetchall()
    finally:
        conn.close()
    found = {m.group(1) for r in rows
             for m in [_EBAY_ORDER_IN_NOTES.search(r["notes"] or "")] if m}
    return sorted(found - labelled)


def set_presale_status(presale_id, status):
    """Move a presale between open states.

    Arriving is not one of them — that has to go through
    `mark_presale_arrived`, which writes the stock and the sale. Flipping the
    status alone would leave a fulfilled presale with no sale behind it.
    """
    if status == "arrived":
        raise ValueError("Use mark_presale_arrived to fulfil a presale")
    if status not in ("presold", "cancelled"):
        raise ValueError("Unknown presale status")
    conn = get_conn()
    row = conn.execute("SELECT * FROM presales WHERE id = ?", (presale_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute("UPDATE presales SET status = ?, updated_at = ? WHERE id = ?",
                 (status, _now(), presale_id))
    if row["inventory_id"]:
        conn.execute("UPDATE inventory SET presale_status = ?, updated_at = ? WHERE id = ?",
                     (status, _now(), row["inventory_id"]))
    conn.commit()
    conn.close()
    return True


# What a presale may be edited to. Deliberately excludes order_id and
# inventory_id: moving a commitment to a different order changes which stock it
# draws on and what it costs, and a presold row silently repointed would
# oversell one order while freeing another. Cancel and re-add for that.
_PRESALE_EDITABLE = ("customer", "product_name", "quantity", "release_date", "sold_date",
                     "payment_type", "deposit_amount", "cost_price", "sale_price",
                     "fees", "shipping_cost", "shipping_charged", "platform", "notes")

_PRESALE_MONEY = ("deposit_amount", "cost_price", "sale_price", "fees",
                  "shipping_cost", "shipping_charged")


def update_presale(presale_id, data: dict):
    """Edit a presale in place. Returns (row, error).

    Only a presale that has not arrived can be edited: once it has, a sale
    exists with its own cost basis and consumed FIFO lots, and editing the
    commitment behind it would leave the two disagreeing with nothing to say so.

    Raising the quantity is re-checked against the order the same way adding one
    is, so an edit cannot oversell what was bought.
    """
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM presales WHERE id = ?", (presale_id,)).fetchone()
        if not row:
            return None, "Presale not found"
        current = dict(row)
        if current.get("status") == "arrived" or current.get("sale_id"):
            return None, "This presale has already arrived - edit the sale instead"

        payload = {}
        for key in _PRESALE_EDITABLE:
            if key not in data:
                continue
            value = data[key]
            if key in _PRESALE_MONEY:
                # None stays None: an unknown postage cost is not the same as
                # free postage, and coercing it to 0 inflates the profit.
                if value is None:
                    payload[key] = None
                    continue
                try:
                    payload[key] = round(float(value), 2)
                except (TypeError, ValueError):
                    return None, f"{key.replace('_', ' ').title()} must be a number"
                if key == "deposit_amount" and payload[key] < 0:
                    return None, "Amount received cannot be negative"
            elif key == "quantity":
                try:
                    qty = int(value)
                except (TypeError, ValueError):
                    return None, "Quantity must be a whole number"
                if qty < 1:
                    return None, "Quantity must be at least 1"
                payload["quantity"] = qty
            else:
                text = str(value).strip() if value is not None else None
                payload[key] = text or None

        if "customer" in payload and not payload["customer"]:
            return None, "Customer is required"

        new_qty = payload.get("quantity", current["quantity"])
        order_id = current.get("order_id")
        if order_id and new_qty > int(current["quantity"] or 0):
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if order:
                ordered = int(dict(order).get("quantity") or 1)
                others = int(conn.execute(
                    "SELECT IFNULL(SUM(quantity), 0) q FROM presales "
                    "WHERE order_id = ? AND status = 'presold' AND id != ?",
                    (order_id, presale_id)).fetchone()["q"])
                if new_qty + others > ordered:
                    return None, (f"Only {ordered - others} of {ordered} left to "
                                  f"presell on this order")

        if not payload:
            return dict(row), None
        payload["updated_at"] = _now()
        conn.execute(
            f"UPDATE presales SET {', '.join(f'{k} = ?' for k in payload)} WHERE id = ?",
            list(payload.values()) + [presale_id])
        conn.commit()
        return dict(conn.execute("SELECT * FROM presales WHERE id = ?",
                                 (presale_id,)).fetchone()), None
    finally:
        conn.close()


def delete_presale(presale_id):
    """Cancel a commitment. A bundle goes as a whole — it was sold as one lot
    for one price, so cancelling half of it would leave a customer owed an
    amount that no longer corresponds to anything."""
    conn = get_conn()
    row = conn.execute("SELECT inventory_id, bundle_id FROM presales WHERE id = ?",
                       (presale_id,)).fetchone()
    if row and row["bundle_id"]:
        cur = conn.execute("DELETE FROM presales WHERE bundle_id = ?", (row["bundle_id"],))
    else:
        cur = conn.execute("DELETE FROM presales WHERE id = ?", (presale_id,))
    # Returning the stock to the Presales view is the point of deleting.
    if row and row["inventory_id"]:
        conn.execute("UPDATE inventory SET presale_status = NULL WHERE id = ?",
                     (row["inventory_id"],))
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    return deleted


EBAY_PRO_THRESHOLD = 25000.0


def get_ebay_trailing_sales(today=None):
    """Total eBay sales over the trailing 12 months, and which fee tier that
    implies. eBay moves a seller to Pro Starter automatically above $25,000, so
    this lets the app flag the tier instead of the user guessing.

    Counts completed sales whose platform looks like eBay.
    """
    import datetime as _dt
    today = today or _dt.date.today()
    start = (today - _dt.timedelta(days=365)).isoformat()

    conn = get_conn()
    row = conn.execute(
        """SELECT COALESCE(SUM(sale_price * quantity_sold), 0) AS total,
                  COUNT(*) AS sales
           FROM sales
           WHERE status = 'completed'
             AND LOWER(IFNULL(platform, '')) LIKE '%ebay%'
             AND sale_date >= ?""",
        (start,),
    ).fetchone()
    conn.close()

    total = round(float(row["total"] or 0), 2)
    return {
        "total": total,
        "sales_count": row["sales"],
        "window_start": start,
        "window_end": today.isoformat(),
        "threshold": EBAY_PRO_THRESHOLD,
        "implied_plan": "pro" if total > EBAY_PRO_THRESHOLD else "free",
        "remaining_to_threshold": round(max(EBAY_PRO_THRESHOLD - total, 0), 2),
    }


def get_fx_rate(rate_date, base, quote):
    conn = get_conn()
    row = conn.execute(
        "SELECT rate FROM fx_rates WHERE rate_date = ? AND base = ? AND quote = ?",
        (rate_date, base, quote),
    ).fetchone()
    conn.close()
    return row["rate"] if row else None


def save_fx_rate(rate_date, base, quote, rate):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO fx_rates (rate_date, base, quote, rate) VALUES (?, ?, ?, ?)",
        (rate_date, base, quote, float(rate)),
    )
    conn.commit()
    conn.close()


def get_product_match(source_name, retailer=None):
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM product_matches WHERE source_name = ? AND retailer = ?",
        (source_name, retailer or ""),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def save_product_match(source_name, retailer, inventory_id, confidence, decided_by):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO product_matches "
        "(source_name, retailer, inventory_id, confidence, decided_by) VALUES (?, ?, ?, ?, ?)",
        (source_name, retailer or "", inventory_id, confidence, decided_by),
    )
    conn.commit()
    conn.close()


def queue_match_review(source_name, retailer, order_id, candidates, suggested_id, confidence):
    """Park an uncertain match for the user. Deduped on the pending name so a
    repeated retailer format doesn't stack up identical rows."""
    import json as _json
    conn = get_conn()
    existing = conn.execute(
        "SELECT id FROM match_queue WHERE source_name = ? AND IFNULL(retailer,'') = ? "
        "AND status = 'pending'", (source_name, retailer or ""),
    ).fetchone()
    if existing:
        conn.close()
        return existing["id"]
    c = conn.cursor()
    c.execute(
        """INSERT INTO match_queue
           (source_name, retailer, order_id, candidates, suggested_inventory_id, confidence)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (source_name, retailer, order_id, _json.dumps(candidates or []),
         suggested_id, confidence),
    )
    qid = c.lastrowid
    conn.commit()
    conn.close()
    return qid


def get_match_queue(status="pending"):
    import json as _json
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM match_queue WHERE status = ? ORDER BY created_at DESC", (status,)
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["candidates"] = _json.loads(d.get("candidates") or "[]")
        except ValueError:
            d["candidates"] = []
        out.append(d)
    return out


def resolve_match(queue_id, inventory_id):
    """Apply the user's decision and remember it, so the same retailer wording
    is never queued again. inventory_id None records a confirmed 'no match'."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM match_queue WHERE id = ?", (queue_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute("UPDATE match_queue SET status = 'resolved' WHERE id = ?", (queue_id,))
    conn.execute(
        "INSERT OR REPLACE INTO product_matches "
        "(source_name, retailer, inventory_id, confidence, decided_by) VALUES (?, ?, ?, 1.0, 'user')",
        (row["source_name"], row["retailer"] or "", inventory_id),
    )
    conn.commit()
    conn.close()
    return True


def get_dedupe_verdicts() -> dict:
    """Every cached same/different decision, keyed by pair_key."""
    conn = get_conn()
    rows = conn.execute("SELECT * FROM dedupe_verdicts").fetchall()
    conn.close()
    return {r["pair_key"]: {"same": bool(r["same"]), "confidence": r["confidence"],
                            "decided_by": r["decided_by"], "reason": r["reason"]}
            for r in rows}


def save_dedupe_verdict(key, same, confidence, decided_by, reason=None):
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO dedupe_verdicts "
        "(pair_key, same, confidence, decided_by, reason) VALUES (?, ?, ?, ?, ?)",
        (key, 1 if same else 0, confidence, decided_by, reason),
    )
    conn.commit()
    conn.close()
    return True


# Everything that points at an inventory row. Kept as one list so a merge can
# never silently miss a table: a new reference gets added here or the merge
# leaves an orphan.
_INVENTORY_REFS = (
    ("inventory_batches", "inventory_id"),
    ("sales", "inventory_id"),
    ("presales", "inventory_id"),
    ("ebay_listings", "inventory_id"),
    ("product_matches", "inventory_id"),
    ("match_queue", "suggested_inventory_id"),
)


def merge_inventory_items(keep_id, drop_id):
    """Fold `drop_id` into `keep_id` — one product, one row.

    Stock and batches move rather than being recreated, so FIFO cost basis and
    sales history survive the merge. The dropped row's wording is remembered as
    a resolved match, so the next order using it links to the survivor instead
    of splitting the product again.
    """
    keep_id, drop_id = int(keep_id), int(drop_id)
    if keep_id == drop_id:
        raise ValueError("Cannot merge an item into itself")

    conn = get_conn()
    try:
        keep = conn.execute("SELECT * FROM inventory WHERE id = ?", (keep_id,)).fetchone()
        drop = conn.execute("SELECT * FROM inventory WHERE id = ?", (drop_id,)).fetchone()
        if not keep or not drop:
            raise ValueError("Item not found")
        keep, drop = dict(keep), dict(drop)

        for table, column in _INVENTORY_REFS:
            conn.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                         (keep_id, drop_id))

        keep_qty = int(keep.get("quantity") or 0)
        drop_qty = int(drop.get("quantity") or 0)
        keep_cost = float(keep.get("cost_price") or 0)
        drop_cost = float(drop.get("cost_price") or 0)
        total_qty = keep_qty + drop_qty
        # Weighted average by the units each row is carrying, matching how
        # cost_price is maintained everywhere else. With no stock on either
        # side there is nothing to weight by, so keep the survivor's figure.
        if total_qty > 0:
            cost = round((keep_cost * keep_qty + drop_cost * drop_qty) / total_qty, 4)
        else:
            cost = keep_cost or drop_cost

        note = (f"Merged in #{drop_id} \"{drop.get('product_name')}\""
                + (f" ({drop['retailer']})" if drop.get("retailer") else "")
                + f" - {drop_qty} unit(s) @ {drop_cost:.2f}")
        notes = "\n".join(x for x in [(keep.get("notes") or "").strip(), note] if x)

        conn.execute(
            """UPDATE inventory SET quantity = ?, cost_price = ?, notes = ?,
                   sale_price = ?, release_date = ?, presale_status = ?,
                   retailer_presale = ?, sku = ?, category = ?, updated_at = ?
               WHERE id = ?""",
            (total_qty, cost, notes,
             keep.get("sale_price") or drop.get("sale_price") or 0,
             keep.get("release_date") or drop.get("release_date"),
             keep.get("presale_status") or drop.get("presale_status"),
             keep.get("retailer_presale") or drop.get("retailer_presale"),
             keep.get("sku") or drop.get("sku"),
             keep.get("category") or drop.get("category"),
             _now(), keep_id),
        )
        conn.execute("DELETE FROM inventory WHERE id = ?", (drop_id,))

        import product_matcher
        import inventory_dedupe
        conn.execute(
            "INSERT OR REPLACE INTO product_matches "
            "(source_name, retailer, inventory_id, confidence, decided_by) "
            "VALUES (?, ?, ?, 1.0, 'merge')",
            (product_matcher.normalise(drop.get("product_name")),
             drop.get("retailer") or "", keep_id),
        )
        conn.execute(
            "INSERT OR REPLACE INTO dedupe_verdicts "
            "(pair_key, same, confidence, decided_by, reason) VALUES (?, 1, 1.0, 'user', ?)",
            (inventory_dedupe.pair_key(keep.get("product_name"), drop.get("product_name")),
             "merged by user"),
        )
        conn.commit()
    finally:
        conn.close()

    return {"id": keep_id, "quantity": total_qty, "cost_price": cost,
            "merged": drop.get("product_name")}


def reject_duplicate(name_a, name_b):
    """Record that two inventory names are NOT the same product, so the scan
    stops suggesting them."""
    import inventory_dedupe
    save_dedupe_verdict(inventory_dedupe.pair_key(name_a, name_b),
                        False, 1.0, "user", "marked different by user")
    return True


def order_exists(email_uid, merchant=None, order_number=None) -> bool:
    """True if this email (by uid) or its (merchant, order_number) is already an
    order — used to flag Fetcher candidates that aren't actually new."""
    conn = get_conn()
    try:
        if email_uid and conn.execute(
                "SELECT 1 FROM orders WHERE email_uid = ?", (email_uid,)).fetchone():
            return True
        if merchant and order_number and conn.execute(
                "SELECT 1 FROM orders WHERE merchant = ? AND order_number = ?",
                (merchant, order_number)).fetchone():
            return True
        return False
    finally:
        conn.close()


def upsert_order_by_uid(data: dict):
    """Insert a new order or update status if a better status arrived."""
    conn = get_conn()
    c = conn.cursor()
    existing = c.execute(
        "SELECT * FROM orders WHERE email_uid = ?", (data.get("email_uid"),)
    ).fetchone()

    if existing:
        conn.close()
        return False  # duplicate

    # Check if same order number already exists and we should upgrade status
    order_number = data.get("order_number")
    merchant = data.get("merchant")
    new_status = data.get("status", "confirmed")
    STATUS_RANK = {"confirmed": 1, "shipped": 2, "delivered": 3, "cancelled": 4, "refunded": 4}

    if order_number and merchant:
        existing_order = c.execute(
            "SELECT * FROM orders WHERE order_number = ? AND merchant = ? ORDER BY created_at DESC LIMIT 1",
            (order_number, merchant),
        ).fetchone()
        if existing_order:
            old_status = existing_order["status"]
            if STATUS_RANK.get(new_status, 0) > STATUS_RANK.get(old_status, 0):
                update_fields = {
                    "status": new_status,
                    "email_uid": data.get("email_uid"),
                    "updated_at": _now(),
                }
                if new_status == "shipped":
                    update_fields["shipped_date"] = data.get("shipped_date") or _now()
                    update_fields["tracking_number"] = data.get("tracking_number")
                    update_fields["tracking_url"] = data.get("tracking_url")
                    update_fields["carrier"] = data.get("carrier")
                elif new_status in ("cancelled", "refunded"):
                    pass  # just status update

                set_clause = ", ".join(f"{k} = ?" for k in update_fields)
                vals = list(update_fields.values()) + [existing_order["id"]]
                c.execute(f"UPDATE orders SET {set_clause} WHERE id = ?", vals)
                if new_status == "delivered":
                    merged = dict(existing_order)
                    merged.update(data)
                    _auto_add_inventory(conn, merged)
                conn.commit()
                conn.close()
                return True
            else:
                # Just record the uid so we don't reprocess
                conn.close()
                return False

    # Insert new order
    cols = [
        "merchant", "order_number", "status", "item_description", "amount", "currency",
        "order_date", "shipped_date", "tracking_number", "tracking_url", "carrier",
        "email_subject", "email_from", "email_received_date", "email_uid", "notes", "quantity",
        "original_amount", "original_currency", "fx_rate", "fx_mid_rate", "fx_margin_pct",
    ]
    vals = [data.get(col) for col in cols]
    placeholders = ", ".join("?" for _ in cols)
    c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES ({placeholders})", vals)
    if data.get("status") == "delivered":
        # Pass the new row id so the FIFO lot is traceable back to this order.
        _auto_add_inventory(conn, {**data, "id": c.lastrowid})
    conn.commit()
    conn.close()
    return True


_STATUS_RANK = {"preorder": 1, "confirmed": 1, "shipped": 2, "delivered": 3, "cancelled": 4, "refunded": 4}


_REVERSAL_STATUS = ("cancelled", "refunded")


def _norm_line(s):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split())


def _same_line(a, b):
    """Whether two emails' lines are the same product on one order.

    By SKU when both carry one; otherwise by name, allowing one to be cut short
    -- Kmart stops at 50 characters and Amazon's subject lines trail off -- but
    never on a fragment so short that it would match anything.
    """
    if a.get("sku") and b.get("sku"):
        return str(a["sku"]).strip().lower() == str(b["sku"]).strip().lower()
    x, y = _norm_line(a.get("name")), _norm_line(b.get("name"))
    if not x or not y:
        return False
    return x == y or (min(len(x), len(y)) >= 12 and (x.startswith(y) or y.startswith(x)))


def _cancel_lines(c, order_id, cancelled):
    """Mark what a cancellation email names as cancelled; an empty list is the
    whole order. Returns True when nothing on the order is left to arrive."""
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()]
    if not cancelled:
        c.execute("UPDATE order_items SET quantity_cancelled = quantity WHERE order_id = ?",
                  (order_id,))
        return True
    for it in cancelled:
        want = int(it.get("quantity") or 1)
        for r in rows:
            live = int(r["quantity"] or 1) - int(r["quantity_cancelled"] or 0)
            if want <= 0 or live <= 0 or not _same_line(r, it):
                continue
            take = min(live, want)
            r["quantity_cancelled"] = int(r["quantity_cancelled"] or 0) + take
            c.execute("UPDATE order_items SET quantity_cancelled = ? WHERE id = ?",
                      (r["quantity_cancelled"], r["id"]))
            want -= take
        if want > 0:
            # Named but not on the order as we know it -- the confirmation never
            # arrived, or listed it differently. Keep it, cancelled, so the
            # record says what went; it cannot be counted as stock either way.
            c.execute("INSERT INTO order_items (order_id, name, sku, quantity, unit_price, "
                      "quantity_cancelled) VALUES (?,?,?,?,?,?)",
                      (order_id, it.get("name") or "(cancelled item)", it.get("sku"), want,
                       it.get("unit_price"), want))
    left = c.execute("SELECT COALESCE(SUM(quantity - COALESCE(quantity_cancelled, 0)), 0) "
                     "FROM order_items WHERE order_id = ?", (order_id,)).fetchone()[0]
    return left <= 0


def _refund_cancels_lines(c, order_id, refunded):
    """Money back on goods that never arrived is those goods cancelled.

    Mattel refunded AUD 92.00 on a $140 order -- exactly its two cars -- and
    sent no cancellation: read as money only, the cars stayed due forever. So a
    refund that the cancelled lines do not already explain cancels the live
    lines that add up to it, when exactly one set of them does. Returns True
    when that leaves nothing on the order.
    """
    from itertools import combinations
    rows = [dict(r) for r in c.execute(
        "SELECT id, quantity, unit_price, COALESCE(quantity_cancelled, 0) AS gone "
        "FROM order_items WHERE order_id = ?", (order_id,)).fetchall()]
    if not rows or any(r["unit_price"] is None for r in rows):
        return False
    explained = sum(float(r["unit_price"]) * r["gone"] for r in rows)
    owed = round(refunded - explained, 2)
    if owed <= 0.05:
        return False
    live = [r for r in rows if r["quantity"] - r["gone"] > 0]
    fits = [combo for n in range(1, len(live) + 1) for combo in combinations(live, n)
            if abs(sum(float(r["unit_price"]) * (r["quantity"] - r["gone"]) for r in combo) - owed) <= 0.05]
    if len(fits) != 1:
        return False        # ambiguous or no fit: money only, never a guess
    for r in fits[0]:
        c.execute("UPDATE order_items SET quantity_cancelled = quantity WHERE id = ?", (r["id"],))
    left = c.execute("SELECT COALESCE(SUM(quantity - COALESCE(quantity_cancelled, 0)), 0) "
                     "FROM order_items WHERE order_id = ?", (order_id,)).fetchone()[0]
    return left <= 0


def _replace_lines(c, order_id, items):
    """A fuller email's line items replace the old ones, keeping what has
    already been cancelled -- a dispatch notice re-listing the order must not
    bring a cancelled line back to life."""
    old = [dict(r) for r in c.execute(
        "SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()]
    c.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
    for it in items:
        qty = int(it.get("quantity") or 1)
        gone, price, sku = 0, it.get("unit_price"), it.get("sku")
        for r in old:
            if r.get("_used") or not _same_line(r, it):
                continue
            gone = min(qty, int(r.get("quantity_cancelled") or 0))
            # JB's tax invoice re-lists the order without prices; taking it at
            # its word left every JB line at $0 and every JB sale pure profit.
            if price is None:
                price = r.get("unit_price")
            sku = sku or r.get("sku")
            r["_used"] = True
            break
        c.execute("INSERT INTO order_items (order_id, name, sku, quantity, unit_price, "
                  "quantity_cancelled) VALUES (?,?,?,?,?,?)",
                  (order_id, it.get("name"), sku, qty, price, gone))
    # A cancelled line the fuller email no longer lists is still a cancellation.
    for r in old:
        if not r.get("_used") and int(r.get("quantity_cancelled") or 0) > 0:
            c.execute("INSERT INTO order_items (order_id, name, sku, quantity, unit_price, "
                      "quantity_cancelled) VALUES (?,?,?,?,?,?)",
                      (order_id, r["name"], r.get("sku"), r["quantity"], r.get("unit_price"),
                       r["quantity_cancelled"]))


def save_order_record(order: dict, items: list):
    """Persist a parsed retailer email (order + line items) from the parser registry.

    Each email is applied once (order_emails), and merged into the existing
    (merchant, order_number) row:

    - confirmed / shipped / delivered move the status up, never down, and
      backfill fields the earlier email lacked. Their line items replace the
      old ones, keeping what was already cancelled.
    - cancelled marks the lines it names as cancelled -- the email's own items,
      or `cancelled_items` -- and the order only becomes cancelled once nothing
      is left to arrive. No items means the whole order went.
    - refunded adds `refund_amount` to amount_refunded; the order reads as
      refunded only once the refunds cover what it cost.

    Returns the order id, or None when this email was already recorded."""
    conn = get_conn()
    c = conn.cursor()
    uid = order.get("email_uid")
    if uid and (c.execute("SELECT 1 FROM order_emails WHERE email_uid = ?", (uid,)).fetchone()
                or c.execute("SELECT 1 FROM orders WHERE email_uid = ?", (uid,)).fetchone()):
        conn.close()
        return None

    status = order.get("status") or ""
    reversal = status in _REVERSAL_STATUS
    cancelled = list(order.get("cancelled_items") or [])
    if status == "cancelled" and not cancelled:
        cancelled = list(items or [])
    refund = order.get("refund_amount")

    existing = None
    if order.get("order_number") and order.get("merchant"):
        existing = c.execute(
            "SELECT * FROM orders WHERE order_number = ? AND merchant = ? ORDER BY created_at DESC LIMIT 1",
            (order["order_number"], order["merchant"]),
        ).fetchone()

    if existing:
        order_id = existing["id"]
        current = existing["status"] or ""
        updates = {"email_uid": uid, "updated_at": _now()}
        if not reversal:
            if (current not in _REVERSAL_STATUS
                    and _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(current, 0)):
                updates["status"] = status
                if status == "shipped":
                    updates["shipped_date"] = order.get("shipped_date") or _now()
            # Only a confirmation speaks for the whole order. A dispatch notice
            # lists the parcel it is about -- Kmart's "part of your order is on
            # its way" names two lines of three -- and letting it replace the
            # lines dropped the third. Later emails only fill an empty order.
            has_lines = c.execute("SELECT 1 FROM order_items WHERE order_id = ? LIMIT 1",
                                  (order_id,)).fetchone()
            if items and (status == "confirmed" or not has_lines):
                _replace_lines(c, order_id, items)
        if status == "cancelled" and current not in _REVERSAL_STATUS:
            if _cancel_lines(c, order_id, cancelled):
                updates["status"] = "cancelled"
        if refund:
            total_refunded = round(float(existing["amount_refunded"] or 0) + float(refund), 2)
            updates["amount_refunded"] = total_refunded
            if (current not in _REVERSAL_STATUS + ("delivered",)
                    and _refund_cancels_lines(c, order_id, total_refunded)):
                updates["status"] = "cancelled"
            paid = float(existing["amount"] or order.get("amount") or 0)
            if (status == "refunded" and paid and total_refunded >= paid - 0.01
                    and current not in _REVERSAL_STATUS and current != "delivered"):
                # Every dollar back on goods that never came: none of them is
                # still due, whatever the email listed.
                updates["status"] = "refunded"
                c.execute("UPDATE order_items SET quantity_cancelled = quantity WHERE order_id = ?",
                          (order_id,))
        # Backfill fields the earlier email lacked — never blank existing data
        for f in ("item_description", "amount", "order_date", "delivery_method",
                  "estimated_delivery", "pickup_location", "quantity"):
            if order.get(f) is not None and existing[f] in (None, "") and not reversal:
                updates[f] = order[f]
        if order.get("contact_email") and not existing["contact_email"]:
            updates["contact_email"] = order["contact_email"]
        # Fresh tracking / delivery estimate always wins
        if order.get("tracking_number"):
            updates["tracking_number"] = order["tracking_number"]
            updates["tracking_url"] = order.get("tracking_url")
            updates["carrier"] = order.get("carrier")
        if order.get("estimated_delivery"):
            updates["estimated_delivery"] = order["estimated_delivery"]
        if updates.get("status") == "delivered":
            updates["delivered_at"] = order.get("delivered_at") or _now()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        c.execute(f"UPDATE orders SET {set_clause} WHERE id = ?", list(updates.values()) + [order_id])
        if updates.get("status") == "delivered":
            merged = dict(existing)
            merged.update({k: v for k, v in order.items() if v is not None})
            _auto_add_inventory(conn, merged)
    else:
        cols = [
            "merchant", "order_number", "status", "item_description", "amount", "currency",
            "order_date", "shipped_date", "tracking_number", "tracking_url", "carrier",
            "email_subject", "email_from", "email_received_date", "email_uid", "notes", "quantity",
        "original_amount", "original_currency", "fx_rate", "fx_mid_rate", "fx_margin_pct",
            "delivery_method", "estimated_delivery", "pickup_location", "amount_refunded",
            "contact_email", "delivered_at",
        ]
        row = {**order, "amount_refunded": refund}
        if status == "delivered":
            row["delivered_at"] = order.get("delivered_at") or _now()
            order = {**order, "delivered_at": row["delivered_at"]}
        placeholders = ", ".join("?" for _ in cols)
        c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES ({placeholders})",
                  [row.get(col) for col in cols])
        order_id = c.lastrowid
        if status == "cancelled":
            # First word of this order is that it went: what it names is all
            # there is to record, and all of it is cancelled.
            for it in cancelled:
                q = int(it.get("quantity") or 1)
                c.execute("INSERT INTO order_items (order_id, name, sku, quantity, unit_price, "
                          "quantity_cancelled) VALUES (?,?,?,?,?,?)",
                          (order_id, it.get("name"), it.get("sku"), q, it.get("unit_price"), q))
            items = []
        elif reversal:
            items = []

    if uid:
        c.execute("INSERT OR IGNORE INTO order_emails (email_uid, order_id) VALUES (?, ?)",
                  (uid, order_id))

    images = [(it.get("name"), it["image_url"], it.get("sku"))
              for it in (items or []) if it.get("image_url")]
    if items and not existing:
        for it in items:
            c.execute(
                "INSERT INTO order_items (order_id, name, sku, quantity, unit_price) VALUES (?,?,?,?,?)",
                (order_id, it.get("name"), it.get("sku"), it.get("quantity", 1), it.get("unit_price")),
            )
    # Stock lands per line, so the lines have to be written first.
    if not existing and status == "delivered":
        _auto_add_inventory(conn, {**order, "id": order_id})
    conn.commit()
    conn.close()

    # After the commit, and on its own connection: remembering a picture must
    # never be able to roll back an order that parsed fine. Nothing is
    # downloaded here — ingestion runs on a schedule and shouldn't need the
    # network to be up.
    if images:
        import product_images
        merchant = order.get("merchant")
        for name, url, sku in images:
            try:
                product_images.remember(sys.modules[__name__], name, url, merchant, sku)
            except Exception:               # noqa: BLE001 - a picture is never critical
                pass
        # The order's own description is what Inventory and the recap key on,
        # so point that at the same picture.
        desc = order.get("item_description")
        if desc and len(images) == 1 and desc != images[0][0]:
            try:
                product_images.remember(sys.modules[__name__], desc, images[0][1],
                                        merchant, images[0][2])
            except Exception:               # noqa: BLE001
                pass
    return order_id


def get_order_items(order_id):
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()]
    conn.close()
    return rows


# ── Kmart truncated-name repair ──────────────────────────────────────

# Kmart cuts product names at 50 characters in its emails, and the invoice is
# the ONLY Kmart mail that carries line items at all. So the single email we can
# enrich from arrives while the order is still unshipped — which is exactly when
# Kmart's guest order route returns no line items to resolve names against. The
# names become available later, on dispatch, by which point no email carries
# items and the enrichment never re-runs. These two helpers let a later email
# repair the names already in the database.

# Kmart's cut is exactly 50 characters, trimmed back to 49 where it lands on a
# space. So a truncated name is 49 or 50 characters and nothing else — a
# LENGTH >= 49 test would keep flagging names it had already repaired and
# re-query Kmart on every later email for the same order, forever.
TRUNCATED_NAME_LENGTHS = (49, 50)


def order_items_needing_names(order_number, merchant="Kmart", lengths=TRUNCATED_NAME_LENGTHS):
    """Stored line items whose name is still at the email's truncation length.

    A genuine 49- or 50-character name gets re-resolved harmlessly — the lookup
    returns the same text or a longer one — but a name of any other length is
    known-complete and is never touched.
    """
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT oi.id, oi.sku, oi.name FROM order_items oi "
        "JOIN orders o ON o.id = oi.order_id "
        "WHERE o.order_number = ? AND o.merchant = ? "
        "AND oi.sku IS NOT NULL AND oi.sku != '' "
        "AND LENGTH(oi.name) IN (" + ",".join("?" * len(lengths)) + ") "
        "ORDER BY oi.id",
        (order_number, merchant, *lengths)).fetchall()]
    conn.close()
    return rows


def apply_product_names(names, merchant="Kmart"):
    """Apply an authoritative {sku: full name} mapping supplied by the user.

    This exists because the truncation cannot be resolved automatically. Kmart
    cuts product names at 50 characters in its OWN order record, not just in the
    email — getOrderByHash returns the identical 49-character string behind the
    login — and the catalog has no entry at all for a delisted pre-order. So for
    those items no Kmart surface holds the full name, and a person supplying it
    is the only route.

    Writes to two places, and the second is the one that matters longer term:
      - every matching line item, so existing orders read correctly;
      - product_cache, which kmart_lookup consults BEFORE any live lookup, so a
        future order of the same SKU is named correctly at ingestion with no
        network call and no repeat of this exercise.
    """
    # The names file carries a "_comment" block; it is notes, not a product.
    names = {k: v for k, v in (names or {}).items() if not str(k).startswith("_")}
    conn = get_conn()
    updated = cached = 0
    unmatched = []
    try:
        for sku, name in names.items():
            sku, name = str(sku).strip(), " ".join(str(name or "").split())
            if not sku or not name:
                continue
            cur = conn.execute(
                "UPDATE order_items SET name = ? WHERE sku = ? AND name != ? AND order_id IN "
                "(SELECT id FROM orders WHERE merchant = ?)",
                (name, sku, name, merchant))
            updated += cur.rowcount
            if cur.rowcount == 0:
                still = conn.execute(
                    "SELECT 1 FROM order_items oi JOIN orders o ON o.id = oi.order_id "
                    "WHERE oi.sku = ? AND o.merchant = ? LIMIT 1", (sku, merchant)).fetchone()
                if not still:
                    unmatched.append(sku)
            conn.execute(
                "INSERT INTO product_cache (retailer, sku, product_name, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(retailer, sku) DO UPDATE SET product_name = excluded.product_name, "
                "updated_at = excluded.updated_at",
                (merchant, sku, name, _now()))
            cached += 1

        # Keep each affected order's summary line in step; it is what the Orders
        # list renders, so leaving it stale would look like nothing had changed.
        for row in conn.execute(
                "SELECT DISTINCT order_id FROM order_items WHERE sku IN (%s)"
                % ",".join("?" * len(names or {})), tuple(str(k) for k in (names or {}))).fetchall():
            parts = [r["name"] for r in conn.execute(
                "SELECT name FROM order_items WHERE order_id = ? ORDER BY id",
                (row["order_id"],)).fetchall()]
            conn.execute("UPDATE orders SET item_description = ?, updated_at = ? WHERE id = ?",
                         ("; ".join(n for n in parts if n) or None, _now(), row["order_id"]))
        conn.commit()
    finally:
        conn.close()
    return {"updated": updated, "cached": cached, "unmatched": sorted(set(unmatched))}


def all_truncated_kmart_items():
    """Every stored Kmart line item still sitting at the email's truncation cut,
    across all orders — what an account-wide name sync has to repair.

    order_items_needing_names() answers the same question for one order, driven
    by an incoming email. This one is the standalone sweep, so it is not tied to
    an email arriving.
    """
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT oi.id, oi.sku, oi.name, o.order_number FROM order_items oi "
        "JOIN orders o ON o.id = oi.order_id "
        "WHERE o.merchant = 'Kmart' AND oi.sku IS NOT NULL AND oi.sku != '' "
        "AND LENGTH(oi.name) IN (" + ",".join("?" * len(TRUNCATED_NAME_LENGTHS)) + ") "
        "ORDER BY oi.id",
        TRUNCATED_NAME_LENGTHS).fetchall()]
    conn.close()
    return rows


def set_order_item_name(item_id, name):
    """Replace one line item's name, and keep the order's summary text in step."""
    if not name:
        return False
    conn = get_conn()
    try:
        cur = conn.execute("UPDATE order_items SET name = ? WHERE id = ?", (name, item_id))
        if cur.rowcount:
            row = conn.execute(
                "SELECT order_id FROM order_items WHERE id = ?", (item_id,)).fetchone()
            if row:
                names = [r["name"] for r in conn.execute(
                    "SELECT name FROM order_items WHERE order_id = ? ORDER BY id",
                    (row["order_id"],)).fetchall()]
                conn.execute("UPDATE orders SET item_description = ?, updated_at = ? WHERE id = ?",
                             ("; ".join(n for n in names if n) or None, _now(), row["order_id"]))
        conn.commit()
        return bool(cur.rowcount)
    finally:
        conn.close()


# ── Parse-failure review queue ────────────────────────────────────────────────

def record_parse_failure(email_uid, merchant_guess, subject, from_hdr, received_date, reasons):
    """Flag an email the parsers couldn't handle for manual review (idempotent per email)."""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO parse_failures "
        "(email_uid, merchant_guess, email_subject, email_from, email_received_date, reasons) "
        "VALUES (?,?,?,?,?,?)",
        (email_uid, merchant_guess, subject, from_hdr, received_date, "; ".join(reasons or [])),
    )
    conn.commit()
    conn.close()


def get_parse_failures(status="pending"):
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM parse_failures WHERE status = ? ORDER BY created_at DESC", (status,)).fetchall()]
    conn.close()
    return rows


def resolve_parse_failure(failure_id):
    conn = get_conn()
    conn.execute("UPDATE parse_failures SET status = 'resolved' WHERE id = ?", (failure_id,))
    conn.commit()
    conn.close()


# Editing any of these on a delivered order changes the stock it produced.
_STOCK_FIELDS = ("item_description", "amount", "quantity")


def update_order(order_id, data: dict):
    conn = get_conn()
    existing = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()

    transitioning_to_delivered = False
    resync = False
    warning = None
    merged = None
    if existing:
        merged = dict(existing)
        merged.update(data)
        was_delivered = (existing["status"] or "") == "delivered"
        will_be_delivered = (merged.get("status") or "") == "delivered"

        if will_be_delivered and not was_delivered:
            transitioning_to_delivered = True
        elif was_delivered and will_be_delivered:
            # Already delivered: if the details behind its stock changed, the
            # inventory it created is now wrong and has to be rebuilt.
            if any(f in data and data[f] != existing[f] for f in _STOCK_FIELDS):
                reverted, reason = _revert_order_inventory(conn, order_id)
                if reverted:
                    resync = True
                else:
                    warning = (
                        "Inventory was not updated — " + (reason or "unknown") + "."
                        if reason != "no linked stock" else None
                    )
        elif was_delivered and not will_be_delivered:
            # Taken back out of delivered, usually a delivery recorded against
            # the wrong order: the stock it brought in never arrived either.
            # Units already sold did arrive, so those are refused rather than
            # rewriting a completed sale's cost, and the edit says so.
            reverted, reason = _revert_order_inventory(conn, order_id)
            if not reverted and reason != "no linked stock":
                warning = "Stock was left in inventory — " + reason + "."
            data.setdefault("delivered_at", None)

    data["updated_at"] = _now()
    allowed = [
        "status", "order_number", "item_description", "amount", "currency",
        "order_date", "shipped_date", "tracking_number", "tracking_url",
        "carrier", "notes", "quantity", "updated_at", "expected_arrival", "delivered_at",
    ]
    if transitioning_to_delivered and not data.get("delivered_at"):
        data["delivered_at"] = _now()
        if merged is not None:
            merged["delivered_at"] = data["delivered_at"]
    fields = {k: v for k, v in data.items() if k in allowed}
    if not fields:
        conn.close()
        return False
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [order_id]
    conn.execute(f"UPDATE orders SET {set_clause} WHERE id = ?", vals)
    if transitioning_to_delivered or resync:
        _auto_add_inventory(conn, merged)
    if transitioning_to_delivered:
        _settle_preorder_for_order(conn, order_id)
    conn.commit()
    conn.close()
    # Landing is half of what moves a presale; its eBay postage label is the
    # other (see arrive_presales_with_labels). Run after the close because it
    # opens its own connections, and after the stock is in, which it draws on.
    if transitioning_to_delivered:
        arrive_presales_with_labels(order_id=order_id)
    # Truthy dict on success (False on failure), so `if not update_order(...)`
    # still reads correctly while callers can surface `warning`.
    return {"updated": True, "warning": warning}


def duplicate_order(order_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not row:
        conn.close()
        return None
    d = dict(row)
    cols = [
        "merchant", "order_number", "status", "item_description", "amount", "currency",
        "order_date", "shipped_date", "tracking_number", "tracking_url", "carrier",
        "email_subject", "email_from", "email_received_date", "notes", "quantity",
    ]
    vals = [d.get(col) for col in cols]
    c = conn.cursor()
    c.execute(
        f"INSERT INTO orders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
        vals,
    )
    new_id = c.lastrowid
    if d.get("status") == "delivered":
        _auto_add_inventory(conn, {**d, "id": new_id})
    conn.commit()
    conn.close()
    return new_id


def delete_order(order_id):
    conn = get_conn()
    conn.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
    conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
    conn.commit()
    conn.close()


def bulk_delete_orders(ids: list):
    if not ids:
        return 0
    conn = get_conn()
    placeholders = ",".join("?" for _ in ids)
    conn.execute(f"DELETE FROM order_items WHERE order_id IN ({placeholders})", ids)
    conn.execute(f"DELETE FROM orders WHERE id IN ({placeholders})", ids)
    count = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    return count


def bulk_update_order_status(ids: list, status: str):
    if not ids:
        return 0
    valid = {"confirmed", "shipped", "delivered", "cancelled", "refunded"}
    if status not in valid:
        return 0
    conn = get_conn()
    placeholders = ",".join("?" for _ in ids)
    # Same rule as update_order: an order taken back out of delivered takes
    # its unsold stock with it. Sold stock is left where it is.
    undelivered = [] if status == "delivered" else [r["id"] for r in conn.execute(
        f"SELECT id FROM orders WHERE status = 'delivered' AND id IN ({placeholders})",
        ids).fetchall()]
    conn.execute(
        f"UPDATE orders SET status = ?, updated_at = ? WHERE id IN ({placeholders})",
        [status, _now()] + list(ids),
    )
    count = conn.execute("SELECT changes()").fetchone()[0]
    for oid in undelivered:
        _revert_order_inventory(conn, oid)
        conn.execute("UPDATE orders SET delivered_at = NULL WHERE id = ?", (oid,))
    if status == "delivered":
        rows = conn.execute(
            f"SELECT * FROM orders WHERE id IN ({placeholders})", ids
        ).fetchall()
        for row in rows:
            _auto_add_inventory(conn, dict(row))
    conn.commit()
    conn.close()
    return count


# ── Inventory ─────────────────────────────────────────────────────────────────

def get_inventory():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM inventory ORDER BY (quantity > 0) DESC, product_name COLLATE NOCASE ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def upsert_tracking_snapshot(order_id, snap: dict):
    """Store/refresh the latest courier tracking snapshot for an order (one row
    per order). `events` is stored as JSON."""
    import json as _json
    events = snap.get("events", [])
    if not isinstance(events, str):
        events = _json.dumps(events, ensure_ascii=False)
    conn = get_conn()
    conn.execute(
        "INSERT INTO tracking_snapshots (order_id, tracking_number, carrier, status, "
        "last_location, estimated_delivery, events, checked_at) VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT(order_id) DO UPDATE SET tracking_number=excluded.tracking_number, "
        "carrier=excluded.carrier, status=excluded.status, last_location=excluded.last_location, "
        "estimated_delivery=excluded.estimated_delivery, events=excluded.events, "
        "checked_at=excluded.checked_at",
        (order_id, snap.get("tracking_number"), snap.get("carrier"), snap.get("status"),
         snap.get("last_location"), snap.get("estimated_delivery"), events, _now()))
    conn.commit()
    conn.close()


def _snapshot_row_to_dict(row):
    import json as _json
    d = dict(row)
    try:
        d["events"] = _json.loads(d.get("events") or "[]")
    except (TypeError, ValueError):
        d["events"] = []
    return d


def get_tracking_snapshot(order_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM tracking_snapshots WHERE order_id = ?", (order_id,)).fetchone()
    conn.close()
    return _snapshot_row_to_dict(row) if row else None


def get_cached_product(retailer, sku):
    """Cached full product name for a retailer SKU, or None (cache miss)."""
    conn = get_conn()
    row = conn.execute(
        "SELECT product_name FROM product_cache WHERE retailer = ? AND sku = ?",
        (retailer, str(sku))).fetchone()
    conn.close()
    return row["product_name"] if row else None


def cache_product(retailer, sku, product_name):
    """Store/refresh a retailer SKU → product name mapping so future emails with
    the same SKU never need a live retailer lookup."""
    conn = get_conn()
    conn.execute(
        "INSERT INTO product_cache (retailer, sku, product_name, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(retailer, sku) DO UPDATE SET product_name = excluded.product_name, "
        "updated_at = excluded.updated_at",
        (retailer, str(sku), product_name, _now()))
    conn.commit()
    conn.close()


def list_cached_products(retailer=None, search=None, limit=500):
    """Every cached SKU → name mapping (newest first), for the dev cache manager.
    Optional retailer filter + free-text search over sku/name."""
    conn = get_conn()
    where, params = [], []
    if retailer:
        where.append("retailer = ?"); params.append(retailer)
    if search:
        where.append("(sku LIKE ? OR product_name LIKE ?)")
        params += [f"%{search}%", f"%{search}%"]
    sql = "SELECT retailer, sku, product_name, updated_at FROM product_cache"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(int(limit))
    rows = conn.execute(sql, params).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM product_cache").fetchone()[0]
    conn.close()
    return {"items": [dict(r) for r in rows], "total": total}


def delete_cached_product(retailer, sku):
    """Remove a cached mapping. Returns True if a row was deleted."""
    conn = get_conn()
    cur = conn.execute("DELETE FROM product_cache WHERE retailer = ? AND sku = ?",
                       (retailer, str(sku)))
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    return deleted


def get_inventory_item(item_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM inventory WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def build_listing_from_inventory(inv: dict) -> dict:
    """Map an inventory item to a listing draft, filling only the fields that
    carry over verbatim. Category, item specifics, photos, and the description
    are left empty — those need per-listing personalisation and pricing research."""
    sku = (inv.get("sku") or "").strip() or f"MM-INV-{inv['id']}"
    price = inv.get("sale_price")
    return {
        "sku":          sku,
        "inventory_id": inv["id"],
        "title":        inv.get("product_name") or "",
        "condition":    "NEW",
        "price":        float(price) if price else None,
        "quantity":     max(1, int(inv.get("quantity") or 1)),
        "currency":     "AUD",
        "marketplace":  "EBAY_AU",
        "category_id":  None,
        "aspects":      {},
    }


def get_listing_for_inventory(inv_id):
    """Return an existing editable (draft/error) listing linked to this inventory
    item, so we reuse it instead of creating duplicate drafts. Published/ended
    listings are ignored — those are done."""
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM ebay_listings WHERE inventory_id = ? AND status IN ('draft', 'error') "
        "ORDER BY updated_at DESC LIMIT 1", (inv_id,)).fetchone()
    conn.close()
    return _listing_row_to_dict(row) if row else None


def get_untracked_order_items():
    """Return distinct item_descriptions from orders not yet in inventory."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT DISTINCT item_description, merchant, order_date
        FROM orders
        WHERE item_description IS NOT NULL AND item_description != ''
          AND item_description NOT IN (SELECT product_name FROM inventory)
        ORDER BY item_description
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_inventory_item(data: dict):
    conn = get_conn()
    c = conn.cursor()
    cols = ["product_name", "retailer", "order_number", "quantity", "cost_price", "sale_price", "notes"]
    vals = [data.get(col) for col in cols]
    c.execute(
        f"INSERT INTO inventory ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
        vals,
    )
    item_id = c.lastrowid
    conn.commit()
    conn.close()
    return item_id


def update_inventory_item(item_id, data: dict):
    conn = get_conn()
    data["updated_at"] = _now()
    allowed = ["product_name", "retailer", "order_number", "quantity", "cost_price", "sale_price", "notes", "updated_at"]
    fields = {k: v for k, v in data.items() if k in allowed}
    if not fields:
        conn.close()
        return False
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [item_id]
    conn.execute(f"UPDATE inventory SET {set_clause} WHERE id = ?", vals)
    conn.commit()
    conn.close()
    return True


def delete_inventory_item(item_id):
    conn = get_conn()
    conn.execute("DELETE FROM inventory WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()


# ── Sales ─────────────────────────────────────────────────────────────────────

def record_sale(data: dict):
    conn = get_conn()
    c = conn.cursor()

    is_presale = data.get("status") == "presale"
    inventory_id = data.get("inventory_id")
    qty = int(data.get("quantity_sold", 1))

    item = None
    if inventory_id:
        item = c.execute("SELECT * FROM inventory WHERE id = ?", (inventory_id,)).fetchone()
        if not item:
            conn.close()
            return None, "Inventory item not found"
        if not is_presale and item["quantity"] < qty:
            conn.close()
            return None, f"Only {item['quantity']} in stock"

    sale_price = round(float(data.get("sale_price") or 0) / qty, 4) if qty > 0 else 0
    product_name = (item["product_name"] if item else None) or data.get("product_name") or ""

    taken_lots = []
    if not is_presale and inventory_id and item:
        # FIFO: consume oldest batches and use their actual cost
        fifo_total, taken_lots = _consume_fifo_batches(conn, inventory_id, qty)
        cost_price = round(fifo_total / qty, 4) if qty else 0
    else:
        cost_price = float(item["cost_price"] if item else (data.get("cost_price") or 0))
        if not cost_price and data.get("preorder_id"):
            preorder = c.execute("SELECT unit_cost FROM preorders WHERE id = ?", (data["preorder_id"],)).fetchone()
            if preorder:
                cost_price = float(preorder["unit_cost"] or 0)

    c.execute(
        """INSERT INTO sales
           (inventory_id, product_name, quantity_sold, sale_price, cost_price, sale_date, order_ref, notes, status, platform, preorder_id, shipping_cost, fees)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            inventory_id,
            product_name,
            qty,
            sale_price,
            cost_price,
            data.get("sale_date") or datetime.utcnow().date().isoformat(),
            data.get("order_ref"),
            data.get("notes"),
            "presale" if is_presale else "completed",
            data.get("platform") or None,
            data.get("preorder_id") or None,
            float(data.get("shipping_cost") or 0),
            float(data.get("fees") or 0),
        ),
    )

    if not is_presale and item:
        c.execute(
            "UPDATE inventory SET quantity = quantity - ?, updated_at = ? WHERE id = ?",
            (qty, _now(), item["id"]),
        )

    sale_id = c.lastrowid

    if taken_lots:
        now = _now()
        c.executemany(
            "INSERT INTO sale_lot_consumption "
            "(sale_id, batch_id, quantity, cost_per_unit, created_at) VALUES (?,?,?,?,?)",
            [(sale_id, t["batch_id"], t["quantity"], t["cost_per_unit"], now)
             for t in taken_lots])

    conn.commit()
    conn.close()
    return sale_id, None


def fulfill_presale(sale_id, shipping_cost=None):
    conn = get_conn()
    c = conn.cursor()
    sale = c.execute("SELECT * FROM sales WHERE id = ? AND status = 'presale'", (sale_id,)).fetchone()
    if not sale:
        conn.close()
        return False, "Pre-sale not found"

    inventory_id = sale["inventory_id"]
    preorder_arrived = False

    # Auto-arrive the linked preorder if it hasn't been received yet
    if sale["preorder_id"] and not inventory_id:
        preorder = c.execute("SELECT * FROM preorders WHERE id = ?", (sale["preorder_id"],)).fetchone()
        if preorder:
            if preorder["status"] != "arrived":
                total_cost = round(int(preorder["quantity"] or 1) * float(preorder["unit_cost"] or 0), 2)
                now = _now()
                # Same route as marking it arrived by hand, so fulfilling a
                # presale doesn't leave a pre-order with no order behind it.
                arrived = dict(preorder)
                arrived["arrived_at"] = now
                order_id = _preorder_to_order(conn, arrived)
                conn.execute(
                    "UPDATE preorders SET status = 'arrived', amount_paid = ?, arrived_at = ?, "
                    "updated_at = ?, order_id = ? WHERE id = ?",
                    (total_cost, now, now, order_id, preorder["id"]),
                )
                preorder_arrived = True
            # Resolve inventory item by product name
            inv_item = conn.execute(
                "SELECT id FROM inventory WHERE product_name = ? LIMIT 1",
                (preorder["product_name"],),
            ).fetchone()
            if inv_item:
                inventory_id = inv_item["id"]
                conn.execute("UPDATE sales SET inventory_id = ? WHERE id = ?", (inventory_id, sale_id))

    if inventory_id:
        item = c.execute("SELECT * FROM inventory WHERE id = ?", (inventory_id,)).fetchone()
        if not item:
            conn.close()
            return False, "Linked inventory item not found"
        if item["quantity"] < sale["quantity_sold"]:
            conn.close()
            return False, f"Only {item['quantity']} in stock"
        _consume_fifo_batches(conn, inventory_id, sale["quantity_sold"])
        c.execute(
            "UPDATE inventory SET quantity = quantity - ?, updated_at = ? WHERE id = ?",
            (sale["quantity_sold"], _now(), inventory_id),
        )

    update = "UPDATE sales SET status = 'completed'"
    params = []
    if shipping_cost is not None:
        update += ", shipping_cost = ?"
        params.append(float(shipping_cost))
    update += " WHERE id = ?"
    params.append(sale_id)
    c.execute(update, params)
    conn.commit()
    conn.close()
    return True, {"preorder_arrived": preorder_arrived}


def get_sales():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM sales ORDER BY sale_date DESC, created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_sale(sale_id, data):
    """Edit a sale while keeping its FIFO stock consumption in balance.

    Prices in the sales table are per unit. When a completed stock sale's
    quantity changes, its old lots are restored and the new quantity is
    consumed FIFO again, so both inventory and cost basis stay consistent.
    """
    import json
    import math

    allowed = {"quantity_sold", "sale_price", "shipping_cost", "shipping_charged",
               "fees", "sale_date", "platform", "order_ref", "notes"}
    edits = {k: data[k] for k in allowed if k in data}
    if not edits:
        return None, "No editable sale fields supplied"

    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("BEGIN IMMEDIATE")
        sale = c.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
        if not sale:
            conn.rollback()
            return None, "Sale not found"

        if "quantity_sold" in edits:
            try:
                raw_qty = edits["quantity_sold"]
                qty_num = float(raw_qty)
            except (TypeError, ValueError):
                conn.rollback()
                return None, "Quantity must be a whole number"
            if isinstance(raw_qty, bool) or not math.isfinite(qty_num) or not qty_num.is_integer():
                conn.rollback()
                return None, "Quantity must be a whole number"
            qty = int(qty_num)
            if qty < 1:
                conn.rollback()
                return None, "Quantity must be at least 1"
            edits["quantity_sold"] = qty

        for key in ("sale_price", "shipping_cost", "shipping_charged", "fees"):
            if key not in edits or edits[key] is None or edits[key] == "":
                if key == "shipping_cost" and key in edits:
                    edits[key] = None
                elif key in edits:
                    conn.rollback()
                    return None, f"{key.replace('_', ' ').capitalize()} must be a number"
                continue
            try:
                value = float(edits[key])
            except (TypeError, ValueError):
                conn.rollback()
                return None, f"{key.replace('_', ' ').capitalize()} must be a number"
            if not math.isfinite(value) or value < 0:
                conn.rollback()
                return None, f"{key.replace('_', ' ').capitalize()} must be zero or more"
            edits[key] = round(value, 4 if key == "sale_price" else 2)

        changed = {k for k, v in edits.items() if k not in ("cost_price", "postage_source")
                   and v != sale[k]}
        old_qty = int(sale["quantity_sold"] or 1)
        new_qty = int(edits.get("quantity_sold", old_qty))
        completed_stock_sale = ((sale["status"] or "completed") == "completed"
                                and sale["inventory_id"] is not None)
        if new_qty != old_qty and completed_stock_sale:
            if not _restore_sale_lots(conn, sale_id):
                c.execute("UPDATE inventory SET quantity = quantity + ?, updated_at = ? WHERE id = ?",
                          (old_qty, _now(), sale["inventory_id"]))
            item = c.execute("SELECT * FROM inventory WHERE id = ?",
                             (sale["inventory_id"],)).fetchone()
            if not item:
                conn.rollback()
                return None, "Linked inventory item not found"
            if int(item["quantity"] or 0) < new_qty:
                conn.rollback()
                return None, f"Only {item['quantity']} in stock after restoring this sale"
            total_cost, taken = _consume_fifo_batches(conn, sale["inventory_id"], new_qty)
            edits["cost_price"] = round(total_cost / new_qty, 4)
            c.execute("UPDATE inventory SET quantity = quantity - ?, updated_at = ? WHERE id = ?",
                      (new_qty, _now(), sale["inventory_id"]))
            c.execute("DELETE FROM sale_lot_consumption WHERE sale_id = ?", (sale_id,))
            if taken:
                now = _now()
                c.executemany(
                    "INSERT INTO sale_lot_consumption (sale_id,batch_id,quantity,cost_per_unit,created_at) VALUES (?,?,?,?,?)",
                    [(sale_id, t["batch_id"], t["quantity"], t["cost_per_unit"], now) for t in taken])

        if "shipping_cost" in edits and "shipping_cost" in changed:
            edits["postage_source"] = "manual" if edits["shipping_cost"] is not None else None

        if sale["source"] == "ebay":
            overrides = json.loads(sale["sync_overrides"] or "{}")
            for key in ("quantity_sold", "sale_price", "fees", "shipping_charged"):
                if key in changed:
                    overrides[key] = True
            edits["sync_overrides"] = json.dumps(overrides, separators=(",", ":"))

        c.execute(f"UPDATE sales SET {', '.join(f'{k} = ?' for k in edits)} WHERE id = ?",
                  list(edits.values()) + [sale_id])
        updated = dict(c.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone())
        conn.commit()
        return updated, None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fill_missing_items(email_uid, item_description=None, order_date=None):
    """Backfill item_description and/or order_date for an already-recorded order."""
    if not item_description and not order_date:
        return False
    conn = get_conn()
    if item_description:
        conn.execute(
            """UPDATE orders SET item_description = ?, updated_at = ?
               WHERE email_uid = ?
               AND (item_description IS NULL OR item_description = '')""",
            (item_description, _now(), email_uid),
        )
    if order_date:
        conn.execute(
            """UPDATE orders SET order_date = ?, updated_at = ?
               WHERE email_uid = ?
               AND (order_date IS NULL OR order_date = '' OR order_date LIKE '2026-03-17%')""",
            (order_date, _now(), email_uid),
        )
    conn.commit()
    conn.close()
    return True


def fill_missing_tracking(email_uid, tracking_number, carrier, tracking_url):
    """Backfill tracking data — always update tracking_url/carrier if we now have them."""
    if not tracking_number:
        return False
    conn = get_conn()
    conn.execute(
        """UPDATE orders SET
               tracking_number = ?,
               carrier = COALESCE(?, carrier),
               tracking_url = COALESCE(?, tracking_url),
               updated_at = ?
           WHERE email_uid = ?""",
        (tracking_number, carrier, tracking_url, _now(), email_uid),
    )
    # Also patch any order that shares the same tracking_number but has no URL yet
    if tracking_url:
        conn.execute(
            """UPDATE orders SET
                   carrier = COALESCE(carrier, ?),
                   tracking_url = ?,
                   updated_at = ?
               WHERE tracking_number = ?
               AND (tracking_url IS NULL OR tracking_url = '')""",
            (carrier, tracking_url, _now(), tracking_number),
        )
    conn.commit()
    conn.close()
    return True


# Carrier name → tracking URL template
_CARRIER_URL_TEMPLATES = {
    "Australia Post":   "https://auspost.com.au/mypost/track/#/details/{}",
    "StarTrack":        "https://startrack.com.au/track-and-trace/?ref={}",
    "Couriers Please":  "https://couriersplease.com.au/Track/Summary?consignmentNumber={}",
    "Amazon Logistics": "https://track.amazon.com.au/tracking/{}",
    "FedEx":            "https://www.fedex.com/apps/fedextrack/?tracknumbers={}",
    "DHL":              "https://www.dhl.com/au-en/home/tracking.html?tracking-id={}",
    "UPS":              "https://www.ups.com/track?tracknum={}",
    "Sendle":           "https://track.sendle.com/tracking?ref={}",
    "Aramex/Fastway":   "https://www.aramex.com.au/tools/track?l={}",
    "Hunter Express":   "https://www.hunterexpress.com.au/track?ref={}",
    "TNT":              "https://www.tnt.com/express/en_au/site/shipping-tools/tracking.html?searchType=CON&cons={}",
    "GoPeople":         "https://www.gopeople.com.au/tracking/?code={}",
}


def rebuild_tracking_urls():
    """Fix any shipped orders that have a carrier but are missing a tracking URL."""
    conn = get_conn()
    rows = conn.execute(
        """SELECT id, tracking_number, carrier FROM orders
           WHERE status = 'shipped'
           AND tracking_number IS NOT NULL AND tracking_number != ''
           AND (tracking_url IS NULL OR tracking_url = '')
           AND carrier IS NOT NULL AND carrier != ''"""
    ).fetchall()
    for row in rows:
        tpl = _CARRIER_URL_TEMPLATES.get(row["carrier"])
        if tpl:
            conn.execute(
                "UPDATE orders SET tracking_url = ?, updated_at = ? WHERE id = ?",
                (tpl.format(row["tracking_number"]), _now(), row["id"]),
            )
    conn.commit()
    conn.close()
    return len(rows)


def _restore_sale_lots(conn, sale_id):
    """Put a sale's units back in the lots they came from.

    Returns True when the lots were restored, False when this sale predates the
    consumption ledger -- its lots are unknowable, so the caller falls back to
    restoring inventory.quantity rather than inventing one.
    """
    rows = conn.execute(
        "SELECT batch_id, quantity FROM sale_lot_consumption WHERE sale_id = ?",
        (sale_id,)).fetchall()
    if not rows:
        return False
    inv_ids = set()
    for r in rows:
        conn.execute(
            "UPDATE inventory_batches SET quantity_remaining = quantity_remaining + ? "
            "WHERE id = ?", (r["quantity"], r["batch_id"]))
        row = conn.execute("SELECT inventory_id FROM inventory_batches WHERE id = ?",
                           (r["batch_id"],)).fetchone()
        if row:
            inv_ids.add(row["inventory_id"])
    conn.execute("DELETE FROM sale_lot_consumption WHERE sale_id = ?", (sale_id,))
    for inv_id in inv_ids:
        _recompute_inventory_from_batches(conn, inv_id)
    return True


def delete_sale(sale_id):
    conn = get_conn()
    sale = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
    # Only restore inventory if the sale was actually fulfilled (not a presale)
    if sale and sale["inventory_id"] and (sale["status"] or "completed") == "completed":
        # Exact restore when we know the lots; otherwise the legacy behaviour,
        # which leaves quantity and lots out of step but is the best available
        # for a sale recorded before the ledger existed.
        if not _restore_sale_lots(conn, sale_id):
            conn.execute(
                "UPDATE inventory SET quantity = quantity + ?, updated_at = ? WHERE id = ?",
                (sale["quantity_sold"], _now(), sale["inventory_id"]),
            )
    conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
    conn.commit()
    conn.close()


# ── Pre-orders ────────────────────────────────────────────────────────────────

def get_preorders(include_arrived=False):
    """Open pre-orders. Arrived ones are excluded: they've become orders and
    live in Orders now, so leaving them here would list the same goods twice.
    The rows are kept (payment history), just not shown."""
    conn = get_conn()
    where = "" if include_arrived else " WHERE status != 'arrived' OR order_id IS NULL"
    rows = conn.execute(
        f"SELECT * FROM preorders{where} ORDER BY CASE status WHEN 'pending' THEN 0 "
        "WHEN 'arrived' THEN 1 ELSE 2 END, expected_date ASC, created_at DESC"
    ).fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        total = (d.get("quantity") or 0) * (d.get("unit_cost") or 0)
        d["total_cost"] = round(total, 2)
        d["amount_owed"] = round(max(total - (d.get("amount_paid") or 0), 0), 2)
        result.append(d)
    return result


def add_preorder(data: dict):
    conn = get_conn()
    c = conn.cursor()
    cols = ["product_name", "supplier", "order_number", "quantity", "unit_cost", "amount_paid", "expected_date", "status", "notes"]
    vals = [data.get(col) for col in cols]
    c.execute(
        f"INSERT INTO preorders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
        vals,
    )
    item_id = c.lastrowid
    conn.commit()
    conn.close()
    return item_id


def duplicate_preorder(item_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM preorders WHERE id = ?", (item_id,)).fetchone()
    if not row:
        conn.close()
        return None
    d = dict(row)
    cols = ["product_name", "supplier", "order_number", "quantity", "unit_cost", "amount_paid", "expected_date", "status", "notes"]
    vals = [d.get(col) for col in cols]
    c = conn.cursor()
    c.execute(
        f"INSERT INTO preorders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
        vals,
    )
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    return new_id


def _ensure_preorder_order(conn, preorder: dict):
    """The orders row standing for an OPEN pre-order, created once.

    Status `preorder`, so it shows in Orders as its own section and reaches
    Presales (which reads orders) without landing any stock -- stock only lands
    when the order becomes `delivered`.

    `amount` is the full commitment, not the deposit: _auto_add_inventory
    derives cost per unit from amount / quantity, so a deposit here would cost
    the goods at a fraction of what they really cost.

    Deliberately does NOT set expected_arrival -- that is the user's manual
    override, and resolve_expected_arrival already reads the street date from
    preorders.expected_date by order_number.
    """
    existing = preorder.get("order_id")
    if existing and conn.execute(
        "SELECT 1 FROM orders WHERE id = ?", (existing,)
    ).fetchone():
        return existing

    qty = int(preorder.get("quantity") or 1)
    amount = round(qty * float(preorder.get("unit_cost") or 0), 2)
    cols = ["merchant", "order_number", "status", "item_description",
            "amount", "quantity", "order_date", "notes"]
    vals = ["EB Games", preorder.get("order_number") or "", "preorder",
            preorder.get("product_name"), amount, qty,
            (preorder.get("created_at") or _now())[:10], preorder.get("notes")]
    c = conn.cursor()
    c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES "
              f"({', '.join('?' for _ in cols)})", vals)
    order_id = c.lastrowid
    conn.execute("UPDATE preorders SET order_id = ? WHERE id = ?",
                 (order_id, preorder["id"]))
    return order_id


def _settle_preorder_for_order(conn, order_id):
    """Mark the pre-order behind a delivered order fully paid.

    The balance is settled by SETTING amount_paid to the full cost, never by
    adding to it, so delivering twice cannot bill the goods twice.

    Guarded by `status != 'arrived'` in the WHERE clause rather than a prior
    read: concurrent deliveries would both pass a read-based check.
    """
    row = conn.execute(
        "SELECT id, quantity, unit_cost FROM preorders WHERE order_id = ?",
        (order_id,)).fetchone()
    if not row:
        return False
    total = round(int(row["quantity"] or 1) * float(row["unit_cost"] or 0), 2)
    now = _now()
    cur = conn.execute(
        "UPDATE preorders SET status = 'arrived', amount_paid = ?, "
        "arrived_at = ?, updated_at = ? WHERE id = ? AND IFNULL(status,'') != 'arrived'",
        (total, now, now, row["id"]))
    return cur.rowcount > 0


def _preorder_to_order(conn, preorder: dict, add_stock=True):
    """Turn an arrived pre-order into a real, delivered order.

    A pre-order is a commitment; once it lands it is an order like any other,
    so it belongs in Orders with everything else rather than lingering in a
    separate list. The order then owns the stock — `_auto_add_inventory` writes
    a FIFO batch carrying `order_id`, so the goods are traceable back to it,
    which is not something the old pre-order path did.

    `add_stock=False` is for reconstructing an order behind a pre-order that
    already delivered its stock the old way; writing it again would count the
    same goods twice.
    """
    product_name = (preorder.get("product_name") or "").strip()
    if not product_name:
        return None

    # Already converted: hand back the order it made rather than minting a
    # second one. The caller's status check happens before its write, so two
    # arrivals racing each other can both reach here believing they're first.
    existing_order = preorder.get("order_id")
    if existing_order and conn.execute(
        "SELECT 1 FROM orders WHERE id = ?", (existing_order,)
    ).fetchone():
        return existing_order

    qty = int(preorder.get("quantity") or 1)
    amount = round(qty * float(preorder.get("unit_cost") or 0), 2)
    when = (preorder.get("arrived_at") or _now())[:10]

    order = {
        "merchant": preorder.get("supplier") or "Pre-order",
        "order_number": preorder.get("order_number") or "",
        "status": "delivered",
        "item_description": product_name,
        "amount": amount,
        "quantity": qty,
        "order_date": (preorder.get("created_at") or when)[:10],
        "notes": preorder.get("notes"),
    }
    cols = list(order)
    c = conn.cursor()
    c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
              [order[k] for k in cols])
    order_id = c.lastrowid

    if add_stock:
        order["id"] = order_id
        _auto_add_inventory(conn, order)
    return order_id


def _preorder_arrived_to_inventory(conn, preorder: dict):
    """Add pre-order stock to inventory when it arrives."""
    product_name = (preorder.get("product_name") or "").strip()
    if not product_name:
        return
    qty       = int(preorder.get("quantity") or 1)
    unit_cost = float(preorder.get("unit_cost") or 0)

    existing = conn.execute(
        "SELECT id, quantity, cost_price FROM inventory WHERE product_name = ? LIMIT 1", (product_name,)
    ).fetchone()

    if existing:
        old_qty = int(existing["quantity"] or 0)
        old_cost = float(existing["cost_price"] or 0)
        new_qty = old_qty + qty
        avg_cost = round((old_cost * old_qty + unit_cost * qty) / new_qty, 4) if new_qty else 0
        conn.execute(
            "UPDATE inventory SET quantity = ?, cost_price = ?, updated_at = ? WHERE id = ?",
            (new_qty, avg_cost, _now(), existing["id"]),
        )
        _insert_inventory_batch(conn, existing["id"], qty, unit_cost)
    else:
        conn.execute(
            """INSERT INTO inventory (product_name, retailer, order_number, quantity, cost_price, sale_price)
               VALUES (?, ?, ?, ?, ?, 0)""",
            (product_name, preorder.get("supplier"), preorder.get("order_number"), qty, unit_cost),
        )
        inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        _insert_inventory_batch(conn, inv_id, qty, unit_cost)


def update_preorder(item_id, data: dict):
    conn = get_conn()

    # Detect transition to "arrived" so we can push stock to inventory
    transitioning_to_arrived = False
    if data.get("status") == "arrived":
        existing = conn.execute("SELECT * FROM preorders WHERE id = ?", (item_id,)).fetchone()
        if existing and existing["status"] != "arrived":
            transitioning_to_arrived = True
            # Merge incoming data over existing so helper has the final values
            merged = dict(existing)
            merged.update(data)
            # Mark as fully paid and record arrival timestamp
            qty       = int(merged.get("quantity") or 1)
            unit_cost = float(merged.get("unit_cost") or 0)
            data["amount_paid"] = round(qty * unit_cost, 2)
            data["arrived_at"]  = _now()

    data["updated_at"] = _now()
    allowed = ["product_name", "supplier", "order_number", "quantity", "unit_cost", "amount_paid",
               "expected_date", "status", "notes", "updated_at", "arrived_at", "order_id"]
    fields = {k: v for k, v in data.items() if k in allowed}
    if not fields:
        conn.close()
        return False
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [item_id]
    # The arrival guard has to BE the write. Checking the status in a separate
    # read lets concurrent requests — six impatient clicks on ✓ Arrived — all
    # see "pending" before any of them commits, and every one then lands the
    # stock again. Making the status change conditional means SQLite settles
    # it: exactly one UPDATE matches, and the losers do no work.
    guard = " AND status != 'arrived'" if transitioning_to_arrived else ""
    cur = conn.execute(f"UPDATE preorders SET {set_clause} WHERE id = ?{guard}", vals)
    if transitioning_to_arrived and cur.rowcount == 0:
        conn.commit()
        conn.close()
        return True

    if transitioning_to_arrived:
        # Becomes a delivered order, which brings the stock in with it. The
        # pre-order row is kept for its payment history but drops out of the
        # Pre-orders list — the order carries it from here.
        merged["arrived_at"] = data["arrived_at"]
        # An open pre-order already has an order (sync makes one). Arrival means
        # that order is delivered -- flip it and let the delivered path land the
        # stock. Calling _preorder_to_order here would return the existing id
        # and skip _auto_add_inventory entirely, so nothing would arrive.
        order_id = merged.get("order_id") or _preorder_to_order(conn, merged)
        if order_id:
            conn.execute("UPDATE preorders SET order_id = ? WHERE id = ?",
                         (order_id, item_id))
            row = conn.execute("SELECT * FROM orders WHERE id = ?",
                               (order_id,)).fetchone()
            if row and (row["status"] or "") != "delivered":
                delivered = dict(row)
                delivered["status"] = "delivered"
                conn.execute(
                    "UPDATE orders SET status = 'delivered', updated_at = ? "
                    "WHERE id = ? AND status != 'delivered'", (_now(), order_id))
                _auto_add_inventory(conn, delivered)

    conn.commit()
    conn.close()
    return True


def delete_preorder(item_id):
    conn = get_conn()
    conn.execute("DELETE FROM preorders WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()


# ── eBay order sync ───────────────────────────────────────────────────────────

def get_ebay_sync_state():
    conn = get_conn()
    row = conn.execute("SELECT * FROM ebay_sync_state WHERE id = 1").fetchone()
    conn.close()
    return dict(row) if row else {}


def set_ebay_sync_state(**fields):
    """Update the single sync-state row. Unknown keys are ignored."""
    allowed = ("cursor_modified_at", "last_run_at", "last_success_at", "last_error",
               "labels_checked_at", "labels_error")
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return False
    conn = get_conn()
    conn.execute(f"UPDATE ebay_sync_state SET {', '.join(f'{k} = ?' for k in sets)} "
                 "WHERE id = 1", list(sets.values()))
    conn.commit()
    conn.close()
    return True


def add_review_item(source, ref, reason, **fields):
    """Queue a line we will not guess at. Idempotent on (source, ref)."""
    conn = get_conn()
    conn.execute(
        "INSERT OR IGNORE INTO review_items (source, ref, title, sku, listing_id, "
        "quantity, sale_price, payload, reason, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,'open',?)",
        (source, ref, fields.get("title"), fields.get("sku"), fields.get("listing_id"),
         fields.get("quantity"), fields.get("sale_price"), fields.get("payload"),
         reason, _now()))
    conn.commit()
    conn.close()
    return True


def dismissed_refs(source="ebay"):
    """The order lines already dismissed, as their refs.

    Dismissal is remembered per LINE, not per listing. It used to be written
    into ebay_match_map against the listing, so turning down one buyer's order
    silently blocked every other order of the same listing — five real unshipped
    sales went missing that way, because the same poster sold to several people.
    """
    conn = get_conn()
    rows = conn.execute(
        "SELECT ref FROM review_items WHERE source = ? AND status = 'dismissed'",
        (source,)).fetchall()
    conn.close()
    return {r["ref"] for r in rows}


def get_review_items(status="open"):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM review_items WHERE status = ? ORDER BY id DESC",
                        (status,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def resolve_review_item(item_id, status="resolved"):
    conn = get_conn()
    conn.execute("UPDATE review_items SET status = ? WHERE id = ?", (status, item_id))
    conn.commit()
    conn.close()
    return True


def ebay_match_key(sku=None, listing_id=None, title=None):
    """How a remembered decision is looked up.

    Listing id when eBay gives one, else the title -- which is all most of
    these listings actually have. Lower-cased and squashed so trivial
    whitespace edits on eBay do not lose the mapping.
    """
    import re as _re
    if listing_id:
        return f"listing:{listing_id}"
    if sku:
        return f"sku:{str(sku).strip().lower()}"
    return "title:" + _re.sub(r"\s+", " ", (title or "").strip().lower())


def remember_ebay_match(match_key, inventory_id=None, order_id=None, ignored=0, note=None,
                        units_per_sale=1):
    """Record a decision so the next sync applies it without asking.

    `units_per_sale` is how many of YOUR units one sold eBay unit represents --
    5 for a "5x ..." bundle listing, which eBay reports as quantity 1.
    """
    conn = get_conn()
    conn.execute(
        "INSERT INTO ebay_match_map (match_key, inventory_id, order_id, ignored, "
        "units_per_sale, note, created_at) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(match_key) DO UPDATE SET inventory_id=excluded.inventory_id, "
        "order_id=excluded.order_id, ignored=excluded.ignored, "
        "units_per_sale=excluded.units_per_sale, note=excluded.note",
        (match_key, inventory_id, order_id, 1 if ignored else 0,
         max(1, int(units_per_sale or 1)), note, _now()))
    conn.commit()
    conn.close()
    return True


def get_ebay_match(match_key):
    conn = get_conn()
    row = conn.execute("SELECT * FROM ebay_match_map WHERE match_key = ?",
                       (match_key,)).fetchone()
    conn.close()
    return dict(row) if row else None


def dismiss_review_items(ids=None, shipped_only=False):
    """Close review items without recording a sale.

    `shipped_only` is the backlog case: everything eBay had already shipped was
    entered by hand long before sync existed, so importing it would double the
    ledger. Judged per LINE from the stored payload, because a part-shipped
    order has one line out and one still on the shelf.
    """
    import json as _json
    conn = get_conn()
    rows = conn.execute("SELECT * FROM review_items WHERE status = 'open'").fetchall()
    hit = []
    for r in rows:
        if ids is not None and r["id"] not in ids:
            continue
        if shipped_only:
            payload = _json.loads(r["payload"] or "{}")
            if payload.get("lineItemFulfillmentStatus") != "FULFILLED":
                continue
        hit.append(dict(r))
    for r in hit:
        conn.execute("UPDATE review_items SET status = 'dismissed' WHERE id = ?", (r["id"],))
    conn.commit()
    conn.close()
    return len(hit)


def find_inventory_for_ebay(sku=None, listing_id=None, title=None):
    """The inventory item a sold eBay line refers to, or None.

    SKU, then the listing published from this app (ebay_listings already maps
    ebay_listing_id -> inventory_id), then an exact name match.

    Deliberately no fuzzy fallback. A wrong match consumes the wrong FIFO lot,
    which corrupts this sale's profit and the remaining stock's cost basis at
    once -- far worse than asking, so anything less certain goes to review.
    """
    # A decision the user already made beats every heuristic below -- that is
    # the whole point of asking them once.
    remembered = get_ebay_match(ebay_match_key(sku, listing_id, title))
    if remembered and remembered.get("inventory_id"):
        return remembered["inventory_id"]

    conn = get_conn()
    try:
        if sku:
            row = conn.execute(
                "SELECT id FROM inventory WHERE sku = ? AND sku IS NOT NULL AND sku != '' "
                "LIMIT 1", (sku,)).fetchone()
            if row:
                return row["id"]
        if listing_id:
            row = conn.execute(
                "SELECT inventory_id FROM ebay_listings WHERE ebay_listing_id = ? "
                "AND inventory_id IS NOT NULL LIMIT 1", (str(listing_id),)).fetchone()
            if row:
                return row["inventory_id"]
        if title:
            row = conn.execute(
                "SELECT id FROM inventory "
                "WHERE LOWER(TRIM(product_name)) = LOWER(TRIM(?)) LIMIT 1",
                (title,)).fetchone()
            if row:
                return row["id"]
        return None
    finally:
        conn.close()


def set_ebay_sale_shipping_cost(order_id, line_item_id, shipping_cost):
    """What posting one eBay line cost, set after the fact.

    Matching a queued line re-applies the whole order, so the postage cannot
    ride along inside that -- the sale is found again afterwards by the pair
    that identifies it. None clears it back to "not yet known" rather than
    writing a zero that would read as free postage.
    """
    conn = get_conn()
    cur = conn.execute(
        "UPDATE sales SET shipping_cost = ? WHERE ebay_order_id = ? AND ebay_line_item_id = ?",
        (None if shipping_cost is None else float(shipping_cost), order_id, line_item_id))
    conn.commit()
    n = cur.rowcount
    conn.close()
    return n


def earliest_unknown_postage_sale():
    """The oldest eBay sale whose postage is still unknown, as 'YYYY-MM-DD', or None."""
    conn = get_conn()
    row = conn.execute("SELECT MIN(sale_date) FROM sales "
                       "WHERE platform = 'eBay' AND shipping_cost IS NULL").fetchone()
    conn.close()
    return (row[0] or "")[:10] or None


def save_label_postage(by_order):
    """Remember what each order's eBay postage labels cost, net of voids."""
    conn = get_conn()
    conn.executemany("INSERT INTO ebay_label_postage (order_id, amount, updated_at) VALUES (?,?,?) "
                     "ON CONFLICT(order_id) DO UPDATE SET amount = excluded.amount, "
                     "updated_at = excluded.updated_at",
                     [(oid, round(amt, 2), _now()) for oid, amt in by_order.items()])
    conn.commit()
    conn.close()


def _order_lines(conn, oid):
    """An eBay order's sales and its lines still waiting to be matched.

    Returns (sales, waiting): the sale rows, and what the waiting lines sold
    for. Both count when a label is split, so a line matched before the rest of
    its parcel takes only its own share rather than the whole label.
    """
    sales = conn.execute(
        "SELECT id, quantity_sold, sale_price, shipping_cost, postage_source FROM sales "
        "WHERE ebay_order_id = ? OR (ebay_order_id IS NULL AND platform = 'eBay' "
        "AND notes LIKE ?) ORDER BY id", (oid, f"%{oid}%")).fetchall()
    waiting = [float(r["sale_price"] or 0) for r in conn.execute(
        "SELECT sale_price FROM review_items WHERE source = 'ebay' AND status = 'open' AND ref LIKE ?",
        (f"{oid}:%",))]
    return sales, waiting


def label_postage_share(ref):
    """What the eBay label for this waiting line's order comes to for the line.

    `ref` is the review item's "order:line". None when no label is known. A
    parcel's label is split across its lines by what each sold for, the same
    split apply_label_postage makes once they are all sales.
    """
    oid = (ref or "").split(":")[0]
    conn = get_conn()
    try:
        row = conn.execute("SELECT amount FROM ebay_label_postage WHERE order_id = ?", (oid,)).fetchone()
        if not row or (row["amount"] or 0) <= 0:
            return None
        mine = conn.execute("SELECT sale_price FROM review_items WHERE source = 'ebay' AND ref = ?",
                            (ref,)).fetchone()
        sales, waiting = _order_lines(conn, oid)
    finally:
        conn.close()
    total = sum(max(0.0, (r["sale_price"] or 0) * (r["quantity_sold"] or 0)) for r in sales) + sum(waiting)
    line = float(mine["sale_price"] or 0) if mine else 0.0
    if total <= 0 or line <= 0:
        return round(row["amount"], 2)
    return round(row["amount"] * line / total, 2)


def mark_label_postage(order_id, line_item_id):
    """The postage just set on this sale is its eBay label's, so later syncs may correct it."""
    conn = get_conn()
    conn.execute("UPDATE sales SET postage_source = 'ebay_label' "
                 "WHERE ebay_order_id = ? AND ebay_line_item_id = ?", (order_id, line_item_id))
    conn.commit()
    conn.close()


def apply_label_postage(by_order):
    """Postage from labels bought through eBay, onto the sales they were bought for.

    `by_order` maps an eBay order id to what its labels cost net of any voided
    one. An order's sales are found by their eBay ids, or -- for one recorded by
    hand before sync existed -- by the order id in their notes. A label covers
    the whole parcel, so an order sold as several lines is split by what each
    line sold for, to the cent, with the rounding left on the largest. A line
    still waiting to be matched keeps its share back for when it is.

    Postage the seller entered themselves is never overwritten: that order is
    reported under kept_yours instead, beside what eBay says, so a difference
    can be seen rather than silently resolved. Returns a summary dict.
    """
    out = {"orders": 0, "updated": 0, "kept_yours": [], "unmatched": []}
    conn = get_conn()
    try:
        for oid, amount in by_order.items():
            rows, waiting = _order_lines(conn, oid)
            if not rows:
                out["unmatched"].append(oid)
                continue
            typed = [r for r in rows if r["shipping_cost"] is not None
                     and (r["postage_source"] or "") != "ebay_label"]
            if typed:
                out["kept_yours"].append({"order_id": oid,
                                          "yours": round(sum(r["shipping_cost"] for r in typed), 2),
                                          "ebay": round(amount, 2)})
                continue
            out["orders"] += 1
            if round(amount, 2) <= 0:
                # every label on it was voided: back to "not known yet"
                for r in rows:
                    if r["postage_source"] == "ebay_label":
                        conn.execute("UPDATE sales SET shipping_cost = NULL, postage_source = NULL "
                                     "WHERE id = ?", (r["id"],))
                        out["updated"] += 1
                continue
            weights = [max(0.0, (r["sale_price"] or 0) * (r["quantity_sold"] or 0)) for r in rows]
            if not sum(weights) and not sum(waiting):
                weights = [1.0] * len(rows)
            cents = round(amount * 100)
            total = sum(weights) + sum(waiting)
            if waiting:
                shares = [round(cents * w / total) for w in weights]
            else:
                shares = [int(cents * w / total) for w in weights]
                shares[weights.index(max(weights))] += cents - sum(shares)
            for r, c in zip(rows, shares):
                if r["shipping_cost"] is None or r["postage_source"] != "ebay_label" \
                        or abs(r["shipping_cost"] - c / 100) > 0.004:
                    # With the label's cost known the margin is settled, so a
                    # sale moved on its tracking number stops reading provisional.
                    conn.execute("UPDATE sales SET shipping_cost = ?, postage_source = 'ebay_label', "
                                 "provisional = 0 WHERE id = ?", (c / 100, r["id"]))
                    out["updated"] += 1
        conn.commit()
    finally:
        conn.close()
    return out


_EBAY_SALE_UPDATABLE = ("status", "provisional", "fees", "fees_estimated",
                        "tracking_number", "carrier", "sale_price", "quantity_sold",
                        "shipping_charged")


def upsert_ebay_sale(data: dict):
    """Create the sale on first sight; update it on every later sync.

    Returns True when created. Cost basis is taken by record_sale exactly as a
    manual sale does, so FIFO behaves identically -- and is deliberately NOT
    re-taken on update, or every re-sync would drain the stock again.

    shipping_cost defaults to NULL, meaning "not yet known" -- 0 would read as
    free postage and quietly inflate profit. A caller who actually knows what
    posting it cost may pass it, and then it is kept, including a real 0.
    """
    conn = get_conn()
    row = conn.execute(
        "SELECT id, quantity_sold, sync_overrides FROM sales WHERE ebay_order_id = ? AND ebay_line_item_id = ?",
        (data["ebay_order_id"], data["ebay_line_item_id"])).fetchone()
    conn.close()

    if row:
        sets = {k: data[k] for k in _EBAY_SALE_UPDATABLE if k in data}
        try:
            overrides = json.loads(row["sync_overrides"] or "{}")
        except (TypeError, ValueError):
            overrides = {}
        sets = {k: v for k, v in sets.items() if not overrides.get(k)}
        if not sets:
            return False
        # sale_price arrives as the LINE TOTAL here, exactly as it does on
        # insert -- but insert goes through record_sale, which divides it by the
        # quantity before storing, because the column means price PER UNIT.
        # This path wrote it in undivided, so every re-sync after the first
        # multiplied the sale by its own quantity. A single-unit sale hid it
        # perfectly ($900 over 1 is $900), which is why it survived: it only
        # shows on a multi-unit line, and then it is enormous. Fifteen units of
        # a $900 order came back reading $13,500.
        if "sale_price" in sets:
            qty = int(sets.get("quantity_sold") or row["quantity_sold"] or 1)
            sets["sale_price"] = (round(float(sets["sale_price"] or 0) / qty, 4)
                                  if qty > 0 else 0)
        conn = get_conn()
        conn.execute(f"UPDATE sales SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                     list(sets.values()) + [row["id"]])
        conn.commit()
        conn.close()
        return False

    sale_id, err = record_sale({
        "inventory_id": data["inventory_id"],
        "product_name": data.get("product_name"),
        "quantity_sold": data["quantity_sold"],
        "sale_price": data["sale_price"],
        "sale_date": data.get("sale_date"),
        "platform": "eBay",
        "order_ref": data.get("order_ref"),
        "fees": data.get("fees") or 0,
        "status": "completed" if data.get("status") == "completed" else "presale",
    })
    if err:
        logger.warning("eBay sale %s not recorded: %s", data.get("ebay_order_id"), err)
        return False

    extra = {k: data.get(k) for k in
             ("source", "ebay_order_id", "ebay_line_item_id", "ebay_listing_id",
              "buyer_state", "buyer_postcode", "fees_estimated", "provisional",
              "tracking_number", "carrier", "shipping_charged")}
    # record_sale coerces a missing shipping_cost to 0, which would read as free
    # postage. What the BUYER paid is not what posting it cost us, and eBay
    # cannot tell us that -- so it is unknown unless the seller has said.
    extra["shipping_cost"] = data.get("shipping_cost")
    conn = get_conn()
    conn.execute(f"UPDATE sales SET {', '.join(f'{k} = ?' for k in extra)} WHERE id = ?",
                 list(extra.values()) + [sale_id])
    conn.commit()
    conn.close()
    return True


def reverse_ebay_sale(ebay_order_id, ebay_line_item_id):
    """Cancellation or refund: undo the sale and return its units to their lots.

    Returns False when there is no sale to reverse, which is what makes a
    repeated cancellation harmless rather than restoring the stock twice.
    """
    conn = get_conn()
    row = conn.execute(
        "SELECT id FROM sales WHERE ebay_order_id = ? AND ebay_line_item_id = ?",
        (ebay_order_id, ebay_line_item_id)).fetchone()
    conn.close()
    if not row:
        return False
    delete_sale(row["id"])
    return True


def cancel_ebay_line(ebay_order_id, ebay_line_item_id):
    """A cancelled eBay order, undone wherever its line had got to.

    reverse_ebay_sale only finds a line recorded straight from eBay as a sale.
    A line still waiting in the review queue kept asking to be matched to
    stock, and a presale made from it kept holding its units, so a cancelled
    Mega Box presale left the Topps order one box short. Here the queue line
    is closed, and a presale from that eBay order is cancelled; one that has
    already become a sale has the sale undone first, its units going back to
    their lots. Returns what was undone: {"review": n, "presales": n}.
    """
    ref = f"{ebay_order_id}:{ebay_line_item_id}"
    conn = get_conn()
    try:
        closed = conn.execute(
            "UPDATE review_items SET status = 'dismissed', reason = 'cancelled on eBay' "
            "WHERE source = 'ebay' AND ref = ? AND status = 'open'", (ref,)).rowcount
        conn.commit()
        presales = [dict(r) for r in conn.execute(
            "SELECT id, status, sale_id, notes FROM presales "
            "WHERE platform = 'eBay' AND status IN ('presold', 'arrived') AND notes LIKE ?",
            (f"%eBay {ebay_order_id}%",)).fetchall()]
    finally:
        conn.close()
    for p in presales:
        if p["status"] == "arrived" and p["sale_id"]:
            delete_sale(p["sale_id"])
        set_presale_status(p["id"], "cancelled")
        conn = get_conn()
        conn.execute("UPDATE presales SET sale_id = NULL, notes = ?, updated_at = ? WHERE id = ?",
                     ((p["notes"] or "") + " · cancelled on eBay", _now(), p["id"]))
        conn.commit()
        conn.close()
    return {"review": closed, "presales": len(presales)}


def get_preorder_stats():
    conn = get_conn()
    c = conn.cursor()
    total_count    = c.execute("SELECT COUNT(*) FROM preorders WHERE status='pending'").fetchone()[0]
    total_paid     = c.execute("SELECT COALESCE(SUM(amount_paid), 0) FROM preorders WHERE status='pending'").fetchone()[0]
    total_cost     = c.execute("SELECT COALESCE(SUM(quantity * unit_cost), 0) FROM preorders WHERE status='pending'").fetchone()[0]
    arrived_count  = c.execute("SELECT COUNT(*) FROM preorders WHERE status='arrived'").fetchone()[0]
    presales_owed  = c.execute("""
        SELECT COALESCE(SUM(
            MAX(0,
                CASE WHEN s.cost_price > 0 THEN s.cost_price ELSE COALESCE(p.unit_cost, 0) END
                * s.quantity_sold
                - COALESCE(p.amount_paid, 0)
                  * CAST(s.quantity_sold AS REAL) / NULLIF(p.quantity, 0)
            )
        ), 0)
        FROM sales s
        LEFT JOIN preorders p ON p.id = s.preorder_id
        WHERE s.status = 'presale'
    """).fetchone()[0]
    conn.close()
    return {
        "pending_count":  total_count,
        "arrived_count":  arrived_count,
        "total_paid":     round(total_paid, 2),
        "total_cost":     round(total_cost, 2),
        "total_owed":     round(max(total_cost - total_paid, 0), 2),
        "presales_owed":  round(presales_owed, 2),
    }


# ── Preorder payments (incremental pay-off ledger) ───────────────────────────

def get_preorder_payments(preorder_id):
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM preorder_payments WHERE preorder_id = ? ORDER BY paid_date, id",
        (preorder_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _sync_preorder_paid_total(conn, preorder_id):
    """Keep preorders.amount_paid equal to the sum of its logged payments."""
    total = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM preorder_payments WHERE preorder_id = ?",
        (preorder_id,),
    ).fetchone()[0]
    conn.execute("UPDATE preorders SET amount_paid = ?, updated_at = ? WHERE id = ?",
                 (round(total, 2), _now(), preorder_id))
    return round(total, 2)


def add_preorder_payment(preorder_id, amount, paid_date=None, notes=None):
    """Record a payment against a preorder and refresh its paid total.

    Returns {"id", "amount_paid", "amount_owed"} or None when the preorder does
    not exist. Once any payment is logged the ledger becomes the source of truth
    for amount_paid (see _EBGAMES_SYNC_FIELDS handling in sync_ebgames_preorders).
    """
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("amount must be a number")
    if amount <= 0:
        raise ValueError("amount must be greater than zero")

    conn = get_conn()
    pre = conn.execute("SELECT * FROM preorders WHERE id = ?", (preorder_id,)).fetchone()
    if not pre:
        conn.close()
        return None

    c = conn.cursor()
    # First manual payment on a preorder that already shows money paid (an EB
    # Games deposit, say): open the ledger with that balance so taking over as
    # source of truth doesn't silently erase what was already paid.
    existing = conn.execute(
        "SELECT COUNT(*) FROM preorder_payments WHERE preorder_id = ?", (preorder_id,)
    ).fetchone()[0]
    prior = round(float(pre["amount_paid"] or 0), 2)
    if existing == 0 and prior > 0:
        c.execute(
            "INSERT INTO preorder_payments (preorder_id, amount, paid_date, notes) "
            "VALUES (?, ?, ?, ?)",
            (preorder_id, prior, pre["created_at"][:10] if pre["created_at"] else _today(),
             "Opening balance (already paid before the ledger started)"),
        )

    c.execute(
        "INSERT INTO preorder_payments (preorder_id, amount, paid_date, notes) VALUES (?, ?, ?, ?)",
        (preorder_id, amount, paid_date or _today(), notes),
    )
    payment_id = c.lastrowid
    paid = _sync_preorder_paid_total(conn, preorder_id)
    conn.commit()

    total_cost = (pre["quantity"] or 0) * (pre["unit_cost"] or 0)
    conn.close()
    return {"id": payment_id, "amount_paid": paid,
            "amount_owed": round(max(total_cost - paid, 0), 2)}


def delete_preorder_payment(payment_id):
    """Remove a mistaken payment and refresh the preorder's paid total."""
    conn = get_conn()
    row = conn.execute("SELECT preorder_id FROM preorder_payments WHERE id = ?",
                       (payment_id,)).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute("DELETE FROM preorder_payments WHERE id = ?", (payment_id,))
    _sync_preorder_paid_total(conn, row["preorder_id"])
    conn.commit()
    conn.close()
    return True


def preorder_has_payments(preorder_id) -> bool:
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) FROM preorder_payments WHERE preorder_id = ?",
                     (preorder_id,)).fetchone()[0]
    conn.close()
    return n > 0


# ── Subscriptions (recurring expenses) ───────────────────────────────────────

_SUBSCRIPTION_COLS = ("name", "amount", "category", "cycle", "next_charge_date",
                      "active", "notes")


def get_subscriptions(active_only=False):
    conn = get_conn()
    sql = "SELECT * FROM subscriptions"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY next_charge_date IS NULL, next_charge_date, name"
    rows = conn.execute(sql).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_subscription(data: dict):
    conn = get_conn()
    c = conn.cursor()
    vals = [data.get(col) for col in _SUBSCRIPTION_COLS]
    c.execute(
        f"INSERT INTO subscriptions ({', '.join(_SUBSCRIPTION_COLS)}) "
        f"VALUES ({', '.join('?' for _ in _SUBSCRIPTION_COLS)})",
        vals,
    )
    sub_id = c.lastrowid
    conn.commit()
    conn.close()
    return sub_id


def update_subscription(sub_id, data: dict):
    fields = {k: v for k, v in data.items() if k in _SUBSCRIPTION_COLS}
    if not fields:
        return False
    fields["updated_at"] = _now()
    conn = get_conn()
    sets = ", ".join(f"{k} = ?" for k in fields)
    cur = conn.execute(f"UPDATE subscriptions SET {sets} WHERE id = ?",
                       list(fields.values()) + [sub_id])
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def delete_subscription(sub_id):
    conn = get_conn()
    cur = conn.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
    conn.execute("DELETE FROM notifications WHERE kind = 'subscription_due' AND ref_id = ?",
                 (sub_id,))
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    return deleted


def _next_cycle_date(d, cycle):
    """The date one billing cycle after `d`, clamping for short months."""
    import calendar
    import datetime as _dt

    cycle = (cycle or "monthly").lower()
    if cycle == "weekly":
        return d + _dt.timedelta(days=7)
    # Whop bills every 30 days, not on the same date each month. Treated as
    # monthly it drifts about five days a year, until reminders land after
    # the charge they were meant to warn about.
    if cycle == "30 days":
        return d + _dt.timedelta(days=30)
    if cycle == "yearly":
        try:
            return d.replace(year=d.year + 1)
        except ValueError:                       # 29 Feb -> 28 Feb
            return d.replace(year=d.year + 1, day=28)
    month = d.month + 1
    year = d.year + (1 if month > 12 else 0)
    month = 1 if month > 12 else month
    return _dt.date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


# A subscription that somehow has a date far in the past shouldn't post hundreds
# of expenses in one run — cap the catch-up and surface the rest as still due.
_MAX_CATCHUP_CHARGES = 24


def post_due_subscription_charges(today=None):
    """Log expenses for subscriptions whose charge date has arrived, rolling each
    to its next cycle.

    The expense insert and the date roll happen in ONE transaction per charge:
    a crash between them would either bill the user twice or lose the charge
    entirely. Missed cycles are caught up in order (the money did leave the
    account), capped so a stale date can't flood the ledger.

    Returns a list of {subscription_id, name, amount, expense_date} actually
    posted, so the caller can report exactly what was booked.
    """
    import datetime as _dt

    today = today or _dt.date.today()
    conn = get_conn()
    posted = []
    try:
        subs = conn.execute(
            "SELECT * FROM subscriptions WHERE active = 1 AND next_charge_date IS NOT NULL"
        ).fetchall()
        for sub in subs:
            try:
                due = _dt.date.fromisoformat(sub["next_charge_date"])
            except (TypeError, ValueError):
                continue
            for _ in range(_MAX_CATCHUP_CHARGES):
                if due > today:
                    break
                nxt = _next_cycle_date(due, sub["cycle"])
                # One transaction: expense + roll, so neither can happen alone.
                conn.execute(
                    """INSERT INTO expenses (description, amount, category, expense_date, notes)
                       VALUES (?, ?, ?, ?, ?)""",
                    (sub["name"], float(sub["amount"] or 0),
                     sub["category"] or "Subscriptions", due.isoformat(),
                     "Auto-logged from subscription"),
                )
                conn.execute(
                    "UPDATE subscriptions SET next_charge_date = ?, updated_at = ? WHERE id = ?",
                    (nxt.isoformat(), _now(), sub["id"]),
                )
                conn.commit()
                posted.append({
                    "subscription_id": sub["id"], "name": sub["name"],
                    "amount": round(float(sub["amount"] or 0), 2),
                    "expense_date": due.isoformat(), "next_charge_date": nxt.isoformat(),
                })
                due = nxt
    finally:
        conn.close()
    return posted


def advance_subscription(sub_id):
    """Roll next_charge_date forward one cycle (used once a charge has passed)."""
    import datetime as _dt

    conn = get_conn()
    row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
    if not row or not row["next_charge_date"]:
        conn.close()
        return None
    try:
        d = _dt.date.fromisoformat(row["next_charge_date"])
    except ValueError:
        conn.close()
        return None

    d = _next_cycle_date(d, row["cycle"])

    conn.execute("UPDATE subscriptions SET next_charge_date = ?, updated_at = ? WHERE id = ?",
                 (d.isoformat(), _now(), sub_id))
    conn.commit()
    conn.close()
    return d.isoformat()


# ── Notification dedupe log ──────────────────────────────────────────────────

def notification_sent(kind, ref_id, dedupe_key) -> bool:
    conn = get_conn()
    row = conn.execute(
        "SELECT 1 FROM notifications WHERE kind = ? AND ref_id = ? AND dedupe_key = ?",
        (kind, ref_id, str(dedupe_key)),
    ).fetchone()
    conn.close()
    return row is not None


def record_notification(kind, ref_id, dedupe_key) -> bool:
    """Log a delivered alert. False when it was already logged (the UNIQUE key
    is what makes the daily job idempotent)."""
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO notifications (kind, ref_id, dedupe_key) VALUES (?, ?, ?)",
            (kind, ref_id, str(dedupe_key)),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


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

    from ebgames_account import _same_product

    # One order number can carry several lines -- a White and a Black
    # controller, a Booster and a Hangsell Booster -- so the number alone is
    # not a preorder. Keying on it alone made every line of an order overwrite
    # the one before, renaming the Black controller to White.
    by_number = {}
    for r in existing:
        if r.get("order_number"):
            by_number.setdefault(r["order_number"], []).append(r)
    by_name = {(r.get("product_name") or "").strip().lower(): r for r in existing}

    created = updated = unchanged = 0
    seen_numbers = set()

    for rec in records:
        number = rec.get("order_number")
        if number:
            seen_numbers.add(number)
        match = next((r for r in by_number.get(number, [])
                      if _same_product(r.get("product_name"), rec.get("product_name"))),
                     None) if number else None
        if match is None:
            # The name is only a fallback for a side that has no number. Two
            # numbered orders of one product are two orders -- the same set on
            # two accounts, or bought twice -- and folding the second into the
            # first overwrote its quantity and cost and never created the row.
            named = by_name.get((rec.get("product_name") or "").strip().lower())
            if named is not None and (not number or not named.get("order_number")):
                match = named

        if match is None:
            c = conn.cursor()
            cols = ["product_name", "supplier", "order_number", "quantity",
                    "unit_cost", "amount_paid", "expected_date", "status", "notes"]
            # A caller-supplied note (e.g. "quantity unknown") carries a warning
            # the user needs; only fall back to the generic one. Notes are never
            # touched on update, so the user's own edits are never clobbered.
            vals = [rec.get("product_name"), "EB Games", number,
                    rec.get("quantity") or 1, rec.get("unit_cost") or 0,
                    rec.get("amount_paid") or 0, rec.get("expected_date"),
                    "pending", rec.get("notes") or "Added by EB Games sync"]
            c.execute(
                f"INSERT INTO preorders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                vals,
            )
            created += 1
            new_id = c.lastrowid
            row = dict(conn.execute(
                "SELECT * FROM preorders WHERE id = ?", (new_id,)).fetchone())
            _ensure_preorder_order(conn, row)
            if number:
                by_number.setdefault(number, []).append(row)
            continue

        # Once the user has logged payments, that ledger owns amount_paid — the
        # site's deposit figure must not overwrite their paper trail.
        has_ledger = conn.execute(
            "SELECT 1 FROM preorder_payments WHERE preorder_id = ? LIMIT 1",
            (match["id"],),
        ).fetchone() is not None

        changes = {}
        for field in _EBGAMES_SYNC_FIELDS:
            if field == "amount_paid" and has_ledger:
                continue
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

    # Existing rows too: a pre-order that predates this feature, or whose order
    # was deleted, still needs one. Idempotent by preorders.order_id.
    for row in conn.execute(
        "SELECT * FROM preorders WHERE supplier = 'EB Games' "
        "AND IFNULL(status, '') != 'arrived'"
    ).fetchall():
        _ensure_preorder_order(conn, dict(row))

    flagged = [n for n in by_number if n not in seen_numbers]

    conn.commit()
    conn.close()
    return {"created": created, "updated": updated,
            "unchanged": unchanged, "flagged": flagged}



def get_stats():
    conn = get_conn()
    c = conn.cursor()

    orders_total = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    orders_confirmed = c.execute("SELECT COUNT(*) FROM orders WHERE status='confirmed'").fetchone()[0]
    orders_preorder = c.execute("SELECT COUNT(*) FROM orders WHERE status='preorder'").fetchone()[0]
    orders_shipped = c.execute("SELECT COUNT(*) FROM orders WHERE status='shipped'").fetchone()[0]
    orders_delivered = c.execute("SELECT COUNT(*) FROM orders WHERE status='delivered'").fetchone()[0]
    orders_cancelled = c.execute("SELECT COUNT(*) FROM orders WHERE status IN ('cancelled','refunded')").fetchone()[0]

    # Postage the buyer paid is money received, as Products and Performance
    # already count it. Leaving it out here while still deducting the postage
    # we paid understated revenue and profit by every dollar of it.
    revenue = c.execute("SELECT COALESCE(SUM(sale_price * quantity_sold + COALESCE(shipping_charged, 0)), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    postage_in = c.execute("SELECT COALESCE(SUM(shipping_charged), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    cost = c.execute("SELECT COALESCE(SUM(cost_price * quantity_sold), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    shipping = c.execute("SELECT COALESCE(SUM(shipping_cost), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    fees = c.execute("SELECT COALESCE(SUM(fees), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    product_profit = revenue - cost - shipping - fees
    # Bot/cook service fees are a separate income stream, reported alongside
    # product margin rather than blended into it.
    bot_paid = c.execute(
        "SELECT COALESCE(SUM(fee), 0) FROM bot_income WHERE status = 'paid'").fetchone()[0]
    bot_unpaid = c.execute(
        "SELECT COALESCE(SUM(fee), 0) FROM bot_income WHERE status = 'unpaid'").fetchone()[0]
    # Business expenses too, or "net profit" isn't net: this used to report
    # product margin plus service fees and silently ignore every expense, so
    # the dashboard disagreed with Reports by the whole expense total.
    expenses_total = c.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses").fetchone()[0]
    trading_profit = product_profit + bot_paid
    profit = trading_profit - expenses_total
    # Margin stays a PRODUCT metric — a service fee has no cost of goods, so
    # folding it in would flatter the resale margin.
    margin = (product_profit / revenue * 100) if revenue > 0 else 0

    inv_value = c.execute(
        "SELECT COALESCE(SUM(cost_price * quantity), 0) FROM inventory"
    ).fetchone()[0]
    inv_items = c.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]

    conn.close()

    # Money already taken for presales whose goods haven't landed. It becomes
    # revenue only when they arrive and turn into sales, so it is reported
    # beside revenue, never inside it. Paid-in-full and deposit rows are read
    # the way the Presales tab reads them, so the two can't disagree.
    waiting = get_presales("presold")
    presales_held = sum(p["amount_paid"] for p in waiting)
    presales_owed = sum(p["owed"] for p in waiting)

    return {
        "orders_total": orders_total,
        "orders_preorder": orders_preorder,
        "orders_confirmed": orders_confirmed,
        "orders_shipped": orders_shipped,
        "orders_delivered": orders_delivered,
        "orders_cancelled": orders_cancelled,
        "revenue": round(revenue, 2),                  # postage the buyer paid included
        "postage_in": round(postage_in, 2),
        "cost": round(cost, 2),
        "profit": round(profit, 2),                    # net: both streams, less expenses
        "trading_profit": round(trading_profit, 2),    # before expenses
        "product_profit": round(product_profit, 2),    # TCG/resale margin
        "bot_income": round(bot_paid, 2),              # service fees received
        "bot_income_unpaid": round(bot_unpaid, 2),     # invoiced, not yet paid
        "expenses_total": round(expenses_total, 2),
        "margin_pct": round(margin, 2),
        "inventory_value": round(inv_value, 2),
        "inventory_items": inv_items,
        "presales_held": round(presales_held, 2),      # received, goods not landed
        "presales_owed": round(presales_owed, 2),      # still to collect on them
        "presales_count": len(waiting),
    }


# ── Expenses ──────────────────────────────────────────────────────────────────

def get_expenses():
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM expenses ORDER BY expense_date DESC, created_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_expense_stats():
    conn = get_conn()
    c = conn.cursor()
    total = c.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses").fetchone()[0]
    by_category = c.execute(
        "SELECT category, COALESCE(SUM(amount), 0) as total FROM expenses GROUP BY category ORDER BY total DESC"
    ).fetchall()
    conn.close()
    return {
        "total": round(total, 2),
        "by_category": [{"category": r["category"], "total": round(r["total"], 2)} for r in by_category],
    }


# Whop, Proxies and Bots are the running costs of buying at release: the groups
# and monitors (mostly paid through Whop), the proxies and the checkout bots.
EXPENSE_CATEGORIES = ("Shipping", "Packaging", "Platform Fees", "Subscriptions",
                      "Whop", "Proxies", "Bots",
                      "Equipment", "Stock write-off", "Other")


def validate_expense(data: dict, partial=False) -> dict:
    """Normalise and validate an expense payload, shared by add and update so
    the two can't drift apart. Raises ValueError with a displayable message.

    `partial=True` (edit) only checks the fields actually supplied.
    """
    out = {}
    if not partial or "description" in data:
        desc = str(data.get("description") or "").strip()
        if not desc:
            raise ValueError("Description is required")
        out["description"] = desc[:200]

    if not partial or "amount" in data:
        raw = data.get("amount")
        try:
            amount = float(raw)
        except (TypeError, ValueError):
            raise ValueError("Amount must be a number")
        if amount < 0:
            raise ValueError("Amount cannot be negative")
        out["amount"] = round(amount, 2)

    if not partial or "category" in data:
        cat = (data.get("category") or "Other").strip()
        out["category"] = cat if cat in EXPENSE_CATEGORIES else "Other"

    if not partial or "expense_date" in data:
        d = (data.get("expense_date") or "").strip()
        if d:
            try:
                datetime.strptime(d[:10], "%Y-%m-%d")
            except ValueError:
                raise ValueError("Date must be YYYY-MM-DD")
            out["expense_date"] = d[:10]
        elif not partial:
            out["expense_date"] = datetime.now(timezone.utc).date().isoformat()

    if "notes" in data:
        out["notes"] = data.get("notes")
    return out


def add_expense(data: dict):
    fields = validate_expense(data)
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        """INSERT INTO expenses (description, amount, category, expense_date, notes)
           VALUES (?, ?, ?, ?, ?)""",
        (
            fields["description"],
            fields["amount"],
            fields["category"],
            fields["expense_date"],
            fields.get("notes"),
        ),
    )
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    return new_id


def update_expense(expense_id: int, data: dict):
    """Update an expense. Validates exactly like add (created_at is never
    touched; updated_at always is). False when the id doesn't exist."""
    fields = validate_expense(data, partial=True)
    if not fields:
        return False
    fields["updated_at"] = _now()
    conn = get_conn()
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    cur = conn.execute(f"UPDATE expenses SET {set_clause} WHERE id = ?",
                       list(fields.values()) + [expense_id])
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def delete_expense(expense_id: int):
    conn = get_conn()
    conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    conn.commit()
    conn.close()


# ── Summary ───────────────────────────────────────────────────────────────────

def get_summary(year: int, month: int):
    conn = get_conn()
    c = conn.cursor()
    ym = f"{year:04d}-{month:02d}"

    # Stock value and units that came IN from delivered orders this month
    inv_in_row = c.execute("""
        SELECT COALESCE(SUM(amount), 0), COALESCE(SUM(quantity), 0) FROM orders
        WHERE status = 'delivered' AND strftime('%Y-%m', order_date) = ?
    """, (ym,)).fetchone()
    inv_in       = inv_in_row[0]
    inv_in_units = inv_in_row[1]

    # Pre-orders that arrived this month, EXCEPT those that became an order —
    # those are already in the delivered-orders figure above, and counting both
    # would report the same goods coming in twice.
    preorder_in_row = c.execute("""
        SELECT COALESCE(SUM(unit_cost * quantity), 0), COALESCE(SUM(quantity), 0)
        FROM preorders
        WHERE status = 'arrived' AND order_id IS NULL
          AND strftime('%Y-%m', arrived_at) = ?
    """, (ym,)).fetchone()
    inv_in       += preorder_in_row[0]
    inv_in_units += preorder_in_row[1]

    # Sales this month, postage the buyer paid included (see get_stats)
    revenue, postage_in = c.execute("""
        SELECT COALESCE(SUM(sale_price * quantity_sold + COALESCE(shipping_charged, 0)), 0),
               COALESCE(SUM(shipping_charged), 0)
        FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()

    cogs = c.execute("""
        SELECT COALESCE(SUM(cost_price * quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()[0]

    shipping_out = c.execute("""
        SELECT COALESCE(SUM(shipping_cost), 0) FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()[0]

    fees_total = c.execute("""
        SELECT COALESCE(SUM(fees), 0) FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()[0]

    sales_row = c.execute("""
        SELECT COUNT(*), COALESCE(SUM(quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()
    sales_count  = sales_row[0]
    units_sold   = sales_row[1]

    # Expenses this month
    expenses_total = c.execute("""
        SELECT COALESCE(SUM(amount), 0) FROM expenses
        WHERE strftime('%Y-%m', expense_date) = ?
    """, (ym,)).fetchone()[0]

    expenses_by_cat = c.execute("""
        SELECT category, COALESCE(SUM(amount), 0) as total
        FROM expenses WHERE strftime('%Y-%m', expense_date) = ?
        GROUP BY category ORDER BY total DESC
    """, (ym,)).fetchall()

    # Pre-order payments still outstanding this month (pending only — arrived ones move to stock in)
    preorder_spend = c.execute("""
        SELECT COALESCE(SUM(amount_paid), 0) FROM preorders
        WHERE status = 'pending' AND strftime('%Y-%m', created_at) = ?
    """, (ym,)).fetchone()[0]

    # Orders placed this month that haven't arrived yet
    pending_orders = c.execute("""
        SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM orders
        WHERE status IN ('confirmed', 'shipped')
        AND strftime('%Y-%m', order_date) = ?
    """, (ym,)).fetchone()
    pending_count = pending_orders[0]
    pending_value = pending_orders[1]

    # Bot/cook service fees are income too. Only what's actually been paid
    # counts — unpaid is a receivable, and that's how the dashboard treats it.
    bot_income = c.execute("""
        SELECT COALESCE(SUM(fee), 0) FROM bot_income
        WHERE status = 'paid' AND strftime('%Y-%m', income_date) = ?
    """, (ym,)).fetchone()[0]

    gross_profit = revenue - cogs - shipping_out - fees_total
    net_profit = gross_profit + bot_income - expenses_total

    conn.close()
    return {
        "year": year, "month": month,
        "inv_in":         round(inv_in, 2),
        "inv_in_units":   inv_in_units,
        "units_sold":     units_sold,
        "revenue":        round(revenue, 2),
        "postage_in":     round(postage_in, 2),
        "cogs":           round(cogs, 2),
        "shipping_out":   round(shipping_out, 2),
        "fees_total":     round(fees_total, 2),
        "sales_count":    sales_count,
        "gross_profit":   round(gross_profit, 2),
        "bot_income":     round(bot_income, 2),
        "expenses_total": round(expenses_total, 2),
        "expenses_by_cat": [{"category": r["category"], "total": round(r["total"], 2)} for r in expenses_by_cat],
        "net_profit":     round(net_profit, 2),
        "preorder_spend": round(preorder_spend, 2),
        "pending_count":  pending_count,
        "pending_value":  round(pending_value, 2),
    }


def get_fy_summary(year: int, month: int):
    """Revenue and net profit for the Australian financial year (Jul–Jun) containing the given month."""
    conn = get_conn()
    c = conn.cursor()

    fy_start_year = year if month >= 7 else year - 1
    fy_end_year   = fy_start_year + 1
    fy_start = f"{fy_start_year}-07-01"
    fy_end   = f"{fy_end_year}-06-30"

    revenue, postage_in = c.execute("""
        SELECT COALESCE(SUM(sale_price * quantity_sold + COALESCE(shipping_charged, 0)), 0),
               COALESCE(SUM(shipping_charged), 0)
        FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()

    cogs = c.execute("""
        SELECT COALESCE(SUM(cost_price * quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    shipping_out = c.execute("""
        SELECT COALESCE(SUM(shipping_cost), 0) FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    fees_total = c.execute("""
        SELECT COALESCE(SUM(fees), 0) FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    expenses_total = c.execute("""
        SELECT COALESCE(SUM(amount), 0) FROM expenses
        WHERE expense_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    bot_income = c.execute("""
        SELECT COALESCE(SUM(fee), 0) FROM bot_income
        WHERE status = 'paid' AND income_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    gross_profit = revenue - cogs - shipping_out - fees_total
    net_profit   = gross_profit + bot_income - expenses_total

    conn.close()
    return {
        "fy_label":       f"FY{fy_start_year}/{str(fy_end_year)[-2:]}",
        "revenue":        round(revenue, 2),
        # The parts, so the Reports receipt can print the year's column from
        # the year's own figures instead of back-solving them from all-time ones.
        "postage_in":     round(postage_in, 2),
        "cogs":           round(cogs, 2),
        "shipping_out":   round(shipping_out, 2),
        "fees_total":     round(fees_total, 2),
        "gross_profit":   round(gross_profit, 2),
        "bot_income":     round(bot_income, 2),
        "expenses_total": round(expenses_total, 2),
        "net_profit":     round(net_profit, 2),
    }


# ── Drop recap ────────────────────────────────────────────────────────────────

# What a cancelled order means for the numbers: you were charged nothing, so it
# counts towards the odds (stick rate) but never towards spend.
_DEAD_STATUSES = ("cancelled", "refunded")


def get_drop_recap(since, before=None, merchant=None, top_n=6):
    """Totals for one drop — the shape a cook-group recap card shows.

    `since`/`before` are inclusive YYYY-MM-DD bounds on the order date; a drop
    is usually a single day, so `before` defaults to `since`.

    Spend counts only orders that survived. A cancelled order took your stock
    slot but not your money, and adding it in would report a spend you were
    never charged.
    """
    before = before or since
    conn = get_conn()
    try:
        where = "WHERE date(order_date) BETWEEN date(?) AND date(?)"
        params = [since, before]
        if merchant:
            where += " AND merchant = ?"
            params.append(merchant)

        dead = ", ".join("?" for _ in _DEAD_STATUSES)
        row = conn.execute(f"""
            SELECT COUNT(*) AS orders,
                   SUM(CASE WHEN status IN ({dead}) THEN 1 ELSE 0 END) AS cancels,
                   COALESCE(SUM(CASE WHEN status IN ({dead}) THEN 0
                                     ELSE IFNULL(amount, 0) END), 0) AS spend,
                   COALESCE(SUM(CASE WHEN status IN ({dead}) THEN 0
                                     ELSE IFNULL(quantity, 1) END), 0) AS units,
                   SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END) AS delivered
            FROM orders {where}
        """, list(_DEAD_STATUSES) * 3 + params).fetchone()   # cancels, spend, units

        total = int(row["orders"] or 0)
        cancels = int(row["cancels"] or 0)
        alive = total - cancels

        products = [dict(r) for r in conn.execute(f"""
            SELECT item_description AS name, merchant,
                   COUNT(*) AS orders,
                   SUM(IFNULL(quantity, 1)) AS units,
                   COALESCE(SUM(IFNULL(amount, 0)), 0) AS spend
            FROM orders {where} AND status NOT IN ({dead})
            GROUP BY item_description, merchant
            ORDER BY units DESC, orders DESC
            LIMIT ?
        """, params + list(_DEAD_STATUSES) + [top_n]).fetchall()]
    finally:
        conn.close()

    for p in products:
        p["spend"] = round(p["spend"] or 0, 2)

    return {
        "since": since, "before": before, "merchant": merchant,
        "orders": total, "cancels": cancels, "alive": alive,
        # Of what stuck: in hand, and still on its way.
        "delivered": int(row["delivered"] or 0), "pending": alive - int(row["delivered"] or 0),
        "stick_rate": round(alive / total * 100, 1) if total else 0.0,
        "spend": round(row["spend"] or 0, 2),
        "units": int(row["units"] or 0),
        "avg_unit": round((row["spend"] or 0) / row["units"], 2) if row["units"] else 0.0,
        "products": products,
    }


# ── Profit analytics ──────────────────────────────────────────────────────────

def get_profit_analytics(top_n=5, trend_months=6, today=None):
    """Which SKUs make (or lose) money, plus efficiency metrics and a monthly
    profit trend. All-time, based on completed sales; profit is net of the item's
    cost and the postage recorded on the sale."""
    if today is None:
        today = datetime.now(timezone.utc).date().isoformat()
    today_d = date.fromisoformat(today)
    conn = get_conn()
    c = conn.cursor()

    # Grouped on the stock row, not on the name it was sold under. The same
    # product goes out worded differently across orders -- "First Partners
    # Illustration Collection Series 2 - Assorted" and "First Partner
    # Illustration Collection Series 2" are one thing that sold 23 units, and
    # by name they were two rows of 11 and 12 that each looked like a minor
    # line. inventory_id survives both renames and a dedupe merge, so it is the
    # identity; the name only falls back for a sale with no stock row at all.
    rows = c.execute("""
        SELECT COALESCE('inv:' || s.inventory_id, 'name:' || s.product_name) key,
               s.inventory_id inventory_id,
               COALESCE(NULLIF(i.product_name, ''),
                        NULLIF(s.product_name, ''), '(unnamed)') name,
               SUM(s.quantity_sold) units,
               SUM(s.sale_price  * s.quantity_sold + COALESCE(s.shipping_charged, 0)) revenue,
               SUM(s.cost_price  * s.quantity_sold) cogs,
               SUM((s.sale_price - s.cost_price) * s.quantity_sold
                   + COALESCE(s.shipping_charged, 0)
                   - COALESCE(s.shipping_cost, 0) - COALESCE(s.fees, 0)) profit
        FROM sales s LEFT JOIN inventory i ON i.id = s.inventory_id
        WHERE s.status = 'completed'
        GROUP BY key
    """).fetchall()

    def _prod(r):
        rev, cogs, profit = r["revenue"] or 0, r["cogs"] or 0, r["profit"] or 0
        return {
            "name": r["name"], "inventory_id": r["inventory_id"],
            "units": r["units"] or 0,
            "revenue": round(rev, 2), "profit": round(profit, 2),
            "roi_pct": round(profit / cogs * 100, 1) if cogs else None,
            "margin_pct": round(profit / rev * 100, 1) if rev else None,
        }
    products = [_prod(r) for r in rows]
    products.sort(key=lambda p: p["profit"], reverse=True)
    best = products[:top_n]
    worst = [p for p in reversed(products) if p["profit"] < 0][:top_n]

    # overall efficiency
    tot_rev = sum(p["revenue"] for p in products)
    tot_profit = sum(p["profit"] for p in products)
    tot_units = sum(p["units"] for p in products)
    tot_cogs = sum((r["cogs"] or 0) for r in rows)
    on_hand = c.execute("SELECT COALESCE(SUM(quantity), 0) FROM inventory WHERE quantity > 0").fetchone()[0]
    sell_through = (tot_units / (tot_units + on_hand) * 100) if (tot_units + on_hand) else 0

    dts = c.execute("""
        SELECT AVG(julianday(s.sale_date) - julianday(i.created_at))
        FROM sales s JOIN inventory i ON s.inventory_id = i.id
        WHERE s.status = 'completed' AND s.sale_date IS NOT NULL AND i.created_at IS NOT NULL
          AND julianday(s.sale_date) >= julianday(i.created_at)
    """).fetchone()[0]

    # continuous monthly trend (fill gaps with 0 for a clean chart)
    raw = {r["m"]: r for r in c.execute("""
        SELECT strftime('%Y-%m', sale_date) m,
               SUM((sale_price - cost_price) * quantity_sold + COALESCE(shipping_charged, 0)
                   - COALESCE(shipping_cost, 0) - COALESCE(fees, 0)) profit,
               SUM(sale_price * quantity_sold + COALESCE(shipping_charged, 0)) revenue
        FROM sales WHERE status = 'completed' AND sale_date IS NOT NULL
        GROUP BY m
    """).fetchall()}
    trend = []
    y, m = today_d.year, today_d.month
    months = []
    for _ in range(trend_months):
        months.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12; y -= 1
    for key in reversed(months):
        r = raw.get(key)
        trend.append({"month": key,
                      "profit": round(r["profit"], 2) if r else 0.0,
                      "revenue": round(r["revenue"], 2) if r else 0.0})
    conn.close()

    return {
        "totals": {
            "revenue": round(tot_rev, 2), "profit": round(tot_profit, 2),
            "units_sold": tot_units,
            "roi_pct": round(tot_profit / tot_cogs * 100, 1) if tot_cogs else None,
            "margin_pct": round(tot_profit / tot_rev * 100, 1) if tot_rev else None,
            "sell_through_pct": round(sell_through, 1),
            "avg_days_to_sell": round(dts, 1) if dts is not None else None,
        },
        "best": best,
        "worst": worst,
        "trend": trend,
    }



# ── One product, over a period ────────────────────────────────────────────────

def _bucket_of(day: date, bucket: str) -> str:
    """The key a sale on this day belongs to."""
    if bucket == "week":
        return (day - timedelta(days=day.weekday())).isoformat()   # Monday
    return f"{day.year:04d}-{day.month:02d}"


def _bucket_keys(start: date, end: date, bucket: str):
    """Every bucket between two dates, including the empty ones.

    Gaps have to be present rather than skipped: a month with no sales is the
    most important thing a performance chart can tell you, and a series that
    simply omits it draws a straight line over the hole.
    """
    keys, seen = [], set()
    if bucket == "week":
        cur = start - timedelta(days=start.weekday())
        while cur <= end:
            keys.append(cur.isoformat())
            cur += timedelta(days=7)
        return keys
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        k = f"{y:04d}-{m:02d}"
        if k not in seen:
            keys.append(k); seen.add(k)
        m += 1
        if m == 13:
            m = 1; y += 1
    return keys


def _bucket_label(key: str, bucket: str) -> str:
    if bucket == "week":
        d = date.fromisoformat(key)
        return f"{d.day} {_MONTH_ABBR[d.month - 1]}"
    y, m = key.split("-")
    return f"{_MONTH_ABBR[int(m) - 1]} {y[2:]}"


_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _sale_profit(r) -> float:
    """The one profit formula, so a product's own page cannot disagree with the
    totals it is a part of."""
    return ((r["sale_price"] - r["cost_price"]) * r["quantity_sold"]
            + (r["shipping_charged"] or 0)
            - (r["shipping_cost"] or 0) - (r["fees"] or 0))


def _window_totals(rows):
    units = sum(r["quantity_sold"] for r in rows)
    revenue = sum(r["sale_price"] * r["quantity_sold"] + (r["shipping_charged"] or 0)
                  for r in rows)
    cogs = sum(r["cost_price"] * r["quantity_sold"] for r in rows)
    fees = sum(r["fees"] or 0 for r in rows)
    shipping = sum(r["shipping_cost"] or 0 for r in rows)
    profit = sum(_sale_profit(r) for r in rows)
    return {
        "sales": len(rows), "units": units,
        "revenue": round(revenue, 2), "cogs": round(cogs, 2),
        "fees": round(fees, 2), "shipping": round(shipping, 2),
        "profit": round(profit, 2),
        # Per UNIT, not per sale: one order of six and six orders of one are the
        # same thing to a price trend, and averaging over sales makes a bundle
        # look like a price rise.
        "avg_price": round(revenue / units, 2) if units else None,
        "margin_pct": round(profit / revenue * 100, 1) if revenue else None,
        "roi_pct": round(profit / cogs * 100, 1) if cogs else None,
    }


def _change_pct(now, before):
    """None rather than a number when there is nothing to compare against.

    A product's first period has no previous one, and reporting that as +100%
    would read as growth where there is only a beginning.
    """
    if before in (None, 0):
        return None
    return round((now - before) / abs(before) * 100, 1)


def get_product_performance(inventory_id=None, name=None, date_from=None,
                            date_to=None, today=None):
    """How one product has done over a window, and against the window before it.

    Identity is the inventory row wherever there is one: the same goods are sold
    under several spellings, and grouping on the name splits one product's
    history into two half-histories that each look like a minor line.
    """
    if today is None:
        today = datetime.now(timezone.utc).date().isoformat()
    end = date.fromisoformat(date_to) if date_to else date.fromisoformat(today)
    conn = get_conn()
    c = conn.cursor()

    if inventory_id is not None:
        inv = c.execute("SELECT * FROM inventory WHERE id = ?", (inventory_id,)).fetchone()
        where, params = "s.inventory_id = ?", (inventory_id,)
        label = (inv["product_name"] if inv else None) or name or "(unnamed)"
    elif name:
        inv = None
        where, params = "s.product_name = ?", (name,)
        label = name
    else:
        conn.close()
        raise ValueError("inventory_id or name is required")

    # "all" means this product's own history, not the ledger's: opening at the
    # first ledger sale would draw a chart mostly made of a product that did not
    # exist yet, and monthly buckets stretching back to whenever the ledger
    # began.
    if date_from == "all":
        first = c.execute(
            f"SELECT MIN(date(s.sale_date)) FROM sales s "
            f"WHERE s.status = 'completed' AND {where} AND s.sale_date IS NOT NULL",
            params).fetchone()[0]
        start = date.fromisoformat(first) if first else end
    elif date_from:
        start = date.fromisoformat(date_from)
    else:
        start = end - timedelta(days=89)
    if start > end:
        start, end = end, start
    span = (end - start).days + 1
    # Weekly below a quarter: three monthly points is not a trend, it is three
    # numbers, and this ledger's whole history is currently seven weeks long.
    bucket = "week" if span <= 92 else "month"

    def _rows(a, b):
        return c.execute(f"""
            SELECT s.* FROM sales s
            WHERE s.status = 'completed' AND {where}
              AND s.sale_date IS NOT NULL
              AND date(s.sale_date) BETWEEN ? AND ?
            ORDER BY s.sale_date, s.id
        """, params + (a.isoformat(), b.isoformat())).fetchall()

    rows = _rows(start, end)
    # The equally long window immediately before, so "up 40%" means against a
    # comparable stretch rather than against all of history.
    prev_end = start - timedelta(days=1)
    prev_rows = _rows(prev_end - timedelta(days=span - 1), prev_end)

    totals, previous = _window_totals(rows), _window_totals(prev_rows)

    buckets = {k: {"period": k, "label": _bucket_label(k, bucket), "units": 0,
                   "revenue": 0.0, "profit": 0.0, "sales": 0}
               for k in _bucket_keys(start, end, bucket)}
    for r in rows:
        k = _bucket_of(date.fromisoformat(r["sale_date"][:10]), bucket)
        b = buckets.get(k)
        if b is None:                       # a sale dated outside its own window
            continue
        b["units"] += r["quantity_sold"]
        b["revenue"] += r["sale_price"] * r["quantity_sold"] + (r["shipping_charged"] or 0)
        b["profit"] += _sale_profit(r)
        b["sales"] += 1
    series = []
    for k in _bucket_keys(start, end, bucket):
        b = buckets[k]
        series.append({**b, "revenue": round(b["revenue"], 2),
                       "profit": round(b["profit"], 2),
                       "avg_price": round(b["revenue"] / b["units"], 2) if b["units"] else None})

    # How long this product sits before it sells. Its own number, not the
    # ledger-wide average, because that is the figure that decides whether to
    # buy it again.
    dts = c.execute(f"""
        SELECT AVG(julianday(s.sale_date) - julianday(i.created_at))
        FROM sales s JOIN inventory i ON i.id = s.inventory_id
        WHERE s.status = 'completed' AND {where}
          AND s.sale_date IS NOT NULL AND i.created_at IS NOT NULL
          AND julianday(s.sale_date) >= julianday(i.created_at)
    """, params).fetchone()[0]

    on_hand = inv["quantity"] if inv else 0
    conn.close()

    return {
        "product": {
            "inventory_id": inventory_id,
            "name": label,
            "sku": (inv["sku"] if inv else None),
            "on_hand": on_hand or 0,
            "stock_cost": round((on_hand or 0) * (inv["cost_price"] or 0), 2) if inv else 0.0,
        },
        "range": {"from": start.isoformat(), "to": end.isoformat(),
                  "days": span, "bucket": bucket},
        "totals": totals,
        "previous": {**previous,
                     "from": (prev_end - timedelta(days=span - 1)).isoformat(),
                     "to": prev_end.isoformat()},
        "change": {
            "units_pct": _change_pct(totals["units"], previous["units"]),
            "profit_pct": _change_pct(totals["profit"], previous["profit"]),
            "avg_price_pct": _change_pct(totals["avg_price"] or 0, previous["avg_price"]),
        },
        "buckets": series,
        "avg_days_to_sell": round(dts, 1) if dts is not None else None,
        "sales": [{
            "id": r["id"], "date": r["sale_date"], "quantity": r["quantity_sold"],
            "sale_price": round(r["sale_price"], 2),
            "cost_price": round(r["cost_price"], 2),
            "fees": round(r["fees"] or 0, 2),
            "platform": r["platform"], "order_ref": r["order_ref"],
            "profit": round(_sale_profit(r), 2),
        } for r in rows],
    }

# ── Inventory intelligence ────────────────────────────────────────────────────

def get_inventory_intelligence(aging_days=60, low_stock_threshold=3, today=None):
    """Capital tied up in stock, what's running low, and what's gone stale —
    valuation at cost, low-stock alerts, and an aging / dead-stock report."""
    if today is None:
        today = datetime.now(timezone.utc).date().isoformat()
    today_d = date.fromisoformat(today)
    conn = get_conn()
    c = conn.cursor()

    units, cost_value, retail_value = c.execute("""
        SELECT COALESCE(SUM(quantity), 0),
               COALESCE(SUM(quantity * cost_price), 0),
               COALESCE(SUM(quantity * COALESCE(sale_price, 0)), 0)
        FROM inventory WHERE quantity > 0
    """).fetchone()

    low_stock = [
        {"id": r["id"], "name": r["product_name"], "sku": r["sku"], "quantity": r["quantity"]}
        for r in c.execute("""
            SELECT id, product_name, sku, quantity FROM inventory
            WHERE quantity > 0 AND quantity <= ? ORDER BY quantity, product_name
        """, (low_stock_threshold,)).fetchall()
    ]

    items = c.execute("""
        SELECT id, product_name, sku, quantity, cost_price, created_at, category, retailer
        FROM inventory WHERE quantity > 0
    """).fetchall()

    buckets = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
    aging = []
    for r in items:
        val = (r["quantity"] or 0) * (r["cost_price"] or 0)
        days = None
        if r["created_at"]:
            try:
                days = (today_d - date.fromisoformat(r["created_at"][:10])).days
            except ValueError:
                days = None
        d = days if days is not None else 0
        b = "0-30" if d <= 30 else "31-60" if d <= 60 else "61-90" if d <= 90 else "90+"
        buckets[b] += val
        if days is not None and days >= aging_days:
            aging.append({
                "id": r["id"], "name": r["product_name"], "sku": r["sku"],
                "quantity": r["quantity"], "days_in_stock": days,
                "cost_value": round(val, 2),
            })
    aging.sort(key=lambda x: x["days_in_stock"], reverse=True)
    conn.close()

    return {
        "valuation": {
            "units": units,
            "cost_value": round(cost_value, 2),
            "retail_value": round(retail_value, 2),
            "potential_profit": round(retail_value - cost_value, 2),
        },
        "low_stock": low_stock,
        "low_stock_threshold": low_stock_threshold,
        "aging_days": aging_days,
        "dead_stock": aging,
        "dead_stock_value": round(sum(x["cost_value"] for x in aging), 2),
        "age_buckets": [{"bucket": k, "value": round(v, 2)} for k, v in buckets.items()],
    }


# ── Dashboard ─────────────────────────────────────────────────────────────────

def get_dashboard(today=None, low_stock_threshold=3):
    """Aggregates for the hero Dashboard. `today` is an ISO date string (injectable for tests)."""
    if today is None:
        today = datetime.now(timezone.utc).date().isoformat()
    today_d     = date.fromisoformat(today)
    week_start  = (today_d - timedelta(days=6)).isoformat()
    trend_start = (today_d - timedelta(days=29)).isoformat()
    ym          = today[:7]

    conn = get_conn()
    c = conn.cursor()

    # Same definition as get_stats: postage the buyer paid is revenue, and
    # selling fees come off profit. These cards used to skip both, so "This
    # month" read higher than the month's real profit by its whole fee bill.
    def _period(where, params):
        revenue, cost, shipping, fees, count, units = c.execute(f"""
            SELECT
              COALESCE(SUM(sale_price * quantity_sold + COALESCE(shipping_charged, 0)), 0),
              COALESCE(SUM(cost_price  * quantity_sold), 0),
              COALESCE(SUM(shipping_cost), 0),
              COALESCE(SUM(fees), 0),
              COUNT(*),
              COALESCE(SUM(quantity_sold), 0)
            FROM sales
            WHERE status = 'completed' AND {where}
        """, params).fetchone()
        profit = revenue - cost - shipping - fees
        margin = (profit / revenue * 100) if revenue > 0 else 0
        return {
            "revenue":     round(revenue, 2),
            "profit":      round(profit, 2),
            "margin_pct":  round(margin, 2),
            "sales_count": count,
            "units":       units,
        }

    today_stats = _period("date(sale_date) = ?", (today,))
    week_stats  = _period("date(sale_date) BETWEEN ? AND ?", (week_start, today))
    month_stats = _period("strftime('%Y-%m', sale_date) = ?", (ym,))

    low_stock = [dict(r) for r in c.execute("""
        SELECT id, product_name, sku, quantity
        FROM inventory
        WHERE quantity > 0 AND quantity <= ?
        ORDER BY quantity ASC, product_name ASC
        LIMIT 8
    """, (low_stock_threshold,)).fetchall()]
    low_stock_count = c.execute(
        "SELECT COUNT(*) FROM inventory WHERE quantity > 0 AND quantity <= ?",
        (low_stock_threshold,),
    ).fetchone()[0]

    to_ship = [dict(r) for r in c.execute("""
        SELECT id, product_name, quantity_sold, sale_price, sale_date
        FROM sales
        WHERE status = 'presale'
        ORDER BY sale_date ASC, id ASC
        LIMIT 8
    """).fetchall()]
    to_ship_count = c.execute(
        "SELECT COUNT(*) FROM sales WHERE status = 'presale'"
    ).fetchone()[0]

    top_sellers = [
        {
            "product_name": r["product_name"],
            "units":        r["units"],
            "revenue":      round(r["revenue"], 2),
            "profit":       round(r["profit"], 2),
        }
        for r in c.execute("""
            SELECT product_name,
                   COALESCE(SUM(quantity_sold), 0) AS units,
                   COALESCE(SUM(sale_price * quantity_sold
                                + COALESCE(shipping_charged, 0)), 0) AS revenue,
                   COALESCE(SUM(sale_price * quantity_sold
                                + COALESCE(shipping_charged, 0)
                                - cost_price * quantity_sold
                                - COALESCE(shipping_cost, 0) - COALESCE(fees, 0)), 0) AS profit
            FROM sales
            WHERE status = 'completed'
            GROUP BY product_name
            ORDER BY profit DESC, revenue DESC
            LIMIT 5
        """).fetchall()
    ]

    trend_rows = {
        r["d"]: r
        for r in c.execute("""
            SELECT date(sale_date) AS d,
                   COALESCE(SUM(sale_price * quantity_sold
                                + COALESCE(shipping_charged, 0)), 0) AS revenue,
                   COALESCE(SUM(sale_price * quantity_sold
                                + COALESCE(shipping_charged, 0)
                                - cost_price * quantity_sold
                                - COALESCE(shipping_cost, 0) - COALESCE(fees, 0)), 0) AS profit
            FROM sales
            WHERE status = 'completed' AND date(sale_date) BETWEEN ? AND ?
            GROUP BY date(sale_date)
        """, (trend_start, today)).fetchall()
    }
    trend = []
    for i in range(29, -1, -1):
        dstr = (today_d - timedelta(days=i)).isoformat()
        row = trend_rows.get(dstr)
        trend.append({
            "date":    dstr,
            "revenue": round(row["revenue"], 2) if row else 0,
            "profit":  round(row["profit"], 2) if row else 0,
        })

    conn.close()
    return {
        "today":            today_stats,
        "week":             week_stats,
        "month":            month_stats,
        "low_stock":        low_stock,
        "low_stock_count":  low_stock_count,
        "to_ship":          to_ship,
        "to_ship_count":    to_ship_count,
        "top_sellers":      top_sellers,
        "trend":            trend,
    }


# ── eBay listings ─────────────────────────────────────────────────────────────

_LISTING_FIELDS = (
    "sku", "inventory_id", "title", "description", "condition", "category_id",
    "price", "quantity", "currency", "marketplace", "image_urls", "aspects",
    "template_id", "fulfillment_policy_id", "payment_policy_id", "return_policy_id",
)
_LISTING_JSON_FIELDS = ("image_urls", "aspects")


def _listing_row_to_dict(row):
    import json as _json
    d = dict(row)
    for f in _LISTING_JSON_FIELDS:
        try:
            d[f] = _json.loads(d.get(f) or ("[]" if f == "image_urls" else "{}"))
        except (TypeError, ValueError):
            d[f] = [] if f == "image_urls" else {}
    return d


def save_listing(data: dict):
    """Insert a new listing draft, or update an existing one when data['id'] is set.
    Only supplied fields are written on update. Returns the listing id."""
    import json as _json
    conn = get_conn()
    c = conn.cursor()
    payload = dict(data)
    for f in _LISTING_JSON_FIELDS:
        if f in payload and not isinstance(payload[f], str):
            payload[f] = _json.dumps(payload[f], ensure_ascii=False)

    listing_id = payload.pop("id", None)
    if listing_id:
        fields = {k: v for k, v in payload.items() if k in _LISTING_FIELDS}
        if fields:
            fields["updated_at"] = _now()
            set_clause = ", ".join(f"{k} = ?" for k in fields)
            c.execute(f"UPDATE ebay_listings SET {set_clause} WHERE id = ?",
                      list(fields.values()) + [listing_id])
        conn.commit()
        conn.close()
        return listing_id

    if payload.get("sku") and c.execute(
            "SELECT 1 FROM ebay_listings WHERE sku = ?", (payload["sku"],)).fetchone():
        conn.close()
        raise ValueError(f"SKU already has a listing: {payload['sku']}")
    cols = [f for f in _LISTING_FIELDS if f in payload]
    placeholders = ", ".join("?" for _ in cols)
    c.execute(f"INSERT INTO ebay_listings ({', '.join(cols)}) VALUES ({placeholders})",
              [payload[c_] for c_ in cols])
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    return new_id


def get_listing(listing_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM ebay_listings WHERE id = ?", (listing_id,)).fetchone()
    conn.close()
    return _listing_row_to_dict(row) if row else None


def get_listings(status=None):
    conn = get_conn()
    if status:
        rows = conn.execute("SELECT * FROM ebay_listings WHERE status = ? ORDER BY updated_at DESC",
                            (status,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM ebay_listings ORDER BY updated_at DESC").fetchall()
    conn.close()
    return [_listing_row_to_dict(r) for r in rows]


def delete_listing(listing_id):
    conn = get_conn()
    conn.execute("DELETE FROM ebay_listings WHERE id = ?", (listing_id,))
    conn.commit()
    conn.close()


def mark_listing_published(listing_id, offer_id, listing_id_ebay):
    conn = get_conn()
    conn.execute(
        "UPDATE ebay_listings SET status = 'published', offer_id = ?, ebay_listing_id = ?, "
        "error = NULL, updated_at = ? WHERE id = ?",
        (offer_id, listing_id_ebay, _now(), listing_id))
    conn.commit()
    conn.close()


def mark_listing_error(listing_id, error: str):
    conn = get_conn()
    conn.execute("UPDATE ebay_listings SET status = 'error', error = ?, updated_at = ? WHERE id = ?",
                 (str(error)[:1000], _now(), listing_id))
    conn.commit()
    conn.close()


def mark_listing_ended(listing_id):
    conn = get_conn()
    conn.execute("UPDATE ebay_listings SET status = 'ended', updated_at = ? WHERE id = ?",
                 (_now(), listing_id))
    conn.commit()
    conn.close()


def get_listing_templates():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM listing_templates ORDER BY id").fetchall()
    conn.close()
    import json as _json
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["aspects"] = _json.loads(d.get("aspects") or "{}")
        except (TypeError, ValueError):
            d["aspects"] = {}
        out.append(d)
    return out


def save_listing_template(data: dict):
    import json as _json
    conn = get_conn()
    aspects = data.get("aspects", {})
    if not isinstance(aspects, str):
        aspects = _json.dumps(aspects, ensure_ascii=False)
    if data.get("id"):
        conn.execute(
            "UPDATE listing_templates SET name = ?, category_id = ?, condition = ?, aspects = ?, "
            "description_template = ? WHERE id = ?",
            (data.get("name"), data.get("category_id"), data.get("condition", "NEW"),
             aspects, data.get("description_template"), data["id"]))
        tpl_id = data["id"]
    else:
        cur = conn.execute(
            "INSERT INTO listing_templates (name, category_id, condition, aspects, description_template) "
            "VALUES (?,?,?,?,?)",
            (data.get("name"), data.get("category_id"), data.get("condition", "NEW"),
             aspects, data.get("description_template")))
        tpl_id = cur.lastrowid
    conn.commit()
    conn.close()
    return tpl_id


# ── Demo data ───────────────────────────────────────────────────────────────

_DEMO_TABLES = ("orders", "inventory", "sales", "preorders", "expenses", "inventory_batches")


def demo_status():
    """Whether any demo rows exist, with per-table counts."""
    conn = get_conn()
    c = conn.cursor()
    counts = {t: c.execute(f"SELECT COUNT(*) FROM {t} WHERE is_demo = 1").fetchone()[0] for t in _DEMO_TABLES}
    conn.close()
    return {"present": any(counts.values()), "counts": counts}


def clear_demo_data():
    """Delete ONLY is_demo=1 rows; real data (is_demo=0) is never touched. Returns delete counts."""
    conn = get_conn()
    c = conn.cursor()
    # FK-safe delete order (child rows first; superset of _DEMO_TABLES)
    order = ("inventory_batches", "sales", "orders", "preorders", "expenses", "inventory")
    counts = {}
    for t in order:
        counts[t] = c.execute(f"DELETE FROM {t} WHERE is_demo = 1").rowcount
    conn.commit()
    conn.close()
    return counts


def load_demo_data():
    """Insert the sample dataset with every row tagged is_demo=1. Idempotent: a no-op if demo data is already present. Returns per-table insert counts."""
    counts = {"orders": 0, "inventory": 0, "sales": 0, "expenses": 0, "preorders": 0}
    if demo_status()["present"]:
        return counts

    conn = get_conn()
    c = conn.cursor()

    def days_ago(n):
        return (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%d")

    orders = [
        # (merchant, item, amount, status, days_ago, order_number, qty)
        ("Amazon",   "PlayStation 5 Disc Console",         699.00, "delivered",  85, "113-4821093-5567812", 1),
        ("Amazon",   "Samsung Galaxy S24 Ultra 256GB",      1599.00, "delivered", 78, "113-9823471-2234561", 1),
        ("eBay",     "Air Jordan 1 Retro High OG Chicago",  430.00, "delivered",  70, "EBY-03821934",        1),
        ("Amazon",   "DJI Mini 4 Pro Drone",                899.00, "delivered",  65, "113-5567123-9901234", 1),
        ("Kmart",    "LEGO Technic McLaren Formula 1",      289.00, "delivered",  60, "KMT-887234",          1),
        ("Target",   "Dyson V15 Detect Vacuum",             999.00, "delivered",  55, "TGT-229834",          1),
        ("Amazon",   "Nintendo Switch OLED White",          449.00, "delivered",  50, "113-1122334-5566778", 1),
        ("eBay",     "Yeezy Boost 350 V2 Zebra",            380.00, "delivered",  45, "EBY-04912837",        1),
        ("Amazon",   "iPad Pro 11-inch M4 256GB",           1499.00,"delivered",  40, "113-2233445-6677889", 1),
        ("Kmart",    "LEGO Star Wars Millennium Falcon",    999.00, "delivered",  35, "KMT-992344",          2),
        ("Amazon",   "Sony WH-1000XM5 Headphones",         349.00, "delivered",  30, "113-3344556-7788990", 1),
        ("eBay",     "New Balance 990v6 Made in USA",       349.00, "delivered",  28, "EBY-05102938",        1),
        ("Target",   "Barbie Dreamhouse 2024",              249.00, "delivered",  25, "TGT-334521",          3),
        ("Amazon",   "Instant Pot Duo 7-in-1 6Qt",         189.00, "delivered",  22, "113-4455667-8899001", 1),
        ("Amazon",   "Apple AirPods Pro 2nd Gen USB-C",     329.00, "delivered",  18, "113-5566778-9900112", 1),
        ("eBay",     "Jordan 4 Retro Military Black",       550.00, "delivered",  15, "EBY-06234019",        1),
        ("Amazon",   "Funko Pop! One Piece Luffy Gear 5",   29.99, "delivered",   12, "113-6677889-0011223", 4),
        ("Amazon",   "Samsung 65\" QLED 4K TV",             1299.00,"shipped",    10, "113-7788990-1122334", 1),
        ("Kmart",    "Hot Wheels Collector Set 2024",        79.00, "confirmed",   8, "KMT-112938",          2),
        ("Amazon",   "MacBook Air 13-inch M3",              1899.00,"confirmed",   6, "113-8899001-2233445", 1),
        ("eBay",     "Travis Scott x Nike Air Max 1",       680.00, "confirmed",   5, "EBY-07384920",        1),
        ("Target",   "LEGO Icons Botanical Collection",    159.00, "confirmed",   4, "TGT-445612",          2),
        ("Amazon",   "Garmin Forerunner 965",               699.00, "confirmed",   3, "113-9900112-3344556", 1),
        ("Amazon",   "GoPro HERO12 Black",                  499.00, "confirmed",   2, "113-0011223-4455667", 1),
    ]
    inventory_items = [
        # (name, cost, sale, qty, retailer)
        ("PlayStation 5 Disc Console",      699,  890,  1, "Amazon"),
        ("Samsung Galaxy S24 Ultra 256GB",  1599, 1950, 1, "Amazon"),
        ("Air Jordan 1 Retro High OG",      430,  680,  1, "eBay"),
        ("DJI Mini 4 Pro Drone",            899,  1150, 1, "Amazon"),
        ("LEGO Technic McLaren F1 42141",   289,  420,  1, "Kmart"),
        ("Nintendo Switch OLED White",      449,  580,  1, "Amazon"),
        ("Yeezy Boost 350 V2 Zebra",        380,  620,  1, "eBay"),
        ("iPad Pro 11-inch M4 256GB",       1499, 1850, 0, "Amazon"),
        ("LEGO Star Wars Millennium Falcon",999,  1380, 2, "Kmart"),
        ("Sony WH-1000XM5 Headphones",      349,  489,  0, "Amazon"),
        ("New Balance 990v6",               349,  520,  1, "eBay"),
        ("Barbie Dreamhouse 2024",          249,  380,  2, "Target"),
        ("Apple AirPods Pro 2nd Gen",       329,  459,  0, "Amazon"),
        ("Jordan 4 Retro Military Black",   550,  820,  1, "eBay"),
        ("Funko Pop! Luffy Gear 5",         29.99, 59.99, 3, "Amazon"),
    ]
    sales = [
        # (product_name, qty, sale_price_total, cost_per_unit, platform, days_ago, shipping)
        ("PlayStation 5",       1, 890,   699,  "eBay",                55, 15),
        ("Samsung Galaxy S24",  1, 1950,  1599, "Facebook Marketplace", 50, 0),
        ("Air Jordan 1",        1, 680,   430,  "eBay",                45, 12),
        ("DJI Mini 4 Pro",      1, 1150,  899,  "eBay",                38, 18),
        ("Nintendo Switch",     1, 580,   449,  "Facebook Marketplace", 33, 0),
        ("Yeezy Boost",         1, 620,   380,  "eBay",                28, 10),
        ("Sony WH-1000XM5",     1, 489,   349,  "eBay",                24, 9),
        ("New Balance 990",     1, 520,   349,  "eBay",                20, 11),
        ("Barbie Dreamhouse",   1, 385,   249,  "Facebook Marketplace", 16, 0),
        ("Apple AirPods Pro",   1, 459,   329,  "eBay",                13, 8),
        ("LEGO Star Wars",      1, 1380,  999,  "eBay",                10, 22),
        ("Funko Pop",           2, 119.98, 29.99,"eBay",               8,  5),
        ("LEGO Technic McLaren",1, 420,   289,  "Facebook Marketplace", 6,  0),
        ("Jordan 4 Retro",      1, 820,   550,  "eBay",                3,  14),
    ]
    expenses = [
        ("eBay Seller Fees — June",    87.40,  "Platform Fees",  days_ago(5)),
        ("Australia Post satchels ×50", 45.00, "Packaging",      days_ago(12)),
        ("Bubble wrap roll (50m)",      22.00, "Packaging",      days_ago(20)),
        ("eBay Seller Fees — May",     112.80, "Platform Fees",  days_ago(38)),
        ("Thermal label printer",      189.00, "Equipment",      days_ago(55)),
        ("Aftership Pro subscription",  29.00, "Subscriptions",  days_ago(62)),
        ("Australia Post satchels ×50", 45.00, "Packaging",      days_ago(68)),
        ("eBay Seller Fees — April",    93.50, "Platform Fees",  days_ago(72)),
    ]
    preorders = [
        ("MacBook Air 13-inch M3 Midnight",   "Amazon",  2, 1899, 1500, days_ago(-14), "pending"),
        ("Adidas Samba OG White/Black x3",    "eBay",    3,  180,  140, days_ago(-7),  "pending"),
        ("LEGO Icons Eiffel Tower 10307",     "BigW",    1,  299,  240, days_ago(-21), "pending"),
    ]

    for merchant, item, amount, status, age, order_num, qty in orders:
        c.execute(
            """INSERT INTO orders (merchant, order_number, status, item_description, amount,
                                   currency, order_date, email_uid, quantity, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
            (merchant, order_num, status, item, amount, "AUD", days_ago(age),
             f"demo-{order_num}", qty, _now(), _now()),
        )
        counts["orders"] += 1

    for name, cost, sale, qty, retailer in inventory_items:
        c.execute(
            """INSERT INTO inventory (product_name, retailer, quantity, cost_price, sale_price, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,?,1,?,?)""",
            (name, retailer, qty, cost, sale, _now(), _now()),
        )
        inv_id = c.lastrowid
        if qty > 0:
            c.execute(
                """INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, received_at, is_demo)
                   VALUES (?,?,?,?,1)""",
                (inv_id, qty, cost, _now()),
            )
        counts["inventory"] += 1

    def get_inv(name):
        row = c.execute("SELECT id FROM inventory WHERE product_name LIKE ?", (f"%{name}%",)).fetchone()
        return row["id"] if row else None

    for product, qty, total_price, cost_unit, platform, age, shipping in sales:
        c.execute(
            """INSERT INTO sales (inventory_id, product_name, quantity_sold, sale_price, cost_price,
                                  sale_date, platform, status, shipping_cost, is_demo, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,1,?)""",
            (get_inv(product), product, qty, round(total_price / qty, 4), cost_unit,
             days_ago(age), platform, "completed", shipping, _now()),
        )
        counts["sales"] += 1

    for desc, amount, cat, date in expenses:
        c.execute(
            """INSERT INTO expenses (description, amount, category, expense_date, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,1,?,?)""",
            (desc, amount, cat, date, _now(), _now()),
        )
        counts["expenses"] += 1

    for name, supplier, qty, unit_cost, amount_paid, expected, status in preorders:
        c.execute(
            """INSERT INTO preorders (product_name, supplier, quantity, unit_cost, amount_paid,
                                      expected_date, status, is_demo, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,1,?,?)""",
            (name, supplier, qty, unit_cost, amount_paid, expected, status, _now(), _now()),
        )
        counts["preorders"] += 1

    conn.commit()
    conn.close()
    return counts


# ── EB Games account history ─────────────────────────────────────────────────
# The account is the authority on its own orders: its invoices carry the real
# quantities, prices, shipping and totals that no EB Games email does, and its
# in-store transactions are the only record at all of what was bought over the
# counter. So these write the order outright rather than merging an email.

_EB_SKIP = re.compile(r"^\s*GWP\b|Donation\b|Gift ?Card", re.I)
_EB_DONE = ("collected", "picked up", "complete", "delivered", "purchase")
_EB_CXL = ("cancel",)


def _eb_line_state(status):
    s = (status or "").lower()
    if any(k in s for k in _EB_CXL):
        return "cancelled"
    if "ship" in s or "dispatch" in s:
        return "shipped"
    if any(k in s for k in _EB_DONE):
        return "delivered"
    return "open"


def _eb_iso(text):
    import ebgames_account as eb
    return eb._card_date(text) if text else None


def _eb_tag(account):
    return f"EB Games account: {account}"


def _eb_find(conn, number):
    return conn.execute("SELECT * FROM orders WHERE merchant = 'EB Games' AND order_number = ?",
                        (number,)).fetchone()


def _eb_write(conn, number, account, *, status, lines, amount, order_date,
              delivery_method=None, pickup_location=None, estimated=None, tracking=None,
              delivered_at=None):
    """Create or update one EB Games order from the account's own pages.

    `lines`: [{name, sku, quantity, unit_price, cancelled}]. Status never moves
    back from delivered, and a cancellation the account shows always lands.
    Returns the order id.
    """
    c = conn.cursor()
    row = _eb_find(conn, number)
    items = [{"name": l["name"], "sku": l.get("sku"), "quantity": l["quantity"],
              "unit_price": l.get("unit_price")} for l in lines]
    live = sum(l["quantity"] - l.get("cancelled", 0) for l in lines)
    fields = {
        "status": status, "amount": amount, "order_date": order_date,
        "item_description": "; ".join(l["name"] for l in lines) or None,
        "quantity": live or None, "delivery_method": delivery_method,
        "pickup_location": pickup_location, "estimated_delivery": estimated,
    }
    if tracking:
        fields.update(tracking_number=tracking, carrier="Australia Post")
    if status == "delivered" and (row is None or (row["status"] or "") != "delivered"):
        # In hand on the day of the purchase or the pickup.
        fields["delivered_at"] = delivered_at or (f"{order_date}T12:00:00" if order_date else _now())
    if row is None:
        cols = ["merchant", "order_number", "notes"] + list(fields)
        c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                  ["EB Games", number, _eb_tag(account)] + list(fields.values()))
        oid = c.lastrowid
        was = ""
        for it in items:
            c.execute("INSERT INTO order_items (order_id, name, sku, quantity, unit_price) "
                      "VALUES (?,?,?,?,?)", (oid, it["name"], it["sku"], it["quantity"], it["unit_price"]))
    else:
        oid, was = row["id"], (row["status"] or "")
        if was == "delivered" and status != "delivered":
            fields["status"] = "delivered"
        elif was == "cancelled" and status != "cancelled":
            # Cancelled at the counter while the online invoice still says
            # Processed: the invoice is the one that is out of date.
            fields["status"] = "cancelled"
        if was == "delivered":
            # Stock already landed at the old figures; leave the cost basis be.
            fields.pop("amount")
            items = []
        notes = row["notes"] or ""
        if _eb_tag(account) not in notes:
            fields["notes"] = (notes + "\n" if notes else "") + _eb_tag(account)
        fields = {k: v for k, v in fields.items() if v is not None}
        fields["updated_at"] = _now()
        c.execute(f"UPDATE orders SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                  list(fields.values()) + [oid])
        if items:
            _replace_lines(c, oid, items)
    for l in lines:
        if l.get("cancelled"):
            c.execute("UPDATE order_items SET quantity_cancelled = MAX(COALESCE(quantity_cancelled, 0), ?) "
                      "WHERE order_id = ? AND name = ? AND COALESCE(sku, '') = COALESCE(?, '')",
                      (l["cancelled"], oid, l["name"], l.get("sku")))
    if status != "delivered":
        _eb_settle(conn, oid)
    if status == "delivered" and was != "delivered":
        _auto_add_inventory(conn, dict(conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone()))
    return oid


def _eb_preorder(conn, oid, number, account, line, *, deposit_each, expected, status="pending"):
    """Keep the Pre-orders tab's row for one open line in step with the order."""
    row = conn.execute("SELECT * FROM preorders WHERE supplier = 'EB Games' AND order_id = ? "
                       "AND product_name = ?", (oid, line["name"])).fetchone()
    qty = line["quantity"] - line.get("cancelled", 0)
    vals = {"quantity": qty or line["quantity"], "unit_cost": line.get("unit_price") or 0,
            "amount_paid": round((deposit_each or 0) * (qty or line["quantity"]), 2),
            "expected_date": expected, "status": status, "order_number": number}
    if row is None:
        if status != "pending":
            return
        conn.execute("INSERT INTO preorders (product_name, supplier, order_id, notes, "
                     + ", ".join(vals) + ") VALUES (?, 'EB Games', ?, ?, "
                     + ", ".join("?" for _ in vals) + ")",
                     [line["name"], oid, f"Added by EB Games sync ({account})"] + list(vals.values()))
        return
    if row["status"] == "arrived" or (row["status"] == "cancelled" and status == "pending"):
        # Collected or cancelled is final. The online invoice of an order
        # cancelled at the counter still says Processed; it must not revive it.
        return
    has_ledger = conn.execute("SELECT 1 FROM preorder_payments WHERE preorder_id = ? LIMIT 1",
                              (row["id"],)).fetchone()
    if has_ledger:
        vals.pop("amount_paid")
    if status == "arrived":
        # Collected means paid in full -- the same rule _settle_preorder_for_order
        # applies -- so the deposit owed does not linger on a finished preorder.
        vals["arrived_at"] = _now()
        vals["amount_paid"] = round((line.get("unit_price") or row["unit_cost"] or 0)
                                    * (qty or line["quantity"]), 2)
    elif status == "cancelled":
        vals["amount_paid"] = 0      # the deposit came back
    conn.execute(f"UPDATE preorders SET {', '.join(f'{k} = ?' for k in vals)}, updated_at = ? "
                 "WHERE id = ?", list(vals.values()) + [_now(), row["id"]])


def _eb_open_lines(conn, account, sku, name):
    """This account's order lines still waiting on goods, oldest order first."""
    rows = conn.execute(
        "SELECT o.id AS order_id, o.order_number, i.id AS item_id, i.name, i.sku, i.quantity, "
        "COALESCE(i.quantity_cancelled, 0) AS gone FROM orders o JOIN order_items i ON i.order_id = o.id "
        "WHERE o.merchant = 'EB Games' AND o.status IN ('preorder', 'confirmed', 'shipped') "
        "AND o.notes LIKE ? ORDER BY o.order_date, o.id, i.id", (f"%{_eb_tag(account)}%",)).fetchall()
    out = []
    for r in rows:
        if r["quantity"] - r["gone"] <= 0:
            continue
        if (sku and r["sku"] and str(r["sku"]) == str(sku)) or (
                not (sku and r["sku"]) and _same_line({"name": r["name"]}, {"name": name})):
            out.append(dict(r))
    return out


def _eb_order_lines(conn, oid):
    return [{"name": r["name"], "sku": r["sku"], "quantity": r["quantity"],
             "unit_price": r["unit_price"], "cancelled": r["quantity_cancelled"] or 0}
            for r in conn.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (oid,))]


def _eb_settle(conn, oid):
    """An order whose every line is cancelled or in hand is finished."""
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone()
    lines = _eb_order_lines(conn, oid)
    live = [l for l in lines if l["quantity"] - l["cancelled"] > 0]
    if not live and row["status"] != "cancelled":
        conn.execute("UPDATE orders SET status = 'cancelled', updated_at = ? WHERE id = ?", (_now(), oid))
        # The deposit comes back with a cancellation, so nothing stays owed.
        conn.execute("UPDATE preorders SET status = 'cancelled', amount_paid = 0, updated_at = ? "
                     "WHERE order_id = ? AND status = 'pending'", (_now(), oid))


def _eb_rules(rules):
    import ledger_rules
    return rules or ledger_rules.rules()


def _eb_keep(conn, rules, number, line, date):
    """Whether an EB line is stock. A membership is booked as an expense on
    the way past; a personal line is simply left out."""
    import ledger_rules
    kind, cat = ledger_rules.classify("EB Games", line["name"], rules)
    if kind == "expense" and (line.get("each") or 0) >= 0.5:
        record_order_expense("EB Games", number, line["name"], line["each"] * line["qty"], cat, date, conn=conn)
    return kind == "stock"


def apply_ebgames_history(account: str, cards: list, rules=None) -> dict:
    """Write one EB Games account's history (from ebgames_account.fetch_history).

    Online orders come from their invoices: quantities, the total paid
    including shipping, and each line's status. In-store transactions are
    applied oldest first, and within one transaction cancellations, then
    deposits, then purchases -- so a purchase that redeems a deposit fulfils
    that preorder instead of being bought a second time, and a counter
    cancellation closes the online order it belongs to.
    """
    conn = get_conn()
    rules = _eb_rules(rules)
    report = {"orders": 0, "in_store": 0, "fulfilled": 0, "cancelled_lines": 0, "skipped": 0}
    try:
        for card in sorted(cards, key=lambda k: (k.get("date") or "", k.get("kind") != "invoice")):
            d = card.get("detail")
            if not d:
                report["skipped"] += 1
                continue
            if card["kind"] == "invoice":
                _eb_apply_invoice(conn, account, card, d, rules)
                report["orders"] += 1
            else:
                # A transaction's effects -- a cancellation, a pickup -- land on
                # OTHER orders, so applying one twice would cancel twice. Each
                # is applied once and remembered.
                marker = f"ebgames-transaction:{card['id']}"
                if conn.execute("SELECT 1 FROM order_emails WHERE email_uid = ?", (marker,)).fetchone():
                    continue
                r = _eb_apply_transaction(conn, account, card, d, rules)
                conn.execute("INSERT INTO order_emails (email_uid) VALUES (?)", (marker,))
                report["in_store"] += 1
                report["fulfilled"] += r["fulfilled"]
                report["cancelled_lines"] += r["cancelled"]
        conn.commit()
    finally:
        conn.close()
    return report


def _eb_apply_invoice(conn, account, card, d, rules=None):
    number = d.get("order_id") or card["id"]
    rules = _eb_rules(rules)
    states = {}
    for name, st in card.get("lines") or []:
        states[_norm_line(name)] = _eb_line_state(st)
    # A membership, a download, a free gift: none of it is stock. A line paid
    # for in full at under 50c is the membership's gift, not a purchase.
    raw = [(sec, l) for sec in d["sections"] for l in sec["lines"]
           if sec["kind"] in ("deposit", "purchase") and not _EB_SKIP.search(l["name"])
           and not (sec["column"] == "price" and (l["each"] or 0) < 0.5)
           and _eb_keep(conn, rules, number, l, card.get("date"))]
    if not raw:
        # Nothing on it is stock. An email may already have opened an order for
        # it (the "ready to collect" notice for a free gift does); with no
        # stock, sale or presale behind it, that order is noise -- remove it.
        row = _eb_find(conn, d.get("order_id") or card["id"])
        if row and row["status"] != "delivered" and not conn.execute(
                "SELECT 1 FROM inventory_batches WHERE order_id = ? UNION ALL "
                "SELECT 1 FROM presales WHERE order_id = ? LIMIT 1", (row["id"], row["id"])).fetchone():
            conn.execute("DELETE FROM order_items WHERE order_id = ?", (row["id"],))
            conn.execute("DELETE FROM orders WHERE id = ?", (row["id"],))
        return
    total = d.get("total") or card.get("total") or 0
    shipping = round((d.get("shipping") or 0) * 1.1, 2)
    goods = max(0.0, total - shipping)
    priced = all(sec["column"] == "price" and l["each"] for sec, l in raw)
    weight = sum((l["each"] or 0) * l["qty"] for _, l in raw)
    units = sum(l["qty"] for _, l in raw) or 1
    # A preorder invoice shows only deposits, and EB's deposit is a flat $20
    # whatever the product costs, so splitting the total by deposit split it
    # evenly: an ETB and a premium collection on one invoice ($120 + $199)
    # came out at $159.50 each, and that is the cost the stock would land at.
    real = {} if priced or len(raw) < 2 else _eb_real_prices(conn, raw, goods, number)
    real_weight = sum(real[i] * l["qty"] for i, (_, l) in enumerate(raw)) if real else 0
    lines, line_states = [], []
    for i, (sec, l) in enumerate(raw):
        if priced:
            unit = l["each"]
        elif real_weight:
            unit = round(goods * real[i] / real_weight, 2)
        elif weight:
            unit = round(goods * (l["each"] or 0) / weight, 2)
        else:
            unit = round(goods / units, 2)
        state = next((v for k, v in states.items()
                      if _same_line({"name": k}, {"name": l["name"]})), "open")
        raw_status = next((st for n, st in card.get("lines") or []
                           if _same_line({"name": n}, {"name": l["name"]})), "")
        if state == "open" and sec["kind"] == "purchase" and "processed" in raw_status.lower():
            # Paid in full and Processed is as far as EB's tracker goes: the
            # order is done. Only a preorder still owes its balance at the
            # counter, and that one stays open until the pickup shows up.
            state = "delivered"
        lines.append({"name": l["name"], "sku": l["sku"], "quantity": l["qty"], "unit_price": unit,
                      "cancelled": l["qty"] if state == "cancelled" else 0,
                      "_deposit": l["each"] if sec["kind"] == "deposit" else None})
        line_states.append(state)
    live = [s for s in line_states if s != "cancelled"]
    if not live:
        status = "cancelled"
    elif all(s == "delivered" for s in live):
        status = "delivered"
    elif any(s == "shipped" for s in live):
        status = "shipped"
    elif any(sec["kind"] == "deposit" for sec, _ in raw) and \
            any("pending" in (st or "").lower() for _, st in card.get("lines") or []):
        status = "preorder"
    else:
        status = "confirmed"
    location = card.get("location") or ""
    pickup = "click & collect" in location.lower()
    expected = _eb_iso(d.get("release")) if d.get("release") and "out now" not in d["release"].lower() else None
    oid = _eb_write(conn, number, account, status=status, lines=lines, amount=total or None,
                    order_date=card.get("date"), delivery_method="pickup" if pickup else "delivery",
                    pickup_location=d["fields"].get("Store") if pickup else None,
                    estimated=expected, tracking=d.get("tracking"))
    for l, st in zip(lines, line_states):
        if l["_deposit"] is not None:
            _eb_preorder(conn, oid, number, account, l, deposit_each=l["_deposit"], expected=expected,
                         status={"delivered": "arrived", "cancelled": "cancelled"}.get(st, "pending"))


def _eb_real_prices(conn, raw, goods, number):
    """What each line of a multi-product preorder invoice really costs.

    Taken from EB orders where that product was bought on its own, so the
    order's total is its price (an order holding several products is itself
    a split, so it can't vouch for one). With every product known the total
    is shared by those prices; with one unknown, it takes what's left. With
    less to go on than that, returns {} and the caller splits as before.
    Keys are positions in `raw`.
    """
    skus = sorted({l["sku"] for _, l in raw if l.get("sku")})
    if not skus:
        return {}
    marks = ",".join("?" for _ in skus)
    known = {}
    for r in conn.execute(
            f"SELECT oi.sku, oi.unit_price FROM order_items oi "
            f"JOIN orders o ON o.id = oi.order_id "
            f"WHERE o.merchant = 'EB Games' AND o.order_number != ? AND oi.unit_price > 0 "
            f"AND oi.sku IN ({marks}) "
            f"AND (SELECT COUNT(*) FROM order_items x WHERE x.order_id = oi.order_id) = 1 "
            f"ORDER BY o.order_date DESC, o.id DESC", [number] + skus):
        known.setdefault(r["sku"], r["unit_price"])
    missing = [i for i, (_, l) in enumerate(raw) if l.get("sku") not in known]
    if len(missing) > 1:
        return {}
    prices = {i: known[l["sku"]] for i, (_, l) in enumerate(raw) if i not in missing}
    if missing:
        i = missing[0]
        rest = goods - sum(prices[j] * raw[j][1]["qty"] for j in prices)
        if rest <= 0:
            return {}
        prices[i] = rest / raw[i][1]["qty"]
    return prices


def _eb_apply_transaction(conn, account, card, d, rules=None):
    txn = card["id"]
    rules = _eb_rules(rules)
    r = {"fulfilled": 0, "cancelled": 0}
    by_kind = {}
    for sec in d["sections"]:
        by_kind.setdefault(sec["kind"], []).extend(sec["lines"])

    # 1. Cancellations close whatever open line they name, online or in store.
    for l in by_kind.get("cancelled", []):
        want = l["qty"]
        for ol in _eb_open_lines(conn, account, l["sku"], l["name"]):
            take = min(want, ol["quantity"] - ol["gone"])
            conn.execute("UPDATE order_items SET quantity_cancelled = COALESCE(quantity_cancelled, 0) + ? "
                         "WHERE id = ?", (take, ol["item_id"]))
            _eb_settle(conn, ol["order_id"])
            r["cancelled"] += take
            want -= take
            if want <= 0:
                break

    # 2. A deposit at the counter is a preorder of its own, one per product, so
    #    each can be picked up -- or cancelled -- on its own day.
    for l in by_kind.get("deposit", []):
        if _EB_SKIP.search(l["name"]):
            continue
        number = f"T{txn}-{l['sku'] or len(l['name'])}"
        line = {"name": l["name"], "sku": l["sku"], "quantity": l["qty"], "unit_price": None}
        oid = _eb_write(conn, number, account, status="preorder", lines=[line], amount=None,
                        order_date=card.get("date"), delivery_method="pickup",
                        pickup_location=d["fields"].get("Store"))
        _eb_preorder(conn, oid, number, account, line, deposit_each=l["each"], expected=None)

    # 3. Purchases: a redemption picks up an open preorder; the rest is new stock.
    redeeming = any((t or "").lower().startswith("preorder redemption") for t, _ in d["tenders"])
    fresh = []
    for l in by_kind.get("purchase", []):
        if _EB_SKIP.search(l["name"]) or (l["each"] or 0) < 0.5:
            continue
        if not _eb_keep(conn, rules, f"T{txn}", l, card.get("date")):
            continue
        want = l["qty"]
        if redeeming:
            for ol in _eb_open_lines(conn, account, l["sku"], l["name"]):
                take = min(want, ol["quantity"] - ol["gone"])
                _eb_pick_up(conn, account, ol, take, l["each"], card.get("date"))
                r["fulfilled"] += take
                want -= take
                if want <= 0:
                    break
        if want > 0:
            fresh.append({"name": l["name"], "sku": l["sku"], "quantity": want, "unit_price": l["each"]})
    if fresh:
        _eb_write(conn, f"T{txn}", account, status="delivered", lines=fresh,
                  amount=round(sum(f["quantity"] * f["unit_price"] for f in fresh), 2),
                  order_date=card.get("date"), delivery_method="pickup",
                  pickup_location=d["fields"].get("Store"))
    return r


def _eb_pick_up(conn, account, ol, qty, each, date):
    """Collect `qty` of an open line at the counter, at the price actually paid."""
    oid = ol["order_id"]
    row = dict(conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone())
    lines = _eb_order_lines(conn, oid)
    target = next(l for l in lines if l["name"] == ol["name"] and (l["sku"] or None) == (ol["sku"] or None))
    open_qty = target["quantity"] - target["cancelled"]
    if qty < open_qty:
        # Part of it collected today: the rest stays a preorder of its own.
        rest = {**target, "quantity": open_qty - qty, "cancelled": 0}
        _eb_write(conn, f"{row['order_number']}-R", account, status=row["status"], lines=[rest],
                  amount=None, order_date=row["order_date"], delivery_method=row["delivery_method"],
                  pickup_location=row["pickup_location"])
        target["quantity"] = target["cancelled"] + qty
    target["unit_price"] = each
    others_open = [l for l in lines if l is not target and l["quantity"] - l["cancelled"] > 0]
    if others_open:
        # Only some of a multi-line order collected: leave it open until the
        # rest is, rather than stocking goods still on the shelf.
        _replace_lines(conn.cursor(), oid, [{k: v for k, v in l.items() if k != "cancelled"} for l in lines])
        return
    amount = round(sum((l["quantity"] - l["cancelled"]) * (l["unit_price"] or 0) for l in lines), 2)
    _eb_write(conn, row["order_number"], account, status="delivered", lines=lines,
              amount=amount or row["amount"], order_date=row["order_date"],
              delivery_method=row["delivery_method"], pickup_location=row["pickup_location"],
              delivered_at=f"{date}T12:00:00" if date else None)
    for l in lines:
        _eb_preorder(conn, oid, row["order_number"], account, l, deposit_each=None,
                     expected=None, status="arrived")


def find_order_by_tracking(tracking_number):
    """The order a parcel belongs to, by its tracking number (any case)."""
    if not tracking_number:
        return None
    num = tracking_number.strip().upper()
    conn = get_conn()
    row = conn.execute("SELECT * FROM orders WHERE UPPER(tracking_number) = ? "
                       "ORDER BY id DESC LIMIT 1", (num,)).fetchone()
    if row is None and len(num) >= 10:
        # Australia Post writes the consignment (36CWQ0000002) on the
        # retailer's email and the full article id (36CWQ000000201000930306)
        # on its own, so one is often the start of the other.
        row = conn.execute(
            "SELECT * FROM orders WHERE LENGTH(tracking_number) >= 10 AND "
            "(? LIKE UPPER(tracking_number) || '%' OR UPPER(tracking_number) LIKE ? || '%') "
            "ORDER BY id DESC LIMIT 1", (num, num)).fetchone()
    conn.close()
    return dict(row) if row else None


# ── Orders kept out of the ledger, and the expenses that come from orders ────

def is_skipped_order(merchant, order_number):
    if not (merchant and order_number):
        return None
    conn = get_conn()
    row = conn.execute("SELECT reason FROM skipped_orders WHERE merchant = ? AND order_number = ?",
                       (merchant, order_number)).fetchone()
    conn.close()
    return row["reason"] if row else None


def skip_order(merchant, order_number, reason):
    if not (merchant and order_number):
        return
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO skipped_orders (merchant, order_number, reason) VALUES (?, ?, ?)",
                 (merchant, order_number, reason))
    conn.commit()
    conn.close()


def _auto_expense_marker(merchant, order_number, name):
    return f"auto:{merchant}:{order_number}:{name}"


def record_order_expense(merchant, order_number, name, amount, category, date, conn=None):
    """An expense that came off an order (a mailer, a membership), written once.

    Keyed on the order and the line, so re-reading the email -- or the EB
    Games sync running again -- never books it twice.
    """
    own = conn is None
    conn = conn or get_conn()
    marker = _auto_expense_marker(merchant, order_number, name)
    new = not conn.execute("SELECT 1 FROM expenses WHERE notes = ?", (marker,)).fetchone()
    if new:
        conn.execute("INSERT INTO expenses (description, amount, category, expense_date, notes) "
                     "VALUES (?, ?, ?, ?, ?)",
                     (f"{merchant}: {name}", round(float(amount or 0), 2),
                      category if category in EXPENSE_CATEGORIES else "Other",
                      (date or _now())[:10], marker))
    if own:
        conn.commit()
        conn.close()
    return new


def drop_order_expenses(merchant, order_number):
    """A cancelled supplies order is money that never left: take its expenses back out."""
    conn = get_conn()
    n = conn.execute("DELETE FROM expenses WHERE notes LIKE ?",
                     (_auto_expense_marker(merchant, order_number, "") + "%",)).rowcount
    conn.commit()
    conn.close()
    return n


def order_expenses_exist(merchant, order_number):
    """Whether any expense booked off this order is still on the books."""
    conn = get_conn()
    row = conn.execute("SELECT 1 FROM expenses WHERE notes LIKE ? LIMIT 1",
                       (_auto_expense_marker(merchant, order_number, "") + "%",)).fetchone()
    conn.close()
    return row is not None


def email_applied(email_uid):
    """Whether this email has already been applied to the ledger."""
    if not email_uid:
        return False
    conn = get_conn()
    try:
        return bool(conn.execute("SELECT 1 FROM order_emails WHERE email_uid = ?", (email_uid,)).fetchone()
                    or conn.execute("SELECT 1 FROM orders WHERE email_uid = ?", (email_uid,)).fetchone())
    finally:
        conn.close()


def mark_email_applied(email_uid, order_id):
    """Record that an email's effect is already in the ledger without applying
    it again -- used once, to carry emails read under the old inbox-position
    names over to their permanent ones."""
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO order_emails (email_uid, order_id) VALUES (?, ?)",
                 (email_uid, order_id))
    conn.commit()
    conn.close()


def find_order(merchant, order_number):
    """The latest order with this merchant and number, or None."""
    if not (merchant and order_number):
        return None
    conn = get_conn()
    row = conn.execute("SELECT * FROM orders WHERE merchant = ? AND order_number = ? "
                       "ORDER BY created_at DESC LIMIT 1", (merchant, order_number)).fetchone()
    conn.close()
    return dict(row) if row else None


def order_on_record(merchant, order_number):
    if not (merchant and order_number):
        return False
    conn = get_conn()
    row = conn.execute("SELECT 1 FROM orders WHERE merchant = ? AND order_number = ? LIMIT 1",
                       (merchant, order_number)).fetchone()
    conn.close()
    return row is not None


def set_track_ref(merchant, order_number, ref):
    if not (merchant and order_number and ref):
        return
    conn = get_conn()
    conn.execute("UPDATE orders SET track_ref = ? WHERE merchant = ? AND order_number = ? "
                 "AND (track_ref IS NULL OR track_ref = '')", (ref, merchant, order_number))
    conn.commit()
    conn.close()


def get_track_ref(merchant, order_number):
    conn = get_conn()
    row = conn.execute("SELECT track_ref FROM orders WHERE merchant = ? AND order_number = ?",
                       (merchant, order_number)).fetchone()
    conn.close()
    return row["track_ref"] if row else None


def sole_untracked_order_from(store):
    """The one open order from `store` with no tracking number, or None.

    For a courier's notice whose number was never on the retailer's email:
    "Your parcel from TOYMATE has been delivered". Only when exactly one order
    fits -- two open Toymate orders and the parcel could be either.
    """
    key = re.sub(r"[^a-z0-9]", "", (store or "").lower())
    if len(key) < 4:
        return None
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM orders WHERE status IN ('confirmed', 'shipped', 'preorder') "
        "AND (tracking_number IS NULL OR tracking_number = '')").fetchall()]
    conn.close()
    fits = [r for r in rows
            if re.sub(r"[^a-z0-9]", "", (r["merchant"] or "").lower()).startswith(key)]
    return fits[0] if len(fits) == 1 else None


def dismiss_review_line(source, ref, reason, **fields):
    """Queue a line already settled as not ours to match -- a single card --
    so it is remembered (dismissed_refs) and never offered again."""
    add_review_item(source, ref, reason, **fields)
    conn = get_conn()
    conn.execute("UPDATE review_items SET status = 'dismissed', reason = ? WHERE source = ? AND ref = ?",
                 (reason, source, ref))
    conn.commit()
    conn.close()


def write_off_stock(inventory_id, qty, reason, date=None, dry_run=False):
    """Take units out of stock that will never be sold -- opened, damaged, lost.

    They leave the oldest lots first, exactly as a sale would, so what remains
    keeps its true cost; and what they cost becomes a "Stock write-off"
    expense, so the loss shows in the profit instead of the stock quietly
    shrinking. Returns {written_off, cost} or raises ValueError.

    `dry_run` works out the cost the same way and then undoes it, so a
    confirmation can name the exact amount before anything is written.
    """
    qty = int(qty or 0)
    conn = get_conn()
    try:
        row = conn.execute("SELECT product_name, quantity FROM inventory WHERE id = ?",
                           (inventory_id,)).fetchone()
        if row is None:
            raise ValueError("no such stock")
        if qty <= 0:
            raise ValueError("Write off at least 1")
        if qty > int(row["quantity"] or 0):
            raise ValueError(f"only {row['quantity']} in stock")
        cost, _ = _consume_fifo_batches(conn, inventory_id, qty)
        conn.execute("UPDATE inventory SET quantity = quantity - ?, updated_at = ? WHERE id = ?",
                     (qty, _now(), inventory_id))
        conn.execute("INSERT INTO expenses (description, amount, category, expense_date, notes) "
                     "VALUES (?, ?, 'Stock write-off', ?, ?)",
                     (f"{qty} x {row['product_name']}", round(cost, 2), (date or _now())[:10], reason))
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
        return {"written_off": qty, "cost": round(cost, 2)}
    finally:
        conn.close()


def rebuild_fifo(inventory_id):
    """Re-run one product's sales against its lots, oldest arrival first.

    For when the lots' dates were wrong at the time the sales consumed them --
    a bulk import dated every lot "today" -- so a sale took a later, dearer lot
    ahead of one that had landed first. Each completed sale is replayed in sale
    order and its cost set from the lots it now draws.

    Refuses (returns None) when anything but a sale has taken stock from the
    lots -- a write-off, a hand edit -- because replaying only the sales would
    hand those units back. Returns {sales, cost_before, cost_after} otherwise.
    """
    conn = get_conn()
    try:
        lots = conn.execute("SELECT id, quantity_received, quantity_remaining FROM inventory_batches "
                            "WHERE inventory_id = ?", (inventory_id,)).fetchall()
        sales = [dict(r) for r in conn.execute(
            "SELECT * FROM sales WHERE inventory_id = ? AND COALESCE(status, 'completed') = 'completed' "
            "ORDER BY sale_date, id", (inventory_id,)).fetchall()]
        used = sum(int(l["quantity_received"] or 0) - int(l["quantity_remaining"] or 0) for l in lots)
        by_sales = conn.execute(
            "SELECT COALESCE(SUM(x.quantity), 0) FROM sale_lot_consumption x JOIN sales s ON s.id = x.sale_id "
            "WHERE s.inventory_id = ?", (inventory_id,)).fetchone()[0]
        if used != by_sales or any(l["quantity_received"] is None for l in lots):
            return None
        before = sum(float(s["cost_price"] or 0) * int(s["quantity_sold"] or 0) for s in sales)
        conn.execute("UPDATE inventory_batches SET quantity_remaining = quantity_received WHERE inventory_id = ?",
                     (inventory_id,))
        conn.execute("DELETE FROM sale_lot_consumption WHERE sale_id IN "
                     "(SELECT id FROM sales WHERE inventory_id = ?)", (inventory_id,))
        after = 0.0
        now = _now()
        for s in sales:
            qty = int(s["quantity_sold"] or 0)
            total, taken = _consume_fifo_batches(conn, inventory_id, qty)
            conn.execute("UPDATE sales SET cost_price = ? WHERE id = ?",
                         (round(total / qty, 4) if qty else 0, s["id"]))
            conn.executemany("INSERT INTO sale_lot_consumption (sale_id, batch_id, quantity, cost_per_unit, "
                             "created_at) VALUES (?,?,?,?,?)",
                             [(s["id"], t["batch_id"], t["quantity"], t["cost_per_unit"], now) for t in taken])
            after += total
        _recompute_inventory_from_batches(conn, inventory_id)
        conn.commit()
        return {"sales": len(sales), "cost_before": round(before, 2), "cost_after": round(after, 2)}
    finally:
        conn.close()
