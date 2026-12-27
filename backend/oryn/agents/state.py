"""Inputs, outputs and graph state for one agent step. All Temporal-serializable (pydantic)."""

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, TypedDict

from pydantic import BaseModel

from oryn.core.tenancy import Role
from oryn.llm.types import ChatMessage, ToolCall, Usage
from oryn.models import AgentKey, MemoryScope, OutcomeType
from oryn.policies.approval import WorkflowPolicies

PendingKind = Literal["action", "question"]


class ActionOutcome(BaseModel):
    """What a person decided about something the agent was waiting on (an action or a question)."""

    approved: bool
    tool_call_id: str
    kind: PendingKind = "action"
    result: dict[str, Any] | None = None
    comment: str | None = None
    answer: str | None = None  # questions: what the person said
    # Approve-with-edits: what the agent asked for, and what actually ran.
    original_args: dict[str, Any] | None = None
    applied_args: dict[str, Any] | None = None


class Requirement(BaseModel):
    min_role: Role
    reasons: list[str]


class PendingAction(BaseModel):
    """Something the step is waiting on a person for: a held tool call, or a question."""

    tool: str
    args: dict[str, Any]
    idempotency_key: str
    requirement: Requirement
    tool_call_id: str
    agent_id: uuid.UUID | None = None
    kind: PendingKind = "action"
    question: str | None = None
    options: list[str] = []
    note: str | None = None  # what the agent wrote next to the call, for the person deciding


class BudgetUsage(BaseModel):
    """Why a step paused for budget, and how far it got."""

    reason: Literal["iterations", "tokens", "cost"]
    iterations: int
    tokens: int
    cost_usd: Decimal
    max_iterations: int
    max_tokens: int
    max_cost_usd: Decimal

    def describe(self) -> str:
        if self.reason == "iterations":
            return f"{self.iterations} of {self.max_iterations} reasoning steps"
        if self.reason == "tokens":
            return f"{self.tokens:,} of {self.max_tokens:,} tokens"
        return f"${self.cost_usd:.4f} of ${self.max_cost_usd:.2f}"


class Handoff(BaseModel):
    role: AgentKey  # the key of the agent taking over
    goal: str
    context: dict[str, Any] = {}


class ExecutedAction(BaseModel):
    tool: str
    idempotency_key: str
    result: dict[str, Any]


class AgentStepInput(BaseModel):
    tenant_id: uuid.UUID
    run_id: uuid.UUID
    step_key: str
    agent_role: AgentKey  # the key of the agent doing this step
    agent_id: uuid.UUID | None = None
    goal: str
    blackboard: dict[str, Any] = {}
    trigger: dict[str, Any] = {}
    subject_keys: list[tuple[MemoryScope, str]] = []
    policies: WorkflowPolicies = WorkflowPolicies()
    resume_with: ActionOutcome | None = None
    inbound_message: str | None = None
    conversation_id: uuid.UUID | None = None
    channel: str | None = None
    # The request a person has just settled by handing the chat back: this step is the one that acts on their note.
    handed_back: uuid.UUID | None = None
    time_offset_seconds: float = 0
    # How many times a person allowed this step to go past its caps (each one adds the caps again).
    budget_extensions: int = 0
    # Context for a fresh attempt: an operator's note, what an earlier attempt already did.
    notes: list[str] = []
    model: str | None = None  # a workflow step's or scheduled task's model, over the agent's own
    # A practice run: reads are real, anything with a side effect is simulated, nobody is asked.
    practice: bool = False
    # Practice only: what the person who would have been asked says to an action that needs approval.
    if_asked: Literal["approve", "decline"] = "approve"
    # Practice only: unsaved settings to try in place of the agent's saved ones (never written back).
    agent_overrides: dict[str, Any] | None = None


# paused: someone paused the agent. What this step was given is on its thread, so calling it again carries on.
Status = Literal["finished", "handoff", "pending_action", "escalated", "failed", "over_budget", "paused"]


class AgentStepOutput(BaseModel):
    status: Status
    summary: str
    reply_text: str | None = None
    blackboard_updates: dict[str, Any] = {}
    executed_actions: list[ExecutedAction] = []
    handoff: Handoff | None = None
    pending_action: PendingAction | None = None
    outcome: OutcomeType | None = None
    outcome_value_usd: float | None = None
    usage: Usage = Usage()
    cost_usd: Decimal = Decimal(0)
    iterations: int = 0
    agent_id: uuid.UUID | None = None
    budget: BudgetUsage | None = None


class GraphState(TypedDict, total=False):
    messages: list[ChatMessage]
    queued_calls: list[ToolCall]
    iterations: int
    usage: Usage
    cost: Decimal
    blackboard_updates: dict[str, Any]
    executed: list[ExecutedAction]
    status: Status | None
    summary: str
    reply: str | None
    handoff: Handoff | None
    pending: PendingAction | None
    outcome: OutcomeType | None
    outcome_value: float | None
    budget: BudgetUsage | None


@dataclass
class StepScope:
    """Per-step constants the graph nodes close over."""

    inp: AgentStepInput
    agent_id: uuid.UUID
    models: list[str]  # the step's model, then the agent's fallbacks, tried in order
    system: str
    max_tokens: int
    max_cost: Decimal
    agent_span: uuid.UUID
    # Caps measure from here: 0 for a workflow step, the thread's totals when the turn began for a
    # conversation (approval resumes included), so caps apply per turn rather than per conversation.
    base_iterations: int = 0
    base_tokens: int = 0
    base_cost: Decimal = Decimal(0)
    budget_multiplier: int = 1  # 1 + the budget extensions a person granted
    # Who it can hand off to (key -> name), or None to not check.
    teammates: dict[str, str] | None = None
    # The conversations of earlier attempts at this step (a failure policy starts a fresh one each time).
    earlier_attempts: list[list[ChatMessage]] = field(default_factory=list)
