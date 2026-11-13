from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import actions, agent_client, db, execution, ownership, runs
from backend import tables as t
from backend.main import app
from backend.models import DecisionInput

client = TestClient(app)


def test_backend_restart_preserves_same_attempt(database):
    run = runs.start("CLM-1001", "test")
    with TestClient(app) as restarted:
        result = restarted.get(f"/api/claims/{run.claim_id}/run").json()
    assert result["id"] == str(run.id)
    assert result["state"] == "running"
    assert execution.pending()["attempts"][0]["thread_id"] == run.thread_id


def test_lease_fences_stale_executor_and_preserves_attempt(database):
    run = runs.start("CLM-1001", "test")
    key = f"claim:{run.id}"
    first, second = uuid4(), uuid4()
    assert execution.acquire(key, first)
    assert not execution.acquire(key, second)
    token = ownership.request_token.set(str(first))
    try:
        execution.reserve_call(run.claim_id, run.id)
    finally:
        ownership.request_token.reset(token)
    with db.connect() as connection:
        connection.execute(
            t.execution_leases.update().values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
        )
    assert execution.acquire(key, second)
    token = ownership.request_token.set(str(first))
    try:
        with pytest.raises(HTTPException, match="409"):
            execution.reserve_call(run.claim_id, run.id)
        execution.release(key, first)
    finally:
        ownership.request_token.reset(token)
    token = ownership.request_token.set(str(second))
    try:
        assert execution.reserve_call(run.claim_id, run.id)["calls"] == 2
    finally:
        ownership.request_token.reset(token)
    assert runs.current(run.claim_id).id == run.id


def test_signoff_is_committed_with_service_offline(database, monkeypatch):
    async def offline(*args):
        pass

    monkeypatch.setattr(agent_client, "notify", offline)
    run = runs.start("CLM-1001", "test")
    actions.decide(
        run.claim_id,
        DecisionInput(
            run_id=run.id,
            outcome="approve",
            payout=Decimal("1250"),
            explanation="Covered loss. Handler sign-off is required.",
            policy_section=3,
        ),
    )
    runs.finish(run, None)
    assert execution.pending()["attempts"] == []
    result = client.post(
        f"/api/claims/{run.claim_id}/sign-off", json={"handler_id": "HND-01"}
    )
    assert result.status_code == 200
    detail = client.get(f"/api/claims/{run.claim_id}").json()
    assert detail["summary"]["state"] == "in_progress"
    assert detail["payment"] is None
    assert execution.pending()["attempts"][0]["id"] == str(run.id)
