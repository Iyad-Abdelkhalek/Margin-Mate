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

## Endpoints (v1)
- `GET /health`
- `orders`: `GET /orders` (filters: `merchant`, `status`, `needs_attention`), `GET /orders/{id}`, `POST /orders`, `PATCH /orders/{id}`, `DELETE /orders/{id}`
- `tracking`: `GET /tracking` (timeline), `PUT /orders/{id}/tracking` (server job pushes snapshots; `delivered` advances the order)
- `product-cache`: `GET /product-cache`, `GET /product-cache/{retailer}/{sku}`, `POST /product-cache` (shared, grows organically from resolutions)

## Increment status
- **1 (done):** FastAPI + SQLAlchemy foundation, orders/tracking/product-cache API, API-key auth, OpenAPI docs. Local SQLite, Supabase-ready.
- **2 (next):** import existing SQLite data → Postgres; move email parsing + courier/Kmart tracking to run as server jobs writing here; eBay listings API.
- **3:** Supabase Auth/JWT (multi-tenant + row-level security), realtime (Supabase Realtime / SSE).
- **4:** Next.js web dashboard (order list + status, filters, needs-attention, eBay listing status) against this API.
