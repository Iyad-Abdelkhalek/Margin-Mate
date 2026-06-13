import os
import sqlite3
import json
from datetime import datetime, timezone, timedelta, date

import paths


def _now():
    return datetime.now(timezone.utc).isoformat()

DB_PATH = os.path.join(paths.get_data_dir(), "orders.db")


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

    # Backfill inventory_batches for existing inventory items that predate this feature
    conn.execute("""
        INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, received_at)
        SELECT id, quantity, cost_price,
               COALESCE(updated_at, created_at, CURRENT_TIMESTAMP)
        FROM inventory
        WHERE quantity > 0
          AND id NOT IN (SELECT DISTINCT inventory_id FROM inventory_batches)
    """)

    conn.commit()
    conn.close()


# ── FIFO helpers ──────────────────────────────────────────────────────────────

def _insert_inventory_batch(conn, inventory_id, qty, cost_per_unit):
    conn.execute(
        "INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, received_at) VALUES (?, ?, ?, ?)",
        (inventory_id, qty, cost_per_unit, _now()),
    )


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
    """Consume qty units from FIFO batches oldest-first; return total cost consumed."""
    batches = conn.execute(
        "SELECT id, quantity_remaining, cost_per_unit FROM inventory_batches "
        "WHERE inventory_id = ? AND quantity_remaining > 0 ORDER BY received_at ASC, id ASC",
        (inventory_id,),
    ).fetchall()
    remaining = qty
    total = 0.0
    for b in batches:
        take = min(remaining, b["quantity_remaining"])
        total += take * b["cost_per_unit"]
        conn.execute(
            "UPDATE inventory_batches SET quantity_remaining = quantity_remaining - ? WHERE id = ?",
            (take, b["id"]),
        )
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        inv = conn.execute("SELECT cost_price FROM inventory WHERE id = ?", (inventory_id,)).fetchone()
        total += remaining * float(inv["cost_price"] or 0)
    return round(total, 4)


def get_fifo_cost(inventory_id, qty):
    """Public: total FIFO cost for qty units of an inventory item (read-only)."""
    conn = get_conn()
    cost = _fifo_cost(conn, inventory_id, qty)
    conn.close()
    return cost


# ── Orders ────────────────────────────────────────────────────────────────────

def _auto_add_inventory(conn, data: dict):
    """Create or update an inventory entry — only for delivered orders."""
    product_name = (data.get("item_description") or "").strip()
    if not product_name:
        return
    if (data.get("status") or "") != "delivered":
        return
    qty = int(data.get("quantity") or 1)
    amount = float(data.get("amount") or 0)
    cost_per_unit = round(amount / qty, 2) if qty > 0 else 0
    existing = conn.execute(
        "SELECT id, quantity, cost_price FROM inventory WHERE product_name = ? LIMIT 1", (product_name,)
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
        _insert_inventory_batch(conn, existing["id"], qty, cost_per_unit)
    else:
        conn.execute(
            """INSERT INTO inventory (product_name, retailer, order_number, quantity, cost_price, sale_price)
               VALUES (?, ?, ?, ?, ?, 0)""",
            (product_name, data.get("merchant"), data.get("order_number"), qty, cost_per_unit),
        )
        inv_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        _insert_inventory_batch(conn, inv_id, qty, cost_per_unit)


def get_orders(status=None, merchant=None, search=None):
    conn = get_conn()
    c = conn.cursor()
    sql = "SELECT * FROM orders WHERE 1=1"
    params = []
    if status and status != "all":
        sql += " AND status = ?"
        params.append(status)
    if merchant and merchant != "all":
        sql += " AND merchant = ?"
        params.append(merchant)
    if search:
        sql += " AND (order_number LIKE ? OR item_description LIKE ? OR tracking_number LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like, like])
    sql += " ORDER BY DATE(order_date) DESC, item_description COLLATE NOCASE ASC, created_at DESC"
    rows = c.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_order(order_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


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
    ]
    vals = [data.get(col) for col in cols]
    placeholders = ", ".join("?" for _ in cols)
    c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES ({placeholders})", vals)
    if data.get("status") == "delivered":
        _auto_add_inventory(conn, data)
    conn.commit()
    conn.close()
    return True


def update_order(order_id, data: dict):
    conn = get_conn()

    transitioning_to_delivered = False
    if data.get("status") == "delivered":
        existing = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if existing and existing["status"] != "delivered":
            transitioning_to_delivered = True
            merged = dict(existing)
            merged.update(data)

    data["updated_at"] = _now()
    allowed = [
        "status", "order_number", "item_description", "amount", "currency",
        "order_date", "shipped_date", "tracking_number", "tracking_url",
        "carrier", "notes", "quantity", "updated_at",
    ]
    fields = {k: v for k, v in data.items() if k in allowed}
    if not fields:
        conn.close()
        return False
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [order_id]
    conn.execute(f"UPDATE orders SET {set_clause} WHERE id = ?", vals)
    if transitioning_to_delivered:
        _auto_add_inventory(conn, merged)
    conn.commit()
    conn.close()
    return True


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
        _auto_add_inventory(conn, d)
    conn.commit()
    conn.close()
    return new_id


def delete_order(order_id):
    conn = get_conn()
    conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
    conn.commit()
    conn.close()


def bulk_delete_orders(ids: list):
    if not ids:
        return 0
    conn = get_conn()
    placeholders = ",".join("?" for _ in ids)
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
    conn.execute(
        f"UPDATE orders SET status = ?, updated_at = ? WHERE id IN ({placeholders})",
        [status, _now()] + list(ids),
    )
    count = conn.execute("SELECT changes()").fetchone()[0]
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

    if not is_presale and inventory_id and item:
        # FIFO: consume oldest batches and use their actual cost
        fifo_total = _consume_fifo_batches(conn, inventory_id, qty)
        cost_price = round(fifo_total / qty, 4) if qty else 0
    else:
        cost_price = float(item["cost_price"] if item else (data.get("cost_price") or 0))
        if not cost_price and data.get("preorder_id"):
            preorder = c.execute("SELECT unit_cost FROM preorders WHERE id = ?", (data["preorder_id"],)).fetchone()
            if preorder:
                cost_price = float(preorder["unit_cost"] or 0)

    c.execute(
        """INSERT INTO sales
           (inventory_id, product_name, quantity_sold, sale_price, cost_price, sale_date, order_ref, notes, status, platform, preorder_id, shipping_cost)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
        ),
    )

    if not is_presale and item:
        c.execute(
            "UPDATE inventory SET quantity = quantity - ?, updated_at = ? WHERE id = ?",
            (qty, _now(), item["id"]),
        )

    sale_id = c.lastrowid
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
                _preorder_arrived_to_inventory(conn, dict(preorder))
                total_cost = round(int(preorder["quantity"] or 1) * float(preorder["unit_cost"] or 0), 2)
                now = _now()
                conn.execute(
                    "UPDATE preorders SET status = 'arrived', amount_paid = ?, arrived_at = ?, updated_at = ? WHERE id = ?",
                    (total_cost, now, now, preorder["id"]),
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


def delete_sale(sale_id):
    conn = get_conn()
    sale = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
    # Only restore inventory if the sale was actually fulfilled (not a presale)
    if sale and sale["inventory_id"] and (sale["status"] or "completed") == "completed":
        conn.execute(
            "UPDATE inventory SET quantity = quantity + ?, updated_at = ? WHERE id = ?",
            (sale["quantity_sold"], _now(), sale["inventory_id"]),
        )
    conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
    conn.commit()
    conn.close()


# ── Pre-orders ────────────────────────────────────────────────────────────────

def get_preorders():
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM preorders ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'arrived' THEN 1 ELSE 2 END, expected_date ASC, created_at DESC"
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
    allowed = ["product_name", "supplier", "order_number", "quantity", "unit_cost", "amount_paid", "expected_date", "status", "notes", "updated_at", "arrived_at"]
    fields = {k: v for k, v in data.items() if k in allowed}
    if not fields:
        conn.close()
        return False
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [item_id]
    conn.execute(f"UPDATE preorders SET {set_clause} WHERE id = ?", vals)

    if transitioning_to_arrived:
        _preorder_arrived_to_inventory(conn, merged)

    conn.commit()
    conn.close()
    return True


def delete_preorder(item_id):
    conn = get_conn()
    conn.execute("DELETE FROM preorders WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()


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



def get_stats():
    conn = get_conn()
    c = conn.cursor()

    orders_total = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    orders_confirmed = c.execute("SELECT COUNT(*) FROM orders WHERE status='confirmed'").fetchone()[0]
    orders_shipped = c.execute("SELECT COUNT(*) FROM orders WHERE status='shipped'").fetchone()[0]
    orders_delivered = c.execute("SELECT COUNT(*) FROM orders WHERE status='delivered'").fetchone()[0]
    orders_cancelled = c.execute("SELECT COUNT(*) FROM orders WHERE status IN ('cancelled','refunded')").fetchone()[0]

    revenue = c.execute("SELECT COALESCE(SUM(sale_price * quantity_sold), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    cost = c.execute("SELECT COALESCE(SUM(cost_price * quantity_sold), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    shipping = c.execute("SELECT COALESCE(SUM(shipping_cost), 0) FROM sales WHERE status = 'completed'").fetchone()[0]
    profit = revenue - cost - shipping
    margin = (profit / revenue * 100) if revenue > 0 else 0

    inv_value = c.execute(
        "SELECT COALESCE(SUM(cost_price * quantity), 0) FROM inventory"
    ).fetchone()[0]
    inv_items = c.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]

    conn.close()
    return {
        "orders_total": orders_total,
        "orders_confirmed": orders_confirmed,
        "orders_shipped": orders_shipped,
        "orders_delivered": orders_delivered,
        "orders_cancelled": orders_cancelled,
        "revenue": round(revenue, 2),
        "cost": round(cost, 2),
        "profit": round(profit, 2),
        "margin_pct": round(margin, 2),
        "inventory_value": round(inv_value, 2),
        "inventory_items": inv_items,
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


def add_expense(data: dict):
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        """INSERT INTO expenses (description, amount, category, expense_date, notes)
           VALUES (?, ?, ?, ?, ?)""",
        (
            data.get("description", ""),
            float(data.get("amount") or 0),
            data.get("category") or "Other",
            data.get("expense_date") or datetime.now(timezone.utc).date().isoformat(),
            data.get("notes"),
        ),
    )
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    return new_id


def update_expense(expense_id: int, data: dict):
    conn = get_conn()
    allowed = ["description", "amount", "category", "expense_date", "notes"]
    fields = {k: v for k, v in data.items() if k in allowed}
    fields["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE expenses SET {set_clause} WHERE id = ?", list(fields.values()) + [expense_id])
    conn.commit()
    conn.close()
    return True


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

    # Also include pre-orders that arrived this month
    preorder_in_row = c.execute("""
        SELECT COALESCE(SUM(unit_cost * quantity), 0), COALESCE(SUM(quantity), 0)
        FROM preorders
        WHERE status = 'arrived' AND strftime('%Y-%m', arrived_at) = ?
    """, (ym,)).fetchone()
    inv_in       += preorder_in_row[0]
    inv_in_units += preorder_in_row[1]

    # Sales this month
    revenue = c.execute("""
        SELECT COALESCE(SUM(sale_price * quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()[0]

    cogs = c.execute("""
        SELECT COALESCE(SUM(cost_price * quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND strftime('%Y-%m', sale_date) = ?
    """, (ym,)).fetchone()[0]

    shipping_out = c.execute("""
        SELECT COALESCE(SUM(shipping_cost), 0) FROM sales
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

    gross_profit = revenue - cogs - shipping_out
    net_profit = gross_profit - expenses_total

    conn.close()
    return {
        "year": year, "month": month,
        "inv_in":         round(inv_in, 2),
        "inv_in_units":   inv_in_units,
        "units_sold":     units_sold,
        "revenue":        round(revenue, 2),
        "cogs":           round(cogs, 2),
        "shipping_out":   round(shipping_out, 2),
        "sales_count":    sales_count,
        "gross_profit":   round(gross_profit, 2),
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

    revenue = c.execute("""
        SELECT COALESCE(SUM(sale_price * quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    cogs = c.execute("""
        SELECT COALESCE(SUM(cost_price * quantity_sold), 0) FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    shipping_out = c.execute("""
        SELECT COALESCE(SUM(shipping_cost), 0) FROM sales
        WHERE status = 'completed' AND sale_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    expenses_total = c.execute("""
        SELECT COALESCE(SUM(amount), 0) FROM expenses
        WHERE expense_date BETWEEN ? AND ?
    """, (fy_start, fy_end)).fetchone()[0]

    gross_profit = revenue - cogs - shipping_out
    net_profit   = gross_profit - expenses_total

    conn.close()
    return {
        "fy_label":       f"FY{fy_start_year}/{str(fy_end_year)[-2:]}",
        "revenue":        round(revenue, 2),
        "gross_profit":   round(gross_profit, 2),
        "expenses_total": round(expenses_total, 2),
        "net_profit":     round(net_profit, 2),
    }


# ── Dashboard ───────────────────────────────────────────────────────────────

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

    def _period(where, params):
        revenue, cost, shipping, count, units = c.execute(f"""
            SELECT
              COALESCE(SUM(sale_price * quantity_sold), 0),
              COALESCE(SUM(cost_price  * quantity_sold), 0),
              COALESCE(SUM(shipping_cost), 0),
              COUNT(*),
              COALESCE(SUM(quantity_sold), 0)
            FROM sales
            WHERE status = 'completed' AND {where}
        """, params).fetchone()
        profit = revenue - cost - shipping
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
                   COALESCE(SUM(sale_price * quantity_sold), 0) AS revenue,
                   COALESCE(SUM(sale_price * quantity_sold
                                - cost_price * quantity_sold
                                - COALESCE(shipping_cost, 0)), 0) AS profit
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
                   COALESCE(SUM(sale_price * quantity_sold), 0) AS revenue,
                   COALESCE(SUM(sale_price * quantity_sold
                                - cost_price * quantity_sold
                                - COALESCE(shipping_cost, 0)), 0) AS profit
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
