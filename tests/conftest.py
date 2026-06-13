import pytest
import database


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Point the database module at a fresh temp SQLite file and initialise the schema."""
    dbfile = tmp_path / "test.db"
    monkeypatch.setattr(database, "DB_PATH", str(dbfile))
    database.init_db()
    return database
