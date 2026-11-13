"""Clear owned checkpoint rows during an explicit application rebuild."""

import os
from pathlib import Path

from sqlalchemy import MetaData, Table, create_engine, inspect, select
from sqlalchemy.pool import NullPool

from backend import tables as t
from backend.db import Connection

CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


def clear_tables(connection: Connection, threads: list[str]) -> None:
    inspector = inspect(connection.raw)
    for name in CHECKPOINT_TABLES:
        if inspector.has_table(name):
            table = Table(name, MetaData(), autoload_with=connection.raw)
            connection.execute(table.delete().where(table.c.thread_id.in_(threads)))


def clear_postgres(connection: Connection) -> None:
    threads = [
        row["thread_id"]
        for row in connection.execute(select(t.runs.c.thread_id)).fetchall()
    ]
    clear_tables(connection, threads)


def clear_sqlite(threads: list[str]) -> None:
    path = Path(os.getenv("CHECKPOINT_SQLITE_PATH", "undercover-checkpoints.sqlite"))
    if not path.exists():
        return
    engine = create_engine(f"sqlite:///{path}", poolclass=NullPool)
    try:
        with engine.begin() as raw:
            clear_tables(Connection(raw), threads)
    finally:
        engine.dispose()
