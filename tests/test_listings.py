"""eBay listing feature: DB layer, config plumbing, payload mapping, AI descriptions."""
import json

import pytest


# ── Config: anthropic key stored, masked, never leaked ───────────────────────

class TestAnthropicConfig:
    def _client(self, tmp_path, monkeypatch):
        import app as app_module
        cfgfile = tmp_path / "config.json"
        cfgfile.write_text(json.dumps({"imap": {"accounts": []}, "merchants": {}}), encoding="utf-8")
        monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
        return app_module.app.test_client(), cfgfile

    def test_put_saves_key_and_get_masks_it(self, tmp_path, monkeypatch):
        client, cfgfile = self._client(tmp_path, monkeypatch)
        r = client.put("/api/config", json={"anthropic": {"api_key": "sk-ant-secret123", "model": "claude-opus-4-8"}})
        assert r.status_code == 200
        saved = json.loads(cfgfile.read_text(encoding="utf-8"))
        assert saved["anthropic"]["api_key"] == "sk-ant-secret123"
        shown = client.get("/api/config").get_json()
        assert shown["anthropic"]["api_key"] == "••••••••"
        assert shown["anthropic"]["model"] == "claude-opus-4-8"

    def test_masked_placeholder_does_not_overwrite_real_key(self, tmp_path, monkeypatch):
        client, cfgfile = self._client(tmp_path, monkeypatch)
        client.put("/api/config", json={"anthropic": {"api_key": "sk-ant-secret123"}})
        client.put("/api/config", json={"anthropic": {"api_key": "••••••••"}})
        saved = json.loads(cfgfile.read_text(encoding="utf-8"))
        assert saved["anthropic"]["api_key"] == "sk-ant-secret123"


# ── DB: ebay_listings + listing_templates ────────────────────────────────────

DRAFT = {
    "sku": "MM-TCG-0001",
    "title": "Pokemon TCG Mega Evolution Booster Box - Sealed",
    "description": "<p>Factory sealed.</p>",
    "condition": "NEW",
    "category_id": "183454",
    "price": 250.0,
    "quantity": 2,
    "aspects": {"Game": "Pokémon TCG", "Language": "English"},
    "image_urls": [],
}


def test_templates_seeded_on_init(db):
    templates = db.get_listing_templates()
    names = {t["name"] for t in templates}
    assert "TCG Sealed" in names
    assert "TCG Single" in names
    sealed = next(t for t in templates if t["name"] == "TCG Sealed")
    assert "Game" in sealed["aspects"]          # aspects come back as a dict
    assert sealed["condition"] == "NEW"


def test_listing_draft_crud_roundtrip(db):
    listing_id = db.save_listing(dict(DRAFT))
    row = db.get_listing(listing_id)
    assert row["sku"] == "MM-TCG-0001"
    assert row["status"] == "draft"
    assert row["aspects"] == {"Game": "Pokémon TCG", "Language": "English"}
    assert row["image_urls"] == []

    db.save_listing({"id": listing_id, "price": 260.0,
                     "image_urls": ["https://i.ebayimg.com/1.jpg"]})
    row = db.get_listing(listing_id)
    assert row["price"] == 260.0
    assert row["image_urls"] == ["https://i.ebayimg.com/1.jpg"]
    assert row["title"] == DRAFT["title"]        # untouched fields survive updates

    assert len(db.get_listings()) == 1
    db.delete_listing(listing_id)
    assert db.get_listings() == []


def test_duplicate_sku_rejected(db):
    db.save_listing(dict(DRAFT))
    with pytest.raises(ValueError, match="SKU"):
        db.save_listing(dict(DRAFT))


def test_mark_listing_published_and_error(db):
    listing_id = db.save_listing(dict(DRAFT))
    db.mark_listing_published(listing_id, offer_id="offer-1", listing_id_ebay="110123456")
    row = db.get_listing(listing_id)
    assert row["status"] == "published"
    assert row["offer_id"] == "offer-1"
    assert row["ebay_listing_id"] == "110123456"

    db.mark_listing_error(listing_id, "25002: A user error has occurred (duplicate SKU)")
    row = db.get_listing(listing_id)
    assert row["status"] == "error"
    assert "duplicate SKU" in row["error"]
