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
