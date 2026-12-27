"""Control tools: how an agent talks to the orchestrator rather than to the outside world.

Their handlers are no-ops; the agent graph interprets the call itself (finish the step,
hand off, write memory, escalate, or share facts on the run blackboard).
"""

from typing import Any

from pydantic import BaseModel, Field

from oryn.models import AgentKey, OutcomeType
from oryn.tools.registry import RiskLevel, ToolContext, ToolRegistry, ToolSpec


class HandoffIn(BaseModel):
    role: AgentKey = Field(description="The key of the teammate to hand over to (see your teammates).")
    goal: str
    context: dict[str, Any] = {}


class FinishIn(BaseModel):
    summary: str
    reply: str | None = Field(
        None, description="What to say to the customer you are talking to. Outside a conversation nobody sees it."
    )
    outcome: OutcomeType | None = None
    outcome_value_usd: float | None = None


class RememberIn(BaseModel):
    """Only the fact: whose record it goes on is the run's business, not the model's (agents/graph.py)."""

    fact: str = Field(min_length=1, max_length=1000)


class EscalateIn(BaseModel):
    reason: str


class BlackboardIn(BaseModel):
    facts: dict[str, Any]


class AskHumanIn(BaseModel):
    question: str = Field(min_length=1, max_length=500, description="One short, specific question.")
    options: list[str] = Field(
        default_factory=list, max_length=5, description="Suggested answers, if the choice is between a few."
    )
    why: str | None = Field(None, max_length=300, description="What you'll do with the answer.")


async def _noop(ctx: ToolContext, args: Any) -> dict:
    return {"ok": True}


def register_control(reg: ToolRegistry) -> None:
    tools: list[tuple[str, str, type[BaseModel]]] = [
        ("control.handoff", "Hand the task to another specialist agent with a clear goal.", HandoffIn),
        ("control.finish", "Finish your task with a summary (and a customer reply if conversational).", FinishIn),
        (
            "control.remember",
            "Save a durable fact about the customer this run is about, for future conversations with them.",
            RememberIn,
        ),
        ("control.escalate_to_human", "Escalate to a human when you cannot proceed safely.", EscalateIn),
        ("control.update_blackboard", "Share structured facts with other agents on this run.", BlackboardIn),
        (
            "control.ask_human",
            "Ask a person on the team for information or a judgment call only they can give. "
            "The task waits for the answer, then you continue.",
            AskHumanIn,
        ),
    ]
    for name, desc, model in tools:
        reg.register(ToolSpec(name, desc, model, RiskLevel.low, False, None), _noop)
