"""ebay_listing payload mapping, publish flow, error mapping — mocked transport.
listing_ai description generation — mocked Anthropic client."""
import pytest

import ebay_listing as el
import listing_ai


LISTING = {
    "id": 1,
    "sku": "MM-TCG-0001",
    "title": "Pokemon TCG Mega Evolution Booster Box - Sealed",
    "description": "<p>Factory sealed.</p>",
    "condition": "NEW",
    "category_id": "183454",
    "price": 250.0,
    "quantity": 2,
    "currency": "AUD",
    "marketplace": "EBAY_AU",
    "image_urls": ["https://i.ebayimg.com/1.jpg"],
    "aspects": {"Game": "Pokémon TCG", "Language": "English", "Set": ""},
    "fulfillment_policy_id": "FP1",
    "payment_policy_id": "PP1",
    "return_policy_id": "RP1",
}


# ── Payload mapping ──────────────────────────────────────────────────────────

def test_inventory_item_payload_shape():
    payload = el.build_inventory_item(LISTING)
    assert payload["product"]["title"] == LISTING["title"]
    assert payload["product"]["imageUrls"] == ["https://i.ebayimg.com/1.jpg"]
    # eBay wants aspect values as lists of strings; empty aspects are dropped
    assert payload["product"]["aspects"] == {"Game": ["Pokémon TCG"], "Language": ["English"]}
    assert payload["condition"] == "NEW"
    assert payload["availability"]["shipToLocationAvailability"]["quantity"] == 2


def test_offer_payload_shape():
    payload = el.build_offer(LISTING, merchant_location_key="margin-mate-default")
    assert payload["sku"] == "MM-TCG-0001"
    assert payload["marketplaceId"] == "EBAY_AU"
    assert payload["format"] == "FIXED_PRICE"
    assert payload["availableQuantity"] == 2
    assert payload["categoryId"] == "183454"
    assert payload["pricingSummary"]["price"] == {"value": "250.00", "currency": "AUD"}
    assert payload["listingPolicies"] == {
        "fulfillmentPolicyId": "FP1", "paymentPolicyId": "PP1", "returnPolicyId": "RP1"}
    assert payload["merchantLocationKey"] == "margin-mate-default"
    assert payload["listingDescription"] == "<p>Factory sealed.</p>"


# ── Publish flow (mocked transport) ──────────────────────────────────────────

def test_publish_flow_creates_inventory_offer_and_publishes(monkeypatch):
    calls = []

    def fake_request(method, url, token, body=None):
        calls.append((method, url, body))
        if url.endswith("/offer"):
            return {"offerId": "offer-99"}
        if url.endswith("/publish"):
            return {"listingId": "110123456"}
        return {}

    monkeypatch.setattr(el, "_request", fake_request)
    result = el.publish_listing("tok", "production", LISTING, "margin-mate-default")
    assert result == {"offer_id": "offer-99", "listing_id": "110123456"}

    methods_urls = [(m, u.split("/sell/inventory/v1/")[-1]) for m, u, _ in calls]
    assert methods_urls[0] == ("PUT", "inventory_item/MM-TCG-0001")
    assert methods_urls[1] == ("POST", "offer")
    assert methods_urls[2] == ("POST", "offer/offer-99/publish")


def test_publish_flow_updates_existing_offer(monkeypatch):
    calls = []

    def fake_request(method, url, token, body=None):
        calls.append((method, url))
        if url.endswith("/publish"):
            return {"listingId": "110123456"}
        return {}

    monkeypatch.setattr(el, "_request", fake_request)
    listing = dict(LISTING, offer_id="offer-42")
    result = el.publish_listing("tok", "production", listing, "margin-mate-default")
    assert result["offer_id"] == "offer-42"
    assert ("PUT", el._urls("production")["inventory"] + "/offer/offer-42") in calls


def test_ebay_error_is_surfaced_with_id_and_message(monkeypatch):
    def fake_request(method, url, token, body=None):
        raise el.EbayListingError(25002, "A user error has occurred. SKU already exists.")

    monkeypatch.setattr(el, "_request", fake_request)
    with pytest.raises(el.EbayListingError) as exc:
        el.publish_listing("tok", "production", LISTING, "loc")
    assert exc.value.error_id == 25002
    assert "SKU already exists" in str(exc.value)


# ── Policies / taxonomy parsing (mocked transport) ───────────────────────────

def test_get_policies_flattens_the_three_policy_types(monkeypatch):
    def fake_request(method, url, token, body=None):
        if "fulfillment_policy" in url:
            return {"fulfillmentPolicies": [{"fulfillmentPolicyId": "F1", "name": "Standard Post"}]}
        if "payment_policy" in url:
            return {"paymentPolicies": [{"paymentPolicyId": "P1", "name": "Managed"}]}
        return {"returnPolicies": [{"returnPolicyId": "R1", "name": "30 days"}]}

    monkeypatch.setattr(el, "_request", fake_request)
    policies = el.get_policies("tok", "production", "EBAY_AU")
    assert policies["fulfillment"] == [{"id": "F1", "name": "Standard Post"}]
    assert policies["payment"] == [{"id": "P1", "name": "Managed"}]
    assert policies["return"] == [{"id": "R1", "name": "30 days"}]


def test_category_suggestions_parsed(monkeypatch):
    def fake_request(method, url, token, body=None):
        assert "category_tree/15" in url          # EBAY_AU tree
        return {"categorySuggestions": [
            {"category": {"categoryId": "183454", "categoryName": "CCG Sealed Booster Packs"},
             "categoryTreeNodeAncestors": [{"categoryName": "Collectible Card Games"}]},
        ]}

    monkeypatch.setattr(el, "_request", fake_request)
    suggestions = el.suggest_categories("tok", "production", "EBAY_AU", "pokemon booster box")
    assert suggestions == [{"id": "183454", "name": "CCG Sealed Booster Packs",
                            "path": "Collectible Card Games"}]


def test_best_category_returns_top_suggestion(monkeypatch):
    monkeypatch.setattr(el, "_request", lambda *a, **k: {"categorySuggestions": [
        {"category": {"categoryId": "183454", "categoryName": "CCG Sealed Booster Packs"},
         "categoryTreeNodeAncestors": [{"categoryName": "Collectible Card Games"}]},
        {"category": {"categoryId": "999", "categoryName": "Other"},
         "categoryTreeNodeAncestors": []},
    ]})
    top = el.best_category("tok", "production", "EBAY_AU", "pokemon booster box")
    assert top["id"] == "183454"
    assert top["name"] == "CCG Sealed Booster Packs"


def test_best_category_none_when_no_suggestions(monkeypatch):
    monkeypatch.setattr(el, "_request", lambda *a, **k: {"categorySuggestions": []})
    assert el.best_category("tok", "production", "EBAY_AU", "zzzz") is None


def test_get_item_aspects_parses_required_and_values(monkeypatch):
    def fake_request(method, url, token, body=None):
        assert "category_tree/15/get_item_aspects_for_category" in url
        assert "category_id=183454" in url
        return {"aspects": [
            {"localizedAspectName": "Game",
             "aspectConstraint": {"aspectRequired": True, "aspectUsage": "REQUIRED"},
             "aspectValues": [{"localizedValue": "Pokémon TCG"}, {"localizedValue": "Magic"}]},
            {"localizedAspectName": "Set",
             "aspectConstraint": {"aspectRequired": False, "aspectUsage": "RECOMMENDED"},
             "aspectValues": []},
            {"localizedAspectName": "California Prop 65 Warning",
             "aspectConstraint": {"aspectRequired": False, "aspectUsage": "OPTIONAL"},
             "aspectValues": []},
        ]}

    monkeypatch.setattr(el, "_request", fake_request)
    aspects = el.get_item_aspects("tok", "production", "EBAY_AU", "183454")
    game = next(a for a in aspects if a["name"] == "Game")
    assert game["required"] is True
    assert "Pokémon TCG" in game["values"]
    setspec = next(a for a in aspects if a["name"] == "Set")
    assert setspec["required"] is False and setspec["recommended"] is True


def test_oauth_scope_includes_inventory_and_account():
    import ebay_api
    assert "sell.inventory" in ebay_api._SCOPE
    assert "sell.account" in ebay_api._SCOPE
    assert "sell.fulfillment.readonly" in ebay_api._SCOPE


# ── AI description generation (mocked Anthropic client) ─────────────────────

class _FakeBlock:
    type = "text"
    text = "<p>Great sealed booster box!</p>"


class _FakeResponse:
    content = [_FakeBlock()]
    stop_reason = "end_turn"


class _FakeMessages:
    def __init__(self, log):
        self._log = log

    def create(self, **kwargs):
        self._log.append(kwargs)
        return _FakeResponse()


class _FakeClient:
    def __init__(self, log):
        self.messages = _FakeMessages(log)


def test_generate_description_uses_product_fields_and_images(monkeypatch, tmp_path):
    log = []
    monkeypatch.setattr(listing_ai, "_get_client", lambda api_key: _FakeClient(log))
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"\xff\xd8\xfffakejpegbytes")

    html = listing_ai.generate_description(
        {"title": "Pokemon TCG Booster Box", "condition": "NEW",
         "aspects": {"Game": "Pokémon TCG"}, "price": 250.0},
        image_paths=[str(img)],
        cfg={"anthropic": {"api_key": "sk-ant-x"}},
    )
    assert html == "<p>Great sealed booster box!</p>"
    (kwargs,) = log
    assert kwargs["model"] == "claude-opus-4-8"     # default model
    content = kwargs["messages"][0]["content"]
    image_blocks = [b for b in content if b.get("type") == "image"]
    assert len(image_blocks) == 1
    assert image_blocks[0]["source"]["type"] == "base64"
    assert image_blocks[0]["source"]["media_type"] == "image/jpeg"
    text_block = next(b for b in content if b.get("type") == "text")
    assert "Pokemon TCG Booster Box" in text_block["text"]


def test_generate_description_without_key_raises_clear_error():
    with pytest.raises(listing_ai.ListingAiError, match="API key"):
        listing_ai.generate_description({"title": "X"}, [], cfg={})


def test_image_block_supports_ebay_hosted_urls():
    # After upload, listing photos live on eBay Picture Services — pass as URL blocks
    block = listing_ai._image_block("https://i.ebayimg.com/eps/photo1.jpg")
    assert block == {"type": "image", "source": {"type": "url",
                                                 "url": "https://i.ebayimg.com/eps/photo1.jpg"}}
