"""Courier tracking providers — a unified interface over the free public
tracking endpoints each carrier exposes to a customer checking their own parcel.

Design:
- One TrackingProvider per courier, selected by tracking-number format OR by a
  carrier hint stored on the order (the email parsers already record the carrier).
- Each provider returns a normalised TrackingStatus {carrier, tracking_number,
  status, last_location, estimated_delivery, events[]}.
- The live fetch (`_fetch`) is isolated behind a seam so the framework is fully
  tested; the actual endpoints/parsing are PROVISIONAL until verified live
  (same pattern as the Kmart lookup). curl_cffi (Chrome impersonation) handles
  the endpoints that sit behind Akamai/Kasada; AusPost may need the Playwright
  browser and is the most brittle.

Scope/ethics: this checks the user's OWN inbound parcels at the same cadence a
person would, via the same public pages — no bulk scraping, no third parties.
"""
import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger("margin_mate.tracking")


# ── Normalised model ──────────────────────────────────────────────────────────

@dataclass
class TrackingEvent:
    date: str | None
    description: str
    location: str | None = None


@dataclass
class TrackingStatus:
    carrier: str
    tracking_number: str
    status: str | None = None        # created|in_transit|out_for_delivery|delivered|exception
    last_location: str | None = None
    estimated_delivery: str | None = None
    events: list = field(default_factory=list)
    delivered: bool = False
    error: str | None = None


# ── Status normalisation ──────────────────────────────────────────────────────

def normalise_status(raw: str) -> str:
    """Map a courier's free-text status onto our vocabulary."""
    s = (raw or "").lower()
    if "out for delivery" in s or "on board for delivery" in s or "with courier" in s:
        return "out_for_delivery"
    if "deliver" in s and "attempt" not in s and "unable" not in s and "failed" not in s:
        return "delivered"
    if any(k in s for k in ("attempt", "card left", "failed", "unable", "return to sender",
                            "exception", "held", "not collected")):
        return "exception"
    if any(k in s for k in ("transit", "picked up", "on its way", "depot", "facility",
                            "sorting", "in progress", "dispatched", "en route", "received by")):
        return "in_transit"
    if any(k in s for k in ("created", "label", "booked", "awaiting", "order received",
                            "manifest", "ready")):
        return "created"
    return "in_transit"      # safe default for an active parcel


def is_delivered(status: str) -> bool:
    return status == "delivered"


# ── Provider base + registry ──────────────────────────────────────────────────

PROVIDERS = []


def register(cls):
    PROVIDERS.append(cls())
    return cls


class TrackingProvider:
    carrier = "Unknown"
    _formats = ()          # compiled regexes matching this carrier's numbers

    def matches(self, tracking_number: str) -> bool:
        return any(p.match(tracking_number) for p in self._formats)

    def fetch(self, tracking_number: str) -> TrackingStatus:
        raw = self._fetch(tracking_number)
        return self._parse(tracking_number, raw)

    # ---- overridden per provider ----
    def _fetch(self, tracking_number: str):
        raise NotImplementedError

    def _parse(self, tracking_number: str, raw) -> TrackingStatus:
        """Default parser for the {"events": [{date, description, location}]}
        shape shared by the JSON providers."""
        events = []
        for e in (raw or {}).get("events", []):
            events.append(TrackingEvent(
                date=e.get("date"),
                description=e.get("description", ""),
                location=e.get("location"),
            ))
        return self._build_status(tracking_number, events,
                                  estimated_delivery=(raw or {}).get("estimated_delivery"))

    def _build_status(self, tracking_number, events, estimated_delivery=None):
        last = events[-1] if events else None
        status = normalise_status(last.description) if last else None
        return TrackingStatus(
            carrier=self.carrier,
            tracking_number=tracking_number,
            status=status,
            last_location=last.location if last else None,
            estimated_delivery=estimated_delivery,
            events=events,
            delivered=is_delivered(status) if status else False,
        )


def get_provider(carrier: str):
    for p in PROVIDERS:
        if p.carrier == carrier:
            return p
    return None


def detect_provider(tracking_number: str, carrier_hint: str = None):
    """Prefer the carrier the order already records; fall back to number format."""
    if carrier_hint:
        for p in PROVIDERS:
            if p.carrier.lower() == carrier_hint.lower():
                return p
    for p in PROVIDERS:
        if p.matches(tracking_number):
            return p
    return None


def track(tracking_number: str, carrier_hint: str = None) -> TrackingStatus:
    """Detect the courier and fetch a normalised status. Never raises — a
    failure comes back as a TrackingStatus with `.error` set."""
    provider = detect_provider(tracking_number, carrier_hint)
    if provider is None:
        return TrackingStatus(carrier=carrier_hint or "Unknown",
                              tracking_number=tracking_number,
                              error="No tracking provider matches this number/carrier")
    try:
        return provider.fetch(tracking_number)
    except Exception as e:
        logger.warning("tracking fetch failed for %s (%s): %s",
                       tracking_number, provider.carrier, e)
        return TrackingStatus(carrier=provider.carrier, tracking_number=tracking_number,
                              error=str(e))


# ── curl_cffi shared session (Chrome impersonation beats Akamai) ─────────────

_sessions = {}


def _session_get(host_key, url, headers=None, timeout=25):
    from curl_cffi import requests as creq
    sess = _sessions.get(host_key)
    if sess is None:
        sess = creq.Session(impersonate="chrome")
        _sessions[host_key] = sess
    resp = sess.get(url, headers=headers or {}, timeout=timeout)
    if resp.status_code == 403:                 # cookie expired — re-prime once
        sess = creq.Session(impersonate="chrome")
        _sessions[host_key] = sess
        resp = sess.get(url, headers=headers or {}, timeout=timeout)
    return resp


# ── Providers (live endpoints PROVISIONAL — verify against a real number) ────

@register
class GoPeopleProvider(TrackingProvider):
    carrier = "GoPeople"
    _formats = (re.compile(r"^GPM[A-Z0-9]{5,}$"),)

    def _fetch(self, tracking_number):
        import json as _json
        # BLOCKED (verified live 2026-07-11): GoPeople's public tracking form is
        # reCAPTCHA-gated and api.gopeople.com.au returns 403 without a sender
        # API key. Free scraping isn't viable — needs a GoPeople API key or an
        # aggregator. Left here so the interface is complete; it will error
        # (captured by track()) until wired to a real credential.
        url = f"https://api.gopeople.com.au/tracking/{tracking_number}"
        resp = _session_get("gopeople", url,
                            headers={"Referer": "https://www.gopeople.com.au/"})
        if resp.status_code != 200:
            raise RuntimeError(f"GoPeople returned HTTP {resp.status_code} "
                               "(reCAPTCHA/API-key gated — see provider note)")
        data = _json.loads(resp.text)
        return {
            "estimated_delivery": data.get("estimatedDeliveryDate"),
            "events": [
                {"date": h.get("time") or h.get("date"),
                 "description": h.get("status") or h.get("description", ""),
                 "location": h.get("location")}
                for h in (data.get("history") or data.get("events") or [])
            ],
        }


@register
class CouriersPleaseProvider(TrackingProvider):
    carrier = "Couriers Please"
    _formats = (re.compile(r"^CP[A-Z0-9]{6,}$"), re.compile(r"^PP[A-Za-z0-9]{8,15}$"))

    def _fetch(self, tracking_number):
        import json as _json
        # PARTIALLY BLOCKED (verified live 2026-07-11): CP's track page is a SPA
        # (returns an HTML shell); the backing JSON endpoint wasn't found by URL
        # probing and is likely protected. NOTE: when a CP parcel is booked
        # through Shippit (as BIG W does), the full CP event history is available
        # via ShippitProvider — prefer that. Direct CP needs deeper reversing or
        # their API. Errors until then (captured by track()).
        url = ("https://www.couriersplease.com.au/api/tracking/"
               f"details?consignmentNumber={tracking_number}")
        resp = _session_get("cp", url,
                            headers={"Referer": "https://www.couriersplease.com.au/"})
        if resp.status_code != 200:
            raise RuntimeError(f"Couriers Please returned HTTP {resp.status_code}")
        data = _json.loads(resp.text)
        return {
            "estimated_delivery": data.get("estimatedDeliveryDate"),
            "events": [
                {"date": s.get("eventDateTime") or s.get("date"),
                 "description": s.get("status") or s.get("description", ""),
                 "location": s.get("location") or s.get("depot")}
                for s in (data.get("statusHistory") or data.get("events") or [])
            ],
        }


@register
class ShippitProvider(TrackingProvider):
    carrier = "Shippit"
    # Shippit slugs are lowercase alphanumeric — too generic to format-detect,
    # so this provider is reached via the carrier hint the BIG W parser records.
    _formats = ()
    # Shippit status codes → our vocabulary (verified live 2026-07-11)
    _STATUS_MAP = {
        "completed": "delivered", "delivered": "delivered",
        "with_driver": "out_for_delivery", "out_for_delivery": "out_for_delivery",
        "in_transit": "in_transit",
        "ready_for_pickup": "in_transit", "collected": "in_transit",
        "despatch_in_progress": "created", "order_placed": "created", "booked": "created",
        "cancelled": "exception", "lost": "exception", "damaged": "exception",
    }

    def _fetch(self, tracking_number):
        import json as _json
        import re
        # Shippit's public tracking page is a Next.js app; the tracking data is
        # embedded in __NEXT_DATA__ — no separate API call needed (verified live).
        url = f"https://app.shippit.com/tracking/{tracking_number}"
        resp = _session_get("shippit", url, headers={"Referer": "https://app.shippit.com/"})
        if resp.status_code != 200:
            raise RuntimeError(f"Shippit returned HTTP {resp.status_code}")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', resp.text, re.S)
        if not m:
            raise RuntimeError("Shippit tracking payload not found on page")
        data = _json.loads(m.group(1))
        summary = data.get("props", {}).get("pageProps", {}).get("orderSummary", {})
        order = summary.get("order", {}) or {}
        parcels = (summary.get("tracking", {}) or {}).get("parcels") or []
        raw_events = (parcels[0].get("events") if parcels else []) or []
        return {
            "order_state": order.get("state"),
            "estimated_delivery": order.get("estimatedDeliveryDatetime") or order.get("expectedDeliveryDate"),
            "raw_events": raw_events,     # newest-first from Shippit
        }

    def _parse(self, tracking_number, raw):
        raw_events = raw.get("raw_events") or []
        # store oldest-first for the timeline
        events = [
            TrackingEvent(
                date=e.get("datetime"),
                description=e.get("description") or (e.get("status") or "").replace("_", " ").strip(),
                location=e.get("location"),
            )
            for e in reversed(raw_events)
        ]
        newest_code = raw_events[0].get("status") if raw_events else None
        status = self._STATUS_MAP.get(newest_code) or normalise_status(raw.get("order_state") or "")
        last = events[-1] if events else None
        return TrackingStatus(
            carrier=self.carrier, tracking_number=tracking_number, status=status,
            last_location=last.location if last else None,
            estimated_delivery=raw.get("estimated_delivery"), events=events,
            delivered=is_delivered(status),
        )


@register
class AusPostProvider(TrackingProvider):
    carrier = "Australia Post"
    _formats = (
        re.compile(r"^[A-Z]{2}\d{9}AU$"),
        re.compile(r"^JD\d{16,}$"),
        re.compile(r"^\d{2}[A-Z]{2,4}\d{7,10}$"),   # e.g. 36UAR00000001
    )

    def _fetch(self, tracking_number):
        import json as _json
        # BLOCKED (verified live 2026-07-11): AusPost's endpoints sit behind
        # aggressive bot protection — curl_cffi Chrome impersonation still 404/403s.
        # Options: (a) the Playwright browser path (Chromium is installed), or
        # (b) the official AusPost Tracking API if a MyPost Business account is
        # available. Left here for interface completeness; errors until wired.
        url = f"https://digitalapi.auspost.com.au/shipmentController/track?id={tracking_number}"
        resp = _session_get("auspost", url,
                            headers={"Referer": "https://auspost.com.au/mypost/track/"})
        if resp.status_code != 200:
            raise RuntimeError(f"Australia Post returned HTTP {resp.status_code} "
                               "(bot protection likely — may need the browser path)")
        data = _json.loads(resp.text)
        result = (data.get("TrackDetails") or [{}])[0] if isinstance(data.get("TrackDetails"), list) else data
        events = result.get("Events") or result.get("events") or []
        return {
            "estimated_delivery": result.get("EstimatedDeliveryDate"),
            "events": [
                {"date": e.get("EventDateTime") or e.get("date"),
                 "description": e.get("Description") or e.get("description", ""),
                 "location": e.get("Location") or e.get("location")}
                for e in events
            ],
        }
