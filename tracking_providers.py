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


def _strip_html(s):
    """Flatten a courier's HTML snippet — CP and GoPeople embed <div>/<a>/<img>
    inside event text — into plain, single-spaced text."""
    if not s:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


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

    def fetch(self, tracking_number: str, verify: str = None) -> TrackingStatus:
        raw = self._fetch(tracking_number, verify=verify)
        return self._parse(tracking_number, raw)

    # ---- overridden per provider ----
    def _fetch(self, tracking_number: str, verify: str = None):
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


def track(tracking_number: str, carrier_hint: str = None, verify: str = None) -> TrackingStatus:
    """Detect the courier and fetch a normalised status. Never raises — a
    failure comes back as a TrackingStatus with `.error` set. `verify` is the
    recipient proof some carriers require (GoPeople Metro: delivery email or the
    mobile's last 4 digits)."""
    provider = detect_provider(tracking_number, carrier_hint)
    if provider is None:
        return TrackingStatus(carrier=carrier_hint or "Unknown",
                              tracking_number=tracking_number,
                              error="No tracking provider matches this number/carrier")
    try:
        return provider.fetch(tracking_number, verify=verify)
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
    """GoPeople has two product lines with separate tracking endpoints (verified
    live 2026-07-12 with real Target/Kmart parcels):
      - Metro / on-demand (GPM…): POST /ppost/tracking.php — needs recipient
        verification (the delivery email OR the mobile's last 4 digits) in the
        `verify` field, exactly as the public tracking page asks.
      - GoEXPRESS (GPS…): POST /ppost/tracking-express.php — no verification.
    Both return JSON with `result.comments` (newest-first event list). No CAPTCHA,
    no proxy — a plain curl_cffi Chrome-impersonation POST is enough."""
    carrier = "GoPeople"
    _formats = (re.compile(r"^GPM[A-Z0-9]{5,}$"), re.compile(r"^GPS[A-Z0-9]{5,}$"))
    _METRO = "https://www.gopeople.com.au/ppost/tracking.php"
    _EXPRESS = "https://www.gopeople.com.au/ppost/tracking-express.php"
    _CLASS_MAP = {
        "complete": "delivered", "delivering": "out_for_delivery",
        "pickingup": "in_transit", "intransit": "in_transit",
        "booked": "created", "preparation": "created",
    }

    def _post(self, url, payload):
        """HTTP seam (mocked in tests) — returns the decoded JSON dict."""
        import json as _json
        from curl_cffi import requests as creq
        sess = _sessions.get("gopeople")
        if sess is None:
            sess = creq.Session(impersonate="chrome")
            _sessions["gopeople"] = sess
        resp = sess.post(url, json=payload, timeout=25, headers={
            "Referer": "https://www.gopeople.com.au/tracking/",
            "Origin": "https://www.gopeople.com.au",
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
        })
        if resp.status_code != 200:
            raise RuntimeError(f"GoPeople returned HTTP {resp.status_code}")
        return _json.loads(resp.text)

    def _fetch(self, tracking_number, verify=None):
        if tracking_number.upper().startswith("GPS"):
            data = self._post(self._EXPRESS, {"code": tracking_number})
            if data.get("errorCode"):
                raise RuntimeError(f"GoPeople: {data.get('message') or data.get('errorCode')}")
            return {"kind": "express", "result": data.get("result") or {}}
        # Metro
        payload = {"code": tracking_number, "timestamp": "", "v": 2, "theme": "",
                   "mode": "", "lang": "en", "userId": "", "brandId": "",
                   "verify": verify or "", "turnOffCommunication": False}
        data = self._post(self._METRO, payload)
        if data.get("errorCode") == 90012:          # this ref is actually a GoEXPRESS order
            data = self._post(self._EXPRESS, {"code": tracking_number})
            return {"kind": "express", "result": data.get("result") or {}}
        if data.get("errorCode"):
            raise RuntimeError(f"GoPeople: {data.get('message') or data.get('errorCode')}")
        result = data.get("result") or {}
        if not result.get("job"):
            raise RuntimeError("GoPeople Metro needs recipient verification — set "
                               "tracking.verify to the delivery email or the mobile's "
                               "last 4 digits")
        return {"kind": "metro", "result": result}

    def _events_from_comments(self, comments):
        events = []
        for c in reversed(comments or []):          # API is newest-first → store oldest-first
            desc = _strip_html(c.get("content") or c.get("title") or "")
            if not desc:
                continue
            stamp = f"{c.get('date','')} {c.get('time','')}".strip()
            events.append(TrackingEvent(date=stamp or None, description=desc))
        return events

    def _status_from_comments(self, comments):
        for c in comments or []:                     # newest-first
            cls = (c.get("className") or "").split()
            if cls and cls[0] in self._CLASS_MAP:
                return self._CLASS_MAP[cls[0]]
        return None

    def _parse(self, tracking_number, raw):
        result = raw.get("result") or {}
        comments = result.get("comments") or []
        events = self._events_from_comments(comments)
        if raw.get("kind") == "express":
            order = result.get("order") or {}
            status_text = order.get("statusText") or ""
            delivered = "delivered" in status_text.lower() or str(order.get("status")) == "5"
            eta = order.get("deliveryDate")
            last_loc = order.get("deliveryAddress")
        else:
            sd = (result.get("job") or {}).get("statusDetails") or {}
            status_text = sd.get("statusText") or ""
            delivered = sd.get("status") == "complete" or "delivered" in status_text.lower()
            eta = None
            last_loc = None
        if delivered:
            status = "delivered"
        else:
            status = self._status_from_comments(comments) or normalise_status(_strip_html(status_text))
        return TrackingStatus(
            carrier=self.carrier, tracking_number=tracking_number, status=status,
            last_location=last_loc, estimated_delivery=eta, events=events,
            delivered=(status == "delivered"),
        )


@register
class CouriersPleaseProvider(TrackingProvider):
    carrier = "Couriers Please"
    _formats = (re.compile(r"^CP[A-Z0-9]{6,}$"), re.compile(r"^PP[A-Za-z0-9]{8,15}$"))

    _URL = "https://www.couriersplease.com.au/api/track/locate"

    def _post(self, tracking_number):
        """HTTP seam (mocked in tests) — returns the decoded JSON dict."""
        import json as _json
        from curl_cffi import requests as creq
        sess = _sessions.get("cp")
        if sess is None:
            sess = creq.Session(impersonate="chrome")
            _sessions["cp"] = sess
        resp = sess.post(self._URL, json={"trackingCode": tracking_number}, timeout=25,
                         headers={"Referer": "https://www.couriersplease.com.au/tools-track",
                                  "Origin": "https://www.couriersplease.com.au",
                                  "Content-Type": "application/json"})
        if resp.status_code != 200:
            raise RuntimeError(f"Couriers Please returned HTTP {resp.status_code}")
        return _json.loads(resp.text)

    def _fetch(self, tracking_number, verify=None):
        # Verified live 2026-07-12: POST /api/track/locate {"trackingCode": …}
        # returns SUCCESS JSON with consignmentInfo (labelled fields) and
        # trakingInfo[].tracker.track (depot-by-depot scans). No auth/CAPTCHA.
        data = self._post(tracking_number)
        if (data.get("msg") or "").upper() != "SUCCESS":
            raise RuntimeError(f"Couriers Please: {data.get('msg') or 'no data'}")
        return (data.get("data") or {}).get("root") or [{}]

    def _parse(self, tracking_number, raw):
        root = raw[0] if isinstance(raw, list) else raw
        info = {x.get("time"): x.get("action") for x in (root.get("consignmentInfo") or [])}
        overall = (root.get("statusInfo") or {}).get("status") or info.get("Status") or ""
        try:
            track = root["trakingInfo"][0]["tracker"]["track"]
        except (KeyError, IndexError, TypeError):
            track = []
        events = []
        for t in track:
            if not (t.get("nodeType") or t.get("contractor")):
                continue
            desc = _strip_html(t.get("action") or "")
            if not desc:
                continue
            loc = t.get("contractor") or ""
            if t.get("stateName"):
                loc = f"{loc} {t['stateName']}".strip()
            events.append(TrackingEvent(
                date=f"{t.get('date','')} {t.get('time','')}".strip() or None,
                description=desc, location=loc or None))
        delivered = overall.lower().startswith("delivered")
        status = "delivered" if delivered else normalise_status(
            _strip_html(overall) or (events[-1].description if events else ""))
        last = events[-1] if events else None
        return TrackingStatus(
            carrier=self.carrier, tracking_number=tracking_number, status=status,
            last_location=last.location if last else None,
            estimated_delivery=info.get("Delivery ETA"),
            events=events, delivered=(status == "delivered"),
        )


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

    def _fetch(self, tracking_number, verify=None):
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
class GlobalEProvider(TrackingProvider):
    """Global-e (Mattel Creations' US store ships through it): epgtrack.com.

    The tracking number in Mattel's dispatch email links to
    https://epgtrack.com/?id=EPG..., and that page POSTs the number to
    /TrackingShipment/ShipmentData, which returns the events as HTML: each in
    a .progrs block (date, time, then description and place), newest first,
    with the overall status on the active card. Verified live 2026-10-05: a
    New Jersey -> Exampleville VIC parcel, "Parcel Delivered" on 22 Sep.
    """
    carrier = "Global-e"
    _formats = (re.compile(r"^EPG\d{10,}$"),)
    _URL = "https://epgtrack.com/TrackingShipment/ShipmentData"

    def _fetch(self, tracking_number, verify=None):
        from curl_cffi import requests as creq
        sess = _sessions.get("globale")
        if sess is None:
            sess = creq.Session(impersonate="chrome")
            _sessions["globale"] = sess
            sess.get(f"https://epgtrack.com/?id={tracking_number}", timeout=25)
        resp = sess.post(self._URL, data={"id": tracking_number}, timeout=25, headers={
            "Referer": f"https://epgtrack.com/?id={tracking_number}",
            "X-Requested-With": "XMLHttpRequest"})
        if resp.status_code != 200:
            raise RuntimeError(f"Global-e returned HTTP {resp.status_code}")
        return resp.text

    def _parse(self, tracking_number, raw):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(raw or "", "lxml")
        events = []
        for blk in soup.select(".tracking-details-content .progrs"):
            date = blk.select_one(".date-time .date")
            time_ = blk.select_one(".date-time .time")
            parts = [p.get_text(" ", strip=True) for p in blk.select(".package-status p")]
            parts = [x for x in parts if x]
            if not parts:
                continue
            stamp = " ".join(x.get_text(" ", strip=True) for x in (date, time_) if x) or None
            events.append(TrackingEvent(date=stamp, description=parts[0],
                                        location=parts[1] if len(parts) > 1 else None))
        events.reverse()                      # newest-first on the page; oldest-first here
        if not events and "no record" in (raw or "").lower():
            raise RuntimeError("Global-e has no record of this number yet")
        card = soup.select_one(".tracking-card-active")
        headline = card.get_text(" ", strip=True) if card else ""
        last = events[-1] if events else None
        delivered = bool(re.search(r"\bDelivered\b", headline)) or bool(
            last and "delivered" in last.description.lower())
        status = "delivered" if delivered else (normalise_status(last.description) if last else None)
        if status != "delivered" and last and re.search(r"available for pick ?up|ready for collection",
                                                          last.description, re.I):
            status = "out_for_delivery"
        return TrackingStatus(carrier=self.carrier, tracking_number=tracking_number, status=status,
                              last_location=last.location if last else None, events=events,
                              delivered=delivered)


@register
class ESWProvider(TrackingProvider):
    """ESW (eShopWorld), which ships Secret Lair: tracking.eshopworld.com.

    The dispatch email links to .../tracking/<reference>_<order guid>; the page
    is an app that POSTs both to the logistics-tracking API and gets the
    carrier's events back as JSON. Both halves are needed, so the "tracking
    number" kept for it is the pair, exactly as the link writes it. Verified
    live 2026-10-05: a FedEx parcel, delivered 21 Aug.
    """
    carrier = "ESW"
    _formats = (re.compile(r"^\d{8,}_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),)
    _URL = "https://logistics-tracking-api.production.eshopworld.com/api/v1/TrackingEvents/GetPortalEvents"

    def _fetch(self, tracking_number, verify=None):
        import json as _json
        from curl_cffi import requests as creq
        ref, _, guid = tracking_number.partition("_")
        sess = _sessions.get("esw")
        if sess is None:
            sess = creq.Session(impersonate="chrome")
            _sessions["esw"] = sess
        resp = sess.post(self._URL, json={"TrackingReference": ref, "CultureInfo": "en-AU", "OrderGuid": guid},
                         headers={"Origin": "https://tracking.eshopworld.com",
                                  "Referer": "https://tracking.eshopworld.com/"}, timeout=25)
        if resp.status_code != 200:
            raise RuntimeError(f"ESW returned HTTP {resp.status_code}")
        return _json.loads(resp.text)

    def _parse(self, tracking_number, raw):
        rows = sorted(raw.get("events") or [], key=lambda e: e.get("sequence") or 0)
        events = [TrackingEvent(date=e.get("eventDateTime") or e.get("localizedDate"),
                                description=e.get("description") or "",
                                location=" ".join((e.get("location") or "").split()) or None)
                  for e in rows if e.get("description")]
        current = next((m for m in raw.get("milestones") or [] if m.get("isCurrentMilestone")), None)
        last = events[-1] if events else None
        delivered = bool(current and (current.get("code") or "").lower() == "delivered") or bool(
            last and last.description.lower() == "delivered")
        status = "delivered" if delivered else (normalise_status(last.description) if last else None)
        return TrackingStatus(carrier=self.carrier, tracking_number=tracking_number, status=status,
                              last_location=last.location if last else None,
                              estimated_delivery=(raw.get("estimatedDeliveryDateToDate") or "")[:10] or None,
                              events=events, delivered=delivered)


@register
class AusPostProvider(TrackingProvider):
    carrier = "Australia Post"
    _formats = (
        re.compile(r"^[A-Z]{2}\d{9}AU$"),
        re.compile(r"^JD\d{16,}$"),
        re.compile(r"^\d{2}[A-Z]{2,4}\d{7,10}$"),   # e.g. 36UAR00000001
    )

    def _fetch(self, tracking_number, verify=None):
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
