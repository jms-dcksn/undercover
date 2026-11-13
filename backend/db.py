"""Bounded SQLAlchemy connections; environment loading belongs to entry points."""

import os
from contextlib import contextmanager
from functools import lru_cache
from threading import Lock
from typing import Any

from sqlalchemy import and_, create_engine, event, select
from sqlalchemy.engine import Connection as SQLConnection

from backend.tables import metadata

type Row = dict[str, Any]


class DatabaseNotConfigured(RuntimeError):
    """The configured database is unavailable."""


class Connection:
    """Return mapping rows for portable Core statements."""

    def __init__(self, connection: SQLConnection):
        self.raw = connection

    def execute(self, statement, parameters=None) -> Any:
        result = self.raw.execute(statement, parameters or {})
        return result.mappings() if result.returns_rows else result


def database_url() -> str:
    return os.getenv("DATABASE_URL") or os.getenv(
        "SQLITE_DATABASE_URL", "sqlite:///undercover.sqlite"
    )


@lru_cache(maxsize=4)
def _engine(url: str):
    """Keep at most four connections in the backend process."""
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    options: dict[str, Any] = {"pool_size": 4, "max_overflow": 0}
    if url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        options["connect_args"] = {
            "options": "-c search_path=undercover -c statement_timeout=10000"
        }
    result = create_engine(url, **options)
    if url.startswith("sqlite"):

        @event.listens_for(result, "connect")
        def configure(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")

    return result


_engine_lock = Lock()


def engine(url: str):
    with _engine_lock:
        return _engine(url)


def clear_engines() -> None:
    with _engine_lock:
        _engine.cache_clear()


@contextmanager
def connect():
    """Serialize SQLite writes and keep all business checks transactional."""
    with engine(database_url()).connect() as raw:
        if raw.dialect.name == "sqlite":
            raw.exec_driver_sql("BEGIN IMMEDIATE")
        with raw.begin() if not raw.in_transaction() else _transaction(raw):
            yield Connection(raw)


@contextmanager
def _transaction(raw):
    try:
        yield
        raw.commit()
    except BaseException:
        raw.rollback()
        raise


def insert_missing(connection: Connection, table, values: Row) -> None:
    """Seed once, preserving existing business records."""
    key = and_(*(column == values[column.name] for column in table.primary_key))
    if connection.execute(select(table).where(key)).fetchone() is None:
        connection.execute(table.insert().values(**values))


def clear(connection: Connection) -> None:
    for table in reversed(metadata.sorted_tables):
        if table.name != "settings":
            connection.execute(table.delete())
