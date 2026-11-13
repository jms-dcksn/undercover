"""Persist claim attempt progress without treating interruptions as failures."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select

from backend import queue_runs
from backend import tables as t
from backend.db import Connection, connect
from backend.models import (
    ActivityInput,
    ActivityRecord,
    QueueRunInput,
    RunRecord,
    TaskInput,
    TasksInput,
)
from backend.records import active_run, activity, lock_claim, required


def start(claim_id: str, thread_id: str) -> RunRecord:
    parent = queue_runs.start(
        QueueRunInput(thread_id=thread_id, claim_limit=None, claim_id=claim_id),
        legacy=True,
    )
    if parent.mode != "named" or parent.claim_id != claim_id:
        raise HTTPException(409, "Another queue or named run is active.")
    if parent.tasks:
        return current(claim_id)
    queue_runs.write_tasks(
        parent.id,
        TasksInput(
            tasks=[
                TaskInput(
                    claim_id=claim_id, description="Work named claim", state="todo"
                )
            ]
        ),
    )
    return queue_runs.delegate(parent.id, claim_id)


def current(claim_id: str) -> RunRecord:
    with connect() as connection:
        row = required(
            connection.execute(
                select(t.runs)
                .where(t.runs.c.claim_id == claim_id)
                .order_by(t.runs.c.created_at.desc())
                .limit(1)
            ).fetchone(),
            "Run",
        )
        return RunRecord.model_validate(row)


def events(claim_id: str) -> list[ActivityRecord]:
    with connect() as connection:
        lock_claim(connection, claim_id)
        return [
            ActivityRecord.model_validate(row)
            for row in connection.execute(
                select(t.activity)
                .where(t.activity.c.claim_id == claim_id)
                .order_by(t.activity.c.id)
            ).fetchall()
        ]


def record_event(claim_id: str, run_id: UUID, request: ActivityInput) -> ActivityRecord:
    with connect() as connection:
        lock_claim(connection, claim_id)
        active_run(connection, claim_id, run_id)
        row = connection.execute(
            t.activity.insert()
            .values(claim_id=claim_id, run_id=run_id, **request.model_dump())
            .returning(t.activity)
        ).fetchone()
        return ActivityRecord.model_validate(row)


def finish(run: RunRecord, error: str | None) -> None:
    with connect() as connection:
        finish_in(connection, run, error)


def finish_in(connection: Connection, run: RunRecord, error: str | None) -> None:
    claim = lock_claim(connection, run.claim_id)
    stored = required(
        connection.execute(
            select(t.runs).where(t.runs.c.id == run.id).with_for_update()
        ).fetchone(),
        "Run",
    )
    if stored["state"] != "running":
        return
    decision = connection.execute(
        select(t.decisions).where(t.decisions.c.claim_id == run.claim_id)
    ).fetchone()
    paused = claim["state"] == "waiting_for_sign_off"
    unpaid = (
        decision
        and decision["outcome"] == "approve"
        and decision["payout"] > 0
        and not connection.execute(
            select(t.payments).where(t.payments.c.claim_id == run.claim_id)
        ).fetchone()
    )
    if unpaid and not paused:
        if error and stored["error"] != error:
            connection.execute(
                t.runs.update().where(t.runs.c.id == run.id).values(error=error)
            )
            activity(connection, run.claim_id, run.id, "recovery", error)
        return
    if not decision and error is None:
        error = "The agent finished without recording a decision. Retry the claim."
    if error and decision:
        activity(connection, run.claim_id, run.id, "recovery", error)
        return
    state = "failed" if error else "paused" if paused else "completed"
    connection.execute(
        t.runs.update()
        .where(t.runs.c.id == run.id)
        .values(
            state=state, error=error, finished_at=None if paused else datetime.now(UTC)
        )
    )
    if error:
        failures = claim["failures"] + 1
        connection.execute(
            t.claims.update()
            .where(t.claims.c.id == run.claim_id)
            .values(
                failures=failures,
                last_error=error,
                state="needs_handler"
                if failures >= queue_runs.MAX_FAILURES
                else "waiting",
            )
        )
    activity(
        connection,
        run.claim_id,
        run.id,
        state,
        error or "Agent run paused for sign-off."
        if paused
        else error or "Agent run completed.",
    )
    if run.parent_id:
        connection.execute(
            t.tasks.update()
            .where(
                t.tasks.c.parent_id == run.parent_id, t.tasks.c.claim_id == run.claim_id
            )
            .values(
                state=queue_runs.terminal_state(connection, run.claim_id) or "todo",
                result=queue_runs.outcome_line(connection, run.claim_id),
            )
        )
