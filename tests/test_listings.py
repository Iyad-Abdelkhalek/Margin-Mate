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


def test_build_listing_from_inventory_maps_impersonal_fields(db):
    inv_id = db.add_inventory_item({
        "product_name": "Pokemon TCG Mega Evolution Booster Box",
        "retailer": "Kmart", "quantity": 3, "cost_price": 40.0, "sale_price": 89.95,
    })
    inv = db.get_inventory_item(inv_id)
    draft = db.build_listing_from_inventory(inv)
    assert draft["title"] == "Pokemon TCG Mega Evolution Booster Box"
    assert draft["price"] == 89.95           # sale_price carries over
    assert draft["quantity"] == 3
    assert draft["condition"] == "NEW"
    assert draft["inventory_id"] == inv_id
    assert draft["sku"].startswith("MM-INV-")  # SKU generated when inventory has none
    # Category, aspects, photos, description stay empty — those need personalisation
    assert draft["category_id"] is None
    assert draft["aspects"] == {}


def test_get_listing_for_inventory_finds_open_draft_only(db):
    inv_id = db.add_inventory_item({"product_name": "X", "quantity": 1})
    lid = db.save_listing(db.build_listing_from_inventory(db.get_inventory_item(inv_id)))
    assert db.get_listing_for_inventory(inv_id)["id"] == lid
    db.mark_listing_published(lid, "o1", "110")
    # A published listing shouldn't be reused as an editable draft
    assert db.get_listing_for_inventory(inv_id) is None


def test_from_inventory_route_creates_then_reuses_draft(api):
    client, app_module, *_ = api
    import database as db
    inv_id = db.add_inventory_item({"product_name": "Sealed Box", "quantity": 2, "sale_price": 120})
    r1 = client.post(f"/api/listings/from-inventory/{inv_id}")
    assert r1.status_code == 201
    first = r1.get_json()
    assert first["listing"]["title"] == "Sealed Box"
    assert first["listing"]["inventory_id"] == inv_id
    # Second call returns the SAME draft, not a duplicate
    r2 = client.post(f"/api/listings/from-inventory/{inv_id}")
    assert r2.get_json()["listing"]["id"] == first["listing"]["id"]
    assert len(db.get_listings()) == 1


def test_from_inventory_autofills_category_and_aspects(api, monkeypatch):
    client, app_module, el, _ = api
    import database as db
    inv_id = db.add_inventory_item({"product_name": "Pokemon TCG Booster Box", "quantity": 1, "sale_price": 90})
    monkeypatch.setattr(app_module, "_ebay_cfg",
                        lambda: {"client_id": "x", "client_secret": "y",
                                 "environment": "production", "marketplace": "EBAY_AU"})
    monkeypatch.setattr(app_module, "_ensure_app_token", lambda ebay, force=False: "app-tok")
    monkeypatch.setattr(el, "best_category", lambda token, env, mkt, q: {"id": "183454", "name": "CCG Sealed"})
    monkeypatch.setattr(el, "get_item_aspects", lambda token, env, mkt, cid: [
        {"name": "Game", "required": True, "recommended": False, "values": ["Pokémon TCG"]},
        {"name": "Set", "required": False, "recommended": True, "values": []},
        {"name": "Prop 65", "required": False, "recommended": False, "values": []},  # dropped
    ])
    listing = client.post(f"/api/listings/from-inventory/{inv_id}").get_json()["listing"]
    assert listing["category_id"] == "183454"
    assert set(listing["aspects"].keys()) == {"Game", "Set"}   # required + recommended only


def test_from_inventory_autofill_degrades_when_ebay_unconfigured(api):
    client, *_ = api
    import database as db
    inv_id = db.add_inventory_item({"product_name": "Widget", "quantity": 1})
    listing = client.post(f"/api/listings/from-inventory/{inv_id}").get_json()["listing"]
    # No client_id in the fixture config → auto-fill skipped, draft still created
    assert listing["category_id"] is None
    assert listing["aspects"] == {}


def test_category_aspects_route(api, monkeypatch):
    client, app_module, el, _ = api
    monkeypatch.setattr(app_module, "_ensure_app_token", lambda ebay, force=False: "app-tok")
    monkeypatch.setattr(el, "get_item_aspects", lambda token, env, mkt, cid:
                        [{"name": "Game", "required": True, "recommended": False, "values": ["Pokémon TCG"]}])
    r = client.get("/api/ebay/category-aspects?category_id=183454")
    assert r.status_code == 200
    assert r.get_json()[0]["name"] == "Game"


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


# ── API routes (eBay + Claude mocked) ────────────────────────────────────────

@pytest.fixture
def api(db, tmp_path, monkeypatch):
    import app as app_module
    import ebay_listing as el
    cfgfile = tmp_path / "config.json"
    cfgfile.write_text(json.dumps({
        "imap": {"accounts": []}, "merchants": {},
        "ebay": {"environment": "sandbox", "access_token": "tok", "refresh_token": "r",
                 "marketplace": "EBAY_AU", "location_postcode": "3000"},
        "anthropic": {"api_key": "sk-ant-x"},
    }), encoding="utf-8")
    monkeypatch.setattr(app_module, "CONFIG_PATH", str(cfgfile))
    monkeypatch.setattr(app_module, "_ensure_ebay_token", lambda ebay: ebay)
    return app_module.app.test_client(), app_module, el, monkeypatch


def _post_draft(client):
    r = client.post("/api/listings", json=dict(DRAFT))
    assert r.status_code == 201
    return r.get_json()["id"]


def test_route_create_update_list_delete(api):
    client, *_ = api
    listing_id = _post_draft(client)
    assert client.get("/api/listings").get_json()[0]["sku"] == "MM-TCG-0001"
    r = client.put(f"/api/listings/{listing_id}", json={"price": 199.0})
    assert r.status_code == 200
    assert client.get("/api/listings").get_json()[0]["price"] == 199.0
    assert client.delete(f"/api/listings/{listing_id}").status_code == 200
    assert client.get("/api/listings").get_json() == []


def test_route_upload_image_appends_eps_url(api):
    import io
    client, app_module, el, monkeypatch = api
    listing_id = _post_draft(client)
    monkeypatch.setattr(el, "upload_picture",
                        lambda token, env, data, filename=None, marketplace=None:
                        "https://i.ebayimg.com/eps/photo1.jpg")
    r = client.post(f"/api/listings/{listing_id}/images",
                    data={"file": (io.BytesIO(b"\xff\xd8\xffjpeg"), "photo1.jpg")},
                    content_type="multipart/form-data")
    assert r.status_code == 200
    assert r.get_json()["image_urls"] == ["https://i.ebayimg.com/eps/photo1.jpg"]


def test_route_generate_description_saves_to_draft(api, db):
    client, app_module, el, monkeypatch = api
    import listing_ai
    listing_id = _post_draft(client)
    monkeypatch.setattr(listing_ai, "generate_description",
                        lambda product, image_paths, cfg: "<p>AI description</p>")
    r = client.post(f"/api/listings/{listing_id}/generate-description")
    assert r.status_code == 200
    assert r.get_json()["description"] == "<p>AI description</p>"
    assert db.get_listing(listing_id)["description"] == "<p>AI description</p>"


def test_route_publish_success(api, db):
    client, app_module, el, monkeypatch = api
    listing_id = _post_draft(client)
    monkeypatch.setattr(el, "ensure_location", lambda *a, **k: "margin-mate-default")
    monkeypatch.setattr(el, "publish_listing",
                        lambda token, env, listing, loc: {"offer_id": "o1", "listing_id": "110"})
    r = client.post(f"/api/listings/{listing_id}/publish")
    assert r.status_code == 200
    row = db.get_listing(listing_id)
    assert row["status"] == "published"
    assert row["ebay_listing_id"] == "110"


def test_route_publish_failure_records_error(api, db):
    client, app_module, el, monkeypatch = api
    listing_id = _post_draft(client)
    monkeypatch.setattr(el, "ensure_location", lambda *a, **k: "loc")

    def boom(*a, **k):
        raise el.EbayListingError(25002, "SKU already exists")
    monkeypatch.setattr(el, "publish_listing", boom)
    r = client.post(f"/api/listings/{listing_id}/publish")
    assert r.status_code == 502
    assert "SKU already exists" in r.get_json()["error"]
    assert db.get_listing(listing_id)["status"] == "error"


def test_route_bulk_publish_reports_per_item(api, db):
    client, app_module, el, monkeypatch = api
    id1 = _post_draft(client)
    r = client.post("/api/listings", json=dict(DRAFT, sku="MM-TCG-0002"))
    id2 = r.get_json()["id"]

    monkeypatch.setattr(el, "ensure_location", lambda *a, **k: "loc")

    def selective(token, env, listing, loc):
        if listing["sku"] == "MM-TCG-0002":
            raise el.EbayListingError(21919188, "Policy violation")
        return {"offer_id": "o1", "listing_id": "110"}
    monkeypatch.setattr(el, "publish_listing", selective)

    r = client.post("/api/listings/bulk-publish", json={"ids": [id1, id2]})
    report = r.get_json()
    assert [s["sku"] for s in report["succeeded"]] == ["MM-TCG-0001"]
    assert report["failed"][0]["sku"] == "MM-TCG-0002"
    assert "Policy violation" in report["failed"][0]["error"]


def test_route_end_listing(api, db):
    client, app_module, el, monkeypatch = api
    listing_id = _post_draft(client)
    db.mark_listing_published(listing_id, "o1", "110")
    monkeypatch.setattr(el, "end_listing", lambda token, env, offer_id: None)
    r = client.post(f"/api/listings/{listing_id}/end")
    assert r.status_code == 200
    assert db.get_listing(listing_id)["status"] == "ended"


def test_route_templates_and_category_suggestions(api):
    client, app_module, el, monkeypatch = api
    templates = client.get("/api/listing-templates").get_json()
    assert {t["name"] for t in templates} >= {"TCG Sealed", "TCG Single"}

    monkeypatch.setattr(app_module, "_ensure_app_token", lambda ebay, force=False: "app-tok")
    monkeypatch.setattr(el, "suggest_categories",
                        lambda token, env, mkt, q: [{"id": "183454", "name": "Sealed", "path": "CCG"}])
    r = client.get("/api/ebay/category-suggestions?q=pokemon")
    assert r.get_json()[0]["id"] == "183454"
