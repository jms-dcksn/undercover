"""Recover saved work and execute agents outside the backend process."""

import asyncio
import logging
from contextlib import suppress
from uuid import uuid4

import httpx

import telemetry
from agent import checkpoints, graph, http, queue

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 0.5
HEARTBEAT_SECONDS = 1


async def heartbeat(client, lease, task):
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            response = await client.post("/api/agent/lease", json=lease)
            response.raise_for_status()
            if response.json()["acquired"]:
                continue
        except httpx.HTTPError:
            logger.warning("Execution lease renewal failed.")
        task.cancel()
        return


async def leased(key: str, operation):
    """Fence an invocation and release ownership without marking cancellation failed."""
    token = str(uuid4())
    lease = {"key": key, "token": token}
    async with http.backend() as client:
        response = await client.post("/api/agent/lease", json=lease)
        response.raise_for_status()
        if not response.json()["acquired"]:
            return
        context = http.execution_token.set(token)
        task = asyncio.create_task(operation(token))
        renew = asyncio.create_task(heartbeat(client, lease, task))
        try:
            await task
        finally:
            renew.cancel()
            with suppress(asyncio.CancelledError):
                await renew
            http.execution_token.reset(context)
            with suppress(httpx.HTTPError):
                await client.post("/api/agent/release", json=lease)


def run_graph(attempt: dict, token: str) -> bool:
    with checkpoints.saver(f"claim:{attempt['id']}", token) as saver:
        return graph.execute(attempt, saver, token=token)


async def claim(attempt: dict):
    async def execute(token):
        error = None
        try:
            await asyncio.to_thread(run_graph, attempt, token)
        except Exception as exception:
            logger.exception("Claim %s failed", attempt["claim_id"])
            error = (
                f"Agent run failed ({type(exception).__name__}). Check the server log."
            )
        async with http.backend() as client:
            response = await client.post(
                f"/api/claims/{attempt['claim_id']}/runs/{attempt['id']}/finish",
                json={"error": error},
            )
            response.raise_for_status()

    await leased(f"claim:{attempt['id']}", execute)


async def parent(parent: dict):
    async def execute(token):
        async with http.backend() as client:
            if parent["mode"] == "named":
                await named(client, parent)
                return
            for retry in range(2):
                try:
                    with telemetry.observation(
                        "process-queue", parent["id"], {"run_id": parent["id"]}
                    ):
                        await queue.arun(parent["id"])
                    response = await client.get(f"/api/agent/runs/{parent['id']}")
                    response.raise_for_status()
                    if response.json()["state"] == "running":
                        response = await client.post(
                            f"/api/agent/runs/{parent['id']}/complete"
                        )
                        response.raise_for_status()
                    return
                except Exception as error:
                    saved = await client.get(f"/api/agent/runs/{parent['id']}")
                    saved.raise_for_status()
                    if saved.json()["state"] == "completed":
                        return
                    if retry:
                        response = await client.post(
                            f"/api/agent/runs/{parent['id']}/fail",
                            json={
                                "error": (
                                    f"Coordinator failed ({type(error).__name__}). "
                                    "Check server log."
                                )
                            },
                        )
                        response.raise_for_status()
                        return
                    logger.exception("Reconstructing coordinator from saved work.")

    await leased(f"parent:{parent['id']}", execute)


async def named(client, parent):
    path = f"/api/agent/runs/{parent['id']}"
    response = await client.get(path)
    response.raise_for_status()
    if not response.json()["tasks"]:
        response = await client.put(
            path + "/tasks",
            json={
                "tasks": [
                    {
                        "claim_id": parent["claim_id"],
                        "description": "Work named claim",
                        "state": "todo",
                    }
                ]
            },
        )
        response.raise_for_status()
    while True:
        response = await client.get(path + "/reconciliation")
        response.raise_for_status()
        check = response.json()
        if check["ready"]:
            response = await client.post(path + "/complete")
            response.raise_for_status()
            return
        if check["active"]:
            await asyncio.sleep(INTERVAL_SECONDS)
            continue
        claim_id = (check["retry"] or check["missing"])[0]
        response = await client.post(path + "/delegate", json={"claim_id": claim_id})
        response.raise_for_status()


class Runtime:
    """One coordinator with independently awaited synchronous claim work."""

    def __init__(self):
        self.tasks: dict[str, asyncio.Task] = {}
        self.claim_lock = asyncio.Lock()
        self.wake = asyncio.Event()

    async def serialized_claim(self, attempt):
        async with self.claim_lock:
            await claim(attempt)

    async def scan(self):
        for key, task in list(self.tasks.items()):
            if task.done():
                self.tasks.pop(key)
                if not task.cancelled() and task.exception():
                    logger.error(
                        "Agent execution ended: %s", type(task.exception()).__name__
                    )
        async with http.backend() as client:
            response = await client.get("/api/agent/pending")
            response.raise_for_status()
            pending = response.json()
        # Resume attempts before starting or reconstructing a coordinator.
        for kind, records, operation in (
            ("claim", pending["attempts"], self.serialized_claim),
            ("parent", pending["parents"], parent),
        ):
            for record in records:
                key = f"{kind}:{record['id']}"
                if key in self.tasks:
                    continue
                self.tasks[key] = asyncio.create_task(operation(record))

    async def watch(self):
        while True:
            try:
                await self.scan()
            except httpx.HTTPError:
                logger.warning("Backend unavailable; recovery will retry.")
            self.wake.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), timeout=INTERVAL_SECONDS)

    async def stop(self):
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        checkpoints.shutdown()
        telemetry.shutdown()
