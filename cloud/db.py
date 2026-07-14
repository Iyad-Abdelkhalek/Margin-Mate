"""Database engine/session for the Margin Mate cloud backend.

DB-agnostic via SQLAlchemy: local dev runs on SQLite out of the box; production
points at Supabase Postgres by setting DATABASE_URL — same models, same code.
  export DATABASE_URL="postgresql+psycopg://user:pass@host:5432/postgres"
"""
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./cloud/marginmate.db")

# Supabase hands out plain postgresql:// URIs; route them to the installed
# psycopg3 driver (SQLAlchemy's bare-postgresql default is psycopg2).
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

# SQLite needs check_same_thread off for FastAPI's threadpool; Postgres ignores it.
_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=_connect_args, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def get_db():
    """FastAPI dependency — a request-scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
