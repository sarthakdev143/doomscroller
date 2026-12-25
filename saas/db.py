"""The SaaS database. Its own engine and its own file: never the growth loop's doomscroller.db.

SQLite (WAL) in dev and on a single box; Postgres in prod via SAAS_DATABASE_URL. Models must stay
portable: no SQLite-only types, timezone-aware UTC datetimes, JSON columns via sqlalchemy.JSON.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import settings


class Base(DeclarativeBase):
    pass


def _make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        memory = ":memory:" in url or url in ("sqlite://", "sqlite:///")
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if memory:
            kwargs["poolclass"] = StaticPool
        eng = create_engine(url, **kwargs)

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA busy_timeout=30000")
            cur.execute("PRAGMA foreign_keys=ON")
            if not memory:
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()

        return eng
    return create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20)


engine = _make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """For workers and scripts: commit on success, roll back on error."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    from . import models  # noqa: F401  (registers every table on Base.metadata)

    Base.metadata.create_all(bind=engine)
    add_missing_columns(engine)  # new columns first: the cleanup below queries the tables
    add_missing_indexes(engine)
    _retire_catalog_features()


def add_missing_indexes(bind: Engine) -> list[str]:
    """Create model indexes (incl. partial/uniques) the live tables lack (reviewer MEDIUM #2).

    `create_all` never adds indexes to existing tables, so a new partial unique index
    (e.g. jobs idempotency, B-S3) silently never existed in production. Idempotent:
    CREATE INDEX IF NOT EXISTS, dialect-portable (SQLite + Postgres both support it and
    partial WHERE clauses). Returns names created.
    """
    from sqlalchemy import inspect, text

    created: list[str] = []
    existing_tables = set(inspect(bind).get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        have = {ix["name"] for ix in inspect(bind).get_indexes(table.name)}
        for index in table.indexes:
            if index.name in have:
                continue
            cols = ", ".join(f'"{c.name}"' for c in index.columns)
            unique = "UNIQUE " if index.unique else ""
            where = ""
            if index.dialect_options.get("sqlite_where") is not None or index.dialect_options.get("postgresql_where") is not None:
                clause = index.dialect_options.get("sqlite_where") or index.dialect_options.get("postgresql_where")
                where = f" WHERE {clause.compile(dialect=bind.dialect)}"
            try:
                with bind.begin() as conn:
                    conn.execute(text(f'CREATE {unique}INDEX IF NOT EXISTS "{index.name}" ON "{table.name}" ({cols}){where}'))
                created.append(index.name)
            except Exception:
                # A racing boot created it first, or the live data violates a new unique
                # constraint. Never block startup; the constraint's absence is logged.
                import logging

                logging.getLogger("saas.db").warning("could not create index %s on %s", index.name, table.name, exc_info=True)
    return created


def add_missing_columns(bind: Engine) -> list[str]:
    """Add, in place, the columns a model has and its existing table lacks. Returns "table.column" for each.

    create_all makes new tables but never alters one that exists, and the app's database is live: a model that
    gains a column would otherwise fail every query on that table. Only additive, portable changes are made
    (SQLite and Postgres): a nullable column, backfilled with the model's scalar default when it declares one, and
    the column's own index. Dropping or retyping a column is not handled.
    """
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import DBAPIError

    added: list[str] = []
    existing = set(inspect(bind).get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing:
            continue
        have = {c["name"] for c in inspect(bind).get_columns(table.name)}
        for column in table.columns:
            if column.name in have:
                continue
            ddl = column.type.compile(dialect=bind.dialect)
            try:
                with bind.begin() as conn:
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ddl}'))
            except DBAPIError:
                # Another process starting at the same time (the server and a worker) added it first.
                if column.name in {c["name"] for c in inspect(bind).get_columns(table.name)}:
                    continue
                raise
            with bind.begin() as conn:
                default = column.default
                if default is not None and getattr(default, "is_scalar", False):
                    # Only this column: a Core update would also run other columns' onupdate (updated_at).
                    conn.execute(text(f'UPDATE "{table.name}" SET "{column.name}" = :value'),
                                 {"value": default.arg})
                if column.index:
                    # Plain DDL: an Index object would attach itself to the shared metadata and be made twice later.
                    conn.execute(text(f'CREATE INDEX IF NOT EXISTS "ix_{table.name}_{column.name}" '
                                      f'ON "{table.name}" ("{column.name}")'))
            added.append(f"{table.name}.{column.name}")
    return added


def _retire_catalog_features() -> None:
    """Plans seeded before a feature key was retired keep it (seeding never overwrites a row), so it is removed once
    at startup, in a session of its own (saas.billing.catalog.RETIRED_FEATURES: the old Shorts-per-job cap). Nothing
    reads or serves those keys either way; a failure here never stops the app starting."""
    from .billing import catalog

    db = SessionLocal()
    try:
        if catalog.retire_features(db):
            db.commit()
    except Exception:
        db.rollback()
        logging.getLogger("saas.db").exception("could not remove retired catalog features")
    finally:
        db.close()
