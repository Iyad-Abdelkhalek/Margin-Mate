"""Kmart order-status tracker: parsing (provisional), status mapping, DB merge,
change detection, credentials, retry/backoff, API route. The live Playwright
driver (login/navigation) is exercised separately once real selectors are
verified against the user's account."""
import json

import pytest

import kmart_tracker as kt


# ── Status mapping ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("Processing", "confirmed"),
    ("We're getting your order ready", "confirmed"),
    ("Dispatched", "shipped"),
    ("On its way", "shipped"),
    ("Delivered", "delivered"),
    ("Cancelled", "cancelled"),
    ("Refunded", "cancelled"),
    ("Something unknown", None),
])
def test_normalise_status(raw, expected):
    assert kt.normalise_status(raw) == expected


# ── Provisional page parsing (real fixture pending from user) ────────────────

SYNTH_HTML = """
<div class="order-details">
  <h2>Order #K123456789</h2>
  <div class="order-status">Dispatched</div>
  <div class="delivery-info">
    Estimated delivery: Friday, 10 July
    <a href="https://auspost.com.au/mypost/track/#/details/36UAR00000001">36UAR00000001</a>
  </div>
</div>
"""


def test_parse_order_page_extracts_status_tracking_eta():
    result = kt.parse_order_page(SYNTH_HTML)
    assert result["status"] == "shipped"
    assert result["raw_status"] == "Dispatched"
    assert result["tracking_number"] == "36UAR00000001"
    assert result["carrier"] == "Australia Post"


def test_parse_order_page_flags_unrecognised_page():
    result = kt.parse_order_page("<html><body>Access denied</body></html>")
    assert result["status"] is None
    assert result["needs_review"] is True


# ── DB merge + change detection ──────────────────────────────────────────────

def _seed_kmart_order(db, status="confirmed"):
    return db.save_order_record({
        "merchant": "Kmart", "order_number": "K123456789", "status": status,
        "item_description": "Pokemon TCG tin", "amount": 25.0, "currency": "AUD",
        "order_date": "2026-07-01", "email_uid": "Kmart:1",
    }, [])


def test_update_order_from_scrape_upgrades_status_and_adds_tracking(db):
    _seed_kmart_order(db)
    changes = kt.update_order_from_scrape(db, "K123456789", {
        "status": "shipped", "raw_status": "Dispatched",
        "tracking_number": "36UAR00000001", "carrier": "Australia Post",
        "tracking_url": "https://auspost.com.au/mypost/track/#/details/36UAR00000001",
        "estimated_delivery": "2026-07-10",
    })
    assert "status: confirmed → shipped" in changes
    orders = db.get_orders(merchant="Kmart")
    assert orders[0]["status"] == "shipped"
    assert orders[0]["tracking_number"] == "36UAR00000001"
    assert orders[0]["estimated_delivery"] == "2026-07-10"


def test_update_order_from_scrape_no_change_returns_empty(db):
    _seed_kmart_order(db, status="shipped")
    changes = kt.update_order_from_scrape(db, "K123456789", {
        "status": "shipped", "raw_status": "Dispatched",
    })
    assert changes == []


def test_get_open_kmart_orders_excludes_terminal_statuses(db):
    _seed_kmart_order(db)
    db.save_order_record({
        "merchant": "Kmart", "order_number": "K000000001", "status": "delivered",
        "email_uid": "Kmart:2",
    }, [])
    db.save_order_record({
        "merchant": "Target", "order_number": "T1", "status": "confirmed",
        "email_uid": "Target:1",
    }, [])
    open_orders = kt.get_open_kmart_orders(db)
    assert open_orders == ["K123456789"]


# ── Credentials ──────────────────────────────────────────────────────────────

def test_credentials_from_env_override_config(monkeypatch):
    monkeypatch.setenv("KMART_EMAIL", "env@example.com")
    monkeypatch.setenv("KMART_PASSWORD", "env-secret")
    email, password = kt.get_credentials({"kmart": {"email": "cfg@example.com", "password": "cfg"}})
    assert (email, password) == ("env@example.com", "env-secret")


def test_credentials_fall_back_to_config(monkeypatch):
    monkeypatch.delenv("KMART_EMAIL", raising=False)
    monkeypatch.delenv("KMART_PASSWORD", raising=False)
    email, password = kt.get_credentials({"kmart": {"email": "cfg@example.com", "password": "cfg"}})
    assert (email, password) == ("cfg@example.com", "cfg")


def test_missing_credentials_raise_clear_error(monkeypatch):
    monkeypatch.delenv("KMART_EMAIL", raising=False)
    monkeypatch.delenv("KMART_PASSWORD", raising=False)
    with pytest.raises(kt.KmartTrackerError, match="credentials"):
        kt.get_credentials({})


# ── Retry / backoff ──────────────────────────────────────────────────────────

def test_with_retries_recovers_then_succeeds(monkeypatch):
    monkeypatch.setattr(kt.time, "sleep", lambda s: None)
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise RuntimeError("transient")
        return "ok"

    assert kt.with_retries(flaky, retries=3, base_delay=0.01) == "ok"
    assert len(attempts) == 3


def test_with_retries_raises_after_exhaustion(monkeypatch):
    monkeypatch.setattr(kt.time, "sleep", lambda s: None)

    def always_fails():
        raise RuntimeError("down")

    with pytest.raises(RuntimeError, match="down"):
        kt.with_retries(always_fails, retries=2, base_delay=0.01)


# ── API route ────────────────────────────────────────────────────────────────

def test_kmart_check_route_reports_results(db, tmp_path, monkeypatch):
    import app as app_module
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {}, "merchants": {},
                                   "kmart": {"email": "a@b.c", "password": "x"}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    _seed_kmart_order(db)
    monkeypatch.setattr(kt, "check_open_orders",
                        lambda cfg, database: {"checked": 1, "changed": ["K123456789: status: confirmed → shipped"],
                                               "errors": []})
    r = app_module.app.test_client().post("/api/kmart/check-orders")
    assert r.status_code == 200
    body = r.get_json()
    assert body["checked"] == 1
    assert body["changed"] == ["K123456789: status: confirmed → shipped"]


def test_config_masks_kmart_password(tmp_path, monkeypatch):
    import app as app_module
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {}, "merchants": {},
                                   "kmart": {"email": "a@b.c", "password": "secret"}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    shown = app_module.app.test_client().get("/api/config").get_json()
    assert shown["kmart"]["password"] == "••••••••"
