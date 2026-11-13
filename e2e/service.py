"""Stand-in on port 8003: real service, graph and HTTP with scripted models."""

import os
from tempfile import TemporaryDirectory

import uvicorn

from agent import runtime
from agent.service import app
from e2e import model

notifications = []


@app.middleware("http")
async def record_notification(request, call_next):
    if request.method == "POST":
        notifications.append(request.url.path)
    return await call_next(request)


@app.get("/notifications", operation_id="test_notifications")
def notification_count() -> dict[str, int]:
    """Read delivery evidence from the isolated service."""
    return {"count": len(notifications)}


def main() -> None:
    with TemporaryDirectory(prefix="undercover-agent-e2e-") as directory:
        os.environ.pop("DATABASE_URL", None)
        os.environ["BACKEND_URL"] = "http://127.0.0.1:8010"
        os.environ["CHECKPOINT_SQLITE_PATH"] = f"{directory}/checkpoints.sqlite"
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
        os.environ["OPENROUTER_API_KEY"] = ""
        runtime.run_graph = model.run_graph
        runtime.queue.arun = model.run_queue
        uvicorn.run(app, host="127.0.0.1", port=8003)


if __name__ == "__main__":
    main()
