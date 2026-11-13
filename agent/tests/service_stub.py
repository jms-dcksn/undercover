"""Subprocess fixture for crash tests; never used by normal startup."""

import os
import sys
import time
from pathlib import Path

import uvicorn
from langchain_core.messages import AIMessage

from agent import checkpoints, graph, http, runtime
from agent.tests.test_agent import StubModel, reply


class CrashModel(StubModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if os.getenv("CRASH_MARKER") and len(messages) > 2:
            Path(os.environ["CRASH_MARKER"]).write_text("checkpoint reached")
            time.sleep(60)
        if len(messages) > 2:
            self.responses = [AIMessage(content="Ready")]
            self.i = 0
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def run(attempt, token):
    model = CrashModel(
        responses=[
            reply("read_section", {"document": "wording", "section": 3}, "read"),
            AIMessage(content="Ready"),
        ],
        decision={
            "outcome": "approve",
            "payout": os.getenv("STUB_PAYOUT", "420.00"),
            "explanation": "Documented covered delay. Eligible costs are $420.",
            "policy_section": 3,
        },
    )
    with checkpoints.saver(f"claim:{attempt['id']}", token) as saver:
        return graph.execute(attempt, saver, model, token)


def payment_fault_client(factory, token=""):
    client = factory(token)

    def after_commit(response):
        if response.request.url.path.endswith("/payment") and response.is_success:
            Path(os.environ["CRASH_AFTER_PAYMENT_MARKER"]).write_text(
                "payment committed"
            )
            time.sleep(60)

    client.event_hooks["response"].append(after_commit)
    return client


if __name__ == "__main__":
    if os.getenv("CRASH_AFTER_PAYMENT_MARKER"):
        original_client = http.sync_backend
        http.sync_backend = lambda token="": payment_fault_client(
            original_client, token
        )
    runtime.run_graph = run
    uvicorn.run("agent.service:app", host="127.0.0.1", port=int(sys.argv[1]))
