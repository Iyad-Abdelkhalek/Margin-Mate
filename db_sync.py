"""Move the ledger between machines by syncing the database FILE.

Margin Mate keeps everything in one SQLite file. Two machines can share it, but
not the way a server-backed app would: pointing the app at a cloud database was
measured at 0.8-2.7 seconds per write from Australia, because every write is a
network round trip and the nearest region is Tokyo. Copying the whole file is
one transfer of ~250 KB per session instead, and in between the app runs at
full local speed.

The transport is Supabase Storage: one object holding the database, one holding
a marker saying which machine wrote it and what it hashed to. A local folder
backend is kept as well — a network share or a USB stick works the same way —
but Supabase is the default because it reaches both machines from anywhere.

The live database deliberately never lives inside the transport. A cloud drive
syncing a file while SQLite has it open is how databases get corrupted; copying
it in and out at known-safe moments is not.

Two machines editing the same ledger is the real hazard, so every operation is
guarded: the fingerprint both machines last agreed on is recorded, and if both
sides have moved since then that's a conflict — nothing is overwritten silently.
"""
import hashlib
import json
import os
import platform
import shutil
import time

STATE_FILE = ".sync_state.json"      # local, per machine — never uploaded
REMOTE_DB = "orders.db"
REMOTE_MARKER = "marginmate-sync.json"
BACKUP_KEEP = 5
TIMEOUT = 60


def machine_name() -> str:
    return platform.node() or "unknown-machine"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256(path) -> str | None:
    if not path or not os.path.exists(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Transports ───────────────────────────────────────────────────────────────
# Each one only has to move bytes and a small JSON marker; all the conflict
# logic below is shared, so a new backend can't get the safety rules wrong.

class SyncError(Exception):
    """The transport failed — network, auth, or a missing bucket."""


def project_url(url):
    """https://<ref>.supabase.co, whatever was pasted.

    Supabase's dashboard hands out the project address with a path on it --
    the Data API's ends in /rest/v1 -- and storage lives at /storage/v1 beside
    it, not under it, so anything after the host is dropped.
    """
    from urllib.parse import urlparse
    u = urlparse((url or "").strip())
    if not u.scheme or not u.netloc:
        return (url or "").strip().rstrip("/")
    return f"{u.scheme}://{u.netloc}"


class SupabaseStorage:
    """Supabase Storage over its REST API.

    Uses the service_role key: this is a desktop app the user controls, and the
    anon key would need bucket policies opened up to write.
    """

    def __init__(self, url, key, bucket, prefix=""):
        self.base = project_url(url)
        self.key = key
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.label = f"Supabase Storage ({bucket})"

    def _url(self, name):
        path = f"{self.prefix}/{name}" if self.prefix else name
        return f"{self.base}/storage/v1/object/{self.bucket}/{path}"

    def _headers(self, **extra):
        h = {"apikey": self.key}
        # The legacy service_role key is a JWT and goes in Authorization too.
        # Supabase's newer secret keys (sb_secret_...) aren't JWTs: they go in
        # `apikey` alone and Supabase turns them into one itself.
        if not self.key.startswith("sb_"):
            h["Authorization"] = f"Bearer {self.key}"
        h.update(extra)
        return h

    def _request(self, method, name, **kw):
        # curl_cffi, as the rest of the app uses: `requests` was never a
        # dependency, so on a fresh install this failed before reaching Supabase.
        try:
            from curl_cffi import requests as creq
            return creq.request(method, self._url(name), timeout=TIMEOUT, **kw)
        except Exception as e:                  # noqa: BLE001 - surfaced, not hidden
            raise SyncError(f"Couldn't reach Supabase: {e}") from e

    def download(self, name) -> bytes | None:
        r = self._request("GET", name, headers=self._headers())
        # A missing bucket answers much like a missing file; only the message
        # tells them apart, and treating it as "nothing uploaded yet" hid a
        # misspelt bucket name until the first push failed.
        if "bucket not found" in r.text.lower():
            raise SyncError(f"Bucket '{self.bucket}' not found — check the name in Supabase Storage.")
        if r.status_code == 404:
            return None
        if r.status_code == 400 and "not_found" in r.text.lower():
            return None
        if not 200 <= r.status_code < 300:
            raise SyncError(self._explain(r))
        return r.content

    def upload(self, name, data: bytes):
        r = self._request("POST", name, headers=self._headers(
            **{"Content-Type": "application/octet-stream", "x-upsert": "true"}), data=data)
        if not 200 <= r.status_code < 300:
            raise SyncError(self._explain(r))

    def _explain(self, r) -> str:
        """Turn the common failures into something actionable."""
        if r.status_code in (401, 403):
            return ("Supabase rejected the key — use the service_role key or a secret "
                    "key (sb_secret_…), not the anon/publishable one, and check it's current.")
        if r.status_code == 404 or "bucket not found" in r.text.lower():
            return f"Bucket '{self.bucket}' not found — check the name in Supabase Storage."
        if r.status_code in (503, 502, 504):
            return ("Supabase isn't responding — a free project pauses after 7 days "
                    "idle; resume it in the dashboard.")
        return f"Supabase returned {r.status_code}: {r.text[:200]}"


class LocalFolder:
    """A directory — network share, USB stick, or a cloud-drive folder."""

    def __init__(self, folder):
        self.folder = folder
        self.label = folder

    def _path(self, name):
        return os.path.join(self.folder, name)

    def download(self, name) -> bytes | None:
        try:
            with open(self._path(name), "rb") as f:
                return f.read()
        except OSError:
            return None

    def upload(self, name, data: bytes):
        os.makedirs(self.folder, exist_ok=True)
        # Write beside the target and move into place: a cloud drive uploading a
        # half-written database would hand the other machine a corrupt file.
        tmp = self._path(name) + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, self._path(name))


def get_backend(cfg=None):
    """The configured transport, or None when sync is switched off."""
    sync = (cfg or {}).get("sync") or {}
    if sync.get("folder"):
        return LocalFolder(sync["folder"])
    url = sync.get("supabase_url") or ""
    key = sync.get("supabase_key") or ""
    bucket = sync.get("bucket") or "marginmate"
    if url and key:
        return SupabaseStorage(url, key, bucket, sync.get("prefix", ""))
    return None


# ── Local bookkeeping ────────────────────────────────────────────────────────

def _state_path(data_dir) -> str:
    return os.path.join(data_dir, STATE_FILE)


def _read_state(data_dir) -> dict:
    try:
        with open(_state_path(data_dir), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_state(data_dir, **kw):
    state = _read_state(data_dir)
    state.update(kw)
    with open(_state_path(data_dir), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def _backup(db_path) -> str | None:
    """Keep a rolling copy before anything overwrites the local database."""
    if not os.path.exists(db_path):
        return None
    d = os.path.join(os.path.dirname(db_path), "sync-backups")
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, f"orders-{time.strftime('%Y%m%d-%H%M%S')}.db")
    shutil.copy2(db_path, dest)
    old = sorted(f for f in os.listdir(d) if f.endswith(".db"))
    for f in old[:-BACKUP_KEEP]:
        try:
            os.remove(os.path.join(d, f))
        except OSError:
            pass
    return dest


# ── The safety logic, shared by every transport ──────────────────────────────

def status(db_path, cfg=None) -> dict:
    """What each side holds, and whether it's safe to move data either way.

    `agreed` is the fingerprint both machines last shared. Anything differing
    from it has changed since; if BOTH have, neither copy contains the other's
    work and a plain copy would destroy some of it.
    """
    backend = get_backend(cfg)
    data_dir = os.path.dirname(db_path) or "."
    agreed = _read_state(data_dir).get("agreed_hash")
    local_hash = _sha256(db_path)

    out = {
        "configured": backend is not None,
        "target": backend.label if backend else None,
        "machine": machine_name(),
        "local_hash": local_hash,
        "local_size": os.path.getsize(db_path) if os.path.exists(db_path) else 0,
        "last_sync": _read_state(data_dir).get("last_sync"),
        "remote_exists": False, "remote_hash": None, "holder": None,
        # Never synced here means there is no baseline to compare against, so
        # the local copy is UNKNOWN rather than "changed". Calling it changed
        # made a brand-new machine's very first pull look like a conflict.
        "never_synced": agreed is None,
        "local_changed": bool(agreed and local_hash and local_hash != agreed),
        "remote_changed": False, "conflict": False, "up_to_date": False,
        "error": None,
    }
    if not backend:
        return out

    try:
        raw = backend.download(REMOTE_MARKER)
    except SyncError as e:
        out["error"] = str(e)
        return out
    if not raw:
        return out

    try:
        marker = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        marker = {}
    remote_hash = marker.get("hash")
    out.update({
        "remote_exists": True,
        "remote_hash": remote_hash,
        "remote_size": marker.get("size"),
        "holder": marker.get("machine"),
        "remote_pushed_at": marker.get("pushed_at"),
        "remote_changed": bool(remote_hash and remote_hash != agreed),
    })
    if out["never_synced"]:
        out["remote_changed"] = True     # unseen from here, whatever it holds
    out["conflict"] = out["local_changed"] and out["remote_changed"] \
        and local_hash != remote_hash
    out["up_to_date"] = bool(local_hash and local_hash == remote_hash)
    return out


def pull(db_path, cfg=None, force=False) -> dict:
    """Bring the shared copy down onto this machine.

    Overwriting the local database is the destructive direction, so this
    refuses on a conflict unless forced, and always takes a backup first.
    """
    backend = get_backend(cfg)
    if not backend:
        return {"ok": False, "reason": "Sync isn't configured"}
    st = status(db_path, cfg)
    if st["error"]:
        return {"ok": False, "reason": st["error"]}
    if not st["remote_exists"]:
        return {"ok": False, "reason": "Nothing uploaded yet — push from the machine that has the data"}
    data_dir = os.path.dirname(db_path) or "."
    if st["up_to_date"]:
        _write_state(data_dir, agreed_hash=st["remote_hash"],
                     last_sync=time.strftime("%Y-%m-%d %H:%M:%S"))
        return {"ok": True, "changed": False, "reason": "Already up to date"}
    if st["conflict"] and not force:
        return {"ok": False, "conflict": True,
                "reason": (f"Both copies changed since the last sync — this machine and "
                           f"{st['holder'] or 'the other one'} have each been edited. "
                           f"Pulling would discard this machine's changes.")}
    # Only this machine changed: not a conflict, but the shared copy is the
    # OLDER one, and pulling it would throw away work that was never sent --
    # what launching after a close that didn't push used to do.
    if st["local_changed"] and not st["remote_changed"] and not force:
        return {"ok": False, "unsent": True,
                "reason": ("This machine has changes that were never sent, and the shared "
                           "copy hasn't moved since. Push them instead of pulling.")}

    try:
        data = backend.download(REMOTE_DB)
    except SyncError as e:
        return {"ok": False, "reason": str(e)}
    if not data:
        return {"ok": False, "reason": "The shared database is missing or empty"}
    got = _sha256_bytes(data)
    if st["remote_hash"] and got != st["remote_hash"]:
        return {"ok": False,
                "reason": "The download didn't match its checksum — nothing was changed"}

    backup = _backup(db_path)
    tmp = db_path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, db_path)
    _write_state(data_dir, agreed_hash=got, last_sync=time.strftime("%Y-%m-%d %H:%M:%S"))
    return {"ok": True, "changed": True, "backup": backup, "from": st["holder"],
            "reason": f"Pulled {len(data) // 1024} KB from {st['holder'] or 'the shared copy'}"}


def _read_settled(db_path) -> bytes:
    """The database's bytes with no write half-done.

    Pushes now also happen while the app is open, and a copy taken mid-write
    would be a broken database on the other machine. Holding SQLite's write
    lock waits out any write in progress and keeps new ones off for the read.
    Best effort: a file SQLite can't open is read as it is.
    """
    import sqlite3
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=15)
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        conn = None
    try:
        with open(db_path, "rb") as f:
            return f.read()
    finally:
        if conn is not None:
            conn.rollback()
            conn.close()


def auto_sync(db_path, cfg=None, allow_pull=True) -> dict:
    """The hands-off step, run on a timer and when the app closes.

    Moves data only when exactly one side has changed: this machine's edits go
    up, the other machine's come down. Anything that needs a decision -- both
    changed, or a machine that has never synced -- is left for the buttons,
    which explain it. `allow_pull=False` for closing, which must only push.
    """
    if get_backend(cfg) is None:
        return {"ok": True, "action": None, "reason": "Sync isn't configured"}
    st = status(db_path, cfg)
    if st["error"]:
        return {"ok": False, "action": None, "reason": st["error"]}
    if st["never_synced"] or st["conflict"] or st["up_to_date"]:
        return {"ok": not st["conflict"], "action": None, "conflict": st["conflict"],
                "reason": "needs a first sync" if st["never_synced"] else
                          "both changed" if st["conflict"] else "up to date"}
    if st["local_changed"] and not st["remote_changed"]:
        return {**push(db_path, cfg), "action": "push"}
    if st["remote_changed"] and not st["local_changed"] and allow_pull:
        return {**pull(db_path, cfg), "action": "pull"}
    return {"ok": True, "action": None, "reason": "nothing to do"}


def push(db_path, cfg=None, force=False) -> dict:
    """Send this machine's database up as the shared copy."""
    backend = get_backend(cfg)
    if not backend:
        return {"ok": False, "reason": "Sync isn't configured"}
    if not os.path.exists(db_path):
        return {"ok": False, "reason": "No local database to push"}
    st = status(db_path, cfg)
    if st["error"]:
        return {"ok": False, "reason": st["error"]}
    data_dir = os.path.dirname(db_path) or "."
    if st["up_to_date"]:
        _write_state(data_dir, agreed_hash=st["local_hash"],
                     last_sync=time.strftime("%Y-%m-%d %H:%M:%S"))
        return {"ok": True, "changed": False, "reason": "Already up to date"}
    if st["never_synced"] and st["remote_exists"] and not force:
        return {"ok": False, "conflict": True,
                "reason": (f"This machine has never synced, and {st['holder'] or 'another one'} "
                           f"already has a copy up there. Pull first, or force to replace it.")}
    if st["remote_changed"] and not force:
        return {"ok": False, "conflict": True,
                "reason": (f"{st['holder'] or 'The other machine'} pushed changes this one "
                           f"hasn't pulled. Pushing would overwrite them.")}

    data = _read_settled(db_path)
    marker = {"machine": machine_name(), "hash": _sha256_bytes(data),
              "size": len(data), "pushed_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        # Database first: a marker without its database would tell the other
        # machine to pull something that isn't there.
        backend.upload(REMOTE_DB, data)
        backend.upload(REMOTE_MARKER, json.dumps(marker, indent=2).encode("utf-8"))
    except SyncError as e:
        return {"ok": False, "reason": str(e)}

    _write_state(data_dir, agreed_hash=marker["hash"], last_sync=marker["pushed_at"])
    return {"ok": True, "changed": True,
            "reason": f"Pushed {len(data) // 1024} KB to {backend.label}"}
