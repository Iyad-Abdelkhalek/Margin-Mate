import shutil

import pytest
import database


@pytest.fixture(scope="session")
def _schema_template(tmp_path_factory):
    """One database with the schema in it, built once for the whole run.

    init_db costs ~490ms, almost all of it the 65 ALTER TABLE migrations that
    bring an old file up to date — each one its own transaction, each one an
    fsync. Paid once that is nothing; paid by every test that touches the
    database it was 460 x 0.49s, close to four minutes of a seven-minute run,
    spent building the same 27 tables over and over.

    Copying the finished file instead costs about a millisecond and produces a
    byte-identical starting point, including the seeded listing templates.
    """
    path = tmp_path_factory.mktemp("schema") / "template.db"
    original = database.DB_PATH
    database.DB_PATH = str(path)
    try:
        database.init_db()
    finally:
        database.DB_PATH = original
    return path


@pytest.fixture
def db(tmp_path, monkeypatch, _schema_template):
    """Point the database module at a fresh temp SQLite file with the schema
    already in it.

    Still a brand new file per test, so nothing leaks between them — it is
    copied rather than rebuilt. init_db stays idempotent and a test that wants
    to exercise a migration can still call it itself.
    """
    dbfile = tmp_path / "test.db"
    shutil.copyfile(_schema_template, dbfile)
    monkeypatch.setattr(database, "DB_PATH", str(dbfile))
    return database


# ── Claude is never called from the tests ───────────────────────────────────
# The app reads the real config.json, which may hold a real API key; one stray
# path would spend money and make the suite depend on the network. Every Claude
# call goes through product_matcher.claude_json, so that is what's stubbed --
# tests that exercise the call itself ask for `real_claude_json`.
import inventory_dedupe as _inventory_dedupe
import product_matcher as _product_matcher

_REAL_CLAUDE_JSON = _product_matcher.claude_json


@pytest.fixture(autouse=True)
def _no_claude_calls(monkeypatch):
    def offline(*a, **k):
        raise _product_matcher.MatcherUnavailable("No Claude API key — tests never call Claude")
    monkeypatch.setattr(_product_matcher, "claude_json", offline)
    monkeypatch.setattr(_inventory_dedupe, "claude_json", offline)


@pytest.fixture
def real_claude_json():
    return _REAL_CLAUDE_JSON


# ── Personal details the email fixtures must not contain ────────────────────
# The fixtures began as real order emails. Each parser's tests check that its
# fixture no longer holds the name, address, phone or card digits it arrived
# with. Those strings are themselves personal, so they live in
# tests/private_strings.json, which is kept out of the repository; see
# tests/private_strings.example.json for the shape. Without the file the
# checks are skipped rather than passed.
import json as _json
import pathlib as _pathlib

_PRIVATE_STRINGS = _pathlib.Path(__file__).resolve().parent / "private_strings.json"


@pytest.fixture
def private_strings():
    def lookup(key):
        if not _PRIVATE_STRINGS.exists():
            pytest.skip("tests/private_strings.json is not present (kept out of the repository)")
        return _json.loads(_PRIVATE_STRINGS.read_text(encoding="utf-8"))[key]
    return lookup
