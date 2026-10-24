"""Syncing the ledger file between two machines.

The dangerous operation is overwriting one machine's database with the other's,
so nearly everything here is about refusing to do that when it would lose work.
A cloud database was measured at 0.8-2.7s per write from Australia (the nearest
Turso region is Tokyo), which is why this copies the file instead.
"""
import json
import os

import pytest

import db_sync


class FakeRemote:
    """Stands in for Supabase Storage — the same interface, in memory."""
    label = "fake-remote"

    def __init__(self):
        self.store = {}
        self.uploads = 0

    def download(self, name):
        return self.store.get(name)

    def upload(self, name, data):
        self.uploads += 1
        self.store[name] = data


@pytest.fixture
def two_machines(tmp_path, monkeypatch):
    remote = FakeRemote()
    monkeypatch.setattr(db_sync, "get_backend", lambda cfg=None: remote)
    pc, mac = tmp_path / "pc", tmp_path / "mac"
    pc.mkdir(); mac.mkdir()
    return remote, str(pc / "orders.db"), str(mac / "orders.db")


def _write(path, content: bytes):
    with open(path, "wb") as f:
        f.write(content)


def _read(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


# ── the happy path ───────────────────────────────────────────────────────────

def test_a_push_then_a_pull_moves_the_ledger(two_machines):
    _, pc, mac = two_machines
    _write(pc, b"LEDGER v1")
    assert db_sync.push(pc)["ok"]
    assert db_sync.pull(mac)["ok"]
    assert _read(mac) == b"LEDGER v1"


def test_syncing_twice_does_nothing_the_second_time(two_machines):
    _, pc, _mac = two_machines
    _write(pc, b"LEDGER")
    db_sync.push(pc)
    again = db_sync.push(pc)
    assert again["ok"] and again["changed"] is False


def test_the_marker_records_which_machine_pushed(two_machines):
    remote, pc, _ = two_machines
    _write(pc, b"LEDGER")
    db_sync.push(pc)
    marker = json.loads(remote.store[db_sync.REMOTE_MARKER])
    assert marker["machine"] == db_sync.machine_name()
    assert marker["size"] == len(b"LEDGER")


# ── refusing to destroy work ─────────────────────────────────────────────────

def test_both_machines_edited_is_a_conflict_not_a_silent_overwrite(two_machines):
    _, pc, mac = two_machines
    _write(pc, b"SHARED")
    db_sync.push(pc)
    db_sync.pull(mac)

    _write(pc, b"PC EDIT")
    _write(mac, b"MAC EDIT")
    db_sync.push(mac)

    r = db_sync.pull(pc)
    assert not r["ok"] and r["conflict"]
    assert _read(pc) == b"PC EDIT", "the local database must be left alone"


def test_pushing_over_someone_elses_newer_copy_is_refused(two_machines):
    _, pc, mac = two_machines
    _write(pc, b"SHARED")
    db_sync.push(pc)
    db_sync.pull(mac)

    _write(mac, b"MAC EDIT")
    db_sync.push(mac)
    _write(pc, b"PC EDIT")

    r = db_sync.push(pc)
    assert not r["ok"] and r["conflict"]


def test_a_conflict_can_be_overridden_and_the_loser_is_backed_up(two_machines):
    _, pc, mac = two_machines
    _write(pc, b"SHARED"); db_sync.push(pc); db_sync.pull(mac)
    _write(pc, b"PC EDIT"); _write(mac, b"MAC EDIT"); db_sync.push(mac)

    r = db_sync.pull(pc, force=True)
    assert r["ok"] and _read(pc) == b"MAC EDIT"
    assert r["backup"] and os.path.exists(r["backup"])
    assert _read(r["backup"]) == b"PC EDIT", "the discarded version must be recoverable"


# ── first run on a new machine ───────────────────────────────────────────────

def test_a_brand_new_machine_can_pull_without_a_false_conflict(two_machines):
    """The app creates an empty database on first launch, so the Mac always has
    a local file before its first pull. Treating that as 'changed' made the
    very first sync look like a conflict."""
    _, pc, mac = two_machines
    _write(pc, b"REAL LEDGER"); db_sync.push(pc)
    _write(mac, b"EMPTY STARTER")

    r = db_sync.pull(mac)
    assert r["ok"] and _read(mac) == b"REAL LEDGER"


def test_a_brand_new_machine_cannot_push_over_the_real_ledger(two_machines):
    """The mirror of the above: a fresh install pushing first would replace a
    real ledger with an empty one."""
    _, pc, mac = two_machines
    _write(pc, b"REAL LEDGER"); db_sync.push(pc)
    _write(mac, b"EMPTY STARTER")

    r = db_sync.push(mac)
    assert not r["ok"] and r["conflict"]
    assert "never synced" in r["reason"]


# ── integrity ────────────────────────────────────────────────────────────────

def test_a_download_that_does_not_match_its_checksum_is_rejected(two_machines):
    remote, pc, mac = two_machines
    _write(pc, b"GOOD LEDGER"); db_sync.push(pc)
    _write(mac, b"OLD"); db_sync.pull(mac)
    _write(pc, b"NEWER"); db_sync.push(pc)

    remote.store[db_sync.REMOTE_DB] = b"CORRUPTED IN TRANSIT"
    r = db_sync.pull(mac)
    assert not r["ok"] and "checksum" in r["reason"]
    assert _read(mac) == b"GOOD LEDGER", "a bad download must not touch the local file"


def test_the_database_is_uploaded_before_the_marker(two_machines):
    """A marker without its database would send the other machine to fetch
    something that isn't there."""
    remote, pc, _ = two_machines
    order = []
    remote.upload = lambda name, data: order.append(name) or remote.store.__setitem__(name, data)
    _write(pc, b"LEDGER")
    db_sync.push(pc)
    assert order == [db_sync.REMOTE_DB, db_sync.REMOTE_MARKER]


# ── configuration ────────────────────────────────────────────────────────────

def test_sync_is_off_unless_configured(tmp_path):
    db = str(tmp_path / "orders.db")
    _write(db, b"LEDGER")
    assert db_sync.get_backend({}) is None
    st = db_sync.status(db, {})
    assert st["configured"] is False
    assert db_sync.push(db, {})["ok"] is False
    assert db_sync.pull(db, {})["ok"] is False


def test_supabase_is_the_backend_when_credentials_are_present():
    cfg = {"sync": {"supabase_url": "https://x.supabase.co", "supabase_key": "k",
                    "bucket": "marginmate"}}
    b = db_sync.get_backend(cfg)
    assert isinstance(b, db_sync.SupabaseStorage)
    assert b._url("orders.db").endswith("/storage/v1/object/marginmate/orders.db")


def test_a_folder_backend_is_still_available(tmp_path):
    cfg = {"sync": {"folder": str(tmp_path / "share")}}
    assert isinstance(db_sync.get_backend(cfg), db_sync.LocalFolder)


def test_supabase_failures_are_explained_not_just_numbered():
    b = db_sync.SupabaseStorage("https://x.supabase.co", "k", "marginmate")

    class R:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text

    assert "service_role" in b._explain(R(401))
    assert "not found" in b._explain(R(404)).lower()
    assert "pauses" in b._explain(R(503))


# ── hands-off syncing: on a timer, and when the app closes ───────────────────

def _write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def test_auto_sync_pushes_this_machines_edits(two_machines):
    remote, pc, mac = two_machines
    _write(pc, b"ledger v1")
    db_sync.push(pc)
    db_sync.pull(mac)
    _write(mac, b"ledger v2 from the mac")
    out = db_sync.auto_sync(mac)
    assert out["action"] == "push" and out["ok"]
    assert remote.store[db_sync.REMOTE_DB] == b"ledger v2 from the mac"


def test_auto_sync_brings_the_other_machines_edits_down(two_machines):
    remote, pc, mac = two_machines
    _write(pc, b"ledger v1")
    db_sync.push(pc)
    db_sync.pull(mac)
    _write(pc, b"ledger v2 from the pc")
    db_sync.push(pc)
    out = db_sync.auto_sync(mac)
    assert out["action"] == "pull"
    assert open(mac, "rb").read() == b"ledger v2 from the pc"


def test_auto_sync_leaves_a_conflict_for_a_person(two_machines):
    remote, pc, mac = two_machines
    _write(pc, b"ledger v1")
    db_sync.push(pc)
    db_sync.pull(mac)
    _write(pc, b"pc edit"); db_sync.push(pc)
    _write(mac, b"mac edit")
    uploads = remote.uploads
    out = db_sync.auto_sync(mac)
    assert out["action"] is None and out["conflict"] is True
    assert remote.uploads == uploads and open(mac, "rb").read() == b"mac edit"


def test_closing_only_ever_pushes(two_machines):
    """Closing must not pull: a pull replaces the database under a closing app."""
    remote, pc, mac = two_machines
    _write(pc, b"ledger v1")
    db_sync.push(pc)
    db_sync.pull(mac)
    _write(pc, b"newer on the pc"); db_sync.push(pc)
    out = db_sync.auto_sync(mac, allow_pull=False)
    assert out["action"] is None and open(mac, "rb").read() == b"ledger v1"


def test_a_machine_that_never_synced_is_left_to_the_buttons(two_machines):
    remote, pc, mac = two_machines
    _write(mac, b"fresh install")
    assert db_sync.auto_sync(mac)["action"] is None
    assert db_sync.REMOTE_DB not in remote.store


def test_auto_sync_does_nothing_when_sync_is_off(tmp_path):
    db = tmp_path / "orders.db"
    db.write_bytes(b"x")
    out = db_sync.auto_sync(str(db), {})
    assert out["ok"] and out["action"] is None


def test_a_push_waits_for_a_write_in_progress(tmp_path):
    """Pushing while the app is open must never copy a half-done write."""
    import sqlite3
    import threading
    import time
    db = str(tmp_path / "orders.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO t VALUES ('half-done')")
    got = {}
    reader = threading.Thread(target=lambda: got.update(data=db_sync._read_settled(db)))
    reader.start()
    time.sleep(0.3)
    assert "data" not in got                      # still waiting on the write
    conn.commit()
    conn.close()
    reader.join(5)
    copy = tmp_path / "copy.db"
    copy.write_bytes(got["data"])
    assert sqlite3.connect(str(copy)).execute("SELECT v FROM t").fetchall() == [("half-done",)]


def test_the_supabase_key_is_saved_from_settings_and_never_sent_back(tmp_path, monkeypatch):
    import app as mm
    store = {"cfg": {"imap": {"accounts": []}}}
    monkeypatch.setattr(mm, "load_config", lambda: json.loads(json.dumps(store["cfg"])))
    monkeypatch.setattr(mm, "save_config", lambda cfg: store.update(cfg=cfg))
    monkeypatch.setattr(mm, "reschedule_db_sync", lambda cfg: None)
    client = mm.app.test_client()
    client.put("/api/config", json={"sync": {"supabase_url": "https://abc.supabase.co/",
                                             "supabase_key": "secret-key", "bucket": "marginmate"}})
    assert store["cfg"]["sync"] == {"supabase_url": "https://abc.supabase.co",
                                    "supabase_key": "secret-key", "bucket": "marginmate"}
    assert client.get("/api/config").get_json()["sync"]["supabase_key"] == "••••••••"
    # saving again with the masked placeholder keeps the real key
    client.put("/api/config", json={"sync": {"supabase_key": "••••••••", "bucket": "marginmate"}})
    assert store["cfg"]["sync"]["supabase_key"] == "secret-key"


def test_supabase_is_reached_through_curl_cffi_not_requests(monkeypatch):
    """`requests` isn't a dependency: on a fresh install the old import failed
    before a single byte reached Supabase."""
    from curl_cffi import requests as creq
    seen = {}

    class R:
        status_code, content, text = 200, b"ledger", ""

    def fake(method, url, timeout=None, **kw):
        seen.update(method=method, url=url, headers=kw.get("headers"))
        return R()

    monkeypatch.setattr(creq, "request", fake)
    st = db_sync.SupabaseStorage("https://abc.supabase.co/", "service-key", "marginmate")
    assert st.download("orders.db") == b"ledger"
    assert seen["url"] == "https://abc.supabase.co/storage/v1/object/marginmate/orders.db"
    assert seen["headers"]["apikey"] == "service-key"
    assert seen["headers"]["Authorization"] == "Bearer service-key"


def test_a_new_style_secret_key_goes_in_apikey_only():
    st = db_sync.SupabaseStorage("https://abc.supabase.co", "sb_secret_abc123", "marginmate")
    assert st._headers() == {"apikey": "sb_secret_abc123"}


def test_a_misnamed_bucket_is_named_as_the_problem(monkeypatch):
    from curl_cffi import requests as creq

    class R:
        status_code, content = 400, b""
        text = '{"statusCode":"404","error":"Bucket not found","message":"Bucket not found"}'

    monkeypatch.setattr(creq, "request", lambda *a, **k: R())
    st = db_sync.SupabaseStorage("https://abc.supabase.co", "k", "margin-mate")
    with pytest.raises(db_sync.SyncError, match="Bucket 'margin-mate' not found"):
        st.download(db_sync.REMOTE_MARKER)


def test_only_a_real_conflict_is_reported_as_one(monkeypatch):
    import app as mm
    client = mm.app.test_client()
    monkeypatch.setattr(mm, "load_config", lambda: {})
    monkeypatch.setattr(db_sync, "push", lambda *a, **k: {"ok": False, "reason": "Bucket 'x' not found"})
    r = client.post("/api/sync/push", json={})
    assert r.status_code == 400 and r.get_json()["error"] == "Bucket 'x' not found"
    monkeypatch.setattr(db_sync, "push", lambda *a, **k: {"ok": False, "conflict": True, "reason": "both changed"})
    r = client.post("/api/sync/push", json={})
    assert r.status_code == 409 and r.get_json()["error"] == "both changed"


@pytest.mark.parametrize("pasted", [
    "https://gnyx.supabase.co", "https://gnyx.supabase.co/", "https://gnyx.supabase.co/rest/v1",
    "https://gnyx.supabase.co/rest/v1/", " https://gnyx.supabase.co/storage/v1 "])
def test_the_project_url_works_however_it_was_pasted(pasted):
    """The dashboard's Data API URL ends in /rest/v1; storage isn't under it."""
    st = db_sync.SupabaseStorage(pasted, "k", "margin-mate")
    assert st._url("orders.db") == "https://gnyx.supabase.co/storage/v1/object/margin-mate/orders.db"


# ── opening the app after a close that never pushed ──────────────────────────
# Until the push moved to the window's closing event, Quit on macOS skipped
# it. The next launch then pulled, and with only this machine changed that
# isn't a conflict -- so the older shared copy replaced the unsent work.

def test_a_pull_will_not_throw_away_work_that_was_never_sent(two_machines):
    remote, pc, mac = two_machines
    _write(pc, b"ledger v1")
    db_sync.push(pc)
    db_sync.pull(mac)
    _write(mac, b"mac edit, never pushed")
    out = db_sync.pull(mac)
    assert not out["ok"] and out.get("unsent")
    assert open(mac, "rb").read() == b"mac edit, never pushed"


def test_the_unsent_work_can_still_be_discarded_on_purpose(two_machines):
    remote, pc, mac = two_machines
    _write(pc, b"ledger v1")
    db_sync.push(pc)
    db_sync.pull(mac)
    _write(mac, b"mac edit, never pushed")
    assert db_sync.pull(mac, force=True)["ok"]
    assert open(mac, "rb").read() == b"ledger v1"
