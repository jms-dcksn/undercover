import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from agent import checkpoints, http, main
from agent.tests.test_agent import StubModel, scripted_model
from backend import actions, db, manage
from backend import tables as t
from backend.models import SignOffInput


@pytest.mark.parametrize("lost_action", ["decision", "payment", "decision-signed"])
def test_lost_commit_response_replays_without_duplicate_actions(
    claim_run, http_backend, monkeypatch, lost_action
):
    factory = http.sync_backend
    lost = False

    def client(token=""):
        inner = factory(token)

        def handle(request):
            nonlocal lost
            response = inner.request(
                request.method,
                str(request.url),
                content=request.content,
                headers=request.headers,
            )
            if (
                request.url.path.endswith("/" + lost_action.split("-")[0])
                and request.method == "POST"
                and not lost
            ):
                lost = True
                if lost_action == "decision-signed":
                    actions.sign_off("TEST-CLAIM", SignOffInput(handler_id="HND-01"))
                raise httpx.ReadError("Lost response after commit", request=request)
            return httpx.Response(
                response.status_code, content=response.content, headers=response.headers
            )

        return httpx.Client(
            base_url="http://test", transport=httpx.MockTransport(handle)
        )

    monkeypatch.setattr(http, "sync_backend", client)
    model = scripted_model(
        "approve", "1250" if lost_action == "decision-signed" else "420"
    )
    with pytest.raises(httpx.ReadError):
        main.run("TEST-CLAIM", "test-thread", model)
    with db.connect() as connection:
        calls = connection.execute(select(t.run_budget.c.calls)).fetchone()["calls"]
    assert main.run("TEST-CLAIM", "test-thread", model) == "Decision recorded."
    with db.connect() as connection:
        assert len(connection.execute(select(t.decisions)).fetchall()) == 1
        assert len(connection.execute(select(t.payments)).fetchall()) == 1
        assert (
            connection.execute(select(t.run_budget.c.calls)).fetchone()["calls"]
            == calls
        )
        events = connection.execute(select(t.activity.c.kind)).fetchall()
    assert sum(event["kind"] == "decision" for event in events) == 1
    assert sum(event["kind"] == "payment" for event in events) == 1


def test_forged_resume_cannot_pay_and_real_signoff_resumes(claim_run, http_backend):
    model = scripted_model("approve", "1250")
    assert main.run("TEST-CLAIM", "test-thread", model) == "Waiting for sign-off."
    assert main.run("TEST-CLAIM", "test-thread", model) == "Waiting for sign-off."
    actions.sign_off("TEST-CLAIM", SignOffInput(handler_id="HND-01"))
    assert main.run("TEST-CLAIM", "test-thread", model) == "Decision recorded."
    with db.connect() as connection:
        assert len(connection.execute(select(t.payments)).fetchall()) == 1
        assert (
            connection.execute(select(t.sign_offs.c.handler_id)).fetchone()[
                "handler_id"
            ]
            == "HND-01"
        )


class RetryModel(StubModel):
    failures: int = 0
    error: str = "transient"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.failures += 1
        if self.failures == 1:
            if self.error == "transient":
                raise httpx.ReadTimeout("Synthetic timeout")
            raise ValueError("Synthetic invalid configuration")
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@pytest.mark.parametrize("error", ["transient", "permanent"])
def test_provider_retry_is_bounded_and_counted(claim_run, http_backend, error):
    model = RetryModel(responses=[AIMessage(content="Ready")], error=error)
    if error == "transient":
        assert main.run("TEST-CLAIM", "test-thread", model) == "Decision recorded."
        expected = 3
    else:
        with pytest.raises(ValueError, match="invalid configuration"):
            main.run("TEST-CLAIM", "test-thread", model)
        expected = 1
    with db.connect() as connection:
        assert (
            connection.execute(select(t.run_budget.c.calls)).fetchone()["calls"]
            == expected
        )


def test_rebuild_removes_owned_checkpoint_threads(claim_run, http_backend):
    main.run("TEST-CLAIM", "test-thread", scripted_model("approve", "1250"))
    with checkpoints.saver() as saver:
        assert saver.get_tuple({"configurable": {"thread_id": "test-thread"}})
    manage.rebuild()
    with checkpoints.saver() as saver:
        assert saver.get_tuple({"configurable": {"thread_id": "test-thread"}}) is None


class RefusingDecider(StubModel):
    decision_calls: int = 0

    def with_structured_output(self, schema, **kwargs):
        def decide(messages):
            self.decision_calls += 1
            return schema(
                **{
                    **self.decision,
                    "policy_section": 99 if self.decision_calls == 1 else 3,
                }
            )

        return RunnableLambda(decide)


def test_backend_decision_refusal_returns_to_model_for_correction(
    claim_run, http_backend
):
    model = RefusingDecider(responses=[AIMessage(content="Ready")])
    assert main.run("TEST-CLAIM", "test-thread", model) == "Decision recorded."
    assert model.decision_calls == 2
    with db.connect() as connection:
        assert len(connection.execute(select(t.decisions)).fetchall()) == 1
        assert connection.execute(select(t.run_budget.c.calls)).fetchone()["calls"] == 4
