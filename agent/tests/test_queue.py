import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from langchain_core.messages import AIMessage
from pydantic import Field

from agent.queue_tools import queue_tools
from agent.tests.test_agent import StubModel, reply


class CapturingModel(StubModel):
    inputs: list = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.inputs.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def parent_model(ids):
    tasks = [
        {"claim_id": claim_id, "description": "Assess claim", "state": "todo"}
        for claim_id in ids
    ]
    messages = [
        reply("list_queue", {}, "list"),
        reply("write_todos", {"tasks": tasks}, "plan"),
    ]
    for index, claim_id in enumerate(ids):
        messages.append(reply("work_claim", {"claim_id": claim_id}, str(index)))
    messages += [
        reply("reconcile", {}, "check"),
        reply("complete_run", {}, "finish"),
        AIMessage(content="Saved"),
    ]
    return CapturingModel(responses=[*messages])


def test_recovered_coordinator_watches_existing_attempt_without_delegating():
    requests = []
    parent = {
        "id": "parent",
        "tasks": [
            {
                "claim_id": "claim",
                "state": "in_progress",
                "result": "claim: decline $0.00; payment not due.",
            }
        ],
    }
    attempt = {
        "id": "attempt",
        "parent_id": "parent",
        "claim_id": "claim",
        "state": "completed",
        "deadline": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
    }

    def handle(request):
        requests.append(request.method)
        return httpx.Response(
            200, json=attempt if "/api/claims/" in request.url.path else parent
        )

    async def invoke():
        async with httpx.AsyncClient(
            base_url="http://test", transport=httpx.MockTransport(handle)
        ) as client:
            tool = next(
                tool
                for tool in queue_tools(client, "parent")
                if tool.name == "work_claim"
            )
            return await tool.ainvoke({"claim_id": "claim"})

    assert asyncio.run(invoke()) == parent["tasks"][0]["result"]
    assert set(requests) == {"GET"}
