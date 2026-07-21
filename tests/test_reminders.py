"""Discord reminder scheduling: business-day maths, thresholds and dedupe."""
import datetime

import pytest

import reminders as rm


class _Notifier:
    """Stand-in for discord_notify: records sends, can simulate an outage."""

    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def send(self, cfg, content, kind="default"):
        self.sent.append((kind, content))
        return self.ok


# ── business days ────────────────────────────────────────────────────────────

def test_business_days_skips_weekends():
    fri = datetime.date(2026, 7, 17)          # Friday
    mon = datetime.date(2026, 7, 20)          # the next Monday
    assert fri.weekday() == 4 and mon.weekday() == 0
    assert rm.business_days_between(fri, mon) == 1   # Sat+Sun don't count


def test_business_days_full_week_is_five():
    mon = datetime.date(2026, 7, 20)
    assert rm.business_days_between(mon, mon + datetime.timedelta(days=7)) == 5


def test_business_days_same_day_is_zero():
    d = datetime.date(2026, 7, 20)
    assert rm.business_days_between(d, d) == 0


def test_business_days_is_negative_for_past_dates():
    mon = datetime.date(2026, 7, 20)
    assert rm.business_days_between(mon, mon - datetime.timedelta(days=7)) == -5


# ── presell reminders ────────────────────────────────────────────────────────

def _preorder(**kw):
    base = {"id": 1, "product_name": "Example Booster Box", "status": "pending",
            "expected_date": "2026-09-30"}
    base.update(kw)
    return base


def test_presell_fires_at_the_40_business_day_mark():
    release = datetime.date(2026, 9, 30)
    # walk back exactly 40 business days
    today, counted = release, 0
    while counted < rm.PRESELL_LEAD_BUSINESS_DAYS:
        today -= datetime.timedelta(days=1)
        if today.weekday() < 5:
            counted += 1
    due = rm.due_presell_reminders([_preorder()], today=today)
    assert len(due) == 1
    assert due[0]["business_days"] == rm.PRESELL_LEAD_BUSINESS_DAYS

    # one business day earlier it is still too far out
    earlier = today - datetime.timedelta(days=1)
    while earlier.weekday() >= 5:
        earlier -= datetime.timedelta(days=1)
    assert rm.due_presell_reminders([_preorder()], today=earlier) == []


def test_presell_ignores_arrived_and_past_releases():
    today = datetime.date(2026, 9, 1)
    assert rm.due_presell_reminders([_preorder(status="arrived")], today=today) == []
    assert rm.due_presell_reminders([_preorder(expected_date="2026-01-01")], today=today) == []
    assert rm.due_presell_reminders([_preorder(expected_date=None)], today=today) == []


def test_presell_message_has_name_date_and_days():
    msg = rm.presell_message("Example Booster Box", "2026-09-30", 40, 56)
    assert "Example Booster Box" in msg
    assert "2026-09-30" in msg
    assert "40 business days" in msg


# ── subscription reminders ───────────────────────────────────────────────────

def _sub(**kw):
    base = {"id": 7, "name": "Adobe CC", "amount": 29.99, "active": 1,
            "next_charge_date": "2026-08-01"}
    base.update(kw)
    return base


def test_subscription_fires_at_seven_and_three_days():
    charge = datetime.date(2026, 8, 1)
    seven = rm.due_subscription_reminders([_sub()], today=charge - datetime.timedelta(days=7))
    assert [d["threshold"] for d in seven] == [7]

    three = rm.due_subscription_reminders([_sub()], today=charge - datetime.timedelta(days=3))
    # inside both windows: 7-day would already have been sent and deduped
    assert sorted(d["threshold"] for d in three) == [3, 7]

    eight = rm.due_subscription_reminders([_sub()], today=charge - datetime.timedelta(days=8))
    assert eight == []


def test_subscription_skips_inactive_and_past_charges():
    today = datetime.date(2026, 7, 28)
    assert rm.due_subscription_reminders([_sub(active=0)], today=today) == []
    assert rm.due_subscription_reminders([_sub(next_charge_date="2026-01-01")], today=today) == []


def test_subscription_message_has_name_amount_and_date():
    msg = rm.subscription_message("Adobe CC", 29.99, "2026-08-01", 7)
    assert "Adobe CC" in msg and "$29.99" in msg and "2026-08-01" in msg


# ── the daily runner: dedupe + failure handling ──────────────────────────────

def test_runner_sends_once_and_never_repeats(db):
    db.add_preorder({"product_name": "Example Booster Box", "supplier": "EB Games",
                     "quantity": 1, "unit_cost": 100, "expected_date": "2026-09-30",
                     "status": "pending"})
    today = datetime.date(2026, 9, 1)
    notifier = _Notifier()

    first = rm.run_daily_reminders({}, db, notifier, today=today)
    assert first["presell"] == 1
    assert len(notifier.sent) == 1

    second = rm.run_daily_reminders({}, db, notifier, today=today)
    assert second["presell"] == 0                 # deduped
    assert len(notifier.sent) == 1                # nothing re-sent


def test_runner_retries_tomorrow_when_the_webhook_fails(db):
    db.add_preorder({"product_name": "Example Booster Box", "supplier": "EB Games",
                     "quantity": 1, "unit_cost": 100, "expected_date": "2026-09-30",
                     "status": "pending"})
    today = datetime.date(2026, 9, 1)

    failing = _Notifier(ok=False)
    result = rm.run_daily_reminders({}, db, failing, today=today)
    assert result["failed"] == 1 and result["presell"] == 0

    # a failed send must NOT be logged, so it goes again next run
    working = _Notifier()
    assert rm.run_daily_reminders({}, db, working, today=today)["presell"] == 1


def test_runner_sends_subscription_alerts_to_the_expenses_webhook(db):
    db.add_subscription({"name": "Adobe CC", "amount": 29.99,
                         "next_charge_date": "2026-08-01", "active": 1})
    result = rm.run_daily_reminders({}, db, (n := _Notifier()),
                                    today=datetime.date(2026, 7, 25))
    assert result["subscription"] == 1
    assert n.sent[0][0] == "expenses"
