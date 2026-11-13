import asyncio
import json
from functools import cache
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import telemetry
from agent import main
from agent.tests.test_agent import StubModel, scripted_model
from backend import actions, runs
from backend.models import SignOffInput


class TracedModel(StubModel):
    model_name: str = "synthetic-model"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        result = super()._generate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )
        message = result.generations[0].message
        assert isinstance(message, AIMessage)
        message.usage_metadata = {
            "input_tokens": 10,
            "output_tokens": 2,
            "total_tokens": 12,
        }
        message.response_metadata = {"model_name": "synthetic-model"}
        return result


@pytest.fixture
def tracing(monkeypatch):
    key = f"pk-lf-test-{uuid4()}"
    secret = f"sk-lf-test-{uuid4()}"
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", key)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", secret)
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://localhost")
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "false")
    exporter = InMemorySpanExporter()
    client = Langfuse(
        public_key=key,
        secret_key=secret,
        base_url="http://localhost",
        environment="test",
        tracer_provider=TracerProvider(),
        span_exporter=exporter,
        mask_otel_spans=telemetry.mask_spans,
    )

    @cache
    def local_client():
        return client

    monkeypatch.setattr(telemetry, "_client", local_client)
    yield client, exporter
    client.shutdown()


def spans(tracing):
    client, exporter = tracing
    client.flush()
    return exporter.get_finished_spans()


def test_disabled_and_incomplete_configuration_do_not_initialize(monkeypatch):
    def unexpected_client():
        pytest.fail("Disabled tracing initialized a client")

    monkeypatch.setattr(telemetry, "_client", unexpected_client)
    assert telemetry.callbacks() == []
    with telemetry.observation("process-queue", "test", {}) as observation:
        assert observation is None
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "true")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    assert telemetry.callbacks() == []
    headers = {}
    telemetry.inject_headers(headers)
    assert headers == {}


def test_claim_session_spans_pause_and_resume(claim_run, http_backend, tracing):
    model = TracedModel(
        responses=scripted_model("approve", "1250").responses,
        decision=scripted_model("approve", "1250").decision,
    )
    assert main.run("TEST-CLAIM", "test-thread", model) == "Waiting for sign-off."
    actions.sign_off("TEST-CLAIM", SignOffInput(handler_id="HND-01"))
    assert main.run("TEST-CLAIM", "test-thread", model) == "Decision recorded."
    other = runs.start("CLM-1002", "other-session")
    main.run(
        "CLM-1002", other.thread_id, TracedModel(responses=[AIMessage(content="Ready")])
    )
    captured = spans(tracing)
    roots = [span for span in captured if span.name == "process-claim"]
    assert len(roots) == 3
    assert [span.attributes["session.id"] for span in roots].count(
        "TEST-CLAIM:test-thread"
    ) == 2
    assert {span.attributes["session.id"] for span in roots} == {
        "TEST-CLAIM:test-thread",
        f"CLM-1002:{other.thread_id}",
    }
    generations = [
        span
        for span in captured
        if span.attributes.get("langfuse.observation.type") == "generation"
    ]
    assert generations
    assert any(
        span.attributes.get("langfuse.observation.model.name") == "synthetic-model"
        and json.loads(span.attributes["langfuse.observation.usage_details"])["input"]
        == 10
        for span in generations
    )
    assert "Covered expenses" not in repr([dict(span.attributes) for span in captured])
    assert all(not span.events for span in captured)


def test_error_and_cancellation_do_not_export_raw_exceptions(tracing):
    for error in (ValueError("PRIVATE ERROR"), asyncio.CancelledError("PRIVATE ERROR")):
        with (
            pytest.raises(type(error)),
            telemetry.observation("process-claim", "test", {}),
        ):
            raise error
    captured = spans(tracing)
    assert len(captured) == 2
    assert all(
        span.attributes["langfuse.observation.level"] == "ERROR" for span in captured
    )
    assert "PRIVATE ERROR" not in repr([dict(span.attributes) for span in captured])
    assert all(not span.events for span in captured)


def test_shutdown_only_drains_an_initialized_client(monkeypatch):
    telemetry._client.cache_clear()
    telemetry.flush()
    telemetry.shutdown()


def test_script_invocations_flush_without_closing_shared_client(
    claim_run, http_backend, tracing
):
    model = TracedModel(responses=scripted_model("refer", "0").responses)
    main.run("TEST-CLAIM", "test-thread", model)
    captured = tracing[1].get_finished_spans()
    assert sum(span.name == "process-claim" for span in captured) == 1


@pytest.mark.parametrize("capture", ["true", "false"])
def test_client_applies_content_policy(monkeypatch, capture):
    options = []
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", capture)
    monkeypatch.setattr(telemetry, "Langfuse", lambda **kwargs: options.append(kwargs))
    telemetry._client.cache_clear()
    telemetry._client()
    assert options[0]["environment"] == "development"
    assert options[0]["mask_otel_spans"] == (
        None if capture == "true" else telemetry.mask_spans
    )
    telemetry._client.cache_clear()
