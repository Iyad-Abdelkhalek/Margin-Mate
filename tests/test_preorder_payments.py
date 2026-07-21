"""Preorder pay-off ledger: individual payments, running total, balance owed."""
import pytest


def _preorder(db, **kw):
    base = {"product_name": "Example Booster Box", "supplier": "EB Games",
            "quantity": 12, "unit_cost": 95.0, "amount_paid": 0,
            "expected_date": "2026-09-03", "status": "pending"}
    base.update(kw)
    return db.add_preorder(base)


def test_payment_updates_total_and_balance(db):
    pid = _preorder(db)                       # 12 x $95 = $1140 owed
    result = db.add_preorder_payment(pid, 120.00, paid_date="2026-07-21")
    assert result["amount_paid"] == 120.00
    assert result["amount_owed"] == 1020.00


def test_existing_deposit_is_carried_into_the_ledger(db):
    """A preorder can already show money paid (an EB Games deposit). The first
    manual payment must not erase it when the ledger takes over."""
    pid = _preorder(db, amount_paid=120.00)
    result = db.add_preorder_payment(pid, 250.00, notes="instalment 2")

    assert result["amount_paid"] == 370.00          # 120 deposit + 250, not 250
    assert result["amount_owed"] == 770.00
    payments = db.get_preorder_payments(pid)
    assert len(payments) == 2
    assert payments[0]["amount"] == 120.00
    assert "Opening balance" in payments[0]["notes"]


def test_opening_balance_is_only_seeded_once(db):
    pid = _preorder(db, amount_paid=120.00)
    db.add_preorder_payment(pid, 100.00)
    db.add_preorder_payment(pid, 100.00)
    payments = db.get_preorder_payments(pid)
    assert len(payments) == 3                       # opening + two payments
    assert sum(p["amount"] for p in payments) == 320.00


def test_payments_accumulate_as_a_paper_trail(db):
    pid = _preorder(db)
    db.add_preorder_payment(pid, 120.00, paid_date="2026-07-21", notes="deposit")
    db.add_preorder_payment(pid, 500.00, paid_date="2026-08-15")
    db.add_preorder_payment(pid, 520.00, paid_date="2026-09-01")

    payments = db.get_preorder_payments(pid)
    assert [p["amount"] for p in payments] == [120.00, 500.00, 520.00]
    assert payments[0]["notes"] == "deposit"

    pre = next(p for p in db.get_preorders() if p["id"] == pid)
    assert pre["amount_paid"] == 1140.00
    assert pre["amount_owed"] == 0.0          # fully paid off


def test_deleting_a_payment_recomputes_the_total(db):
    pid = _preorder(db)
    db.add_preorder_payment(pid, 100.00)
    second = db.add_preorder_payment(pid, 50.00)
    assert db.delete_preorder_payment(second["id"]) is True

    pre = next(p for p in db.get_preorders() if p["id"] == pid)
    assert pre["amount_paid"] == 100.00
    assert len(db.get_preorder_payments(pid)) == 1


def test_rejects_non_positive_and_unknown_preorder(db):
    pid = _preorder(db)
    with pytest.raises(ValueError):
        db.add_preorder_payment(pid, 0)
    with pytest.raises(ValueError):
        db.add_preorder_payment(pid, -25)
    with pytest.raises(ValueError):
        db.add_preorder_payment(pid, "abc")
    assert db.add_preorder_payment(999999, 10) is None


def test_ebgames_sync_never_clobbers_a_manual_payment_ledger(db):
    """Once payments are logged they own amount_paid — the site's deposit figure
    must not overwrite the user's paper trail."""
    pid = _preorder(db, order_number="INV-1")
    db.add_preorder_payment(pid, 500.00)

    db.sync_ebgames_preorders([{
        "order_number": "INV-1", "supplier": "EB Games",
        "product_name": "Example Booster Box", "quantity": 12,
        "unit_cost": 95.0, "amount_paid": 120.0,      # EB Games still shows the deposit
        "expected_date": "2026-09-03", "status": "pending",
    }])

    pre = next(p for p in db.get_preorders() if p["id"] == pid)
    assert pre["amount_paid"] == 500.00            # ledger wins
    assert len(db.get_preorder_payments(pid)) == 1


def test_sync_still_sets_amount_paid_when_there_is_no_ledger(db):
    pid = _preorder(db, order_number="INV-2")
    db.sync_ebgames_preorders([{
        "order_number": "INV-2", "supplier": "EB Games",
        "product_name": "Example Booster Box", "quantity": 12,
        "unit_cost": 95.0, "amount_paid": 120.0,
        "expected_date": "2026-09-03", "status": "pending",
    }])
    pre = next(p for p in db.get_preorders() if p["id"] == pid)
    assert pre["amount_paid"] == 120.00


def test_payments_never_create_inventory(db):
    pid = _preorder(db)
    db.add_preorder_payment(pid, 1140.00)          # fully paid, still not arrived
    pre = next(p for p in db.get_preorders() if p["id"] == pid)
    assert pre["status"] == "pending"
    assert len(db.get_inventory()) == 0
