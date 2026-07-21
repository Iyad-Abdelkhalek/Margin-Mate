"""Scheduled Discord reminders: preorder presell lead-time and subscription charges.

Two daily checks, both idempotent via the `notifications` dedupe log so a run
that happens every day (or twice, after a restart) never re-sends an alert.

Business days here means Mon-Fri. Public holidays are deliberately not modelled
— the lead time is a planning nudge, not a deadline, and a holiday calendar
would add a dependency and per-state config for no practical gain.

Both checks fire on `<= threshold` rather than `== threshold` so a day the app
was closed doesn't silently skip the alert; the dedupe log stops the repeat.
"""
import datetime
import logging

logger = logging.getLogger("margin_mate.reminders")

PRESELL_LEAD_BUSINESS_DAYS = 40
SUBSCRIPTION_LEAD_DAYS = (7, 3)

KIND_PRESELL = "preorder_presell"
KIND_SUBSCRIPTION = "subscription_due"


def business_days_between(start: datetime.date, end: datetime.date) -> int:
    """Mon-Fri days from `start` (exclusive) to `end` (inclusive).

    Negative when `end` is in the past, 0 when it is today or the only days
    between are a weekend.
    """
    if end < start:
        return -business_days_between(end, start)
    days = 0
    cur = start
    while cur < end:
        cur += datetime.timedelta(days=1)
        if cur.weekday() < 5:               # 0=Mon .. 4=Fri
            days += 1
    return days


def _as_date(value):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _money(v):
    return f"${float(v or 0):,.2f}"


# ── Preorder presell reminders ───────────────────────────────────────────────

def presell_message(product_name, release_date, business_days, calendar_days):
    return (
        "🟡 **Time to start preselling**\n"
        f"**{product_name}**\n"
        f"Releases **{release_date}** — {business_days} business days away "
        f"({calendar_days} calendar days)."
    )


def due_presell_reminders(preorders, today=None):
    """Preorders that have reached the presell lead time and not been alerted.

    Only pending preorders with a release date in the future qualify.
    """
    today = today or datetime.date.today()
    due = []
    for p in preorders:
        if (p.get("status") or "pending") != "pending":
            continue
        release = _as_date(p.get("expected_date"))
        if release is None or release < today:
            continue
        bdays = business_days_between(today, release)
        if bdays <= PRESELL_LEAD_BUSINESS_DAYS:
            due.append({
                "preorder": p,
                "dedupe_key": release.isoformat(),
                "business_days": bdays,
                "calendar_days": (release - today).days,
            })
    return due


# ── Subscription charge reminders ────────────────────────────────────────────

def subscription_message(name, amount, charge_date, days_out):
    when = "tomorrow" if days_out == 1 else ("today" if days_out == 0 else f"in {days_out} days")
    return (
        "💳 **Subscription charge coming up**\n"
        f"**{name}** — {_money(amount)}\n"
        f"Charges **{charge_date}** ({when})."
    )


def due_subscription_reminders(subscriptions, today=None):
    """Active subscriptions inside a reminder window, one entry per threshold.

    Each threshold is its own alert (dedupe key charge_date:threshold), so the
    7-day and 3-day notices both fire for the same charge but neither repeats.
    """
    today = today or datetime.date.today()
    due = []
    for s in subscriptions:
        if not s.get("active", 1):
            continue
        charge = _as_date(s.get("next_charge_date"))
        if charge is None or charge < today:
            continue
        days_out = (charge - today).days
        for threshold in sorted(SUBSCRIPTION_LEAD_DAYS, reverse=True):
            if days_out <= threshold:
                due.append({
                    "subscription": s,
                    "dedupe_key": f"{charge.isoformat()}:{threshold}",
                    "days_out": days_out,
                    "threshold": threshold,
                })
    return due


# ── Runner ───────────────────────────────────────────────────────────────────

def run_daily_reminders(cfg, db, notifier, today=None):
    """Send any due reminders. Returns a summary dict; never raises.

    Alerts are logged only after a successful send, so a webhook outage means
    the reminder is retried tomorrow rather than silently lost.
    """
    today = today or datetime.date.today()
    sent = {"presell": 0, "subscription": 0, "failed": 0}

    for item in due_presell_reminders(db.get_preorders(), today):
        p = item["preorder"]
        if db.notification_sent(KIND_PRESELL, p["id"], item["dedupe_key"]):
            continue
        msg = presell_message(p.get("product_name"), p.get("expected_date"),
                              item["business_days"], item["calendar_days"])
        if notifier.send(cfg, msg):
            db.record_notification(KIND_PRESELL, p["id"], item["dedupe_key"])
            sent["presell"] += 1
        else:
            sent["failed"] += 1

    for item in due_subscription_reminders(db.get_subscriptions(active_only=True), today):
        s = item["subscription"]
        if db.notification_sent(KIND_SUBSCRIPTION, s["id"], item["dedupe_key"]):
            continue
        msg = subscription_message(s.get("name"), s.get("amount"),
                                   s.get("next_charge_date"), item["days_out"])
        if notifier.send(cfg, msg, kind="expenses"):
            db.record_notification(KIND_SUBSCRIPTION, s["id"], item["dedupe_key"])
            sent["subscription"] += 1
        else:
            sent["failed"] += 1

    logger.info("daily reminders: %s", sent)
    return sent
