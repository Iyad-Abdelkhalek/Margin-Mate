# Margin Mate — Cloud API (Phase 5)

FastAPI backend that makes orders, courier tracking, and the shared SKU→name cache
one source of truth for the web dashboard and a future mobile app. DB-agnostic:
SQLite for local dev, **Supabase Postgres** in production via one env var.

## Run locally
```bash
pip install -r cloud/requirements.txt
uvicorn cloud.main:app --reload
# → http://127.0.0.1:8000/docs   (Swagger)   ·   /redoc   ·   /openapi.json
```
Auth: send `X-API-Key: <MM_API_KEY>` (default `dev-key`; set `MM_API_KEY` in the env).

## Point at Supabase (production)
```bash
export DATABASE_URL="postgresql+psycopg://postgres:<pw>@<host>:5432/postgres"
export MM_API_KEY="<a real secret>"
uvicorn cloud.main:app
```
No code changes — same models, same routes. Never commit these; they live in `.env`.

## Endpoints
- `GET /health`
- `orders`: `GET /orders` (filters: `merchant`, `status`, `needs_attention`), `GET /orders/{id}`, `POST /orders`, `PATCH /orders/{id}`, `DELETE /orders/{id}`
- `tracking`: `GET /tracking` (timeline), `PUT /orders/{id}/tracking` (snapshot upsert; `delivered` advances the order)
- `product-cache`: `GET /product-cache`, `GET /product-cache/{retailer}/{sku}`, `POST /product-cache` (shared, grows organically)
- `listings`: `GET /listings` (filters `status`, `sku`), `GET/POST/PATCH/DELETE /listings/{id}` — eBay listing status
- `jobs`: `POST /jobs/tracking` (poll couriers → update snapshots), `POST /jobs/catalog-sync` (Kmart sitemap → shared cache). Reuse the proven `tracking_providers` / `kmart_catalog` modules.

## Data migration
`python -m cloud.importer path/to/orders.db` — idempotent one-way import of orders/items/tracking/cache/listings.

## Scope

Single-user personal backend. `X-API-Key` is the only credential; the dashboard
sends no `X-User-Id`, which the API reads as unscoped — per-user filtering
becomes a no-op and owner rights are granted (`auth.py`, `scoping.py`). The
per-user scoping machinery is left in place because it costs nothing at one
user, but there is no sign-in, no billing and no multi-tenant mode.

Leave `MM_REQUIRE_USER` unset or 0, or the API will reject the dashboard's calls.

**Do not host this publicly as-is** — it would need real auth first.
