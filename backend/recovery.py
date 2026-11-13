"""Interrupted work remains resumable; only explicit errors count as failures."""

from uuid import UUID

from backend import queue_runs
from backend import tables as t
from backend.db import connect

pending: dict[UUID, str] = {}


def fail_parent(run_id: UUID, error: str) -> None:
    with connect() as connection:
        parent = queue_runs.read_row(connection, run_id)
        if parent["state"] != "running":
            return
        connection.execute(
            t.queue_runs.update()
            .where(t.queue_runs.c.id == run_id)
            .values(state="failed", error=error)
        )
