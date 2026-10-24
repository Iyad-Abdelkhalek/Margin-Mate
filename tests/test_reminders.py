"""Discord reminder scheduling: business-day maths, thresholds and dedupe."""
import datetime

import pytest

import reminders as rm


import discord_notify


class _Notifier:
    """Stand-in for discord_notify: records sends, can simulate an outage.

    Formatting helpers delegate to the real module so the embeds under test are
    the ones that would actually be posted.
    """

    COLOURS = discord_notify.COLOURS
    timestamp = staticmethod(discord_notify.timestamp)

    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    def send(self, cfg, content=None, kind="default", embed=None):
        self.sent.append({"kind": kind, "content": content, "embed": embed})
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

    eight = rm.due_subscription_reminders([_sub()], today=charge - datetime.timedelta(days=8))
    assert eight == []


def test_only_the_most_urgent_notice_is_sent():
    """A charge 3 days out must not also send the "7 days" notice — that was a
    real duplicate: one subscription, two near-identical alerts at once."""
    charge = datetime.date(2026, 8, 1)
    due = rm.due_subscription_reminders([_sub()], today=charge - datetime.timedelta(days=3))
    assert len(due) == 1
    assert due[0]["threshold"] == 3
    # the skipped 7-day notice is burned so it can never fire late
    assert due[0]["superseded"] == [f"{charge.isoformat()}:7"]


def test_runner_records_superseded_notices_so_they_never_fire(db):
    sid = db.add_subscription({"name": "Lowkey", "amount": 63.0,
                               "next_charge_date": "2026-07-25", "active": 1})
    n = _Notifier()
    # first run: 3 days out -> exactly one alert
    assert rm.run_daily_reminders({}, db, n, today=datetime.date(2026, 7, 22))["subscription"] == 1
    assert len(n.sent) == 1
    assert db.notification_sent(rm.KIND_SUBSCRIPTION, sid, "2026-07-25:7") is True

    # a later run must stay silent, not belatedly send the 7-day notice
    assert rm.run_daily_reminders({}, db, n, today=datetime.date(2026, 7, 23))["subscription"] == 0
    assert len(n.sent) == 1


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
    assert n.sent[0]["kind"] == "expenses"


# ── auto-posting a due subscription charge ───────────────────────────────────

def test_charge_on_its_due_date_is_posted_and_rolled_forward(db):
    sid = db.add_subscription({"name": "Lowkey", "amount": 63.0, "cycle": "monthly",
                               "next_charge_date": "2026-07-25", "active": 1})
    posted = db.post_due_subscription_charges(datetime.date(2026, 7, 25))

    assert len(posted) == 1
    assert posted[0]["amount"] == 63.0
    assert posted[0]["expense_date"] == "2026-07-25"

    expenses = db.get_expenses()
    assert len(expenses) == 1
    assert expenses[0]["description"] == "Lowkey"
    assert expenses[0]["category"] == "Subscriptions"
    assert expenses[0]["expense_date"] == "2026-07-25"

    sub = next(s for s in db.get_subscriptions() if s["id"] == sid)
    assert sub["next_charge_date"] == "2026-08-25"


def test_a_30_day_cycle_rolls_by_30_days_not_a_calendar_month(db):
    """Whop bills every 30 days: PokeSnipe charged 30 Jul, 29 Aug, 28 Sep. A
    calendar month would have put the next charges on 30 Aug and 30 Sep."""
    sid = db.add_subscription({"name": "PokeSnipe (Whop)", "amount": 100.0,
                               "category": "Whop", "cycle": "30 days",
                               "next_charge_date": "2026-07-30", "active": 1})
    posted = db.post_due_subscription_charges(datetime.date(2026, 9, 28))
    assert [p["expense_date"] for p in posted] == ["2026-07-30", "2026-08-29", "2026-09-28"]
    assert {e["category"] for e in db.get_expenses()} == {"Whop"}
    sub = next(s for s in db.get_subscriptions() if s["id"] == sid)
    assert sub["next_charge_date"] == "2026-10-28"


def test_a_charge_is_never_posted_twice(db):
    """The guard that matters: running the job repeatedly must not re-bill."""
    db.add_subscription({"name": "Lowkey", "amount": 63.0, "cycle": "monthly",
                         "next_charge_date": "2026-07-25", "active": 1})
    for _ in range(4):
        db.post_due_subscription_charges(datetime.date(2026, 7, 25))
    assert len(db.get_expenses()) == 1


def test_future_charges_are_left_alone(db):
    db.add_subscription({"name": "Flux", "amount": 29.99, "cycle": "monthly",
                         "next_charge_date": "2026-07-27", "active": 1})
    assert db.post_due_subscription_charges(datetime.date(2026, 7, 22)) == []
    assert db.get_expenses() == []


def test_paused_subscriptions_do_not_post(db):
    db.add_subscription({"name": "Paused", "amount": 10.0, "cycle": "monthly",
                         "next_charge_date": "2026-07-01", "active": 0})
    assert db.post_due_subscription_charges(datetime.date(2026, 7, 25)) == []
    assert db.get_expenses() == []


def test_missed_cycles_are_caught_up_in_order(db):
    """If the app was closed for months, those charges still left the account."""
    db.add_subscription({"name": "Lowkey", "amount": 63.0, "cycle": "monthly",
                         "next_charge_date": "2026-04-25", "active": 1})
    posted = db.post_due_subscription_charges(datetime.date(2026, 7, 25))
    dates = [p["expense_date"] for p in posted]
    assert dates == ["2026-04-25", "2026-05-25", "2026-06-25", "2026-07-25"]
    assert round(sum(e["amount"] for e in db.get_expenses()), 2) == 252.00


def test_catchup_is_capped_so_a_stale_date_cannot_flood_the_ledger(db):
    db.add_subscription({"name": "Ancient", "amount": 1.0, "cycle": "monthly",
                         "next_charge_date": "2000-01-01", "active": 1})
    posted = db.post_due_subscription_charges(datetime.date(2026, 7, 25))
    assert len(posted) == db._MAX_CATCHUP_CHARGES


def test_runner_posts_charges_and_announces_them(db):
    db.add_subscription({"name": "Lowkey", "amount": 63.0, "cycle": "monthly",
                         "next_charge_date": "2026-07-25", "active": 1})
    n = _Notifier()
    result = rm.run_daily_reminders({}, db, n, today=datetime.date(2026, 7, 25))

    assert result["posted"] == 1
    assert len(db.get_expenses()) == 1
    titles = [s["embed"]["title"] for s in n.sent if s["embed"]]
    assert "Subscription expense logged" in titles


def test_a_just_charged_subscription_is_not_also_announced_as_upcoming(db):
    """It charged today; announcing it as 'coming up' would be contradictory."""
    db.add_subscription({"name": "Lowkey", "amount": 63.0, "cycle": "monthly",
                         "next_charge_date": "2026-07-25", "active": 1})
    n = _Notifier()
    rm.run_daily_reminders({}, db, n, today=datetime.date(2026, 7, 25))
    titles = [s["embed"]["title"] for s in n.sent if s["embed"]]
    assert titles == ["Subscription expense logged"]


# ── embed formatting ─────────────────────────────────────────────────────────

def test_presell_embed_is_structured_not_a_wall_of_text():
    p = {"product_name": "Yu-Gi-Oh Magnificent Monsters", "supplier": "EB Games",
         "expected_date": "2026-09-03", "quantity": 12, "unit_cost": 95.0,
         "amount_paid": 120.0, "amount_owed": 1020.0, "order_number": "INV-1"}
    e = rm.presell_embed(p, 40, 56, _Notifier())

    assert e["title"] == "Time to start preselling"
    assert "Yu-Gi-Oh" in e["description"]
    assert e["color"] == discord_notify.COLOURS["gold"]

    fields = {f["name"]: f["value"] for f in e["fields"]}
    assert "40" in fields["Lead time"] and "56" in fields["Lead time"]
    assert "12 × $95.00" in fields["Position"]
    assert "$1,140.00" in fields["Position"]          # 12 x 95, formatted
    assert fields["Still owed"] == "$1,020.00"
    assert "INV-1" in fields["Order"]
    assert "EB Games" in e["footer"]["text"]


def test_presell_embed_uses_dynamic_timestamps():
    """Discord renders <t:...> in the viewer's own timezone and keeps the
    relative form counting down after the message is posted."""
    e = rm.presell_embed({"product_name": "X", "expected_date": "2026-09-03"},
                         40, 56, _Notifier())
    releases = next(f["value"] for f in e["fields"] if f["name"] == "Releases")
    assert "<t:" in releases and ":D>" in releases and ":R>" in releases


def test_presell_embed_omits_money_fields_when_unknown():
    e = rm.presell_embed({"product_name": "X", "expected_date": "2026-09-03"},
                         40, 56, _Notifier())
    names = [f["name"] for f in e["fields"]]
    assert "Position" not in names and "Order" not in names


def test_subscription_embed_colour_escalates_as_the_date_nears():
    s = {"name": "Adobe CC", "amount": 29.99, "next_charge_date": "2026-08-01",
         "cycle": "monthly"}
    assert rm.subscription_embed(s, 7, _Notifier())["color"] == discord_notify.COLOURS["info"]
    assert rm.subscription_embed(s, 3, _Notifier())["color"] == discord_notify.COLOURS["warn"]
    assert rm.subscription_embed(s, 1, _Notifier())["color"] == discord_notify.COLOURS["urgent"]


def test_subscription_embed_fields():
    s = {"name": "Adobe CC", "amount": 29.99, "next_charge_date": "2026-08-01",
         "cycle": "monthly"}
    e = rm.subscription_embed(s, 7, _Notifier(), threshold=7)
    assert "Adobe CC" in e["description"]
    fields = {f["name"]: f["value"] for f in e["fields"]}
    assert "$29.99" in fields["Amount"]
    assert fields["Cycle"] == "Monthly"
    assert fields["Notice"] == "7-day reminder"


def test_subscription_title_carries_no_frozen_day_count():
    """A count baked in at send time goes stale in the channel and competed
    with Discord's live relative timestamp."""
    s = {"name": "Adobe CC", "amount": 29.99, "next_charge_date": "2026-08-01"}
    title = rm.subscription_embed(s, 3, _Notifier(), threshold=3)["title"]
    assert title == "Subscription charge coming up"
    assert "day" not in title.lower()


def test_send_requires_content_or_embed(monkeypatch):
    cfg = {"discord": {"webhook_url": "https://discord.com/api/webhooks/x/y"}}
    assert discord_notify.send(cfg) is False        # nothing to post


# ── scheduling: the desktop app is opened, not left running ──────────────────

def test_launch_schedules_a_catchup_not_just_a_daily_cron():
    """A 9am cron alone never fires on a desktop app that's closed at 9am — due
    charges silently went unposted until the catch-up job was added."""
    import app as flask_app

    flask_app.reschedule_reminders({"discord": {"enabled": True}})
    jobs = {j.id: j for j in flask_app.scheduler.get_jobs()}
    assert "daily_reminders" in jobs          # long-running sessions
    assert "reminders_catchup" in jobs        # every launch

    # the catch-up must be imminent, not a day away
    delay = jobs["reminders_catchup"].next_run_time - datetime.datetime.now(
        jobs["reminders_catchup"].next_run_time.tzinfo)
    assert delay < datetime.timedelta(minutes=2)


def test_disabling_discord_removes_both_jobs():
    import app as flask_app

    flask_app.reschedule_reminders({"discord": {"enabled": True}})
    flask_app.reschedule_reminders({"discord": {"enabled": False}})
    ids = {j.id for j in flask_app.scheduler.get_jobs()}
    assert "daily_reminders" not in ids and "reminders_catchup" not in ids


import json as _json


# ── Presale candidates get the same nudge ───────────────────────────────────
# The presell reminder only ran off pre-orders, so a Kmart or Toymate release
# landing soon was never announced — Presales runs off orders, not pre-orders.

def _cand(**kw):
    base = {"id": 1, "merchant": "Kmart", "item_description": "30th Celebration Bundle",
            "expected_arrival": "2026-09-16", "arrival_source": "email",
            "business_days_to_arrival": 23, "calendar_days_to_arrival": 34,
            "quantity": 5, "available_quantity": 5, "unit_cost": 27.0,
            "order_number": "K-1"}
    base.update(kw)
    return base


TODAY = datetime.date(2026, 7, 29)


def test_a_candidate_landing_inside_the_window_is_due():
    due = rm.due_presale_reminders([_cand()], TODAY)
    assert len(due) == 1
    assert due[0]["merchant"] == "Kmart" and due[0]["arrival"] == "2026-09-16"


def test_a_fully_presold_order_is_not_nudged():
    """Nothing left to sell means nothing to act on."""
    assert rm.due_presale_reminders([_cand(available_quantity=0)], TODAY) == []


def test_an_undated_candidate_is_skipped():
    """A shipped order with no known arrival has no lead time to report."""
    assert rm.due_presale_reminders([_cand(expected_arrival=None)], TODAY) == []


def test_an_arrival_already_past_is_not_a_lead_time():
    assert rm.due_presale_reminders([_cand(expected_arrival="2026-07-01")], TODAY) == []


def test_one_drop_is_one_alert_not_one_per_line():
    """Six Kmart lines from the same release landing the same day is one thing
    to act on. Sending six alerts a minute apart is how a useful nudge becomes
    noise you mute."""
    lines = [_cand(id=i, item_description=f"Line {i}") for i in range(1, 7)]
    due = rm.due_presale_reminders(lines, TODAY)
    assert len(due) == 1
    assert len(due[0]["candidates"]) == 6


def test_different_dates_and_retailers_stay_separate():
    due = rm.due_presale_reminders([
        _cand(id=1),
        _cand(id=2, expected_arrival="2026-10-02"),
        _cand(id=3, merchant="JBHiFiNZ", expected_arrival="2026-10-02"),
    ], TODAY)
    assert len(due) == 3


def test_the_embed_totals_the_whole_drop():
    group = rm.due_presale_reminders(
        [_cand(id=1, quantity=3, available_quantity=3, unit_cost=65.0),
         _cand(id=2, quantity=5, available_quantity=5, unit_cost=27.0)], TODAY)[0]
    embed = rm.presale_group_embed(group, _Notifier())
    body = _json.dumps(embed)
    assert "Time to start preselling" in embed["title"]
    assert "Kmart" in embed["description"]
    assert "8" in body and "$330.00" in body      # 3+5 units, 3x65 + 5x27
    assert "23" in body                            # business days


def test_the_sweep_sends_one_message_per_drop_and_remembers_each_line(db, monkeypatch):
    """Recording every line, not just the group, means a line added to a drop
    that was already announced still gets mentioned next time."""
    notifier = _Notifier()
    sends = notifier.sent
    monkeypatch.setattr(db, "get_presale_candidates",
                        lambda cfg=None, today=None: [_cand(id=1), _cand(id=2, item_description="Second")])
    monkeypatch.setattr(db, "get_preorders", lambda *a, **k: [])
    monkeypatch.setattr(db, "get_subscriptions", lambda *a, **k: [])
    monkeypatch.setattr(db, "post_due_subscription_charges", lambda *a, **k: [])

    sent = rm.run_daily_reminders({}, db, notifier, TODAY)
    assert sent["presale"] == 1 and len(sends) == 1

    # a second sweep says nothing new
    sends.clear()
    assert rm.run_daily_reminders({}, db, notifier, TODAY)["presale"] == 0
    assert sends == []


def test_a_new_line_on_an_announced_drop_still_gets_mentioned(db, monkeypatch):
    notifier = _Notifier()
    sends = notifier.sent
    cands = [_cand(id=1)]
    monkeypatch.setattr(db, "get_presale_candidates", lambda cfg=None, today=None: list(cands))
    monkeypatch.setattr(db, "get_preorders", lambda *a, **k: [])
    monkeypatch.setattr(db, "get_subscriptions", lambda *a, **k: [])
    monkeypatch.setattr(db, "post_due_subscription_charges", lambda *a, **k: [])

    rm.run_daily_reminders({}, db, notifier, TODAY)
    sends.clear()
    cands.append(_cand(id=2, item_description="Bought later"))
    assert rm.run_daily_reminders({}, db, notifier, TODAY)["presale"] == 1
    # only the new line, not the one already announced
    assert "Bought later" in _json.dumps(sends[0])
    assert "30th Celebration Bundle" not in _json.dumps(sends[0])


def test_orders_and_preorders_cannot_suppress_each_other(db):
    """Both dedupe on an integer id; sharing one kind would mean pre-order 7
    silently swallowing the alert for order 7."""
    assert rm.KIND_PRESALE != rm.KIND_PRESELL
    db.record_notification(rm.KIND_PRESELL, 7, "2026-09-16")
    assert not db.notification_sent(rm.KIND_PRESALE, 7, "2026-09-16")
