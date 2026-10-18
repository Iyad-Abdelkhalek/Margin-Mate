"""Courier tracking: provider auto-detection, status normalisation, dispatch,
and the real per-carrier parsers (GoPeople Metro/Express, Couriers Please) pinned
against sanitized fixtures captured from the live endpoints (2026-07-12)."""
import json
import pathlib

import pytest

import tracking_providers as tp

FIX = pathlib.Path(__file__).parent / "fixtures" / "tracking"


def load_fix(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ── Auto-detection by tracking-number format ─────────────────────────────────

@pytest.mark.parametrize("number,carrier", [
    ("GPM00000001", "GoPeople"),          # Target — GoPeople Metro
    ("GPS00000001", "GoPeople"),          # Kmart — GoPeople Express
    ("36UAR00000001", "Australia Post"),  # Target
    ("PPAa00A0A0aaa", "Couriers Please"), # Target
    ("PP1234567890", "Couriers Please"),
    ("CPCAH0Z00000001", "Couriers Please"),
    ("AB123456789AU", "Australia Post"),
])
def test_detect_provider_by_format(number, carrier):
    p = tp.detect_provider(number)
    assert p is not None
    assert p.carrier == carrier


def test_unknown_format_returns_none():
    assert tp.detect_provider("xyz") is None


# ── Auto-detection by carrier hint (Shippit token isn't format-detectable) ───

def test_detect_by_carrier_hint_wins():
    p = tp.detect_provider("ppaaaaaaaaa0d", carrier_hint="Shippit")
    assert p is not None and p.carrier == "Shippit"


def test_carrier_hint_overrides_ambiguous_format():
    p = tp.detect_provider("36UAR00000001", carrier_hint="Australia Post")
    assert p.carrier == "Australia Post"


# ── Status normalisation ─────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("Delivered", "delivered"),
    ("Parcel delivered to front door", "delivered"),
    ("Out for delivery", "out_for_delivery"),
    ("On board for delivery", "out_for_delivery"),
    ("In transit", "in_transit"),
    ("Item picked up", "in_transit"),
    ("Arrived at facility", "in_transit"),
    ("Label created", "created"),
    ("Awaiting collection", "created"),
    ("Delivery attempted - card left", "exception"),
    ("Return to sender", "exception"),
    ("Something odd", "in_transit"),   # safe default for an active parcel
])
def test_normalise_courier_status(raw, expected):
    assert tp.normalise_status(raw) == expected


def test_is_delivered_only_true_for_delivered():
    assert tp.is_delivered("delivered") is True
    assert tp.is_delivered("out_for_delivery") is False


def test_strip_html_flattens_embedded_markup():
    assert tp._strip_html('<div>Shipping information received<img src="x"></div>') \
        == "Shipping information received"


# ── Dispatch (track) with mocked fetch ───────────────────────────────────────

def test_track_dispatches_and_returns_normalised(monkeypatch):
    gp = tp.get_provider("GoPeople")

    def fake_fetch(tracking_number, verify=None):
        return {"kind": "express", "result": {
            "order": {"statusText": '<span class="delivered">Delivered</span>',
                      "status": "5", "deliveryDate": "Fri 30 Jan",
                      "deliveryAddress": "Springfield"},
            "comments": [
                {"date": "10/07", "time": "14:02", "title": "Delivered",
                 "content": "Delivered", "className": "complete current"},
                {"date": "08/07", "time": "09:10", "title": "",
                 "content": "Picked up", "className": "booked"},
            ]}}

    monkeypatch.setattr(gp, "_fetch", fake_fetch)
    result = tp.track("GPS00000001")
    assert result.carrier == "GoPeople"
    assert result.status == "delivered"
    assert result.delivered is True
    assert result.last_location == "Springfield"
    assert len(result.events) == 2
    assert result.error is None


def test_track_no_provider_returns_error_status():
    result = tp.track("totally-unknown-code")
    assert result.error is not None
    assert result.status is None


def test_track_fetch_failure_is_captured(monkeypatch):
    gp = tp.get_provider("GoPeople")
    monkeypatch.setattr(gp, "_fetch",
                        lambda tn, verify=None: (_ for _ in ()).throw(RuntimeError("endpoint down")))
    result = tp.track("GPM00000001")
    assert result.error is not None
    assert "endpoint down" in result.error
    assert result.delivered is False


def test_track_threads_verify_to_metro(monkeypatch):
    gp = tp.get_provider("GoPeople")
    captured = {}
    fix = load_fix("gopeople_metro_delivered.json")

    def fake_post(url, payload):
        captured["verify"] = payload.get("verify")
        return fix

    monkeypatch.setattr(gp, "_post", fake_post)
    tp.track("GPM00000001", verify="4321")
    assert captured["verify"] == "4321"


# ── Generic event-list parse (base shape, still used by AusPost) ─────────────

def test_generic_event_parse_sorts_and_takes_last_location():
    ap = tp.get_provider("Australia Post")
    status = ap._parse("36UAR00000001", {"events": [
        {"date": "2026-07-08", "description": "Picked up", "location": "A"},
        {"date": "2026-07-09", "description": "In transit", "location": "B"},
    ]})
    assert status.status == "in_transit"
    assert status.last_location == "B"
    assert status.events[-1].description == "In transit"


# ── Real parsers against live-captured fixtures ──────────────────────────────

def test_gopeople_metro_parse(monkeypatch):
    gp = tp.get_provider("GoPeople")
    fix = load_fix("gopeople_metro_delivered.json")
    monkeypatch.setattr(gp, "_post", lambda url, payload: fix)
    st = gp.fetch("GPM00000001", verify="1234")
    assert st.carrier == "GoPeople"
    assert st.delivered is True and st.status == "delivered"
    assert len(st.events) == 6
    assert "picked up" in st.events[0].description.lower()   # oldest event first


def test_gopeople_metro_needs_verification(monkeypatch):
    gp = tp.get_provider("GoPeople")
    # the API's "validation needed" response carries no job
    monkeypatch.setattr(gp, "_post", lambda url, payload: {"errorCode": 0, "result": {}})
    st = tp.track("GPM00000001")     # no verify supplied
    assert st.error is not None
    assert "verif" in st.error.lower()


def test_gopeople_express_parse(monkeypatch):
    gp = tp.get_provider("GoPeople")
    fix = load_fix("gopeople_express_delivered.json")
    monkeypatch.setattr(gp, "_post", lambda url, payload: fix)
    st = gp.fetch("GPS00000001")
    assert st.delivered is True and st.status == "delivered"
    assert len(st.events) == 4
    assert st.estimated_delivery == "Monday, 25 May"
    assert st.events[0].description.lower().startswith("we have received")  # oldest first


def test_couriersplease_parse(monkeypatch):
    cp = tp.get_provider("Couriers Please")
    fix = load_fix("couriersplease_delivered.json")
    monkeypatch.setattr(cp, "_post", lambda tn: fix)
    st = cp.fetch("CPCAH0Z00000001")
    assert st.delivered is True and st.status == "delivered"
    assert len(st.events) == 4
    assert st.estimated_delivery == "30 Jan 2026"
    assert "melbourne" in (st.events[-1].location or "").lower()
    assert st.events[0].description   # first scan present, HTML stripped


# ── Global-e (Mattel Creations US) ───────────────────────────────────────────

_EPG = """
<div class="tracking-card-active card"><p>EPG000000000000001</p><p class="last-event">Parcel Delivered</p>
 <span>Delivered</span></div>
<div class="tracking-details-content container">
 <div class="progrs"><div class="date-time"><p class="date">22 Sep 2026</p><span class="time">01:22 PM</span></div>
  <div class="package-status"><p class="arrival-place">Parcel Delivered</p><p>EXAMPLEVILLE VIC,AU</p></div></div>
 <div class="progrs"><div class="date-time"><p class="date">22 Sep 2026</p><span class="time">08:39 AM</span></div>
  <div class="package-status"><p class="arrival-place">Parcel Available for Pick Up</p><p>EXAMPLEVILLE, VIC</p></div></div>
 <div class="progrs"><div class="date-time"><p class="date">11 Sep 2026</p><span class="time">08:46 PM</span></div>
  <div class="package-status"><p class="arrival-place">Parcel Shipped</p><p>South Hackensack NJ</p></div></div>
</div>"""


def test_global_e_numbers_are_recognised():
    assert tp.detect_provider("EPG000000000000001").carrier == "Global-e"


def test_global_e_reads_the_events_and_delivery():
    st = tp.get_provider("Global-e")._parse("EPG000000000000001", _EPG)
    assert st.delivered and st.status == "delivered"
    assert [e.description for e in st.events] == ["Parcel Shipped", "Parcel Available for Pick Up",
                                                   "Parcel Delivered"]
    assert st.events[-1].date == "22 Sep 2026 01:22 PM"


def test_global_e_waiting_at_a_locker_is_not_delivered():
    waiting = _EPG.replace("Parcel Delivered", "In transit").replace("<span>Delivered</span>", "")
    waiting = waiting.replace('<div class="progrs"><div class="date-time"><p class="date">22 Sep 2026</p><span class="time">01:22 PM</span></div>\n  <div class="package-status"><p class="arrival-place">In transit</p><p>EXAMPLEVILLE VIC,AU</p></div></div>', "")
    st = tp.get_provider("Global-e")._parse("EPG1", waiting)
    assert not st.delivered and st.status == "out_for_delivery"


# ── ESW (Secret Lair) ────────────────────────────────────────────────────────

def test_esw_pairs_are_recognised():
    assert tp.detect_provider("6000000000001_00000000-0000-0000-0000-000000000001").carrier == "ESW"


def test_esw_reads_events_in_order_and_delivery():
    raw = {"events": [
               {"sequence": 15, "eventDateTime": "2026-08-21T14:13:00", "description": "Delivered",
                "location": "Australia  3999 EXAMPLEVILLE"},
               {"sequence": 7, "eventDateTime": "2026-08-14T09:00:00", "description": "Shipped", "location": "US"}],
           "milestones": [{"code": "Delivered", "isCurrentMilestone": True, "sequence": 15}],
           "estimatedDeliveryDateToDate": "2026-08-21T00:00:00"}
    st = tp.get_provider("ESW")._parse("1_x", raw)
    assert st.delivered and [e.description for e in st.events] == ["Shipped", "Delivered"]
    assert st.events[-1].location == "Australia 3999 EXAMPLEVILLE"
