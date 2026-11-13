"""HTTP clients and scoped observable tool execution."""

import json
from contextvars import ContextVar

import httpx

import telemetry
from agent.config import backend_url

execution_token: ContextVar[str] = ContextVar("agent_execution_token", default="")


async def trace_request(request: httpx.Request) -> None:
    telemetry.inject_headers(request.headers)


def backend() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=backend_url(),
        timeout=30,
        headers={"X-Execution-Token": execution_token.get()},
        event_hooks={"request": [trace_request]},
    )


def sync_backend(token: str = "") -> httpx.Client:
    headers = {"X-Execution-Token": token}
    telemetry.inject_headers(headers)
    return httpx.Client(base_url=backend_url(), timeout=30, headers=headers)


class ClaimHTTP:
    """Record real tool calls and return backend refusals to the model."""

    def __init__(self, client, claim_path: str, run_id: str):
        self.client = client
        self.claim_path = claim_path
        self.event_path = f"{claim_path}/runs/{run_id}/activity"

    def event(self, kind: str, message: str) -> None:
        response = self.client.post(
            self.event_path, json={"kind": kind, "message": message}
        )
        response.raise_for_status()

    def call(self, name: str, method: str, path: str, body: dict | None) -> str:
        self.event("tool_started", name)
        try:
            response = self.client.request(method, path, json=body)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            self.event(
                "tool_error",
                f"{name}: request rejected ({error.response.status_code}).",
            )
            return json.dumps(
                {"error": error.response.json(), "status": error.response.status_code}
            )
        self.event("tool_finished", name)
        return response.text
