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

Copying the whole file is **one ~1 MB transfer** instead.

## Setup

### 1. Supabase Storage bucket
In your Supabase project → **Storage** → **New bucket**, name it `marginmate`.
Private is fine — the app authenticates. (A free project pauses after a week
unused; resume it from the dashboard if it has.)

### 2. Connect each machine
Project → **Settings → API** gives the **Project URL** and the **`service_role`**
key (not `anon` — `anon` can't write without opening bucket policies).

In Margin Mate: **Settings → Sync between machines → Supabase connection**, paste
the URL and the key, bucket `marginmate`, **Save**. The key is stored in
`config.json` (gitignored) and never shown again on the page.

### 3. First sync
On the machine that has the real data (the Mac): **Push now**.
On the other: it pulls by itself when it opens; or press **Pull now**.

## Day to day

Nothing to press:
- **Opening** the app pulls the latest.
- **Closing** it pushes what you did.
- **While it's open** it checks every 10 minutes: your changes go up, or the
  other machine's come down — whichever side changed. A closed laptop lid
  doesn't close the app; it catches up when it wakes.
- Use **one machine at a time**. If both have been edited, nothing is moved
  automatically: the app warns on launch and **Settings → Sync** lets you choose.

## The Windows PC

1. Install **Python 3.13** from python.org — tick **Add python.exe to PATH**.
2. Get the code: install Git for Windows and `git clone` the repo, or download
   the repo as a ZIP from GitHub (you'll need to be signed in; it's private).
3. Copy `config.json` from the Mac into the same folder — your email logins,
   eBay keys and the sync connection come with it. Copy it by USB stick or a
   private drive, not by email or chat: it holds passwords.
4. Double-click **`start.bat`**. The first run sets itself up (a few minutes),
   then opens Margin Mate and pulls the ledger.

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

## Notes

- Python **3.13** on both (not 3.14 — some dependencies have no wheels for it).
- **EB Games sync runs on one machine.** It drives your signed-in Chrome over a
  debug port, so run it where that Chrome is; the results sync across.

## If Supabase stops responding

A free Supabase project **pauses after 7 days of inactivity**. The app will say
so rather than failing cryptically — resume it from the Supabase dashboard.
Regular use keeps it awake.
