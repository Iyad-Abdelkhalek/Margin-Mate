# Using Margin Mate on two machines

One ledger, two computers. The database is a single SQLite file; the app copies
it up when you finish and down when you start, so in between everything runs at
full local speed.

## Why not a cloud database

Measured, not assumed: pointing the app at a hosted SQLite database (Turso) took
**0.8–2.7 seconds per write** from Australia, because every write is a network
round trip and the nearest region is Tokyo (165ms). Batching didn't help —
explicit transactions and `executemany` were no faster. Importing a day of
orders would have taken minutes.

Copying the whole file is **one 240 KB transfer per session** instead.

## Setup

### 1. Supabase Storage bucket
In your Supabase project → **Storage** → **New bucket**, name it `marginmate`.
Private is fine — the app authenticates.

### 2. The key
Project → **Settings → API** → copy the **`service_role`** key (not `anon` —
`anon` can't write without opening bucket policies).

Put it in `config.json` (gitignored, same as your other credentials):

```json
"sync": {
  "supabase_url": "https://xxxxxxxxxxxxxxxxxxxx.supabase.co",
  "supabase_key": "eyJ…service_role key…",
  "bucket": "marginmate"
}
```

### 3. First run
On the PC (the machine that has the real data): **Settings → Sync → Push**.
On the Mac: launch it once, then **Pull**.

## Day to day

- The app **pulls automatically on launch**.
- **Push before you walk away.** Settings → Sync → Push.
- Only have it open on one machine at a time.

If you forget, nothing is lost silently — see below.

## When it refuses

| Situation | What happens |
|---|---|
| The other machine pushed changes you haven't pulled | Push is refused |
| Both machines edited since the last sync | Pull is refused — a conflict |
| A brand-new machine tries to push first | Refused, so an empty install can't replace the real ledger |
| A download doesn't match its checksum | Rejected, local file untouched |

Every refusal offers an override. Forcing is safe to reconsider: the local
database is copied to `sync-backups/` before anything overwrites it, and the
last 5 are kept.

## The Mac

- Install **Python 3.13** (not 3.14 — some dependencies have no wheels for it).
- `chmod +x start.command`, then double-click it. First run builds a virtualenv.
- **EB Games sync stays on the PC.** It drives your signed-in Chrome over a
  debug port, so it can't run from the Mac's copy. Sync afterwards and the
  results come across.

## If Supabase stops responding

A free Supabase project **pauses after 7 days of inactivity**. The app will say
so rather than failing cryptically — resume it from the Supabase dashboard.
Regular use keeps it awake.
