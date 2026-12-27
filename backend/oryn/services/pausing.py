"""Stopping one agent without breaking its work: its steps wait, its customers go to a person, nothing fails.

A waiting step is an open "wait" span that names the agent. That is what the trace shows, what the run's
one-line summary is made from, and how a resumed agent finds the runs to wake."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client
from temporalio.service import RPCError

from oryn.api.deps import TenantContext
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.models import Agent, Run, RunStatus, Span, SpanKind


async def paused(s: AsyncSession, agent_id: uuid.UUID) -> str | None:
    """Why nothing more may be done by this agent, read afresh: someone may have just paused it."""
    q = select(Agent.name, Agent.paused_reason).where(Agent.id == agent_id, Agent.paused_at.is_not(None))
    row = (await s.execute(q)).first()
    if row is None:
        return None
    return f"{row.name} is paused: {row.paused_reason}" if row.paused_reason else f"{row.name} is paused."


async def pause(s: AsyncSession, ctx: TenantContext, a: Agent, reason: str) -> None:
    """Whoever pauses it first is who paused it, and why."""
    now = datetime.now(UTC)
    if await _set(s, a, Agent.paused_at.is_(None), paused_at=now, paused_by=ctx.user_id, paused_reason=reason):
        await record_audit(s, ctx, "agent.paused", "agent", a.id, after={"reason": reason})


async def resume(s: AsyncSession, ctx: TenantContext, a: Agent) -> None:
    if await _set(s, a, Agent.paused_at.is_not(None), paused_at=None, paused_by=None, paused_reason=""):
        await record_audit(s, ctx, "agent.resumed", "agent", a.id)


async def _set(s: AsyncSession, a: Agent, when: ColumnElement[bool], **values: Any) -> bool:
    """Whether this changed it. Its settings stay as they were, so ``updated_at`` does too: a page where someone is
    editing them must not start over."""
    q = update(Agent).where(Agent.id == a.id, when).values(**values, updated_at=Agent.updated_at)
    changed = (await s.execute(q.returning(Agent.id))).first() is not None
    await s.refresh(a)
    return changed


def _waits() -> Select[Any]:
    """The steps waiting for a paused agent right now."""
    return (
        select(Span)
        .join(Run, Run.id == Span.run_id)
        .where(
            Span.kind == SpanKind.wait,
            Span.status == "running",
            Span.agent_id.is_not(None),
            Run.status.in_((RunStatus.running, RunStatus.waiting_approval)),
        )
    )


async def waiting_step(s: AsyncSession, run_id: uuid.UUID, agent_id: uuid.UUID, step_key: str) -> uuid.UUID | None:
    q = _waits().where(Span.run_id == run_id, Span.agent_id == agent_id, Span.input["step"].astext == step_key)
    return await s.scalar(q.with_only_columns(Span.id).limit(1))


async def waiting_for(s: AsyncSession, run_id: uuid.UUID) -> str | None:
    """ "Waiting for Maya to be resumed." — what a run says about itself meanwhile."""
    q = _waits().join(Agent, Agent.id == Span.agent_id).where(Span.run_id == run_id)
    names = (await s.execute(q.with_only_columns(Agent.name).distinct().order_by(Agent.name))).scalars().all()
    return f"Waiting for {' and '.join(names)} to be resumed." if names else None


async def runs_waiting(s: AsyncSession) -> dict[uuid.UUID, int]:
    """How many runs each agent is holding up."""
    q = _waits().with_only_columns(Span.agent_id, func.count(Span.run_id.distinct())).group_by(Span.agent_id)
    return {agent_id: n for agent_id, n in (await s.execute(q)).tuples() if agent_id}


async def schedule_is_waiting(s: AsyncSession, schedule_id: uuid.UUID) -> bool:
    q = _waits().where(Run.schedule_id == schedule_id)
    return (await s.execute(q.with_only_columns(Span.id).limit(1))).first() is not None


async def wake_up(client: Client, tenant_id: uuid.UUID) -> None:
    """Tell every run whose agent is back (or gone) to carry on. Called when an agent is resumed, and by the
    recovery loop in case a run didn't hear. A run that is told twice just looks again."""
    async with tenant_session(tenant_id) as s:
        q = _waits().outerjoin(Agent, Agent.id == Span.agent_id).where(Agent.paused_at.is_(None))
        ids = (await s.execute(q.with_only_columns(Run.temporal_workflow_id).distinct())).scalars().all()
    for workflow_id in ids:
        try:
            await client.get_workflow_handle(workflow_id).signal("agent_resumed")
        except RPCError as e:
            log.info("agent.resume_not_heard", workflow_id=workflow_id, reason=str(e))
