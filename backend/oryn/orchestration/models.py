"""Temporal payloads. Pydantic models, serialized by Temporal's pydantic data converter."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from oryn.agents.state import ExecutedAction
from oryn.core.tenancy import Role
from oryn.models import ApprovalStatus, OutcomeType, RequestKind, RunStatus
from oryn.workflows.dsl import NotifyStep, WorkflowDefinition


class _TenantRun(BaseModel):
    tenant_id: uuid.UUID
    run_id: uuid.UUID
    time_offset_seconds: float = 0


class RunInput(_TenantRun):
    workflow_version_id: uuid.UUID | None = None
    definition: WorkflowDefinition
    # A practice run: side effects are simulated, nobody is asked, nothing counts as an outcome.
    practice: bool = False
    # Practice only: what people say when a step would have asked them, chosen before it starts.
    if_asked: Literal["approve", "decline"] = "approve"
    # Practice only: settings not saved yet, by agent key, tried in place of the saved ones.
    agent_overrides: dict[str, dict[str, Any]] = {}
    trigger: dict[str, Any] = {}
    trigger_event_id: uuid.UUID | None = None
    started_by_user_id: uuid.UUID | None = None
    time_scale: float = 1.0


class RunResult(BaseModel):
    status: RunStatus
    summary: str
    outcomes: list[OutcomeType] = []


class RunState(BaseModel):
    status: RunStatus
    current_step: str | None
    blackboard: dict[str, Any]
    pending_approval_id: uuid.UUID | None
    steps_done: list[str]


class ApprovalDecisionSignal(BaseModel):
    approval_id: uuid.UUID
    approved: bool
    decided_by: uuid.UUID | None = None
    comment: str | None = None
    # Beyond yes/no, per request kind: {"answer": str} | {"choice": str} | {"edited_args": dict}
    response: dict[str, Any] | None = None


class MarkRunInput(_TenantRun):
    status: RunStatus
    current_step: str | None = None
    wake_at: datetime | None = None  # while a wait step sleeps: when it wakes (shown on the calendar)
    reopen: bool = False  # conversations can be resumed after they ended


class ChannelMessageInput(_TenantRun):
    conversation_id: uuid.UUID
    channel: str
    direction: str  # "in" | "out"
    body: str
    address: str | None = None
    message_id: str
    deliver: bool = False  # out-of-band follow-up: actually send through the channel connector
    said_by: "SaidBy | None" = None  # the person who wrote it, when it wasn't the agent or the customer
    held_by: uuid.UUID | None = None  # the open request it was written on, while a person has the chat


class SaidBy(BaseModel):
    user_id: uuid.UUID | None
    name: str


class PersonReply(BaseModel):
    """What a person writes to a customer whose chat they have."""

    approval_id: uuid.UUID
    text: str
    message_id: str  # the same one again is the same reply: it is sent once
    said_by: SaidBy


class RequestApprovalInput(_TenantRun):
    step_id: str
    kind: RequestKind = RequestKind.action
    options: list[str] = []
    tool: str | None
    args: dict[str, Any] = {}
    idempotency_key: str
    description: str
    reasons: list[str] = []
    min_role: Role
    expires_in_s: int | None  # None: it waits until someone answers
    agent_id: uuid.UUID | None = None
    agent_note: str | None = None


class UpdateApprovalInput(_TenantRun):
    approval_id: uuid.UUID
    status: ApprovalStatus
    min_role: Role | None = None
    escalation_level: int | None = None
    expires_in_s: int | None = None  # read when the level changes; None there means no end
    comment: str | None = None


class ReadApprovalInput(_TenantRun):
    approval_id: uuid.UUID


class ApprovalSnapshot(BaseModel):
    status: str
    response: dict[str, Any] | None = None
    comment: str | None = None


class ExecuteActionInput(_TenantRun):
    agent_id: uuid.UUID | None
    tool: str
    args: dict[str, Any]
    idempotency_key: str


class NotifyInput(_TenantRun):
    step: NotifyStep
    trigger: dict[str, Any] = {}
    blackboard: dict[str, Any] = {}
    practice: bool = False  # write down what would be sent, and to whom; send nothing


class OutcomeInput(_TenantRun):
    type: OutcomeType
    value_usd: float = 0
    key: str | None = None  # idempotency key: a retried activity must not count the outcome twice


class CompensateInput(_TenantRun):
    actions: list[ExecutedAction]


class FinalizeInput(_TenantRun):
    status: RunStatus
    summary: str
    error: str | None = None
    blackboard: dict[str, Any] = {}


class FlagForHumanInput(_TenantRun):
    conversation_id: uuid.UUID
    reason: str
    not_resolved: str | None = None  # key of the "ticket resolved" outcome this takes back, if there is one
    agent_id: uuid.UUID | None = None  # who couldn't go on
    address: str | None = None  # where the customer can be reached


class HandOver(BaseModel):
    """A person has the chat now. Chats from before this existed got no answer here, and carry on as they did."""

    held: bool = False
    approval_id: uuid.UUID | None = None


class EndHandOverInput(_TenantRun):
    conversation_id: uuid.UUID
    approval_id: uuid.UUID
    status: RunStatus  # what the chat's run is now
    because: str | None = None  # why the request closes itself; None when a person has settled it


class WaitForAgentInput(_TenantRun):
    agent_id: uuid.UUID
    step_key: str
    over: bool = False  # the run no longer needs this agent (it was cancelled)


class SpanEventInput(_TenantRun):
    kind: str
    name: str
    data: dict[str, Any] = {}
    status: str = "ok"


# ------------------------------------------------------------------ scheduled tasks
class ScheduleInput(BaseModel):
    tenant_id: uuid.UUID
    schedule_id: uuid.UUID
    generation: int
    fired: int = 0  # carried across continue-as-new


class PlanScheduleInput(BaseModel):
    tenant_id: uuid.UUID
    schedule_id: uuid.UUID
    generation: int
    now: datetime


class SchedulePlan(BaseModel):
    status: str  # active | stopped | finished
    occurrence: datetime | None = None
    fire_at: datetime | None = None


class PrepareScheduledRunInput(BaseModel):
    tenant_id: uuid.UUID
    schedule_id: uuid.UUID
    generation: int
    occurrence: datetime
    late: bool = False


class PreparedRun(BaseModel):
    # started | skipped | skipped_overlap | missed | finished | no_target | workflow_off | agent_paused | stale
    outcome: str
    workflow_id: str | None = None
    run_input: RunInput | None = None
