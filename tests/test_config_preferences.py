import json
import app as app_module


def test_load_config_injects_currency_defaults(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))

    cfg = app_module.load_config()

    assert cfg["preferences"]["currency"] == "AUD"
    assert cfg["preferences"]["locale"] == "en-AU"


def test_load_config_preserves_existing_preferences(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"preferences": {"currency": "USD"}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))

    cfg = app_module.load_config()

    assert cfg["preferences"]["currency"] == "USD"   # kept
    assert cfg["preferences"]["locale"] == "en-AU"    # default filled in


def test_put_config_persists_preferences(tmp_path, monkeypatch):
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({"imap": {"accounts": []}, "merchants": {}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))

    client = app_module.app.test_client()
    r = client.put("/api/config", json={"preferences": {"currency": "USD", "locale": "en-US"}})

    assert r.status_code == 200
    saved = json.loads(cfgfile.read_text(encoding="utf-8"))
    assert saved["preferences"]["currency"] == "USD"
    assert saved["preferences"]["locale"] == "en-US"
