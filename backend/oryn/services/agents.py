"""An agent's history, where it's used, and how it's doing."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.models import (
    Agent,
    AgentVersion,
    Approval,
    ApprovalStatus,
    Memory,
    MemoryScope,
    Run,
    RunStatus,
    Schedule,
    Span,
    SpanKind,
    Workflow,
    WorkflowVersion,
)
from oryn.workflows.dsl import AgentStep, ParallelStep, WorkflowDefinition

# The settings a version records (key and what it's built on never change after creation).
CONFIG_FIELDS = (
    "name",
    "description",
    "model",
    "fallback_models",
    "system_prompt",
    "allowed_tools",
    "autonomy",
    "max_tokens_per_run",
    "max_cost_usd_per_run",
    "enabled",
    "channels",
)
AUTONOMY_WORDS = {
    "suggest": "Suggests only",
    "act_with_approval": "Asks before acting",
    "autonomous": "Acts on its own",
}
PRACTICE = "practice"


def config_of(a: Agent) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in CONFIG_FIELDS:
        v = getattr(a, f)
        if isinstance(v, Decimal):
            v = str(v.normalize()) if v == v.to_integral() else str(v)
        elif hasattr(v, "value"):
            v = v.value
        elif isinstance(v, list):
            v = list(v)
        out[f] = v
    return out


async def record_version(s: AsyncSession, a: Agent, user_id: uuid.UUID | None, note: str = "") -> AgentVersion | None:
    """Save the agent's settings as a new version, unless nothing changed since the last one."""
    last = (
        (
            await s.execute(
                select(AgentVersion).where(AgentVersion.agent_id == a.id).order_by(AgentVersion.version.desc())
            )
        )
        .scalars()
        .first()
    )
    config = config_of(a)
    if last is not None and last.config == config:
        return None
    v = AgentVersion(
        tenant_id=a.tenant_id,
        agent_id=a.id,
        version=(last.version + 1) if last else 1,
        config=config,
        note=note[:200],
        created_by=user_id,
    )
    s.add(v)
    await s.flush()
    return v


def _money(v: Any) -> str:
    return f"${Decimal(str(v)):.2f}"


def describe_changes(before: dict[str, Any] | None, after: dict[str, Any]) -> list[str]:
    """What a person would say changed between two versions, in their words."""
    if before is None:
        return ["Created"]
    out: list[str] = []
    for f in CONFIG_FIELDS:
        a, b = before.get(f), after.get(f)
        if a == b:
            continue
        if f == "name":
            out.append(f"Renamed from {a} to {b}")
        elif f == "description":
            out.append("What it's for was edited")
        elif f == "system_prompt":
            out.append("Instructions were edited")
        elif f == "model":
            out.append(f"Model: {a} → {b}")
        elif f == "fallback_models":
            out.append(f"Backup models: {', '.join(b or []) or 'none'}")
        elif f == "allowed_tools":
            added = [t for t in b or [] if t not in (a or [])]
            removed = [t for t in a or [] if t not in (b or [])]
            parts = ([f"added {', '.join(added)}"] if added else []) + (
                [f"removed {', '.join(removed)}"] if removed else []
            )
            out.append("Tools: " + "; ".join(parts))
        elif f == "autonomy":
            out.append(f"{AUTONOMY_WORDS.get(str(a), a)} → {AUTONOMY_WORDS.get(str(b), b)}")
        elif f == "max_cost_usd_per_run":
            out.append(f"Cost budget per run: {_money(a)} → {_money(b)}")
        elif f == "max_tokens_per_run":
            out.append(f"Token budget per run: {a:,} → {b:,}")
        elif f == "enabled":
            out.append("Turned on" if b else "Turned off")
        elif f == "channels":
            out.append(f"Channels: {', '.join(b or []) or 'none'}")
    return out


class AgentUsage(BaseModel):
    kind: str  # workflow | schedule
    id: uuid.UUID
    name: str
    detail: str  # which step, or the task's cadence


def _steps_for(d: WorkflowDefinition, key: str) -> list[str]:
    out: list[str] = []
    for step in d.steps:
        branches = step.branches if isinstance(step, ParallelStep) else [step] if isinstance(step, AgentStep) else []
        out += [b.id for b in branches if b.role == key]
    return out


async def usage(s: AsyncSession, key: str) -> list[AgentUsage]:
    """Workflows (their current version) and scheduled agent tasks that call this agent."""
    out: list[AgentUsage] = []
    rows = await s.execute(
        select(Workflow, WorkflowVersion)
        .join(WorkflowVersion, WorkflowVersion.id == Workflow.current_version_id)
        .order_by(Workflow.name)
    )
    for wf, version in rows:
        try:
            steps = _steps_for(WorkflowDefinition.model_validate(version.definition), key)
        except ValueError:
            continue
        if steps:
            label = "step" if len(steps) == 1 else "steps"
            out.append(AgentUsage(kind="workflow", id=wf.id, name=wf.name, detail=f"{label} {', '.join(steps)}"))
    tasks = await s.execute(
        select(Schedule).where(Schedule.target == "agent_task", Schedule.agent_role == key).order_by(Schedule.name)
    )
    from oryn.services.schedules import describe_schedule

    for sched in tasks.scalars():
        out.append(AgentUsage(kind="schedule", id=sched.id, name=sched.name, detail=describe_schedule(sched)))
    return out


async def paused_users(s: AsyncSession) -> dict[uuid.UUID, list[str]]:
    """The names of the paused agents that each workflow and scheduled task calls."""
    out: dict[uuid.UUID, list[str]] = {}
    q = select(Agent.key, Agent.name).where(Agent.paused_at.is_not(None), Agent.enabled.is_(True)).order_by(Agent.name)
    for key, name in (await s.execute(q)).all():
        for used in await usage(s, key):
            out.setdefault(used.id, []).append(name)
    return out


class AgentStats(BaseModel):
    days: int
    runs: int  # runs it took part in (practice runs never count)
    finished: int
    failed: int  # failed or escalated
    asked_a_person: int  # requests it raised
    declined: int  # of those, how many a person said no to
    cost_usd: Decimal
    avg_cost_usd: Decimal | None
    last_run_at: datetime | None
    memories: int
    practice_runs: int


async def stats(s: AsyncSession, a: Agent, days: int = 30) -> AgentStats:
    since = datetime.now(UTC) - timedelta(days=days)
    real = Run.kind != PRACTICE
    run_ids = (
        select(Span.run_id)
        .join(Run, Run.id == Span.run_id)
        .where(Span.agent_id == a.id, Span.kind == SpanKind.agent, Run.started_at >= since)
        .distinct()
    )
    totals = (
        await s.execute(
            select(
                func.count().filter(real),
                func.count().filter(real & (Run.status == RunStatus.completed)),
                func.count().filter(real & Run.status.in_([RunStatus.failed, RunStatus.escalated])),
                func.count().filter((Run.kind == PRACTICE) & ~Run.temporal_workflow_id.contains(":rehearsal:")),
                func.max(case((real, Run.started_at))),
            ).where(Run.id.in_(run_ids))
        )
    ).one()
    cost = (
        await s.execute(
            select(func.coalesce(func.sum(Span.cost_usd), 0))
            .join(Run, Run.id == Span.run_id)
            .where(Span.agent_id == a.id, Span.kind == SpanKind.llm_call, Run.started_at >= since, real)
        )
    ).scalar_one()
    asked, declined = (
        await s.execute(
            select(func.count(), func.count().filter(Approval.status == ApprovalStatus.rejected))
            .join(Run, Run.id == Approval.run_id)
            .where(Approval.requested_by_agent_id == a.id, Approval.created_at >= since, real)
        )
    ).one()
    memories = (
        await s.execute(
            select(func.count())
            .select_from(Memory)
            .where(Memory.scope == MemoryScope.agent, Memory.subject_key == f"agent:{a.key}")
        )
    ).scalar_one()
    runs, finished, failed, practice, last = totals
    cost = Decimal(cost)
    return AgentStats(
        days=days,
        runs=runs,
        finished=finished,
        failed=failed,
        asked_a_person=asked,
        declined=declined,
        cost_usd=cost,
        avg_cost_usd=(cost / runs).quantize(Decimal("0.0001")) if runs else None,
        last_run_at=last,
        memories=memories,
        practice_runs=practice,
    )
