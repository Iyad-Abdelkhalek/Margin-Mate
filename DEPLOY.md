# Deploying Margin Mate

Two services: the **cloud API** (FastAPI → Fly.io, Sydney) and the **website**
(Next.js → Vercel). Both talk to the same **Supabase** Postgres. Secrets live in
each host's secret manager — never in the repo. All values are in your local
`.env.cloud` (gitignored).

## 0. One-time: create the Whop OAuth app
Whop dashboard → Developer → create an app → OAuth section:
- Add redirect URI: `https://YOUR_DOMAIN/api/auth/whop/callback`
  (and `http://localhost:3100/api/auth/whop/callback` for local testing)
- Copy **client id** (`app_…`) and **client secret** → into `.env.cloud`
  as `WHOP_OAUTH_CLIENT_ID` / `WHOP_OAUTH_CLIENT_SECRET`.

## 1. Cloud API → Fly.io
```
# once
fly launch --no-deploy         # pick app name margin-mate-api, region syd
# secrets (values from .env.cloud)
fly secrets set \
  DATABASE_URL="…supabase session pooler URI…" \
  MM_API_KEY="…" \
  MM_SECRET_KEY="…" \
  MM_REQUIRE_USER=1 \
  MM_ADMIN_WHOP_USER_ID="…your whop user id…" \
  WHOP_API_KEY="…" \
  WHOP_ACCESS_PASS_ID="prod_…" \
  EBAY_CONFIG='…json…' \
  IMAP_ACCOUNTS='…json…' \
  ANTHROPIC_API_KEY="sk-ant-…" \
  MM_AI_DAILY_LIMIT=25
fly deploy
```
Note the API URL (e.g. `https://margin-mate-api.fly.dev`).

## 2. Website → Vercel
Import the GitHub repo, set **Root Directory = `web`**. Environment variables:
```
API_URL                 = https://margin-mate-api.fly.dev
API_KEY                 = (same as MM_API_KEY above)
WEB_SESSION_SECRET      = (from .env.cloud)
WHOP_API_KEY            = (same)
WHOP_ACCESS_PASS_ID     = prod_…
WHOP_OAUTH_CLIENT_ID    = app_…
WHOP_OAUTH_CLIENT_SECRET= …
MM_ADMIN_WHOP_USER_ID   = …your whop user id…
APP_BASE_URL            = https://YOUR_DOMAIN
# do NOT set ALLOW_DEV_LOGIN in production
```
Deploy, then point your domain at Vercel.

## 3. First login
Sign in with Whop once. Your data (already migrated to Supabase) gets adopted to
your account automatically because `MM_ADMIN_WHOP_USER_ID` matches your Whop id.
If you don't know your Whop id yet, sign in once, check the `users` table in
Supabase for your `whop_user_id`, set it as `MM_ADMIN_WHOP_USER_ID` on both
hosts, redeploy, and sign in again — adoption runs then.

## 4. Whop webhook (optional, keeps status fresh)
Whop → Developer → Webhooks → `https://YOUR_DOMAIN/api/whop/webhook`
(membership.went_valid / went_invalid). Not required for launch — the login-time
membership check already gates access.
