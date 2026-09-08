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
