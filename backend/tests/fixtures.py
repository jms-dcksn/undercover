"""Offline fixtures: every test owns its SQLite business and checkpoint files."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agent import http
from backend import agent_client, db, manage
from backend import tables as t
from backend.main import app


@pytest.fixture(autouse=True)
def disable_external_tracing(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "SQLITE_DATABASE_URL", f"sqlite:///{tmp_path / 'business.sqlite'}"
    )
    monkeypatch.setenv("CHECKPOINT_SQLITE_PATH", str(tmp_path / "checkpoints.sqlite"))
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")

    async def notify(*args):
        pass

    monkeypatch.setattr(agent_client, "notify", notify)
    yield
    db.engine(db.database_url()).dispose()
    db.clear_engines()


@pytest.fixture
def database():
    manage.initialize_test()
    manage.seed()
    return db.database_url()


@pytest.fixture
def claim_run(database):
    run_id = uuid4()
    with db.connect() as connection:
        original = dict(
            connection.execute(
                select(t.claims).where(t.claims.c.id == "CLM-1001")
            ).fetchone()
        )
        original.update(
            id="TEST-CLAIM",
            state="in_progress",
            payload={**original["payload"], "claim_id": "TEST-CLAIM"},
        )
        connection.execute(t.claims.insert().values(**original))
        connection.execute(
            t.runs.insert().values(
                id=run_id,
                claim_id="TEST-CLAIM",
                thread_id="test-thread",
                state="running",
                deadline=datetime.now(UTC) + timedelta(seconds=120),
            )
        )
    return str(run_id)


@pytest.fixture
def http_backend(monkeypatch):
    def sync_client(token=""):
        browser = TestClient(app)

        def handle(request):
            result = browser.request(
                request.method,
                str(request.url),
                content=request.content,
                headers=request.headers,
            )
            return httpx.Response(
                result.status_code, content=result.content, headers=result.headers
            )

        return httpx.Client(
            base_url="http://test",
            transport=httpx.MockTransport(handle),
            headers={"X-Execution-Token": token},
        )

    monkeypatch.setattr(http, "sync_backend", sync_client)
    monkeypatch.setattr(
        http,
        "backend",
        lambda: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"X-Execution-Token": http.execution_token.get()},
            event_hooks={"request": [http.trace_request]},
        ),
    )
