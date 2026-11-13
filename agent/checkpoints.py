"""Synchronous durable savers; pools belong to the agent process."""

import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from uuid import UUID

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from psycopg import Connection, sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool


@cache
def pool() -> ConnectionPool[Connection[DictRow]]:
    return ConnectionPool[Connection[DictRow]](
        os.environ["DATABASE_URL"],
        min_size=0,
        max_size=4,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": "-c search_path=undercover",
        },
        open=True,
    )


@contextmanager
def saver(key: str = "", token: str = ""):
    if os.getenv("DATABASE_URL"):
        yield FencedPostgresSaver(pool(), key, token) if key else PostgresSaver(pool())
    else:
        path = Path(
            os.getenv("CHECKPOINT_SQLITE_PATH", "undercover-checkpoints.sqlite")
        )
        with sqlite3.connect(path, check_same_thread=False) as connection:
            yield (
                FencedSqliteSaver(connection, key, token)
                if key
                else SqliteSaver(connection)
            )


def initialize() -> None:
    with saver() as checkpointer:
        checkpointer.setup()
    if os.getenv("DATABASE_URL"):
        with pool().connection() as connection, connection.cursor() as cursor:
            for name in (
                "checkpoint_migrations",
                "checkpoint_blobs",
                "checkpoint_writes",
                "checkpoints",
            ):
                cursor.execute(
                    sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(
                        sql.Identifier(name)
                    )
                )


def shutdown() -> None:
    if pool.cache_info().currsize:
        pool().close()
        pool.cache_clear()


class FencedPostgresSaver(PostgresSaver):
    """Commit checkpoint writes under the same lease lock as ownership checks."""

    def __init__(self, connection_pool, key: str, token: str):
        super().__init__(connection_pool)
        self.key = key
        self.token = token

    @contextmanager
    def _cursor(self, *, pipeline: bool = False):
        with (
            self.lock,
            pool().connection() as connection,
            connection.transaction(),
            connection.cursor(binary=True, row_factory=dict_row) as cursor,
        ):
            if self.key:
                cursor.execute(
                    "SELECT token, expires_at FROM execution_leases "
                    "WHERE key = %s FOR SHARE",
                    (self.key,),
                )
                lease = cursor.fetchone()
                if (
                    not lease
                    or str(lease["token"]) != self.token
                    or lease["expires_at"] <= datetime.now(UTC)
                ):
                    raise RuntimeError("Checkpoint ownership expired or changed.")
            yield cursor


class FencedSqliteSaver(SqliteSaver):
    """Lock attached business storage while checking the lease and saving state."""

    def __init__(self, connection, key: str, token: str):
        super().__init__(connection)
        self.setup()
        self.key = key
        self.token = token
        url = os.getenv("SQLITE_DATABASE_URL", "sqlite:///undercover.sqlite")
        connection.execute(
            "ATTACH DATABASE ? AS execution", (url.removeprefix("sqlite:///"),)
        )

    @contextmanager
    def cursor(self, transaction: bool = True):
        with self.lock:
            self.setup()
            self.conn.execute("BEGIN IMMEDIATE")
            cursor = self.conn.cursor()
            try:
                cursor.execute(
                    "SELECT token, expires_at FROM execution.execution_leases "
                    "WHERE key = ?",
                    (self.key,),
                )
                lease = cursor.fetchone()
                if (
                    not lease
                    or str(UUID(lease[0])) != self.token
                    or datetime.fromisoformat(lease[1]).replace(tzinfo=UTC)
                    <= datetime.now(UTC)
                ):
                    raise RuntimeError("Checkpoint ownership expired or changed.")
                yield cursor
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise
            finally:
                cursor.close()


if __name__ == "__main__":
    initialize()
    shutdown()
