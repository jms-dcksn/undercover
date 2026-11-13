"""Stored queue scope, admission and reconciliation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend import tables as t
from backend.db import Connection, Row, connect
from backend.models import (
    QueueRunInput,
    QueueRunRecord,
    Reconciliation,
    RunRecord,
    TasksInput,
)
from backend.ownership import assert_owner
from backend.records import activity, lock_claim, required

ATTEMPT_SECONDS = 120
OVERHEAD_SECONDS = 60
MAX_FAILURES = 2


def read_row(connection: Connection, run_id: UUID, *, active: bool = False) -> Row:
    row = required(
        connection.execute(
            select(t.queue_runs).where(t.queue_runs.c.id == run_id).with_for_update()
        ).fetchone(),
        "Queue run",
    )
    if active:
        assert_owner(connection, f"parent:{run_id}")
    if active and row["state"] != "running":
        raise HTTPException(409, "Queue run is no longer active.")
    return row


def record(connection: Connection, row: Row) -> QueueRunRecord:
    attempts = (
        select(func.count())
        .where(
            t.runs.c.parent_id == t.tasks.c.parent_id,
            t.runs.c.claim_id == t.tasks.c.claim_id,
        )
        .correlate(t.tasks)
        .scalar_subquery()
    )
    tasks = connection.execute(
        select(
            t.tasks,
            t.claims.c.failures,
            t.claims.c.last_error.label("error"),
            attempts.label("attempts"),
        )
        .join(t.claims)
        .where(t.tasks.c.parent_id == row["id"])
        .order_by(t.tasks.c.position)
    ).fetchall()
    return QueueRunRecord.model_validate({**row, "tasks": tasks})


def get(run_id: UUID) -> QueueRunRecord:
    with connect() as connection:
        return record(connection, read_row(connection, run_id))


def latest() -> QueueRunRecord | None:
    with connect() as connection:
        row = connection.execute(
            select(t.queue_runs).order_by(t.queue_runs.c.created_at.desc()).limit(1)
        ).fetchone()
        return record(connection, dict(row)) if row else None


def start(request: QueueRunInput, *, legacy: bool = False) -> QueueRunRecord:
    try:
        with connect() as connection:
            existing = connection.execute(
                select(t.queue_runs)
                .where(t.queue_runs.c.state == "running")
                .with_for_update()
            ).fetchone()
            if existing:
                return record(connection, dict(existing))
            if (
                request.claim_id
                and lock_claim(connection, request.claim_id)["state"] != "waiting"
            ):
                raise HTTPException(409, "Only a waiting claim can be started.")
            query = select(t.claims.c.id).where(
                t.claims.c.state == "waiting",
                ~select(t.decisions.c.claim_id)
                .where(t.decisions.c.claim_id == t.claims.c.id)
                .exists(),
            )
            if request.claim_id:
                query = query.where(t.claims.c.id == request.claim_id)
            snapshot = [
                row["id"]
                for row in connection.execute(query.order_by(t.claims.c.id)).fetchall()
            ]
            count = min(len(snapshot), request.claim_limit or len(snapshot))
            row = connection.execute(
                t.queue_runs.insert()
                .values(
                    id=uuid4(),
                    thread_id=request.thread_id,
                    mode="named" if request.claim_id else "queue",
                    claim_id=request.claim_id,
                    claim_limit=request.claim_limit,
                    snapshot=snapshot,
                    state="running",
                    deadline=datetime.now(UTC)
                    + timedelta(seconds=OVERHEAD_SECONDS + count * ATTEMPT_SECONDS * 2),
                    legacy=legacy,
                )
                .returning(t.queue_runs)
            ).fetchone()
            return record(connection, required(row, "Queue run"))
    except IntegrityError as error:
        raise HTTPException(409, "Another queue or named run is active.") from error


def terminal_state(connection: Connection, claim_id: str) -> str | None:
    row = required(
        connection.execute(
            select(
                t.claims.c.state,
                t.decisions.c.outcome,
                t.decisions.c.payout,
                t.payments.c.claim_id.label("paid"),
            )
            .select_from(
                t.claims.outerjoin(t.decisions).outerjoin(
                    t.payments, t.payments.c.claim_id == t.claims.c.id
                )
            )
            .where(t.claims.c.id == claim_id)
        ).fetchone(),
        "Claim",
    )
    if (
        row["state"] in ("needs_handler", "waiting_for_sign_off")
        or row["outcome"] == "refer"
    ):
        return "left_for_handler"
    if row["outcome"]:
        if row["outcome"] == "approve" and row["payout"] > 0 and not row["paid"]:
            return None
        return "done"
    return None


def write_tasks(run_id: UUID, request: TasksInput) -> QueueRunRecord:
    ids = [task.claim_id for task in request.tasks]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Tasks must have unique claim IDs.")
    with connect() as connection:
        parent = read_row(connection, run_id, active=True)
        stored = connection.execute(
            select(t.tasks).where(t.tasks.c.parent_id == run_id)
        ).fetchall()
        if any(row["claim_id"] not in ids for row in stored if row["admitted"]):
            raise HTTPException(409, "Admitted work cannot be deleted.")
        for position, task in enumerate(request.tasks):
            if task.claim_id not in parent["snapshot"]:
                raise HTTPException(422, "Task claim is outside this run snapshot.")
            validate_task(connection, run_id, task.claim_id, task.state)
            key = (t.tasks.c.parent_id == run_id) & (
                t.tasks.c.claim_id == task.claim_id
            )
            values = {
                "position": position,
                "description": task.description,
                "state": task.state,
            }
            if any(row["claim_id"] == task.claim_id for row in stored):
                connection.execute(t.tasks.update().where(key).values(**values))
            else:
                connection.execute(
                    t.tasks.insert().values(
                        parent_id=run_id, claim_id=task.claim_id, **values
                    )
                )
        connection.execute(
            t.tasks.delete().where(
                t.tasks.c.parent_id == run_id, t.tasks.c.claim_id.not_in(ids)
            )
        )
        return record(connection, parent)


def validate_task(
    connection: Connection, parent_id: UUID, claim_id: str, state: str
) -> None:
    terminal = terminal_state(connection, claim_id)
    active = connection.execute(
        select(t.runs.c.id).where(
            t.runs.c.parent_id == parent_id,
            t.runs.c.claim_id == claim_id,
            t.runs.c.state == "running",
        )
    ).fetchone()
    if terminal and state != terminal:
        raise HTTPException(409, f"Recorded outcome requires {terminal}.")
    if not terminal and state in ("done", "left_for_handler"):
        raise HTTPException(409, "No recorded terminal outcome for this task.")
    if not terminal and (state == "in_progress") != bool(active):
        raise HTTPException(409, "Task progress must match its active attempt.")


def delegate(run_id: UUID, claim_id: str) -> RunRecord:
    with connect() as connection:
        parent = read_row(connection, run_id, active=True)
        if claim_id not in parent["snapshot"]:
            raise HTTPException(409, "Claim is outside this run snapshot.")
        task = required(
            connection.execute(
                select(t.tasks).where(
                    t.tasks.c.parent_id == run_id, t.tasks.c.claim_id == claim_id
                )
            ).fetchone(),
            "Planned task",
        )
        active = connection.execute(
            select(t.runs).where(
                t.runs.c.parent_id == run_id, t.runs.c.state == "running"
            )
        ).fetchone()
        if active:
            raise HTTPException(409, "Wait for the active claim attempt first.")
        admitted = connection.execute(
            select(func.count().label("n")).where(
                t.tasks.c.parent_id == run_id, t.tasks.c.admitted
            )
        ).fetchone()
        if (
            not task["admitted"]
            and parent["claim_limit"] is not None
            and admitted
            and admitted["n"] >= parent["claim_limit"]
        ):
            raise HTTPException(409, "Distinct claim cap reached.")
        claim = lock_claim(connection, claim_id)
        if claim["state"] != "waiting" or claim["failures"] >= MAX_FAILURES:
            raise HTTPException(409, "Claim is not eligible for another attempt.")
        row = connection.execute(
            t.runs.insert()
            .values(
                id=uuid4(),
                claim_id=claim_id,
                thread_id=str(uuid4()),
                parent_id=run_id,
                state="running",
                deadline=datetime.now(UTC) + timedelta(seconds=ATTEMPT_SECONDS),
            )
            .returning(t.runs)
        ).fetchone()
        attempt = RunRecord.model_validate(row)
        connection.execute(
            t.claims.update()
            .where(t.claims.c.id == claim_id)
            .values(state="in_progress")
        )
        connection.execute(
            t.tasks.update()
            .where(t.tasks.c.parent_id == run_id, t.tasks.c.claim_id == claim_id)
            .values(admitted=True, state="in_progress")
        )
        activity(
            connection, claim_id, attempt.id, "started", "Fresh claim attempt started."
        )
        return attempt


def reconcile_in(connection: Connection, parent: Row) -> Reconciliation:
    active_query = (
        select(t.runs.c.id)
        .where(
            t.runs.c.parent_id == t.tasks.c.parent_id,
            t.runs.c.claim_id == t.tasks.c.claim_id,
            t.runs.c.state == "running",
        )
        .correlate(t.tasks)
        .exists()
    )
    tasks = connection.execute(
        select(
            t.tasks,
            t.claims.c.state.label("claim_state"),
            active_query.label("active_attempt"),
        )
        .join(t.claims)
        .where(t.tasks.c.parent_id == parent["id"], t.tasks.c.admitted)
        .order_by(t.tasks.c.position)
    ).fetchall()
    admitted = {task["claim_id"] for task in tasks}
    slots = max(0, (parent["claim_limit"] or len(parent["snapshot"])) - len(admitted))
    missing = [claim_id for claim_id in parent["snapshot"] if claim_id not in admitted]
    retry = [task["claim_id"] for task in tasks if task["claim_state"] == "waiting"]
    active = [task["claim_id"] for task in tasks if task["active_attempt"]]
    return Reconciliation(
        ready=not active and not retry and (not missing or slots == 0),
        missing=missing if slots else [],
        retry=retry,
        active=active,
        slots_remaining=slots,
        outside_cap=max(0, len(missing) - slots),
    )


def reconcile(run_id: UUID) -> Reconciliation:
    with connect() as connection:
        return reconcile_in(connection, read_row(connection, run_id, active=True))


def complete(run_id: UUID) -> QueueRunRecord:
    with connect() as connection:
        parent = read_row(connection, run_id, active=True)
        result = reconcile_in(connection, parent)
        if not result.ready:
            raise HTTPException(409, result.model_dump())
        tasks = connection.execute(
            select(
                t.tasks,
                t.claims.c.failures,
                t.decisions.c.outcome,
                t.payments.c.claim_id.label("paid"),
            )
            .select_from(t.tasks.join(t.claims))
            .outerjoin(t.decisions, t.decisions.c.claim_id == t.claims.c.id)
            .outerjoin(t.payments, t.payments.c.claim_id == t.claims.c.id)
            .where(t.tasks.c.parent_id == run_id, t.tasks.c.admitted)
        ).fetchall()
        summary = (
            f"{len(tasks)} claims handled; "
            f"{sum(bool(x['outcome']) for x in tasks)} decisions; "
            f"{sum(bool(x['paid']) for x in tasks)} payments; "
            f"{sum(x['failures'] > 0 for x in tasks)} claims with failures; "
            f"{sum(x['state'] == 'left_for_handler' for x in tasks)} left for handler; "
            f"{result.outside_cap} outside cap."
        )
        row = connection.execute(
            t.queue_runs.update()
            .where(t.queue_runs.c.id == run_id)
            .values(state="completed", summary=summary, finished_at=datetime.now(UTC))
            .returning(t.queue_runs)
        ).fetchone()
        return record(connection, required(row, "Queue run"))


def outcome_line(connection: Connection, claim_id: str) -> str:
    row = required(
        connection.execute(
            select(
                t.claims.c.state,
                t.claims.c.failures,
                t.claims.c.last_error,
                t.decisions.c.outcome,
                t.decisions.c.payout,
                t.payments.c.amount,
            )
            .select_from(
                t.claims.outerjoin(t.decisions).outerjoin(
                    t.payments, t.payments.c.claim_id == t.claims.c.id
                )
            )
            .where(t.claims.c.id == claim_id)
        ).fetchone(),
        "Claim",
    )
    if row["outcome"]:
        payment = "paid" if row["amount"] else "pending"
        if row["state"] == "waiting_for_sign_off":
            payment = "blocked for sign-off"
        if row["outcome"] != "approve" or row["payout"] == 0:
            payment = "not due"
        return f"{claim_id}: {row['outcome']} ${row['payout']:,.2f}; payment {payment}."
    return (
        f"{claim_id}: technical failure {row['failures']}/2; "
        f"{row['state']}; {row['last_error']}"
    )
