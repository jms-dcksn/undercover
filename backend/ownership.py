"""Request-scoped fencing for durable execution ownership."""

from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select

from backend import tables as t
from backend.db import Connection

request_token: ContextVar[str] = ContextVar("execution_token", default="")


def assert_owner(connection: Connection, key: str) -> None:
    lease = connection.execute(
        select(t.execution_leases).where(t.execution_leases.c.key == key)
    ).fetchone()
    if lease and (
        str(lease["token"]) != request_token.get()
        or lease["expires_at"] <= datetime.now(UTC)
    ):
        raise HTTPException(409, "Execution ownership expired or changed.")
