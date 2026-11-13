from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import Field, ValidationError
from sqlalchemy import select

from agent import config, http, main
from agent.tools import claim_tools
from backend import tables as t
from backend.db import connect


class StubModel(FakeMessagesListChatModel):
    """Exercise the real tool loop and structured decision node offline."""

    decision: dict = Field(
        default_factory=lambda: {
            "outcome": "refer",
            "payout": "0.00",
            "explanation": "A receipt is missing. Refer for more information.",
            "policy_section": 3,
        }
    )

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        result = super()._generate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )
        result.generations[0].message = result.generations[0].message.model_copy(
            update={"id": str(uuid4())}
        )
        return result

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        return RunnableLambda(lambda messages: schema(**self.decision))


def reply(name, args, call_id):
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id}]
    )


def scripted_model(outcome, amount, pay=False):
    return StubModel(
        responses=[
            reply("read_claim", {}, "1"),
            reply("read_section", {"document": "wording", "section": 3}, "2"),
            reply("read_company", {}, "3"),
            AIMessage(content="Decision ready."),
        ],
        decision={
            "outcome": outcome,
            "payout": amount,
            "explanation": (
                "The delay meets the policy waiting period. "
                "Eligible documented expenses are payable under section 3."
            ),
            "policy_section": 3,
        },
    )


@pytest.mark.parametrize(
    ("outcome", "amount", "pay"),
    [
        ("approve", "420.00", True),
        ("decline", "0.00", False),
        ("refer", "0.00", False),
        ("approve", "1000.01", False),
        ("approve", "0.00", False),
    ],
)
def test_run(outcome, amount, pay, claim_run, http_backend):
    result = main.run("TEST-CLAIM", "test-thread", scripted_model(outcome, amount))
    assert result == (
        "Waiting for sign-off." if amount == "1000.01" else "Decision recorded."
    )
    with connect() as connection:
        decision = connection.execute(select(t.decisions)).fetchone()
        assert decision["outcome"] == outcome
        assert decision["payout"] == Decimal(amount)
        assert bool(connection.execute(select(t.payments)).fetchall()) == pay
        assert {
            row["kind"] for row in connection.execute(select(t.activity)).fetchall()
        } >= {"tool_started", "tool_finished", "decision"}


def test_tools_are_scoped_and_reject_wrong_thread(claim_run, http_backend):
    with http.sync_backend() as client:
        names = [tool.name for tool in claim_tools(client, "TEST-CLAIM", claim_run)]
    assert names == [
        "read_claim",
        "list_sections",
        "search_sections",
        "read_section",
        "read_company",
        "calculate_payout",
    ]
    with pytest.raises(ValueError, match="thread"):
        main.run("TEST-CLAIM", "other-thread", scripted_model("refer", "0.00"))


def test_model_iteration_limit_is_durable(claim_run, http_backend):
    llm = StubModel(responses=[reply("read_claim", {}, "read")])
    with pytest.raises(httpx.HTTPStatusError, match="409"):
        main.run("TEST-CLAIM", "test-thread", llm)
    with connect() as connection:
        assert (
            connection.execute(select(t.run_budget.c.calls)).fetchone()["calls"] == 30
        )
    with pytest.raises(httpx.HTTPStatusError, match="409"):
        main.run("TEST-CLAIM", "test-thread", llm)


def test_model_name(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    assert config.model().model_name == "deepseek/deepseek-v4.1-flash"
    assert config.model().reasoning_effort == "low"
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    assert config.model().model_name == "openrouter/free"
    assert config.model().reasoning_effort is None


@pytest.mark.parametrize("origin", [None, "http://test-server:9000"])
def test_backend_url(origin, monkeypatch):
    if origin:
        monkeypatch.setenv("BACKEND_URL", origin)
    else:
        monkeypatch.delenv("BACKEND_URL", raising=False)
    with http.sync_backend() as client:
        assert str(client.base_url) == (origin or "http://127.0.0.1:8000")


def test_calculation_tool_uses_scoped_http(claim_run, http_backend):
    with http.sync_backend() as client:
        tool = claim_tools(client, "TEST-CLAIM", claim_run)[-1]
        result = tool.invoke(
            {
                "benefit": "passport",
                "lines": [
                    {
                        "description": "Replacement",
                        "amount": "90.00",
                        "kind": "expense",
                        "quantity": 1,
                        "nights": 0,
                        "hours": "0",
                    }
                ],
                "paid_by_others": "0",
            }
        )
        assert '"payout":"90.00"' in result
        with pytest.raises(ValidationError):
            tool.invoke({"benefit": "invalid", "lines": [], "paid_by_others": "0"})
