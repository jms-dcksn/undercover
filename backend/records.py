"""Shared transactional record access for claims and their attempts."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from backend import tables as t
from backend.db import Connection, Row
from backend.ownership import assert_owner


def required(row, label: str) -> Row:
    if row is None:
        raise HTTPException(404, f"{label} not found.")
    return dict(row)


def setting(connection: Connection, key: str) -> Row:
    row = connection.execute(
        select(t.settings.c.payload).where(t.settings.c.key == key)
    ).fetchone()
    if row is None:
        raise HTTPException(503, "Database seed is missing. Run the documented setup.")
    return row["payload"]


def lock_claim(connection: Connection, claim_id: str) -> Row:
    return required(
        connection.execute(
            select(t.claims).where(t.claims.c.id == claim_id).with_for_update()
        ).fetchone(),
        "Claim",
    )


def activity(
    connection: Connection, claim_id: str, run_id: UUID | None, kind: str, message: str
) -> None:
    connection.execute(
        t.activity.insert().values(
            claim_id=claim_id, run_id=run_id, kind=kind, message=message
        )
    )


def active_run(connection: Connection, claim_id: str, run_id: UUID) -> Row:
    assert_owner(connection, f"claim:{run_id}")
    run = connection.execute(
        select(t.runs).where(t.runs.c.id == run_id, t.runs.c.claim_id == claim_id)
    ).fetchone()
    if not run or run["state"] != "running" or run["deadline"] <= datetime.now(UTC):
        raise HTTPException(409, "This claim attempt is no longer active.")
    return dict(run)
