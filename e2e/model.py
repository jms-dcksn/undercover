"""Deterministic models for the isolated stand-in service."""

import time

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import Field

from agent import checkpoints, graph, http
from agent.queue import arun as run_queue_agent
from e2e.fixtures import SCENARIOS


class ScriptedModel(FakeMessagesListChatModel):
    decision: dict = Field(default_factory=dict)

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        return RunnableLambda(lambda messages: schema(**self.decision))

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        time.sleep(0.15)
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def call(name: str, arguments: dict, identifier: str) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": arguments, "id": identifier}]
    )


def run_graph(attempt: dict, token: str) -> bool:
    claim_id = attempt["claim_id"]
    with http.sync_backend(token) as client:
        response = client.get(f"/api/agent/runs/{attempt['parent_id']}")
        response.raise_for_status()
        task = next(
            task for task in response.json()["tasks"] if task["claim_id"] == claim_id
        )
    if claim_id in ("E2E-FAIL", "HARNESS-TWICE") or (
        claim_id == "HARNESS-RETRY" and task["attempts"] == 1
    ):
        time.sleep(0.3)
        raise RuntimeError("Synthetic model failure")
    outcome, payout = SCENARIOS.get(claim_id, ("decline", "0.00"))
    messages = [
        call("read_claim", {}, "claim"),
        call("read_section", {"document": "wording", "section": 3}, "wording"),
        call("read_section", {"document": "manual", "section": 7}, "manual"),
        AIMessage(content="Ready"),
    ]
    model = ScriptedModel(
        responses=[*messages],
        decision={
            "outcome": outcome,
            "payout": payout,
            "explanation": (
                "The synthetic loss was assessed under section 3. "
                "The saved outcome follows the supplied evidence."
            ),
            "policy_section": 3,
        },
    )
    # A delayed resume makes signed-off work visibly in progress in the browser.
    if attempt["state"] == "paused":
        time.sleep(1)
    with checkpoints.saver() as saver:
        return graph.execute(attempt, saver, model, token)


async def run_queue(run_id):
    async with http.backend() as client:
        response = await client.get(f"/api/agent/runs/{run_id}")
        response.raise_for_status()
        parent = response.json()
    ids = sorted(
        parent["snapshot"], key=lambda value: (not value.startswith("HARNESS-"), value)
    )
    ids = ids[: parent["claim_limit"] or len(ids)]
    tasks = [
        {"claim_id": claim_id, "description": "Assess claim", "state": "todo"}
        for claim_id in ids
    ]
    messages = [
        call("list_queue", {}, "list"),
        call("write_todos", {"tasks": tasks}, "plan"),
    ]
    for index, claim_id in enumerate(ids):
        messages.append(call("work_claim", {"claim_id": claim_id}, f"claim-{index}"))
        if claim_id in ("HARNESS-RETRY", "HARNESS-TWICE"):
            messages.append(call("reconcile", {}, f"missing-{index}"))
            messages.append(call("complete_run", {}, f"premature-{index}"))
            messages.append(
                call("work_claim", {"claim_id": claim_id}, f"retry-{index}")
            )
    messages += [
        call("reconcile", {}, "check"),
        call("complete_run", {}, "finish"),
        AIMessage(content="Saved"),
    ]
    return await run_queue_agent(run_id, ScriptedModel(responses=[*messages]))
