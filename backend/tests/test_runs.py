from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend import actions, db, queue_runs, runs
from backend import tables as t
from backend.models import DecisionInput, Outcome


def decision(run, amount="0", outcome: Outcome = "decline"):
    return DecisionInput(
        run_id=run.id,
        outcome=outcome,
        payout=Decimal(amount),
        explanation="Synthetic documented loss. Section 3 applies.",
        policy_section=3,
    )


def test_failed_run_returns_to_waiting_and_new_thread(database):
    run = runs.start("CLM-1001", "test")
    assert run.parent_id is not None
    runs.finish(run, "Synthetic failure")
    assert runs.current(run.claim_id).state == "failed"
    with db.connect() as connection:
        assert (
            connection.execute(
                select(t.claims.c.failures).where(t.claims.c.id == run.claim_id)
            ).fetchone()["failures"]
            == 1
        )
    retry = queue_runs.delegate(run.parent_id, run.claim_id)
    assert retry.thread_id != run.thread_id
    runs.finish(retry, "Second failure")
    with db.connect() as connection:
        assert (
            connection.execute(
                select(t.claims.c.state).where(t.claims.c.id == run.claim_id)
            ).fetchone()["state"]
            == "needs_handler"
        )
    with pytest.raises(HTTPException):
        queue_runs.delegate(run.parent_id, run.claim_id)


def test_error_preserves_committed_decision_without_hidden_payment(database):
    run = runs.start("CLM-1001", "test")
    assert run.parent_id is not None
    actions.decide(run.claim_id, decision(run, "420", "approve"))
    runs.finish(run, "Lost checkpoint acknowledgement")
    assert runs.current(run.claim_id).state == "running"
    with db.connect() as connection:
        assert connection.execute(select(t.payments)).fetchone() is None
        assert (
            connection.execute(
                select(t.claims.c.failures).where(t.claims.c.id == run.claim_id)
            ).fetchone()["failures"]
            == 0
        )


def test_missing_decision_and_duplicate_finish_count_one_failure(database):
    run = runs.start("CLM-1001", "test")
    assert run.parent_id is not None
    runs.finish(run, None)
    runs.finish(run, None)
    assert "without recording a decision" in runs.events(run.claim_id)[-1].message
    with db.connect() as connection:
        assert (
            connection.execute(
                select(t.claims.c.failures).where(t.claims.c.id == run.claim_id)
            ).fetchone()["failures"]
            == 1
        )


def test_paused_attempt_and_completed_outcomes(database):
    run = runs.start("CLM-1001", "test")
    assert run.parent_id is not None
    actions.decide(run.claim_id, decision(run, "1250", "approve"))
    runs.finish(run, None)
    assert runs.current(run.claim_id).state == "paused"
    assert queue_runs.reconcile(run.parent_id).ready
    queue_runs.complete(run.parent_id)
    with db.connect() as connection:
        assert connection.execute(select(t.payments)).fetchone() is None
