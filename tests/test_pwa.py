"""PWA: installable manifest, root-scoped service worker, icons, and the head
wiring that makes the app installable + offline-capable."""
import json
import pathlib

import pytest

import app as app_module

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture
def client():
    return app_module.app.test_client()


# ── Service worker: must be served at root scope ─────────────────────────────

def test_service_worker_served_at_root_scope(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers.get("Content-Type", "")
    # root scope requires this header when the worker isn't physically at "/"
    assert r.headers.get("Service-Worker-Allowed") == "/"
    body = r.get_data(as_text=True)
    assert "addEventListener" in body and "fetch" in body


def test_service_worker_leaves_api_uncached(client):
    body = client.get("/sw.js").get_data(as_text=True)
    # financial data must never be served stale
    assert "/api/" in body


# ── Manifest ─────────────────────────────────────────────────────────────────

def test_manifest_is_valid_and_installable(client):
    r = client.get("/static/manifest.webmanifest")
    assert r.status_code == 200
    m = json.loads(r.get_data(as_text=True))
    assert m["name"] and m["short_name"]
    assert m["start_url"] == "/"
    assert m["display"] in ("standalone", "fullscreen", "minimal-ui")
    sizes = {i["sizes"] for i in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert any(i.get("purpose") == "maskable" for i in m["icons"]), "need a maskable icon"


# ── Icons exist on disk ──────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png",
])
def test_icon_files_exist(name):
    assert (ROOT / "static" / "icons" / name).is_file()


# ── Head wiring ──────────────────────────────────────────────────────────────

def test_index_head_wires_pwa(client):
    html = client.get("/").get_data(as_text=True)
    assert 'rel="manifest"' in html
    assert 'name="theme-color"' in html
    assert 'rel="apple-touch-icon"' in html


def test_app_registers_service_worker():
    appjs = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'serviceWorker.register("/sw.js"' in appjs
    assert "beforeinstallprompt" in appjs


# ── Install banner: dismissing it must stick across restarts ─────────────────
# It used to be sessionStorage, so it came back every launch. localStorage is
# no better here: the desktop app binds a new random port each launch and
# storage is keyed by origin (port included).

APPJS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_dismissal_is_saved_server_side_not_just_in_the_browser():
    assert "sessionStorage" not in APPJS.split("function dismissInstall")[-1]
    assert ('api.put("/api/config", { preferences: { install_prompt_dismissed: true } })'
            in APPJS)


def test_the_banner_is_never_shown_before_the_preference_is_known():
    """Otherwise a dismissed banner flashes on every launch while the config
    request is in flight."""
    assert "let _installDismissed = null;" in APPJS
    assert "if (!_pwaPrompt || _installDismissed !== false) return;" in APPJS


def test_the_saved_preference_is_applied_at_boot():
    assert "applyInstallPref(_prefs.install_prompt_dismissed);" in APPJS


def test_installing_the_app_also_stops_the_banner_permanently():
    installed = APPJS.split('addEventListener("appinstalled"')[-1][:300]
    assert "_saveInstallDismissed();" in installed


def test_config_round_trips_the_dismissal(client, tmp_path, monkeypatch):
    import json as _json
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(_json.dumps({"preferences": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfg_path))

    r = client.put("/api/config", json={"preferences": {"install_prompt_dismissed": True}})
    assert r.status_code == 200
    assert client.get("/api/config").get_json()["preferences"]["install_prompt_dismissed"] is True


def test_the_dismissal_can_be_undone(client, tmp_path, monkeypatch):
    """False has to be storable too, or there'd be no way back to the banner."""
    import json as _json
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(_json.dumps({"preferences": {"install_prompt_dismissed": True}}),
                        encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfg_path))

    client.put("/api/config", json={"preferences": {"install_prompt_dismissed": False}})
    assert client.get("/api/config").get_json()["preferences"]["install_prompt_dismissed"] is False
