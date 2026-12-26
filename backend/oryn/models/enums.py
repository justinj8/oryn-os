import re
from enum import StrEnum
from typing import Annotated

from pydantic import StringConstraints


class ConnectorKind(StrEnum):
    crm = "crm"
    email = "email"
    sms = "sms"
    voice = "voice"
    calendar = "calendar"
    billing = "billing"
    database = "database"
    docs = "docs"
    chat = "chat"


class AgentRole(StrEnum):
    sales = "sales"
    support = "support"
    scheduler = "scheduler"
    reporting = "reporting"
    ops = "ops"


# What workflows, schedules and hand-offs call an agent. The five built-in roles are also keys, so
# definitions written before agents had keys still name the same agents.
AGENT_KEY_PATTERN = r"^[a-z][a-z0-9_]{1,31}$"
AgentKey = Annotated[str, StringConstraints(pattern=AGENT_KEY_PATTERN)]


def agent_key_from(text: str, taken: set[str] | frozenset[str] = frozenset()) -> str:
    """A valid, unused key from a name: "Collections (west)" -> "collections_west"."""
    base = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if not base or not base[0].isalpha():
        base = "agent_" + base if base else "agent"
    base = base[:28].rstrip("_") or "agent"
    if len(base) < 2:
        base = f"{base}_agent"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


class Autonomy(StrEnum):
    suggest = "suggest"
    act_with_approval = "act_with_approval"
    autonomous = "autonomous"


class RunStatus(StrEnum):
    running = "running"
    waiting_approval = "waiting_approval"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"
    escalated = "escalated"


class SpanKind(StrEnum):
    run = "run"
    agent = "agent"
    llm_call = "llm_call"
    tool_call = "tool_call"
    handoff = "handoff"
    approval = "approval"
    decision = "decision"
    retry = "retry"
    error = "error"
    notify = "notify"
    wait = "wait"


class RequestKind(StrEnum):
    """What a human is being asked for. All kinds share the durable wait and escalation ladder."""

    action = "action"  # approve a held tool call, optionally with edited arguments
    gate = "gate"  # a workflow approval step
    question = "question"  # an agent needs information only a person has
    failure = "failure"  # a step failed: retry, skip or stop
    budget = "budget"  # an agent or the run hit a spending cap: allow more or stop
    customer = "customer"  # a customer in a chat is waiting for a person: reply, or hand the chat back


class ApprovalStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    expired = "expired"
    cancelled = "cancelled"


class MemoryScope(StrEnum):
    contact = "contact"
    account = "account"
    agent = "agent"
    tenant = "tenant"


class OutcomeType(StrEnum):
    meeting_booked = "meeting_booked"
    deal_created = "deal_created"
    ticket_resolved = "ticket_resolved"
    invoice_collected = "invoice_collected"
    report_delivered = "report_delivered"
    lead_nurtured = "lead_nurtured"
