"""Rehearsals: a whole workflow, saved or not, run in practice on an example.

The run is kind ``practice`` and points at no workflow, version, event or schedule, so nothing that counts or lists runs
finds it. What was rehearsed is kept in the trace's first span, which is all the result is read back from.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.builder.rehearsal_example import ExampleField, example_for, shape_of
from oryn.builder.rehearsal_result import Heard, RehearsalReading, read_rehearsal
from oryn.core.logging import log
from oryn.models import DEFAULT_TIMEZONE, Agent, Event, Membership, Run, RunStatus, Span, SpanKind, Tenant, User
from oryn.orchestration.client import LazyClient
from oryn.orchestration.models import RunInput
from oryn.services.ingest import run_title, who_from
from oryn.services.run_records import end_run
from oryn.services.traffic import profile_for
from oryn.workflows.dsl import WorkflowDefinition
from oryn.workflows.recipients import REHEARSAL

Answer = Literal["approve", "decline"]
OPENING = "Rehearsal started"
RECENT = 20  # events looked at for the names of their fields
PICKABLE = 10


class PastEvent(BaseModel):
    id: uuid.UUID
    label: str  # who it was from
    received_at: datetime
    payload: dict[str, Any]


class ExampleOut(BaseModel):
    example: dict[str, Any]  # every detail in it is invented
    fields: list[ExampleField]
    past_events: list[PastEvent]  # real ones that would have started this workflow, newest first


class RehearsalOut(RehearsalReading):
    run_id: uuid.UUID
    workflow_id: uuid.UUID | None  # None for a draft that isn't saved yet
    name: str
    status: RunStatus
    example: dict[str, Any]
    if_asked: Answer
    started_at: datetime
    ended_at: datetime | None
    cost_usd: Decimal
    simulated_cost: bool  # the offline model ran it, so it cost nothing
    limit_usd: float | None  # the workflow's own cost limit, where a rehearsal stops too


def temporal_id(tenant_id: uuid.UUID, run_id: uuid.UUID) -> str:
    return f"{tenant_id}:rehearsal:{run_id}"


def begin(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    d: WorkflowDefinition,
    example: dict[str, Any],
    if_asked: Answer,
    workflow_id: uuid.UUID | None = None,
) -> RunInput:
    """Add the run and what it rehearses; returns what to ``start`` it with, after the commit."""
    run_id, now = uuid.uuid4(), datetime.now(UTC)
    s.add(
        Run(
            id=run_id,
            tenant_id=tenant_id,
            kind="practice",
            title=(REHEARSAL + run_title(d.name, example))[:300],
            temporal_workflow_id=temporal_id(tenant_id, run_id),
            status=RunStatus.running,
            started_by_user_id=user_id,
            started_at=now,
        )
    )
    about = {
        "definition": d.model_dump(mode="json", by_alias=True),
        "example": example,
        "if_asked": if_asked,
        "workflow_id": str(workflow_id) if workflow_id else None,
    }
    opening = Span(
        tenant_id=tenant_id,
        run_id=run_id,
        kind=SpanKind.run,
        name=OPENING,
        status="ok",
        input=about,
        started_at=now,
        ended_at=now,
    )
    s.add(opening)
    return RunInput(
        tenant_id=tenant_id,
        run_id=run_id,
        definition=d,
        trigger=example,
        started_by_user_id=user_id,
        practice=True,
        if_asked=if_asked,
    )


async def start(connect: LazyClient, inp: RunInput, task_queue: str) -> bool:
    """False if it couldn't be started; the run is then ended, saying so."""
    from oryn.orchestration.run_workflow import OrynRunWorkflow

    try:
        client = await connect()
        await client.start_workflow(
            OrynRunWorkflow.run, inp, id=temporal_id(inp.tenant_id, inp.run_id), task_queue=task_queue
        )
    except Exception as e:
        log.warning("rehearsal.start_failed", run_id=str(inp.run_id), error=str(e))
        await end_run(inp.tenant_id, inp.run_id, RunStatus.failed, "The rehearsal couldn't start.", str(e))
        return False
    return True


async def example(s: AsyncSession, tenant_id: uuid.UUID, d: WorkflowDefinition) -> ExampleOut:
    tenant = await s.get(Tenant, tenant_id)
    recent = select(Event).where(Event.type == d.trigger.event).order_by(Event.received_at.desc()).limit(RECENT)
    events = [] if d.trigger.scheduled else list((await s.execute(recent)).scalars())
    made = example_for(d, shape_of([e.payload or {} for e in events]), profile_for(tenant.slug if tenant else ""))
    picks = [
        PastEvent(id=e.id, label=who_from(e.payload or {}) or "No name", received_at=e.received_at, payload=e.payload)
        for e in events
        if d.trigger.accepts(e.payload or {})
    ]
    return ExampleOut(example=made.example, fields=made.fields, past_events=picks[:PICKABLE])


async def result(s: AsyncSession, tenant_id: uuid.UUID, run_id: uuid.UUID) -> RehearsalOut | None:
    """How a rehearsal is going, or went. None if there's no such rehearsal."""
    run = await s.get(Run, run_id)
    if run is None or run.temporal_workflow_id != temporal_id(tenant_id, run_id):
        return None
    spans = list((await s.execute(select(Span).where(Span.run_id == run_id).order_by(Span.started_at))).scalars())
    opening = next((sp for sp in spans if sp.kind == SpanKind.run), None)
    if opening is None:
        return None
    about = opening.input or {}
    d = WorkflowDefinition.model_validate(about["definition"])
    tenant = await s.get(Tenant, tenant_id)
    agents = (await s.execute(select(Agent).order_by(Agent.name))).scalars().all()
    worked = {sp.agent_id for sp in spans}
    people = await s.execute(
        select(User.name, User.email, Membership.role)
        .join(Membership, Membership.user_id == User.id)
        .order_by(User.name, User.email)
    )
    calls = [sp for sp in spans if sp.kind == SpanKind.llm_call]
    simulated = bool(calls) and all(sp.simulated for sp in calls)
    reading = read_rehearsal(
        d,
        [
            Heard(
                id=sp.id,
                parent_id=sp.parent_span_id,
                kind=sp.kind.value,
                name=sp.name,
                status=sp.status,
                input=sp.input or {},
                output=sp.output or {},
                at=sp.started_at,
            )
            for sp in spans
            if sp is not opening
        ],
        status=run.status.value if run.ended_at else "running",
        example=about["example"],
        names={a.key: a.name for a in agents},
        people=[(name or email, role) for name, email, role in people],
        tz=tenant.timezone if tenant else DEFAULT_TIMEZONE,
        simulated=simulated,
        summary=run.outcome_summary or "",
        paused=[a.name for a in agents if a.paused_at and a.id in worked],
    )
    return RehearsalOut(
        **reading.model_dump(),
        run_id=run.id,
        workflow_id=about.get("workflow_id"),
        name=d.name,
        status=run.status,
        example=about["example"],
        if_asked=about["if_asked"],
        started_at=run.started_at,
        ended_at=run.ended_at,
        cost_usd=sum((sp.cost_usd for sp in calls), Decimal(0)),
        simulated_cost=simulated,
        limit_usd=d.policies.limits.max_cost_usd,
    )
