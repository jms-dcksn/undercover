"""Explicit synchronous claim graph with replay-safe decisions and payment."""

from decimal import Decimal
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

import telemetry
from agent import config, http
from agent.retry import transient
from agent.tools import claim_tools

MAX_MODEL_CALLS = 30


class ClaimState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    claim_id: str
    run_id: str
    instructions: str
    decision: dict
    refused: bool


class ClaimDecision(BaseModel):
    outcome: str = Field(description="approve, decline or refer")
    payout: str = Field(description="Exact USD payout, zero for decline or refer")
    explanation: str = Field(
        description="Two or three sentences with the calculation or reason"
    )
    policy_section: int = Field(description="The relevant numbered policy section")


class ClaimNodes:
    def __init__(self, client, attempt: dict, llm):
        model = llm or config.model()
        self.client = client
        self.attempt = attempt
        self.path = f"/api/claims/{attempt['claim_id']}"
        self.run_path = f"{self.path}/runs/{attempt['id']}"
        self.tools = claim_tools(client, attempt["claim_id"], attempt["id"])
        self.bound = model.bind_tools(self.tools)
        self.decider = model.with_structured_output(ClaimDecision)

    def provider(self, runnable, messages):
        for retry in range(2):
            response = self.client.post(
                self.run_path + "/model-call", json={"limit": MAX_MODEL_CALLS}
            )
            response.raise_for_status()
            try:
                return runnable.invoke(messages)
            except Exception as error:
                if retry or not transient(error):
                    raise
        raise RuntimeError("Model retry exhausted.")

    def model_node(self, state: ClaimState):
        result = self.provider(
            self.bound, [SystemMessage(state["instructions"]), *state["messages"]]
        )
        return {"messages": [result]}

    def decide(self, state: ClaimState):
        saved = self.client.get(self.path)
        saved.raise_for_status()
        detail = saved.json()
        if detail["decision"] and detail["decision"]["run_id"] == self.attempt["id"]:
            return {"decision": detail, "refused": False}
        result = self.provider(
            self.decider,
            [
                SystemMessage(state["instructions"]),
                *state["messages"],
                HumanMessage("Record your final structured decision."),
            ],
        )
        body = result.model_dump() if isinstance(result, BaseModel) else result
        response = self.client.post(
            self.path + "/decision", json={"run_id": self.attempt["id"], **body}
        )
        if response.status_code in (409, 422):
            return {
                "refused": True,
                "messages": [HumanMessage("Decision refused: " + response.text)],
            }
        response.raise_for_status()
        return {"decision": response.json(), "refused": False}

    def approval(self, state: ClaimState):
        response = self.client.get(self.path)
        response.raise_for_status()
        detail = response.json()
        while detail["summary"]["state"] == "waiting_for_sign_off":
            interrupt(
                {
                    "claim_id": self.attempt["claim_id"],
                    "payout": detail["decision"]["payout"],
                }
            )
            response = self.client.get(self.path)
            response.raise_for_status()
            detail = response.json()
        return {}

    def pay(self, state: ClaimState):
        response = self.client.get(self.path)
        response.raise_for_status()
        detail = response.json()
        if (
            detail["decision"]["outcome"] == "approve"
            and Decimal(detail["decision"]["payout"]) > 0
        ):
            response = self.client.post(
                self.run_path + "/payment",
                json={"amount": detail["decision"]["payout"]},
            )
            response.raise_for_status()
        return {}


def after_model(state: ClaimState):
    message = state["messages"][-1]
    return (
        "tools" if isinstance(message, AIMessage) and message.tool_calls else "decide"
    )


def after_decide(state: ClaimState):
    if state["refused"]:
        return "model"
    return "approval" if state["decision"]["decision"]["outcome"] == "approve" else END


def build(client, attempt: dict, checkpointer, llm=None):
    nodes = ClaimNodes(client, attempt, llm)
    builder = StateGraph(ClaimState)
    builder.add_node("model", nodes.model_node)
    builder.add_node("tools", ToolNode(nodes.tools, handle_tool_errors=True))
    builder.add_node("decide", nodes.decide)
    builder.add_node("approval", nodes.approval)
    builder.add_node("pay", nodes.pay)
    builder.add_edge(START, "model")
    builder.add_conditional_edges("model", after_model, ["tools", "decide"])
    builder.add_edge("tools", "model")
    builder.add_conditional_edges("decide", after_decide, ["model", "approval", END])
    builder.add_edge("approval", "pay")
    builder.add_edge("pay", END)
    return builder.compile(checkpointer=checkpointer, name="claim-agent")


def execute(attempt: dict, checkpointer, llm=None, token: str = "") -> bool:
    """Resume the saved cursor; return true only when execution has finished."""
    with http.sync_backend(token) as client:
        graph = build(client, attempt, checkpointer, llm)
        graph_config: RunnableConfig = {
            "configurable": {"thread_id": attempt["thread_id"]},
            "recursion_limit": 150,
        }
        value: ClaimState | Command | None
        saved = graph.get_state(graph_config)
        if saved.values:
            value = Command(resume=True) if saved.interrupts else None
            if not saved.next and not saved.interrupts:
                return True
        else:
            response = client.get("/api/agent/instructions")
            response.raise_for_status()
            value = {
                "messages": [HumanMessage(f"Decide claim {attempt['claim_id']}.")],
                "claim_id": attempt["claim_id"],
                "run_id": attempt["id"],
                "instructions": response.json()["text"],
                "decision": {},
                "refused": False,
            }
        with telemetry.observation(
            "process-claim",
            f"{attempt['claim_id']}:{attempt['thread_id']}",
            {
                "claim_id": attempt["claim_id"],
                "run_id": attempt["id"],
                "parent_id": attempt.get("parent_id") or "",
            },
        ):
            graph_config["callbacks"] = telemetry.callbacks()
            graph.invoke(value, graph_config, durability="sync")
        telemetry.flush()
        cursor = graph.get_state(graph_config)
        return not cursor.next and not cursor.interrupts
