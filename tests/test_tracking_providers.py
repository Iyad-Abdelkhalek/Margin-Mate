"""Courier tracking framework: provider auto-detection, status normalisation,
and dispatch. The live fetch per courier is isolated behind `_fetch` (mockable)
and PROVISIONAL pending live verification; these tests pin the framework and
the parse contract."""
import pytest

import tracking_providers as tp


# ── Auto-detection by tracking-number format ─────────────────────────────────

@pytest.mark.parametrize("number,carrier", [
    ("GPM00000001", "GoPeople"),          # Target
    ("36UAR00000001", "Australia Post"),  # Target
    ("PPAa00A0A0aaa", "Couriers Please"), # Target
    ("PP1234567890", "Couriers Please"),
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
    # BIG W gives us the Shippit slug + carrier name — format alone can't detect it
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


# ── Dispatch (track) with mocked fetch ───────────────────────────────────────

def test_track_dispatches_and_returns_normalised(monkeypatch):
    gp = tp.get_provider("GoPeople")

    def fake_fetch(tracking_number):
        return {"events": [
            {"date": "2026-07-08 09:10", "description": "Item picked up", "location": "Melbourne"},
            {"date": "2026-07-10 14:02", "description": "Delivered", "location": "Springfield"},
        ]}

    monkeypatch.setattr(gp, "_fetch", fake_fetch)
    result = tp.track("GPM00000001")
    assert result.carrier == "GoPeople"
    assert result.tracking_number == "GPM00000001"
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
    monkeypatch.setattr(gp, "_fetch", lambda tn: (_ for _ in ()).throw(RuntimeError("endpoint down")))
    result = tp.track("GPM00000001")
    assert result.error is not None
    assert "endpoint down" in result.error
    assert result.delivered is False


# ── Generic event-list parse (shared shape used by the JSON providers) ───────

def test_parse_events_sorts_and_takes_last_location():
    gp = tp.get_provider("GoPeople")
    status = gp._parse("GPM00000001", {"events": [
        {"date": "2026-07-08", "description": "Picked up", "location": "A"},
        {"date": "2026-07-09", "description": "In transit", "location": "B"},
    ]})
    assert status.status == "in_transit"
    assert status.last_location == "B"
    assert status.events[-1].description == "In transit"
