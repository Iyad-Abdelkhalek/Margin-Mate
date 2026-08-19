# Deploying Margin Mate — the free stack

Three pieces, all on free tiers: the **database** (Supabase), the **cloud API**
(FastAPI → Koyeb) and the **website** (Next.js → Netlify). Secrets live in each
host's own secret manager, never in the repo — the values are in your local
`.env.cloud`, which is gitignored.

| Piece | Host | Free tier | The catch |
|---|---|---|---|
| Postgres | Supabase | 500 MB, 2 active projects | **pauses after 7 days idle** |
| API (FastAPI) | Koyeb | 1 instance, 512 MB, 0.1 vCPU, no card | scales to zero after 1h → cold start |
| Web (Next.js) | Netlify | 100 GB bandwidth, 300 build min | SSR is less optimised than Vercel |

## Why not Fly.io and Vercel

The earlier plan used both. Neither is free any more for this:

- **Fly.io removed its free tier.** New accounts get $5 of trial credit; after
  that the smallest always-on machine is about **$1.94/month**.
- **Vercel's Hobby plan is "restricted to non-commercial personal use only."**
  Their definition of commercial includes *advertising the sale of a product or
  service* and *any method of requesting or processing payment from visitors* —
  and the landing page carries live Whop checkout links at $9.99/month. Netlify
  permits commercial use on its free plan, so it's the safer home for this.

Koyeb's free instance likewise **allows commercial use** and needs no card,
which matters if you ever do sell access.

`fly.toml` is kept in the repo for reference only — deploying with it now costs
money.

---

## 0. One-time: the Whop OAuth app
Whop dashboard → Developer → your app → OAuth:
- Redirect URI: `https://YOUR_SITE/api/auth/whop/callback`
  (plus `http://localhost:3100/api/auth/whop/callback` for local testing)
- Copy the **client id** (`app_…`) and **client secret** into `.env.cloud` as
  `WHOP_OAUTH_CLIENT_ID` / `WHOP_OAUTH_CLIENT_SECRET`.

## 1. Database — Supabase
Already provisioned, with the schema and your data. Nothing to do beyond
grabbing the **session pooler** connection URI from
Project → Settings → Database, for `DATABASE_URL` below.

## 2. API — Koyeb

Create the account yourself at koyeb.com, then generate an API token
(Control Panel → Settings → API). Install the CLI and log in:

```bash
# macOS/Linux
curl -fsSL https://raw.githubusercontent.com/koyeb/koyeb-cli/master/install.sh | sh
koyeb init            # paste the API token
```

Deploying straight from this directory avoids needing the GitHub repo to be
reachable:

```bash
koyeb deploy . margin-mate-api \
  --instance-type free \
  --regions was \
  --ports 8000:http \
  --routes /:8000 \
  --checks 8000:http:/health
```

Then set the secrets (values from `.env.cloud`):

```bash
koyeb service update margin-mate-api/margin-mate-api \
  --env DATABASE_URL="…supabase session pooler URI…" \
  --env MM_API_KEY="…" \
  --env MM_SECRET_KEY="…" \
  --env MM_REQUIRE_USER=1 \
  --env MM_ADMIN_WHOP_USER_ID="user_XXXXXXXXXXXXX" \
  --env WHOP_API_KEY="…" \
  --env WHOP_ACCESS_PASS_ID="prod_…" \
  --env EBAY_CONFIG='…json…' \
  --env IMAP_ACCOUNTS='…json…' \
  --env ANTHROPIC_API_KEY="sk-ant-…" \
  --env MM_AI_DAILY_LIMIT=25
```

Note the URL it gives you, e.g. `https://margin-mate-api-you.koyeb.app`.

> The free instance has one region choice and scales to zero after an hour
> idle, so the first request after a quiet spell takes a few seconds. There is
> no Sydney free region, so expect a little more latency than the old Fly plan
> would have had.

## 3. Website — Netlify

Create the account yourself, then:

- **New site → import from Git**, or `netlify deploy` from `web/`
- **Base directory:** `web`
- **Build command:** `npm run build`
- Install the Next.js runtime plugin when Netlify offers it

Environment variables:

```
API_URL                  = https://margin-mate-api-you.koyeb.app
API_KEY                  = (same as MM_API_KEY)
WEB_SESSION_SECRET       = (from .env.cloud)
WHOP_API_KEY             = (same)
WHOP_ACCESS_PASS_ID      = prod_…
WHOP_OAUTH_CLIENT_ID     = app_…
WHOP_OAUTH_CLIENT_SECRET = …
MM_ADMIN_WHOP_USER_ID    = user_XXXXXXXXXXXXX
APP_BASE_URL             = https://YOUR_SITE
# do NOT set ALLOW_DEV_LOGIN in production
```

Then put the real site URL into the Whop redirect URI from step 0.

## 4. Stop it going to sleep

`.github/workflows/keepalive.yml` pings `/health/db` every three days, which is
what keeps **Supabase** from pausing — a plain `/health` ping wouldn't, because
it never opens a database connection. Add an `API_URL` secret to the repo
(Settings → Secrets and variables → Actions) pointing at the Koyeb URL.

Needs the repo pushed to GitHub to run at all.

## 5. First login

Sign in with Whop once. Your existing Supabase data is adopted to your account
automatically because `MM_ADMIN_WHOP_USER_ID` matches your Whop id.

## What stays on the Windows desktop

- **EB Games pre-order sync.** It drives your own signed-in Chrome over a debug
  port; a server has no browser and no session, so this can't move. Run it on
  the PC and the results sync through the shared database.
- The email half of ingestion **is** in the cloud (`/jobs/email`), so orders
  still arrive without the desktop app running.
