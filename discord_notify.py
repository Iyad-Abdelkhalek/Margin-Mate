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


def send(cfg: dict, content: str, kind: str = "default") -> bool:
    """Post a message. Returns True on success; never raises."""
    url = webhook_url(cfg, kind)
    if not url:
        logger.info("Discord webhook not configured (%s) — skipping alert", kind)
        return False

    payload = {"content": content[:_MAX_CONTENT], "allowed_mentions": {"parse": []}}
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
    return send(cfg, "✅ Margin Mate is connected to this channel.", kind)
