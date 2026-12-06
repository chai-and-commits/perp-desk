"""Thin SQLAlchemy Core helpers. Raw SQL with named params; no ORM."""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

MIGRATIONS = Path(__file__).parent / "migrations"
# api and worker both migrate on boot; serialise them so two first boots cannot race on CREATE TYPE/TABLE
MIGRATION_LOCK_KEY = 7_302_015_001


@lru_cache
def engine() -> Engine:
    from desk.settings import env

    return create_engine(env().database_url, pool_pre_ping=True, pool_size=10, max_overflow=20)


@contextmanager
def tx() -> Iterator[Connection]:
    with engine().begin() as conn:
        yield conn


def execute(sql: str, params: dict[str, Any] | None = None, conn: Connection | None = None) -> int:
    if conn is not None:
        return conn.execute(text(sql), params or {}).rowcount
    with tx() as c:
        return c.execute(text(sql), params or {}).rowcount


def fetch_all(sql: str, params: dict[str, Any] | None = None, conn: Connection | None = None) -> list[dict]:
    def run(c: Connection) -> list[dict]:
        return [dict(r._mapping) for r in c.execute(text(sql), params or {})]

    if conn is not None:
        return run(conn)
    with engine().connect() as c:
        return run(c)


def fetch_one(sql: str, params: dict[str, Any] | None = None, conn: Connection | None = None) -> dict | None:
    rows = fetch_all(sql, params, conn)
    return rows[0] if rows else None


def migrate() -> list[str]:
    """Apply migrations in filename order, once each. Safe to run on every start."""
    applied: list[str] = []
    with tx() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATION_LOCK_KEY})
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())"
        ))
        done = {r[0] for r in c.execute(text("SELECT name FROM schema_migrations"))}
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if f.name in done:
                continue
            c.connection.driver_connection.execute(f.read_text())  # no params: % is literal
            c.execute(text("INSERT INTO schema_migrations (name) VALUES (:n)"), {"n": f.name})
            applied.append(f.name)
    return applied


if __name__ == "__main__":
    print("applied:", migrate())
