# Margin Mate — Web Dashboard (Phase 5, increment 4)

Next.js (App Router) dashboard for the cloud API — orders, filters, and eBay
listing status, in the Money & Ink brand. The API key stays server-side (React
Server Components fetch from the API); the browser never sees it.

## Run
```bash
# 1. start the cloud API (from the repo root)
DATABASE_URL="sqlite:///./cloud/marginmate.db" MM_API_KEY="dev-key" \
  uvicorn cloud.main:app --port 8098

# 2. start the dashboard
cd web && npm install && npm run dev      # → http://localhost:3100
```
Config is `web/.env.local` (gitignored):
```
API_URL=http://127.0.0.1:8098
API_KEY=dev-key
```
Point at the deployed API by changing `API_URL` (and the real `API_KEY`).

## Pages
- `/` — dashboard: KPIs (total / open / delivered / needs-attention) + recent orders
- `/orders` — full list with filters: retailer, status, **needs attention** (shipped, no tracking)
- `/listings` — eBay listing status per SKU, filter by status

Server Components fetch live from the cloud API (`lib/api.js`); design lives in
`app/globals.css` (Money & Ink tokens: paper canvas, forest green, gold accent,
Fraunces serif headings, IBM Plex Mono figures).
