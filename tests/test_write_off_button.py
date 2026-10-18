"""The Opened button: units you opened yourself leave stock as a loss.

They leave at what they actually cost -- the oldest lots first, as a sale would
take them -- and that cost is booked as a "Stock write-off" expense, so the
loss shows in the profit. Deleting the product, the only way before, lost the
cost entirely.
"""
import pathlib

import pytest

import app as flask_app

ROOT = pathlib.Path(__file__).resolve().parent.parent
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


@pytest.fixture
def client(db):
    return flask_app.app.test_client()


def _stock(db, lots=((2, 80.0, "2026-07-01"), (2, 95.0, "2026-08-01"))):
    """One product with lots bought at different prices."""
    item = db.add_inventory_item({"product_name": "Elite Trainer Box", "quantity": 0, "cost_price": 87.5})
    conn = db.get_conn()
    for qty, cost, when in lots:
        conn.execute("INSERT INTO inventory_batches (inventory_id, quantity_remaining, cost_per_unit, received_at) "
                     "VALUES (?, ?, ?, ?)", (item, qty, cost, when))
    conn.execute("UPDATE inventory SET quantity = ? WHERE id = ?", (sum(q for q, _, _ in lots), item))
    conn.commit()
    conn.close()
    return item


def _expenses(db):
    conn = db.get_conn()
    rows = [dict(r) for r in conn.execute("SELECT description, amount, category, expense_date, notes FROM expenses")]
    conn.close()
    return rows


def _qty(db, item):
    conn = db.get_conn()
    q = conn.execute("SELECT quantity FROM inventory WHERE id = ?", (item,)).fetchone()[0]
    conn.close()
    return q


def test_opened_units_leave_stock_at_their_oldest_cost(db, client):
    item = _stock(db)
    r = client.post(f"/api/inventory/{item}/write-off",
                    json={"quantity": 3, "reason": "Opened", "date": "2026-10-09"}).get_json()
    assert r["success"] and r["written_off"] == 3
    assert r["cost"] == 255.0                       # 2 x $80 from July, then 1 x $95
    assert _qty(db, item) == 1
    [exp] = _expenses(db)
    assert exp["category"] == "Stock write-off"
    assert exp["amount"] == 255.0
    assert exp["description"] == "3 x Elite Trainer Box"
    assert exp["notes"] == "Opened"
    assert exp["expense_date"] == "2026-10-09"


def test_preview_names_the_cost_and_writes_nothing(db, client):
    item = _stock(db)
    r = client.post(f"/api/inventory/{item}/write-off", json={"quantity": 1, "preview": True}).get_json()
    assert r["cost"] == 80.0
    assert _qty(db, item) == 4
    assert _expenses(db) == []
    conn = db.get_conn()
    left = [row[0] for row in conn.execute(
        "SELECT quantity_remaining FROM inventory_batches WHERE inventory_id = ? ORDER BY received_at", (item,))]
    conn.close()
    assert left == [2, 2]                           # no lot was touched


def test_more_than_is_in_stock_is_refused(db, client):
    item = _stock(db)
    r = client.post(f"/api/inventory/{item}/write-off", json={"quantity": 5})
    assert r.status_code == 400 and "only 4 in stock" in r.get_json()["error"]
    assert _qty(db, item) == 4 and _expenses(db) == []


@pytest.mark.parametrize("qty", [0, -1, "two", None])
def test_a_quantity_that_is_not_a_positive_whole_number_is_refused(db, client, qty):
    item = _stock(db)
    r = client.post(f"/api/inventory/{item}/write-off", json={"quantity": qty})
    assert r.status_code == 400
    assert _qty(db, item) == 4 and _expenses(db) == []


def test_the_reason_defaults_to_opened(db, client):
    item = _stock(db)
    client.post(f"/api/inventory/{item}/write-off", json={"quantity": 1})
    assert _expenses(db)[0]["notes"] == "Opened"


def test_unknown_stock_is_a_400(db, client):
    r = client.post("/api/inventory/9999/write-off", json={"quantity": 1})
    assert r.status_code == 400


# ── the button ──────────────────────────────────────────────────────────────

def test_every_card_with_stock_has_an_opened_button():
    card = JS[JS.index("function renderInventoryCard"):]
    card = card[:card.index("function listFromInventory")]
    assert "App.openWriteOff(${item.id})" in card
    assert "qty > 0 ? `<button class=\"btn-opened\"" in card


def test_the_dialog_previews_then_writes_off_with_todays_local_date():
    block = JS[JS.index("function openWriteOff"):]
    block = block[:block.index("async function deleteInventoryItem")]
    assert "preview: true" in block
    assert 'reason: "Opened", date: _localToday()' in block
    assert "loadInventory(); loadStats();" in block
    assert "openWriteOff, _writeOffPreview" in JS
