import asyncio
import time
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from agent import config, runtime
from agent.service import app
from agent.tests.test_agent import reply, scripted_model
from agent.tests.test_queue import parent_model
from backend import actions, agent_client, execution, queries, queue_runs, runs
from backend.agent_client import notify as notify_service
from backend.models import QueueRunInput, SignOffInput
from backend.tests.test_queue_runs import decide, plan


def wait_until(predicate):
    for _ in range(200):
        if predicate():
            return
        time.sleep(0.02)
    raise TimeoutError("Agent service did not reach the expected state.")


def test_service_health_notifications_and_named_execution(
    database, http_backend, monkeypatch
):
    monkeypatch.setattr(config, "model", lambda: scripted_model("approve", "1250"))
    run = runs.start("CLM-1001", "service-test")
    parent_id = run.parent_id
    assert parent_id is not None
    with TestClient(app) as service:
        assert service.get("/health").json() == {"status": "ok"}
        assert service.post(f"/runs/{run.parent_id}/start", json={}).status_code == 202
        wait_until(lambda: runs.current(run.claim_id).state == "paused")
        wait_until(lambda: queue_runs.get(parent_id).state == "completed")
        assert queries.detail(run.claim_id).payment is None
        actions.sign_off(run.claim_id, SignOffInput(handler_id="HND-01"))
        assert (
            service.post(f"/claims/{run.claim_id}/resume", json={}).status_code == 202
        )
        assert (
            service.post(f"/claims/{run.claim_id}/resume", json={}).status_code == 202
        )
        wait_until(lambda: queries.detail(run.claim_id).payment is not None)
        wait_until(lambda: runs.current(run.claim_id).state == "completed")
        assert runs.current(run.claim_id).id == run.id
        assert service.post("/recover", json={}).status_code == 202
    assert (
        len([event for event in runs.events(run.claim_id) if event.kind == "payment"])
        == 1
    )


def test_queue_service_uses_model_order_and_keeps_claim_evidence_out(
    database, http_backend, monkeypatch
):
    parent = queue_runs.start(
        QueueRunInput(thread_id="queue", claim_limit=2, claim_id=None)
    )
    ids = list(reversed(parent.snapshot))[:2]
    coordinator = parent_model(ids)
    original = runtime.queue.arun

    async def scripted(run_id):
        return await original(run_id, coordinator)

    monkeypatch.setattr(runtime.queue, "arun", scripted)
    monkeypatch.setattr(config, "model", lambda: scripted_model("decline", "0"))
    with TestClient(app):
        wait_until(lambda: queue_runs.get(parent.id).state == "completed")
    saved = queue_runs.get(parent.id)
    assert [task.claim_id for task in saved.tasks] == ids
    assert all(task.attempts == 1 for task in saved.tasks)
    assert "2 decisions" in (saved.summary or "")
    parent_context = "\n".join(
        str(message.content) for step in coordinator.inputs for message in step
    )
    assert "My flight home from Rome" not in parent_context


def test_coordinator_errors_are_bounded_and_visible(
    database, http_backend, monkeypatch
):
    parent = queue_runs.start(
        QueueRunInput(thread_id="failed-queue", claim_limit=1, claim_id=None)
    )
    calls = []

    async def fail(run_id):
        calls.append(run_id)
        raise ValueError("Synthetic coordinator error")

    monkeypatch.setattr(runtime.queue, "arun", fail)
    with TestClient(app):
        wait_until(lambda: queue_runs.get(parent.id).state == "failed")
    assert len(calls) == 2
    assert "ValueError" in (queue_runs.get(parent.id).error or "")


def test_notification_failures_preserve_saved_state(monkeypatch):
    # The notification client never owns the sign-off transaction.
    calls = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, path, **kwargs):
            calls.append(path)
            raise httpx.ConnectError("Synthetic offline")

    monkeypatch.setattr(agent_client.httpx, "AsyncClient", lambda **kwargs: Client())
    asyncio.run(notify_service("claim", "TEST"))
    assert calls == ["/claims/TEST/resume"]


def test_runtime_does_not_steal_an_active_lease(database, http_backend):
    run = runs.start("CLM-1001", "leased")
    assert execution.acquire(f"claim:{run.id}", uuid4())
    asyncio.run(runtime.claim(run.model_dump(mode="json")))
    assert runs.current(run.claim_id).state == "running"
    assert runs.events(run.claim_id)[-1].kind != "failed"


def test_saved_capped_queue_resumes_without_expanding_admission(
    database, http_backend, monkeypatch
):
    parent = queue_runs.start(
        QueueRunInput(thread_id="resumed", claim_limit=2, claim_id=None)
    )
    ids = parent.snapshot[:3]
    plan(parent, ids)
    first = queue_runs.delegate(parent.id, ids[0])
    decide(first)
    original = runtime.queue.arun
    model = scripted_model("decline", "0")
    model.responses = [
        reply("list_queue", {}, "read"),
        reply("work_claim", {"claim_id": ids[1]}, "work"),
        reply("reconcile", {}, "check"),
        reply("complete_run", {}, "finish"),
        AIMessage(content="Saved"),
    ]

    async def resume(run_id):
        return await original(run_id, model)

    monkeypatch.setattr(runtime.queue, "arun", resume)
    monkeypatch.setattr(config, "model", lambda: scripted_model("decline", "0"))
    with TestClient(app):
        wait_until(lambda: queue_runs.get(parent.id).state == "completed")
    saved = queue_runs.get(parent.id)
    assert [task.claim_id for task in saved.tasks if task.admitted] == ids[:2]
    assert [task.attempts for task in saved.tasks] == [1, 1, 0]
    assert runs.current(ids[0]).id == first.id
