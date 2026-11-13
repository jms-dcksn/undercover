"""Durable execution leases, model budgets and recoverable work discovery."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from backend import queue_runs, runs
from backend import tables as t
from backend.db import Connection, connect, insert_missing
from backend.models import RunRecord
from backend.ownership import assert_owner
from backend.records import active_run, lock_claim, required

LEASE_SECONDS = 5
MAX_CALLS = 30


def acquire(key: str, token: UUID) -> bool:
    with connect() as connection:
        now = datetime.now(UTC)
        lease = connection.execute(
            select(t.execution_leases)
            .where(t.execution_leases.c.key == key)
            .with_for_update()
        ).fetchone()
        if lease and lease["token"] != token and lease["expires_at"] > now:
            return False
        values = {
            "token": token,
            "expires_at": now + timedelta(seconds=LEASE_SECONDS),
            "updated_at": now,
        }
        if lease:
            connection.execute(
                t.execution_leases.update()
                .where(t.execution_leases.c.key == key)
                .values(**values)
            )
        else:
            connection.execute(t.execution_leases.insert().values(key=key, **values))
        if key.startswith("parent:") and not resume_parent(
            connection, UUID(key.split(":", 1)[1]), lease, now
        ):
            return False
        if key.startswith("claim:"):
            resume_attempt(connection, UUID(key.split(":", 1)[1]), lease, now)
        return True


def resume_parent(connection: Connection, run_id: UUID, lease, now: datetime) -> bool:
    parent = queue_runs.read_row(connection, run_id)
    if parent["state"] != "running":
        return False
    insert_missing(
        connection, t.queue_budget, {"run_id": run_id, "active_seconds": Decimal(0)}
    )
    budget = required(
        connection.execute(
            select(t.queue_budget).where(t.queue_budget.c.run_id == run_id)
        ).fetchone(),
        "Queue budget",
    )
    elapsed = (
        min(LEASE_SECONDS, max(0, (now - lease["updated_at"]).total_seconds()))
        if lease
        else 0
    )
    used = budget["active_seconds"] + Decimal(str(elapsed))
    connection.execute(
        t.queue_budget.update()
        .where(t.queue_budget.c.run_id == run_id)
        .values(active_seconds=used)
    )
    count = min(
        len(parent["snapshot"]), parent["claim_limit"] or len(parent["snapshot"])
    )
    remaining = (
        queue_runs.OVERHEAD_SECONDS
        + count * queue_runs.ATTEMPT_SECONDS * 2
        - float(used)
    )
    values: dict[str, datetime | str] = {
        "deadline": now + timedelta(seconds=max(0, remaining))
    }
    if remaining <= 0:
        values.update(
            state="failed", error="Queue active-work budget exceeded.", finished_at=now
        )
    connection.execute(
        t.queue_runs.update().where(t.queue_runs.c.id == run_id).values(**values)
    )
    return remaining > 0


def resume_attempt(connection: Connection, run_id: UUID, lease, now: datetime) -> None:
    run = required(
        connection.execute(
            select(t.runs).where(t.runs.c.id == run_id).with_for_update()
        ).fetchone(),
        "Run",
    )
    if run["state"] not in ("running", "paused"):
        raise HTTPException(409, "Attempt is terminal.")
    insert_missing(
        connection,
        t.run_budget,
        {"run_id": run_id, "calls": 0, "active_seconds": Decimal(0)},
    )
    budget = required(
        connection.execute(
            select(t.run_budget).where(t.run_budget.c.run_id == run_id)
        ).fetchone(),
        "Budget",
    )
    elapsed = (
        min(LEASE_SECONDS, max(0, (now - lease["updated_at"]).total_seconds()))
        if lease and run["state"] == "running"
        else 0
    )
    used = budget["active_seconds"] + Decimal(str(elapsed))
    connection.execute(
        t.run_budget.update()
        .where(t.run_budget.c.run_id == run_id)
        .values(active_seconds=used)
    )
    connection.execute(
        t.runs.update()
        .where(t.runs.c.id == run_id)
        .values(
            state="running", deadline=now + timedelta(seconds=max(0, 120 - float(used)))
        )
    )


def release(key: str, token: UUID) -> None:
    with connect() as connection:
        connection.execute(
            t.execution_leases.update()
            .where(t.execution_leases.c.key == key, t.execution_leases.c.token == token)
            .values(expires_at=datetime.now(UTC))
        )


def reserve_call(claim_id: str, run_id: UUID) -> dict[str, int]:
    with connect() as connection:
        lock_claim(connection, claim_id)
        active_run(connection, claim_id, run_id)
        insert_missing(
            connection,
            t.run_budget,
            {"run_id": run_id, "calls": 0, "active_seconds": Decimal(0)},
        )
        budget = required(
            connection.execute(
                select(t.run_budget)
                .where(t.run_budget.c.run_id == run_id)
                .with_for_update()
            ).fetchone(),
            "Budget",
        )
        if budget["calls"] >= MAX_CALLS:
            raise HTTPException(409, "Claim model-call limit reached.")
        calls = budget["calls"] + 1
        connection.execute(
            t.run_budget.update()
            .where(t.run_budget.c.run_id == run_id)
            .values(calls=calls)
        )
        return {"calls": calls}


def pending() -> dict:
    with connect() as connection:
        attempts = connection.execute(
            select(t.runs)
            .join(t.claims)
            .where(
                t.runs.c.state.in_(["running", "paused"]),
                (t.claims.c.state != "waiting_for_sign_off")
                | (t.runs.c.state == "running"),
            )
            .order_by(t.runs.c.created_at)
        ).fetchall()
        parents = connection.execute(
            select(t.queue_runs)
            .where(t.queue_runs.c.state == "running")
            .order_by(t.queue_runs.c.created_at)
        ).fetchall()
        return {
            "attempts": [
                RunRecord.model_validate(row).model_dump(mode="json")
                for row in attempts
            ],
            "parents": [
                queue_runs.record(connection, dict(row)).model_dump(mode="json")
                for row in parents
            ],
        }


def finish(claim_id: str, run_id: UUID, error: str | None) -> RunRecord:
    with connect() as connection:
        assert_owner(connection, f"claim:{run_id}")
        row = required(
            connection.execute(
                select(t.runs).where(
                    t.runs.c.id == run_id, t.runs.c.claim_id == claim_id
                )
            ).fetchone(),
            "Run",
        )
        run = RunRecord.model_validate(row)
        runs.finish_in(connection, run, error)
    return runs.current(claim_id)
