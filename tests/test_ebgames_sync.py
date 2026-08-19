def _rec(**kw):
    base = {
        "order_number": "EB123456789",
        "supplier": "EB Games",
        "product_name": "Prismatic Evolutions ETB",
        "quantity": 2,
        "unit_cost": 59.95,
        "amount_paid": 20.00,
        "expected_date": "2026-09-15",
        "status": "pending",
    }
    base.update(kw)
    return base


def test_creates_new_preorders(db):
    result = db.sync_ebgames_preorders([_rec()])
    assert result["created"] == 1
    assert result["updated"] == 0
    rows = db.get_preorders()
    assert len(rows) == 1
    assert rows[0]["order_number"] == "EB123456789"
    assert rows[0]["supplier"] == "EB Games"


def test_updates_changed_fields_only(db):
    db.sync_ebgames_preorders([_rec()])
    result = db.sync_ebgames_preorders([_rec(expected_date="2026-10-01", unit_cost=64.95)])
    assert result["created"] == 0
    assert result["updated"] == 1
    row = db.get_preorders()[0]
    assert row["expected_date"] == "2026-10-01"
    assert row["unit_cost"] == 64.95


def test_unchanged_record_is_a_noop(db):
    db.sync_ebgames_preorders([_rec()])
    result = db.sync_ebgames_preorders([_rec()])
    assert result["created"] == 0
    assert result["updated"] == 0
    assert result["unchanged"] == 1


def test_never_deletes_missing_preorders(db):
    db.sync_ebgames_preorders([_rec(), _rec(order_number="EB999", product_name="Switch 2 Controller")])
    result = db.sync_ebgames_preorders([_rec()])       # EB999 gone from EB Games
    assert len(db.get_preorders()) == 2                # still there
    assert "EB999" in result["flagged"]


def test_sync_never_touches_inventory(db):
    before = len(db.get_inventory())
    db.sync_ebgames_preorders([_rec()])
    db.sync_ebgames_preorders([_rec(status="fulfilled")])
    assert len(db.get_inventory()) == before
    assert db.get_preorders()[0]["status"] == "pending"   # never auto-arrived


def test_matches_existing_manual_preorder_by_order_number(db):
    db.add_preorder({
        "product_name": "Prismatic Evolutions ETB", "supplier": "EB Games",
        "order_number": "EB123456789", "quantity": 1, "unit_cost": 0,
        "amount_paid": 0, "expected_date": None, "status": "pending",
    })
    result = db.sync_ebgames_preorders([_rec()])
    assert result["created"] == 0                       # merged, not duplicated
    assert len(db.get_preorders()) == 1
