# eBay Listing via API — Implementation Plan

**Goal:** Create, manage, and publish eBay listings entirely from Margin Mate: structured
product records → eBay Inventory/Offer API, with user-uploaded pictures hosted on eBay
Picture Services and optional AI-generated descriptions via the user's Claude API key.

**Date:** 2026-07-07 · **Branch:** continues on `phase-1-email-parsers` (rename at merge)

## Architecture

- `ebay_listing.py` — new module: eBay Sell API client (Inventory Item upsert, Offer
  create/update/publish/withdraw, Account policies, Taxonomy category suggestions,
  inventory location bootstrap, picture upload via Trading API `UploadSiteHostedPictures`
  with curl_cffi multipart). All HTTP behind one `_request()` seam → mockable in tests.
  Typed `EbayListingError` carrying eBay's error id + message; never silent.
- `listing_ai.py` — new module: `generate_description(product, image_paths, cfg)` using the
  official `anthropic` SDK (model default `claude-opus-4-8`, configurable), passing product
  fields + base64 photos; returns eBay-safe HTML. API key from `config.json["anthropic"]`.
- `database.py` — `ebay_listings` table (sku UNIQUE, title, description, condition,
  category_id, price, quantity, image_urls JSON, aspects JSON, policy ids, offer_id,
  listing_id, status draft/published/ended/error, error, marketplace) +
  `listing_templates` table (name, category_id, condition, aspects_json,
  description_template) with two seeded TCG templates. CRUD for both.
- `ebay_api.py` — OAuth scope expands to `sell.fulfillment.readonly sell.inventory
  sell.account.readonly` (user must reconnect once).
- `app.py` — routes: `/api/listings` CRUD; `<id>/images` (multipart → EPS upload);
  `<id>/generate-description`; `<id>/publish`; `<id>/end`; `/api/listings/bulk-publish`
  (per-item results report); `/api/listing-templates` CRUD; `/api/ebay/category-suggestions`;
  `/api/ebay/policies`; anthropic key masked in GET config, saved via PUT.
- Frontend — new "Listings" tab (drafts grid, editor with image dropzone + AI button +
  template picker + publish), via frontend-design skill. Separate task after backend.

## Task order (TDD throughout)

1. Deps + config: `anthropic` in requirements; anthropic block in config example; PUT/GET
   masking.
2. DB: tables, CRUD, template seeding.
3. `ebay_listing.py`: payload mapping + error mapping + policies/taxonomy/location/publish
   flows against a mocked transport; scope change in `ebay_api.py`.
4. `listing_ai.py`: description generation with mocked SDK client (incl. image blocks,
   missing-key and API-error paths).
5. `app.py` routes with modules mocked; bulk report shape `{succeeded: [...], failed:
   [{sku, error}]}`.
6. Frontend Listings tab + contract tests (frontend-design skill).
7. Live sandbox verification with real credentials, then production.

## Notes / risks

- Refresh tokens are scope-bound: after the scope change the stored token can't gain the
  new scopes — the UI must surface "Reconnect eBay" when a listing call returns
  insufficient-scope.
- Publishing requires seller business policies (fulfillment/payment/return) and an
  inventory location; module bootstraps a `margin-mate-default` location (postcode from
  config) and fetches policy ids for the picker.
- Category IDs are never hardcoded — Taxonomy suggestions (tree 15 = EBAY_AU) feed the
  template editor.
