"""Stock, expense, or not the business's at all.

Supplies and memberships are expenses, not things to sell; personal purchases
stay out of the ledger entirely. An order that turns out to be all expense or
all personal is remembered, so its later emails do not reopen it empty.
"""
import email_parser
import ledger_rules
from retailer_parsers import OrderItem, OrderRecord


def _checker(cfg=None):
    return email_parser.EmailChecker(cfg or {})


def _rec(merchant, items, total=None, status="confirmed", number="N1"):
    return OrderRecord(merchant=merchant, status=status, order_number=number, total=total,
                       order_date="2026-08-27",
                       items=[OrderItem(name=n, quantity=q, unit_price=p) for n, q, p in items])


def test_supplies_and_memberships_classify_as_expenses():
    r = ledger_rules.rules()
    assert ledger_rules.classify("Amazon", 'Card Armour 3" x 4" Regular 35pt Toploaders', r) == ("expense", "Packaging")
    assert ledger_rules.classify("Mattel Creations", "Hot Wheels Red Line Club 1-Year Digital Membership", r) == ("expense", "Subscriptions")
    assert ledger_rules.classify("Amazon", "Mini Photo Studio Box PULUZ 20cm", r) == ("expense", "Equipment")
    assert ledger_rules.classify("Amazon", "Monster Energy Drink 24 pack", r) == ("personal", None)
    assert ledger_rules.classify("BigW", "Pokemon TCG: 30th Celebration Elite Trainer Box", r) == ("stock", None)


def test_config_adds_to_the_defaults():
    r = ledger_rules.rules({"ledger_rules": {"personal_stores": ["Pizza Place"],
                                             "expense_items": {"Shipping": ["satchel"]}}})
    assert ledger_rules.is_personal_store("pizza place", r)
    assert ledger_rules.classify("AusPost Shop", "Prepaid satchel 5kg", r) == ("expense", "Shipping")
    assert ledger_rules.is_personal_store("Chile Mojo", r)          # defaults kept


def test_a_supplies_store_order_is_one_expense_and_no_order(db):
    rec = _rec("eBPak", [("Poly Bubble Mailer", 50, 0.42), ("Bubble Wrap", 2, 19.95)], total=117.15)
    assert _checker()._apply_ledger_rules(rec, "") is False
    exps = db.get_expenses()
    assert round(sum(e["amount"] for e in exps), 2) == 117.15      # delivery included
    assert {e["category"] for e in exps} == {"Packaging"}
    assert db.is_skipped_order("eBPak", "N1") == "expense"
    # Its dispatch email later must not reopen it as an empty order.
    later = _rec("eBPak", [], status="shipped")
    assert _checker()._apply_ledger_rules(later, "") is False


def test_a_membership_comes_off_an_order_of_cars(db):
    rec = _rec("Mattel Creations", [("RLC Porsche 959", 2, 46.0),
                                    ("Hot Wheels Red Line Club 1-Year Digital Membership", 1, 16.0)], total=140.0)
    assert _checker()._apply_ledger_rules(rec, "") is True
    assert [i.name for i in rec.items] == ["RLC Porsche 959"]
    assert rec.total == 124.0
    assert [(e["category"], e["amount"]) for e in db.get_expenses()] == [("Subscriptions", 16.0)]


def test_reading_the_email_twice_books_the_expense_once(db):
    for _ in range(2):
        rec = _rec("Mattel Creations", [("Porsche", 1, 46.0), ("Red Line Club Membership", 1, 16.0)], total=62.0)
        _checker()._apply_ledger_rules(rec, "")
    assert len(db.get_expenses()) == 1


def test_a_personal_store_records_nothing(db):
    rec = _rec("Chile Mojo", [("Hot Sauce", 1, 12.0)], total=20.0)
    assert _checker()._apply_ledger_rules(rec, "") is False
    assert db.get_expenses() == []


def test_a_personal_order_is_kept_out_with_its_later_emails(db):
    rec = _rec("Amazon", [("Monster Energy Drink", 1, 39.0)], total=39.0)
    assert _checker()._apply_ledger_rules(rec, "") is False
    assert db.is_skipped_order("Amazon", "N1") == "personal"
    assert db.get_expenses() == []


def test_a_cancelled_supplies_order_takes_its_expense_back(db):
    rec = _rec("eBPak", [("Bubble Wrap", 1, 19.95)], total=29.95)
    _checker()._apply_ledger_rules(rec, "")
    cancel = _rec("eBPak", [], status="cancelled")
    assert _checker()._apply_ledger_rules(cancel, "") is False
    assert db.get_expenses() == []
