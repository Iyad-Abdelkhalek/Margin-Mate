"""Discord alerts via incoming webhooks.

Webhooks, not a bot: Margin Mate has no bot infrastructure and these are one-way
notifications, so a webhook is the whole requirement.

The URL is never hardcoded. Resolution order, first hit wins:
    1. environment  — MM_DISCORD_WEBHOOK_URL (or the per-kind override below)
    2. config.json  — {"discord": {"webhook_url": ..., "expenses_webhook_url": ...}}
so a deployment can inject it via env while the desktop app keeps its Settings UI.

Failures never raise into a scheduled job: send() reports success as a bool and
logs the reason, because a missed alert must not abort the run that produced it.
"""
import json
import logging
import os

logger = logging.getLogger("margin_mate.discord")

ENV_DEFAULT = "MM_DISCORD_WEBHOOK_URL"
ENV_EXPENSES = "MM_DISCORD_EXPENSES_WEBHOOK_URL"

# Discord rejects payloads over 2000 chars on `content`.
_MAX_CONTENT = 1900

# Embed accent colours. Gold matches the app's own accent; urgency escalates
# blue -> amber -> red so the left edge of the card reads at a glance.
COLOURS = {
    "gold":   0xE7B53C,
    "info":   0x3498DB,
    "warn":   0xE67E22,
    "urgent": 0xC0392B,
    "good":   0x1F7A4D,
}


def timestamp(date_iso: str, style: str = "D") -> str:
    """Discord dynamic timestamp for a YYYY-MM-DD date.

    Renders in each viewer's own timezone and locale, and `R` keeps counting
    down on its own — so a message stays accurate after it is posted.
    Styles: D=3 September 2026, R=relative ("in 2 months").
    """
    import datetime
    try:
        d = datetime.date.fromisoformat(str(date_iso)[:10])
    except (TypeError, ValueError):
        return str(date_iso or "")
    # 9am LOCAL, not UTC. Pinning to 09:00 UTC put the moment at 7pm local for an
    # AU user, so Discord's relative form rounded to an extra day and disagreed
    # with the plain calendar-day difference ("in 4 days" for a date 3 days off).
    epoch = int(datetime.datetime(d.year, d.month, d.day, 9, 0).timestamp())
    return f"<t:{epoch}:{style}>"


def webhook_url(cfg: dict, kind: str = "default") -> str:
    """The webhook for `kind` ("default" | "expenses"), or "" when unconfigured.

    Expenses falls back to the default webhook so a single URL covers both.
    """
    discord = (cfg or {}).get("discord", {}) or {}
    if kind == "expenses":
        return (os.environ.get(ENV_EXPENSES)
                or discord.get("expenses_webhook_url")
                or os.environ.get(ENV_DEFAULT)
                or discord.get("webhook_url")
                or "").strip()
    return (os.environ.get(ENV_DEFAULT) or discord.get("webhook_url") or "").strip()


def send(cfg: dict, content=None, kind: str = "default", embed: dict = None) -> bool:
    """Post a message and/or an embed. Returns True on success; never raises.

    `embed` is preferred — Discord renders it as a titled, colour-accented card
    with laid-out fields, which reads far better than a wall of markdown.
    """
    url = webhook_url(cfg, kind)
    if not url:
        logger.info("Discord webhook not configured (%s) — skipping alert", kind)
        return False

    payload = {"allowed_mentions": {"parse": []}}
    if content:
        payload["content"] = str(content)[:_MAX_CONTENT]
    if embed:
        payload["embeds"] = [embed]
    if not (content or embed):
        return False
    try:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "User-Agent": "MarginMate/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if 200 <= resp.status < 300:
                return True
            logger.error("Discord webhook returned HTTP %s", resp.status)
            return False
    except Exception as e:
        logger.error("Discord webhook failed: %s", e)
        return False


def send_test(cfg: dict, kind: str = "default") -> bool:
    return send(cfg, kind=kind, embed={
        "title": "Margin Mate connected",
        "description": "Reminders will arrive in this channel.",
        "color": COLOURS["good"],
        "footer": {"text": "Margin Mate"},
    })
