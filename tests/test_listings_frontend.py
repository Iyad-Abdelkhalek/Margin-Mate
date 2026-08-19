"""Contract tests: Listings tab markup + JS wiring + Settings AI card."""
import pathlib

ROOT = pathlib.Path(__file__).parent.parent
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")


def test_listings_tab_markup_present():
    assert 'id="tab-listings"' in HTML
    assert 'data-tab="listings"' in HTML             # nav item
    assert 'id="listings-grid"' in HTML
    assert 'id="lst-pills"' in HTML                  # status filter pills


def test_listings_controller_present():
    for fn in ("loadListings", "openListingModal", "saveListingDraft",
               "publishListing", "bulkPublishDrafts", "endListing",
               "generateListingDescription", "deleteListing"):
        assert fn in JS, fn
    assert '"/api/listings"' in JS or "'/api/listings'" in JS
    assert "listing-templates" in JS
    assert "category-suggestions" in JS


def test_switchtab_wires_listings():
    assert 'name === "listings"' in JS


def test_image_upload_uses_multipart():
    assert "FormData" in JS
    assert "/images" in JS


def test_settings_ai_card_present():
    assert 'id="anth-api-key"' in HTML
    assert "saveAnthropicSettings" in JS


def test_inventory_to_listing_wiring():
    # Inventory card gets a "List on eBay" action + controller fn hitting the route
    assert "listFromInventory" in JS
    assert "/api/listings/from-inventory/" in JS


def test_listing_editor_has_price_check():
    # Price-gauging button inside the listing editor reuses the research slide-over
    assert "checkListingPrice" in JS
    assert "openEbayResearchQuery" in JS


def test_category_pick_loads_item_specifics():
    # Picking a category pulls that category's item specifics into the editor
    assert "loadCategoryAspects" in JS
    assert "category-aspects" in JS


def test_listing_card_styles_exist():
    assert ".listing-card" in CSS
    assert ".lst-dropzone" in CSS
