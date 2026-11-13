import asyncio
import os
import socket
import sys

import httpx
import pytest

from backend import queue_runs, runs


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def launch(module, args, port, path, env):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        module,
        *args,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", timeout=1
    ) as client:
        for _ in range(100):
            try:
                if (await client.get(path)).status_code == 200:
                    return process
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.05)
    process.kill()
    await process.wait()
    raise TimeoutError("Test process did not start.")


async def scenario(tmp_path, restart_backend, crash_after_payment):
    backend_port, agent_port = free_port(), free_port()
    marker = tmp_path / "checkpoint-reached"
    env = {
        **os.environ,
        "BACKEND_URL": f"http://127.0.0.1:{backend_port}",
        "UNDERCOVER_AGENT": f"http://127.0.0.1:{agent_port}",
        "OPENROUTER_API_KEY": "",
        ("CRASH_AFTER_PAYMENT_MARKER" if crash_after_payment else "CRASH_MARKER"): str(
            marker
        ),
    }
    backend = await launch(
        "uvicorn",
        ["backend.main:app", "--port", str(backend_port)],
        backend_port,
        "/api/health",
        env,
    )
    service = None
    try:
        attempt = runs.start("CLM-1001", "restart-test")
        assert attempt.parent_id is not None
        service = await launch(
            "agent.tests.service_stub", [str(agent_port)], agent_port, "/health", env
        )
        for _ in range(100):
            if marker.exists():
                break
            await asyncio.sleep(0.05)
        assert marker.exists(), "Graph never reached its second model step."
        service.kill()
        await service.wait()
        assert runs.current(attempt.claim_id).id == attempt.id
        env.pop("CRASH_AFTER_PAYMENT_MARKER" if crash_after_payment else "CRASH_MARKER")
        if restart_backend:
            backend.terminate()
            await backend.wait()
            backend = await launch(
                "uvicorn",
                ["backend.main:app", "--port", str(backend_port)],
                backend_port,
                "/api/health",
                env,
            )
        service = await launch(
            "agent.tests.service_stub", [str(agent_port)], agent_port, "/health", env
        )
        async with httpx.AsyncClient(base_url=env["BACKEND_URL"]) as client:
            detail = {}
            for _ in range(200):
                response = await client.get(f"/api/claims/{attempt.claim_id}")
                detail = response.json()
                if detail["payment"] and detail["run"]["state"] == "completed":
                    break
                await asyncio.sleep(0.05)
        assert detail["run"]["id"] == str(attempt.id)
        assert detail["run"]["thread_id"] == attempt.thread_id
        assert detail["summary"]["failures"] == 0
        assert detail["payment"]["amount"] == "420.00"
        assert len(queue_runs.get(attempt.parent_id).tasks) == 1
        events = runs.events(attempt.claim_id)
        assert sum(event.kind == "decision" for event in events) == 1
        assert sum(event.kind == "payment" for event in events) == 1
        assert sum(event.kind == "tool_finished" for event in events) == 1
    finally:
        for process in (service, backend):
            if process and process.returncode is None:
                process.kill()
                await process.wait()


@pytest.mark.parametrize(
    ("restart_backend", "crash_after_payment"),
    [(False, False), (True, False), (True, True)],
)
def test_killed_service_resumes_same_checkpoint_and_attempt(
    database, tmp_path, restart_backend, crash_after_payment
):
    asyncio.run(scenario(tmp_path, restart_backend, crash_after_payment))
