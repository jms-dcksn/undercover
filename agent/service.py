"""Independent agent HTTP service; business state lives behind the backend API."""

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from pydantic import BaseModel

from agent.runtime import Runtime


class RecoveryInput(BaseModel):
    pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    runtime = Runtime()
    app.state.runtime = runtime
    watcher = asyncio.create_task(runtime.watch())
    try:
        yield
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher
        await runtime.stop()


app = FastAPI(title="UnderCover Agent", lifespan=lifespan)


@app.get("/health", operation_id="agent_health")
def health() -> dict[str, str]:
    """Check that the agent service is running."""
    return {"status": "ok"}


@app.post("/recover", operation_id="recover_agent_work", status_code=202)
async def recover(request: RecoveryInput) -> dict[str, str]:
    """Wake recovery of committed pending work without waiting for payment."""
    return {"status": "accepted"}


@app.post("/runs/{run_id}/start", operation_id="start_agent_run", status_code=202)
async def start_run(run_id: str, request: RecoveryInput) -> dict[str, str]:
    """Wake execution of a committed queue or named run."""
    app.state.runtime.wake.set()
    return {"run_id": run_id, "status": "accepted"}


@app.post(
    "/claims/{claim_id}/resume", operation_id="resume_agent_claim", status_code=202
)
async def resume_claim(claim_id: str, request: RecoveryInput) -> dict[str, str]:
    """Wake a saved claim after delegation or handler sign-off."""
    app.state.runtime.wake.set()
    return {"claim_id": claim_id, "status": "accepted"}
