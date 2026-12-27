"""Runs one agent step: load the thread, run the graph, persist the thread, return the result."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.agents.graph import MAX_AGENT_ITERATIONS, build_agent_graph, initial_state, step_without_attempt
from oryn.agents.pairing import close_open_calls, customer_text, deliver_decision, said_with, undecided
from oryn.agents.prompts import system_prompt, task_message
from oryn.agents.state import (
    ActionOutcome,
    AgentStepInput,
    AgentStepOutput,
    ExecutedAction,
    Handoff,
    PendingAction,
    StepScope,
)
from oryn.connectors.registry import ConnectorSet
from oryn.core.config import Settings
from oryn.llm.types import ChatMessage, LLMProvider, Usage
from oryn.memory.lessons import load_lessons
from oryn.memory.store import MemoryStore
from oryn.models import (
    DEFAULT_TIMEZONE,
    Agent,
    AgentThread,
    AgentVersion,
    Approval,
    ApprovalStatus,
    Autonomy,
    Memory,
    MemoryScope,
    SpanKind,
    Tenant,
)
from oryn.observability.clock import OffsetClock
from oryn.observability.sink import SpanSink
from oryn.services.handovers import while_away
from oryn.services.pausing import paused
from oryn.tools.registry import ToolRegistry

__all__ = [
    "MAX_AGENT_ITERATIONS",
    "ActionOutcome",
    "AgentDeps",
    "AgentStepInput",
    "AgentStepOutput",
    "ExecutedAction",
    "Handoff",
    "PendingAction",
    "run_agent",
]


@dataclass
class AgentDeps:
    llm: LLMProvider
    registry: ToolRegistry
    memory: MemoryStore
    spans: SpanSink
    session: AsyncSession
    connectors: ConnectorSet
    settings: Settings
    # Called before every model and tool call so a long step keeps its Temporal heartbeat alive.
    heartbeat: Callable[[], None] = lambda: None


async def _load_agent(s: AsyncSession, inp: AgentStepInput) -> Agent | None:
    if inp.agent_id:
        agent = await s.get(Agent, inp.agent_id)
    else:
        q = select(Agent).where(Agent.key == inp.agent_role, Agent.enabled.is_(True))
        agent = (await s.execute(q)).scalar_one_or_none()
    if agent is not None and inp.practice and inp.agent_overrides:
        return _with_overrides(agent, inp.agent_overrides)
    return agent


# Settings a practice run may try before they're saved (the same ones a person edits).
OVERRIDABLE = {
    "name",
    "description",
    "model",
    "fallback_models",
    "system_prompt",
    "allowed_tools",
    "autonomy",
    "max_tokens_per_run",
    "max_cost_usd_per_run",
}


def _with_overrides(agent: Agent, overrides: dict[str, Any]) -> Agent:
    """A detached copy of the agent with unsaved settings applied; the saved row is never touched."""
    copy = Agent(**{c.key: getattr(agent, c.key) for c in Agent.__table__.columns})
    for k, v in overrides.items():
        if k not in OVERRIDABLE:
            continue
        if k == "autonomy":
            v = Autonomy(v)
        elif k == "max_cost_usd_per_run":
            v = Decimal(str(v))
        setattr(copy, k, v)
    return copy


async def _teammates(s: AsyncSession, agent: Agent) -> list[Agent]:
    q = select(Agent).where(Agent.enabled.is_(True), Agent.id != agent.id).order_by(Agent.name)
    return list((await s.execute(q)).scalars())


async def _version(s: AsyncSession, agent: Agent) -> int | None:
    return await s.scalar(select(func.max(AgentVersion.version)).where(AgentVersion.agent_id == agent.id))


def _local_time(now: datetime, business: Tenant | None) -> str:
    """The day and time where the business is, by the run's own clock."""
    tz = business.timezone if business else DEFAULT_TIMEZONE
    now = now.astimezone(ZoneInfo(tz))
    return f"{now:%A} {now.day} {now:%B %Y, %H:%M} ({tz})"


async def _earlier_attempts(s: AsyncSession, inp: AgentStepInput) -> list[list[ChatMessage]]:
    if "#" not in inp.step_key:
        return []
    threads = (await s.execute(select(AgentThread).where(AgentThread.run_id == inp.run_id))).scalars()
    step = step_without_attempt(inp.step_key)
    return [
        [ChatMessage.model_validate(m) for m in t.messages]
        for t in threads
        if t.step_key != inp.step_key and step_without_attempt(t.step_key) == step
    ]


def _models(primary: str, fallbacks: list[str]) -> list[str]:
    return [primary, *(m for m in dict.fromkeys(fallbacks) if m != primary)]


def resume_payload(r: ActionOutcome) -> dict:
    """The tool result the agent sees once a person has decided what it was waiting on."""
    if r.kind == "question":
        if r.approved and r.answer:
            return {"answered": True, "answer": r.answer}
        return {
            "answered": False,
            "note": "No one answered"
            + (f" ({r.comment})" if r.comment else "")
            + ". Continue with your best judgment, or escalate if you can't proceed safely.",
        }
    if not r.approved:
        return {"approved": False, "declined": True, "comment": r.comment or "declined by a human reviewer"}
    payload: dict = {"approved": True, **(r.result or {})}
    if r.applied_args is not None and r.applied_args != r.original_args:
        payload |= {"edited_by_human": True, "requested_args": r.original_args, "applied_args": r.applied_args}
    if r.comment:
        payload["comment"] = r.comment
    return payload


def _turn_base(thread: AgentThread, new_turn: bool, conversation: bool) -> tuple[int, int, Decimal]:
    """The thread's totals (iterations, tokens, cost) when the current turn began: limits count from there.

    A conversation turn starts with a message and includes everything a person was asked during it, however
    long they took. A workflow step is one turn from start to finish, so it counts from zero."""
    if new_turn or (conversation and thread.turn_base is None):
        thread.turn_base = {
            "iterations": thread.iterations,
            "tokens": thread.input_tokens + thread.output_tokens,
            "cost_usd": str(thread.cost_usd),
        }
    base = thread.turn_base or {}
    return base.get("iterations", 0), base.get("tokens", 0), Decimal(base.get("cost_usd", "0"))


async def _withdrawn(s: AsyncSession, inp: AgentStepInput, calls: set[str]) -> list[ActionOutcome]:
    """Decisions that will never come: these calls' requests were withdrawn when the chat was cancelled."""
    if not calls:
        return []
    q = select(Approval.idempotency_key).where(
        Approval.run_id == inp.run_id, Approval.step_id == inp.step_key, Approval.status == ApprovalStatus.cancelled
    )
    gone = {key.rsplit(":", 1)[-1] for key in (await s.execute(q)).scalars()}
    why = "withdrawn when the conversation was closed, before anyone decided"
    return [ActionOutcome(approved=False, comment=why, tool_call_id=c) for c in sorted(calls & gone)]


async def run_agent(inp: AgentStepInput, deps: AgentDeps) -> AgentStepOutput:
    s = deps.session
    agent = await _load_agent(s, inp)
    if agent is None:
        return AgentStepOutput(status="failed", summary=f"no enabled {inp.agent_role} agent is configured")

    thread = (
        await s.execute(
            select(AgentThread).where(AgentThread.run_id == inp.run_id, AgentThread.step_key == inp.step_key)
        )
    ).scalar_one_or_none()
    if thread is None and not inp.practice and (why := await paused(s, agent.id)):
        return AgentStepOutput(status="paused", summary=why, agent_id=agent.id)  # it starts when it's back
    memories: list[Memory] | None = None  # recalled once, when the step starts; then they're in its messages
    fresh = thread is None
    if thread is None:
        tenant = await s.get(Tenant, inp.tenant_id)
        subjects = [*inp.subject_keys, (MemoryScope.agent, f"agent:{agent.key}")]
        memories = await deps.memory.recall(s, subjects, inp.goal + " " + (inp.inbound_message or ""))
        messages = [
            ChatMessage(role="user", content=task_message(inp.goal, inp.trigger, inp.blackboard, memories, inp.notes))
        ]
        thread = AgentThread(
            tenant_id=inp.tenant_id,
            run_id=inp.run_id,
            step_key=inp.step_key,
            messages=[],
            iterations=0,
            input_tokens=0,
            output_tokens=0,
            cost_usd=Decimal(0),
        )
        s.add(thread)
        tenant_name = tenant.name if tenant else "the business"
    else:
        messages = [ChatMessage.model_validate(m) for m in thread.messages]
        tenant_name = ""
    new_turn = bool(inp.inbound_message)
    if inp.conversation_id:
        since = None if fresh else thread.updated_at
        for update in await while_away(s, inp.conversation_id, since, inp.handed_back):
            messages, new_turn = [*close_open_calls(messages), ChatMessage(role="user", content=update)], True
    if inp.resume_with:
        messages, late = deliver_decision(messages, inp.resume_with, resume_payload(inp.resume_with))
        new_turn = new_turn or late
    if inp.inbound_message:
        for gone in await _withdrawn(s, inp, undecided(messages)):
            messages, _ = deliver_decision(messages, gone, resume_payload(gone))
        # Whatever this thread is still waiting on a person for is answered as waiting first.
        messages = [*close_open_calls(messages), ChatMessage(role="user", content=customer_text(inp.inbound_message))]
    base_iterations, base_tokens, base_cost = _turn_base(thread, new_turn, inp.conversation_id is not None)

    business = await s.get(Tenant, inp.tenant_id)
    messages[-1].now = _local_time(OffsetClock(inp.time_offset_seconds).now(), business)
    team = await _teammates(s, agent)
    lessons = await load_lessons(s, agent.key)  # read every turn, so a new one counts from the next turn on
    models = _models(inp.model or agent.model or deps.settings.default_model, agent.fallback_models or [])
    agent_span = await deps.spans.start(
        SpanKind.agent,
        f"{agent.name} · {inp.step_key}",
        {
            "goal": inp.goal,
            "resume": inp.resume_with is not None,
            "inbound": inp.inbound_message,
            "knew": {
                "instructions": agent.system_prompt,
                "lessons": [m.content for m in lessons],
                "memories": None if memories is None else [m.content for m in memories],
                "agent_version": await _version(s, agent),
                "unsaved_changes": inp.practice and bool(inp.agent_overrides),
                "model": models[0],
            },
        },
        None,
        agent.id,
    )
    scope = StepScope(
        inp=inp,
        agent_id=agent.id,
        models=models,
        system=system_prompt(agent, tenant_name or (business.name if business else "the business"), team, lessons),
        teammates={t.key: t.name for t in team},
        max_tokens=agent.max_tokens_per_run,
        max_cost=Decimal(agent.max_cost_usd_per_run),
        agent_span=agent_span,
        base_iterations=base_iterations,
        base_tokens=base_tokens,
        base_cost=base_cost,
        budget_multiplier=1 + max(0, inp.budget_extensions),
        earlier_attempts=await _earlier_attempts(s, inp),
    )
    graph = build_agent_graph(deps, agent, scope)
    prior_usage = Usage(input_tokens=thread.input_tokens, output_tokens=thread.output_tokens)
    try:
        final = await graph.ainvoke(
            initial_state(messages, thread.iterations, prior_usage, Decimal(thread.cost_usd)),
            {"recursion_limit": 4 * MAX_AGENT_ITERATIONS * scope.budget_multiplier + 4},
        )
    except Exception as e:
        await deps.spans.end(agent_span, {"error": str(e)}, status="error")
        raise

    thread.messages = [m.model_dump(mode="json") for m in final["messages"]]
    step_usage = Usage(
        input_tokens=final["usage"].input_tokens - prior_usage.input_tokens,
        output_tokens=final["usage"].output_tokens - prior_usage.output_tokens,
    )
    step_cost = final["cost"] - Decimal(thread.cost_usd)
    thread.iterations = final["iterations"]
    thread.input_tokens, thread.output_tokens = final["usage"].input_tokens, final["usage"].output_tokens
    thread.cost_usd = final["cost"]
    await s.flush()

    pending = final.get("pending")
    if pending is not None:
        pending = pending.model_copy(update={"note": said_with(final["messages"], pending.tool_call_id)})
    out = AgentStepOutput(
        status=final["status"] or "finished",
        summary=final["summary"],
        reply_text=final.get("reply"),
        blackboard_updates=final["blackboard_updates"],
        executed_actions=final["executed"],
        handoff=final.get("handoff"),
        pending_action=pending,
        outcome=final.get("outcome"),
        outcome_value_usd=final.get("outcome_value"),
        usage=step_usage,
        cost_usd=step_cost,
        iterations=final["iterations"],
        agent_id=agent.id,
        budget=final.get("budget"),
    )
    await deps.spans.end(
        agent_span,
        {"status": out.status, "summary": out.summary},
        status="error" if out.status in ("failed", "escalated") else "ok",
    )
    return out
