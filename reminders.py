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
# Presale candidates are ORDERS, so they need their own kind — an order id and
# a pre-order id can collide, and one would silently suppress the other.
KIND_PRESALE = "presale_presell"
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

def presell_embed(preorder, business_days, calendar_days, notifier):
    """Rich embed for a presell nudge. Fields are inline so Discord lays them
    out three-up rather than as a stack."""
    fields = [
        {"name": "Releases", "inline": True,
         "value": f"{notifier.timestamp(preorder.get('expected_date'))}\n"
                  f"{notifier.timestamp(preorder.get('expected_date'), 'R')}"},
        {"name": "Lead time", "inline": True,
         "value": f"**{business_days}** business days\n{calendar_days} calendar days"},
    ]

    qty = preorder.get("quantity") or 1
    unit = preorder.get("unit_cost")
    if unit:
        fields.append({"name": "Position", "inline": True,
                       "value": f"{qty} × {_money(unit)}\n**{_money(qty * unit)}** total"})

    owed = preorder.get("amount_owed")
    if owed is not None:
        paid = preorder.get("amount_paid") or 0
        fields.append({"name": "Paid so far", "inline": True, "value": _money(paid)})
        fields.append({"name": "Still owed", "inline": True, "value": _money(owed)})

    if preorder.get("order_number"):
        fields.append({"name": "Order", "inline": True,
                       "value": f"`{preorder['order_number']}`"})

    return {
        "title": "Time to start preselling",
        "description": f"**{preorder.get('product_name') or 'Pre-order'}**",
        "color": notifier.COLOURS["gold"],
        "fields": fields,
        "footer": {"text": f"Margin Mate · {preorder.get('supplier') or 'Pre-order'}"},
    }


def presell_message(product_name, release_date, business_days, calendar_days):
    """Plain-text fallback (also the notification preview line on mobile)."""
    return (f"🟡 Time to start preselling — **{product_name}** releases "
            f"{release_date}, {business_days} business days away.")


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


# ── Presale candidate reminders ──────────────────────────────────────────────
# Same nudge as above, for the Presales section. That runs off orders rather
# than pre-orders, so a Kmart or Toymate release landing soon was never
# announced — only EB Games pre-orders were.

_ARRIVAL_SOURCE_WORDS = {
    "manual":   "date you set",
    "courier":  "courier ETA",
    "email":    "from the order email",
    "preorder": "release date",
}


def presale_group_embed(group, notifier):
    """One embed per drop, listing every line landing that day."""
    items = group["candidates"]
    arrival = group["arrival"]
    lead = items[0]

    lines = []
    for c in items[:15]:                      # Discord caps a field at 1024 chars
        left = c.get("available_quantity") or 0
        unit = c.get("unit_cost") or 0
        lines.append(f"• **{left}×** {(c.get('item_description') or 'Order')[:60]}"
                     + (f" — {_money(unit)} ea" if unit else ""))
    if len(items) > 15:
        lines.append(f"…and {len(items) - 15} more")

    units = sum(c.get("available_quantity") or 0 for c in items)
    outlay = sum((c.get("quantity") or 0) * (c.get("unit_cost") or 0) for c in items)

    fields = [
        {"name": "Lands", "inline": True,
         "value": f"{notifier.timestamp(arrival)}\n{notifier.timestamp(arrival, 'R')}"},
        {"name": "Lead time", "inline": True,
         "value": f"**{lead.get('business_days_to_arrival')}** business days\n"
                  f"{lead.get('calendar_days_to_arrival')} calendar days"},
        {"name": "To sell", "inline": True,
         "value": f"**{units}** units\n{_money(outlay)} tied up"},
    ]
    source = _ARRIVAL_SOURCE_WORDS.get(lead.get("arrival_source"))
    if source:
        # Say where the date came from: a date you typed and a courier's live
        # ETA deserve different amounts of trust.
        fields.append({"name": "Arrival date", "inline": True, "value": source})
    fields.append({"name": f"{len(items)} line{'s' if len(items) != 1 else ''}",
                   "inline": False, "value": "\n".join(lines)[:1024]})

    return {
        "title": "Time to start preselling",
        "description": f"**{group['merchant']}** — landing {arrival}",
        "color": notifier.COLOURS["gold"],
        "fields": fields,
        "footer": {"text": f"Margin Mate · {group['merchant']}"},
    }


def due_presale_reminders(candidates, today=None):
    """Presale candidates worth a nudge, grouped into drops.

    The candidate list is already inside the window, so the filtering left to
    do is: a known arrival date still in the future, and units nobody has
    committed yet. A fully presold order needs no nudge, and one whose date has
    passed is a chase, not a lead time.

    Grouped by merchant and arrival date because that's what a drop is — six
    Kmart lines from one release landing the same day is one thing to act on,
    not six alerts a minute apart.
    """
    today = today or datetime.date.today()
    groups = {}
    for c in candidates:
        arrival = _as_date(c.get("expected_arrival"))
        if arrival is None or arrival < today:
            continue
        if (c.get("available_quantity") or 0) <= 0:
            continue
        groups.setdefault((c.get("merchant") or "Order", arrival.isoformat()), []).append(c)

    return [{"merchant": merchant, "arrival": arrival, "candidates": items,
             "dedupe_key": arrival}
            for (merchant, arrival), items in sorted(groups.items(), key=lambda kv: kv[0][1])]


# ── Subscription charge reminders ────────────────────────────────────────────

def subscription_embed(subscription, days_out, notifier, threshold=None):
    """Rich embed for an upcoming charge. Colour escalates as the date nears so
    the 3-day notice is visually distinct from the 7-day one.

    The title deliberately carries no day count. A number baked in at send time
    freezes — it still reads "in 3 days" a week later — and it competed with
    Discord's own relative timestamp, which is computed live and stays correct.
    One number, one source of truth.
    """
    colour = ("urgent" if days_out <= 1 else "warn" if days_out <= 3 else "info")
    charge = subscription.get("next_charge_date")
    fields = [
        {"name": "Amount", "inline": True,
         "value": f"**{_money(subscription.get('amount'))}**"},
        {"name": "Charges", "inline": True,
         "value": f"{notifier.timestamp(charge)}\n{notifier.timestamp(charge, 'R')}"},
        {"name": "Cycle", "inline": True,
         "value": (subscription.get("cycle") or "monthly").capitalize()},
    ]
    if threshold:
        fields.append({"name": "Notice", "inline": True, "value": f"{threshold}-day reminder"})
    if subscription.get("notes"):
        fields.append({"name": "Notes", "inline": False, "value": subscription["notes"][:1000]})

    return {
        "title": "Subscription charge coming up",
        "description": f"**{subscription.get('name') or 'Subscription'}**",
        "color": notifier.COLOURS[colour],
        "fields": fields,
        "footer": {"text": "Margin Mate · subscription"},
    }


def charge_posted_embed(charge, notifier):
    """Confirmation that an expense was booked automatically — this is money
    moving without the user asking, so it must always be visible."""
    return {
        "title": "Subscription expense logged",
        "description": f"**{charge['name']}** — {_money(charge['amount'])}",
        "color": notifier.COLOURS["info"],
        "fields": [
            {"name": "Charged", "inline": True,
             "value": notifier.timestamp(charge["expense_date"])},
            {"name": "Next charge", "inline": True,
             "value": notifier.timestamp(charge["next_charge_date"])},
        ],
        "footer": {"text": "Margin Mate · added to Expenses automatically"},
    }


def _when(days_out):
    if days_out <= 0:
        return "today"
    if days_out == 1:
        return "tomorrow"
    return f"in {days_out} days"


def subscription_message(name, amount, charge_date, days_out):
    """Plain-text fallback (also the notification preview line on mobile)."""
    return (f"💳 {name} — {_money(amount)} charges {charge_date} "
            f"({_when(days_out)}).")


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
        applicable = [t for t in SUBSCRIPTION_LEAD_DAYS if days_out <= t]
        if not applicable:
            continue

        # Only the most urgent applicable notice is worth sending: if something
        # is 3 days away, a "7 days out" alert alongside it is noise. The coarser
        # thresholds are returned as superseded so the runner can mark them sent
        # and they never fire late.
        threshold = min(applicable)
        due.append({
            "subscription": s,
            "dedupe_key": f"{charge.isoformat()}:{threshold}",
            "days_out": days_out,
            "threshold": threshold,
            "superseded": [f"{charge.isoformat()}:{t}" for t in applicable if t != threshold],
        })
    return due


# ── Runner ───────────────────────────────────────────────────────────────────

def run_daily_reminders(cfg, db, notifier, today=None):
    """Send any due reminders. Returns a summary dict; never raises.

    Alerts are logged only after a successful send, so a webhook outage means
    the reminder is retried tomorrow rather than silently lost.
    """
    today = today or datetime.date.today()
    sent = {"presell": 0, "presale": 0, "subscription": 0, "posted": 0, "failed": 0}

    # Charges that have come due: log the expense and roll to the next cycle.
    # Done before the reminder sweep so a subscription that just charged isn't
    # also announced as "coming up".
    try:
        charges = db.post_due_subscription_charges(today)
    except Exception as e:
        logger.error("posting subscription charges failed: %s", e)
        charges = []
    for charge in charges:
        sent["posted"] += 1
        notifier.send(cfg, kind="expenses", embed=charge_posted_embed(charge, notifier))

    for item in due_presell_reminders(db.get_preorders(), today):
        p = item["preorder"]
        if db.notification_sent(KIND_PRESELL, p["id"], item["dedupe_key"]):
            continue
        embed = presell_embed(p, item["business_days"], item["calendar_days"], notifier)
        if notifier.send(cfg, embed=embed):
            db.record_notification(KIND_PRESELL, p["id"], item["dedupe_key"])
            sent["presell"] += 1
        else:
            sent["failed"] += 1

    # Same nudge for the Presales section, which runs off orders — a Kmart or
    # Toymate release landing soon used to go unannounced.
    try:
        candidates = db.get_presale_candidates(cfg, today)
    except Exception as e:
        logger.error("loading presale candidates failed: %s", e)
        candidates = []
    for group in due_presale_reminders(candidates, today):
        key = group["dedupe_key"]
        # Only the lines nobody has been told about yet — an order added to a
        # drop already announced still deserves its own mention.
        fresh = [c for c in group["candidates"]
                 if not db.notification_sent(KIND_PRESALE, c["id"], key)]
        if not fresh:
            continue
        embed = presale_group_embed({**group, "candidates": fresh}, notifier)
        if notifier.send(cfg, embed=embed):
            for c in fresh:
                db.record_notification(KIND_PRESALE, c["id"], key)
            sent["presale"] += 1
        else:
            sent["failed"] += 1

    for item in due_subscription_reminders(db.get_subscriptions(active_only=True), today):
        s = item["subscription"]
        if db.notification_sent(KIND_SUBSCRIPTION, s["id"], item["dedupe_key"]):
            continue
        embed = subscription_embed(s, item["days_out"], notifier, item["threshold"])
        if notifier.send(cfg, kind="expenses", embed=embed):
            db.record_notification(KIND_SUBSCRIPTION, s["id"], item["dedupe_key"])
            # Burn the coarser notices for this charge so they can't fire later
            # and duplicate what we just said.
            for key in item.get("superseded", []):
                db.record_notification(KIND_SUBSCRIPTION, s["id"], key)
            sent["subscription"] += 1
        else:
            sent["failed"] += 1

    logger.info("daily reminders: %s", sent)
    return sent
