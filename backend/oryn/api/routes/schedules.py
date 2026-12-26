"""Scheduled tasks: run a workflow, or give an agent a goal, on any cadence."""

import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from temporalio.client import Client

from oryn.api.deps import TenantContext, require_role
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Schedule, Workflow
from oryn.orchestration.client import get_task_queue, temporal_client
from oryn.scheduling.cadence import Cadence, CadenceError, describe, occurrences, validate
from oryn.services import schedules as svc
from oryn.services.inputs import Moment, Plain

router = APIRouter(prefix="/api/schedules", tags=["schedules"])

WorkflowState = Literal["on", "off", "archived"]
# Why "Run now" started nothing, in words.
NOT_STARTED = {
    "off": "its workflow is off; turn the workflow on first",
    "archived": "its workflow is archived; bring the workflow back first",
}


def workflow_state(wf: Workflow | None) -> WorkflowState | None:
    if wf is None:
        return None
    return "archived" if wf.archived_at is not None else "on" if wf.enabled else "off"


class ScheduleOut(BaseModel):
    id: uuid.UUID
    name: str
    enabled: bool
    target: str
    workflow_id: uuid.UUID | None
    workflow_name: str | None = None
    workflow_state: WorkflowState | None = None  # nothing runs unless it is on; none for an agent's task
    payload: dict[str, Any]
    agent_role: str | None
    goal: str | None
    model: str | None
    on_failure: dict[str, Any] | None
    cadence: dict[str, Any]
    description: str
    timezone: str
    starts_at: datetime | None
    ends_at: datetime | None
    max_runs: int | None
    overlap: str
    catch_up: bool
    jitter_seconds: int
    require_approval: bool
    approval_role: Role
    skip_occurrences: list[str]
    run_count: int
    last_fired_at: datetime | None
    last_run_id: uuid.UUID | None
    last_outcome: str | None
    next_runs: list[datetime]
    created_at: datetime

    @classmethod
    def of(cls, s: Schedule, wf: Workflow | None, now: datetime) -> "ScheduleOut":
        state = workflow_state(wf)
        nxt: list[datetime] = []
        if s.enabled and state in (None, "on"):
            nxt = [t for t, skipped in svc.upcoming(s, now, now + timedelta(days=366), limit=12) if not skipped][:3]
        return cls(
            id=s.id,
            name=s.name,
            enabled=s.enabled,
            target=s.target,
            workflow_id=s.workflow_id,
            workflow_name=wf.name if wf else None,
            workflow_state=state,
            payload=s.payload or {},
            agent_role=s.agent_role,
            goal=s.goal,
            model=s.model,
            on_failure=s.on_failure,
            cadence=s.cadence,
            description=svc.describe_schedule(s),
            timezone=s.timezone,
            starts_at=s.starts_at,
            ends_at=s.ends_at,
            max_runs=s.max_runs,
            overlap=s.overlap,
            catch_up=s.catch_up,
            jitter_seconds=s.jitter_seconds,
            require_approval=s.require_approval,
            approval_role=s.approval_role,
            skip_occurrences=list(s.skip_occurrences or []),
            run_count=s.run_count,
            last_fired_at=s.last_fired_at,
            last_run_id=s.last_run_id,
            last_outcome=s.last_outcome,
            next_runs=nxt,
            created_at=s.created_at,
        )


class SchedulePatch(BaseModel):
    """Any subset of the task's settings. Changing anything restarts its timer."""

    name: str | None = Field(None, min_length=1, max_length=200)
    enabled: bool | None = None
    payload: dict[str, Any] | None = None
    goal: str | None = Field(None, max_length=2000)
    model: str | None = None
    on_failure: dict[str, Any] | None = None
    cadence: Cadence | None = None
    timezone: str | None = None
    starts_at: Moment | None = None
    ends_at: Moment | None = None
    max_runs: int | None = Field(None, ge=1, le=1_000_000)
    overlap: str | None = None
    catch_up: bool | None = None
    jitter_seconds: int | None = Field(None, ge=0, le=3600)
    require_approval: bool | None = None
    approval_role: Role | None = None


class PreviewIn(BaseModel):
    cadence: Cadence
    timezone: str = "UTC"
    starts_at: Moment | None = None
    ends_at: Moment | None = None
    count: int = Field(5, ge=1, le=20)


class PreviewOut(BaseModel):
    description: str
    next_runs: list[datetime]
    errors: list[str]


class SkipIn(BaseModel):
    occurrence: datetime
    skip: bool = True


class RunNowOut(BaseModel):
    run_id: uuid.UUID | None
    outcome: str


def _unprocessable(errors: list[str]) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"errors": errors})


async def _get(s, schedule_id: uuid.UUID) -> Schedule:
    sched = await s.get(Schedule, schedule_id)
    if sched is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "scheduled task not found")
    return sched


async def _out(s, sched: Schedule) -> ScheduleOut:
    wf = await s.get(Workflow, sched.workflow_id) if sched.workflow_id else None
    await s.refresh(sched)
    return ScheduleOut.of(sched, wf, datetime.now(UTC))


@router.get("", response_model=list[ScheduleOut])
async def list_schedules(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[ScheduleOut]:
    now = datetime.now(UTC)
    async with tenant_session(ctx.tenant_id) as s:
        rows = await s.execute(
            select(Schedule, Workflow)
            .outerjoin(Workflow, Workflow.id == Schedule.workflow_id)
            .where(Workflow.archived_at.is_(None))  # put away with its workflow, and back when it comes back
            .order_by(Schedule.name)
        )
        return [ScheduleOut.of(sched, wf, now) for sched, wf in rows.tuples()]


class DefaultsOut(BaseModel):
    timezone: str


@router.get("/defaults", response_model=DefaultsOut)
async def defaults(ctx: TenantContext = Depends(require_role(Role.viewer))) -> DefaultsOut:
    """What a new task starts with: the workspace's time zone."""
    async with tenant_session(ctx.tenant_id) as s:
        return DefaultsOut(timezone=await svc.tenant_timezone(s, ctx.tenant_id))


@router.post("/preview", response_model=PreviewOut)
async def preview(body: PreviewIn, ctx: TenantContext = Depends(require_role(Role.viewer))) -> PreviewOut:
    """Describe a cadence and list its next runs, as the person sets it up."""
    now = datetime.now(UTC)
    errors = validate(body.cadence, body.timezone, now, starts_at=body.starts_at, ends_at=body.ends_at)
    nxt: list[datetime] = []
    if not errors:
        nxt = occurrences(
            body.cadence,
            body.timezone,
            now,
            limit=body.count,
            anchor=body.starts_at or now,
            starts_at=body.starts_at,
            ends_at=body.ends_at,
        )
    return PreviewOut(description=describe(body.cadence), next_runs=nxt, errors=errors)


@router.post("", response_model=ScheduleOut, status_code=201)
async def create_schedule(
    body: Annotated[svc.ScheduleSpec, Plain],
    ctx: TenantContext = Depends(require_role(Role.admin)),
    client: Client = Depends(temporal_client),
) -> ScheduleOut:
    async with tenant_session(ctx.tenant_id) as s:
        tz = body.timezone or await svc.tenant_timezone(s, ctx.tenant_id)
        if errors := svc.validation_errors(body, tz, datetime.now(UTC)):
            raise _unprocessable(errors)
        if body.target == "workflow" and await s.get(Workflow, body.workflow_id) is None:
            raise _unprocessable(["that workflow doesn't exist"])
        missing_agent = body.target == "agent_task" and body.agent_role
        if missing_agent and (await s.execute(select(Agent.id).where(Agent.key == body.agent_role))).first() is None:
            raise _unprocessable([f"there's no agent called '{body.agent_role}'"])
        sched = Schedule(
            tenant_id=ctx.tenant_id,
            **body.model_dump(exclude={"cadence", "timezone", "on_failure", "agent_role", "workflow_id"}),
            workflow_id=body.workflow_id if body.target == "workflow" else None,
            agent_role=body.agent_role if body.agent_role and body.target == "agent_task" else None,
            on_failure=body.on_failure.model_dump(mode="json") if body.on_failure else None,
            cadence=body.cadence.model_dump(mode="json", exclude_none=True),
            timezone=tz,
            skip_occurrences=[],
            run_count=0,
            generation=1,
            created_by=ctx.user_id,
        )
        s.add(sched)
        await s.flush()
        await record_audit(s, ctx, "schedule.created", "schedule", sched.id, after={"name": sched.name})
        out = await _out(s, sched)
    await svc.sync(client, sched)
    return out


@router.get("/{schedule_id}", response_model=ScheduleOut)
async def get_schedule(schedule_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))):
    async with tenant_session(ctx.tenant_id) as s:
        return await _out(s, await _get(s, schedule_id))


@router.patch("/{schedule_id}", response_model=ScheduleOut)
async def update_schedule(
    schedule_id: uuid.UUID,
    body: Annotated[SchedulePatch, Plain],
    ctx: TenantContext = Depends(require_role(Role.admin)),
    client: Client = Depends(temporal_client),
) -> ScheduleOut:
    changes = body.model_dump(exclude_unset=True)
    async with tenant_session(ctx.tenant_id) as s:
        sched = await _get(s, schedule_id)
        current = svc.ScheduleSpec.model_validate(
            {
                "name": sched.name,
                "target": sched.target,
                "workflow_id": sched.workflow_id,
                "payload": sched.payload,
                "agent_role": sched.agent_role,
                "goal": sched.goal,
                "model": sched.model,
                "on_failure": sched.on_failure,
                "cadence": sched.cadence,
                "timezone": sched.timezone,
                "starts_at": sched.starts_at,
                "ends_at": sched.ends_at,
                "max_runs": sched.max_runs,
                "overlap": sched.overlap,
                "catch_up": sched.catch_up,
                "jitter_seconds": sched.jitter_seconds,
                "require_approval": sched.require_approval,
                "approval_role": sched.approval_role,
                "enabled": sched.enabled,
            }
        )
        try:
            spec = svc.ScheduleSpec.model_validate({**current.model_dump(), **changes})
        except ValueError as e:
            raise _unprocessable([str(e)]) from e
        if spec.enabled and (errors := svc.validation_errors(spec, spec.timezone or sched.timezone, datetime.now(UTC))):
            raise _unprocessable(errors)
        before = {k: str(getattr(sched, k)) for k in changes}
        for k in changes:
            value = getattr(spec, k)
            if k == "cadence":
                value = spec.cadence.model_dump(mode="json", exclude_none=True)
            elif k == "on_failure":
                value = spec.on_failure.model_dump(mode="json") if spec.on_failure else None
            setattr(sched, k, value)
        if "cadence" in changes or "timezone" in changes:
            sched.skip_occurrences = []  # skipped instants belong to the old cadence
        sched.generation += 1
        await record_audit(
            s, ctx, "schedule.updated", "schedule", sched.id, before, {k: str(v) for k, v in changes.items()}
        )
        await s.flush()
        out = await _out(s, sched)
    await svc.sync(client, sched)
    return out


async def _set_enabled(ctx: TenantContext, client: Client, schedule_id: uuid.UUID, enabled: bool) -> ScheduleOut:
    async with tenant_session(ctx.tenant_id) as s:
        sched = await _get(s, schedule_id)
        if sched.enabled is enabled:
            return await _out(s, sched)
        sched.enabled = enabled
        sched.generation += 1
        if enabled and svc.plan(sched, sched.generation, datetime.now(UTC))[0] == "finished":
            raise _unprocessable(["this schedule has no runs left; change when it runs before resuming it"])
        await record_audit(s, ctx, f"schedule.{'resumed' if enabled else 'paused'}", "schedule", sched.id)
        await s.flush()
        out = await _out(s, sched)
    await svc.sync(client, sched)
    return out


@router.post("/{schedule_id}/pause", response_model=ScheduleOut)
async def pause_schedule(
    schedule_id: uuid.UUID,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> ScheduleOut:
    """Stop starting runs until it is resumed. Runs already going carry on."""
    return await _set_enabled(ctx, client, schedule_id, False)


@router.post("/{schedule_id}/resume", response_model=ScheduleOut)
async def resume_schedule(
    schedule_id: uuid.UUID,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> ScheduleOut:
    """Start again from the next time it is due. Runs missed while it was paused are not made up."""
    return await _set_enabled(ctx, client, schedule_id, True)


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(
    schedule_id: uuid.UUID,
    ctx: TenantContext = Depends(require_role(Role.admin)),
    client: Client = Depends(temporal_client),
) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        sched = await _get(s, schedule_id)
        await s.delete(sched)
        await record_audit(s, ctx, "schedule.deleted", "schedule", schedule_id, before={"name": sched.name})
    await svc.stop(client, ctx.tenant_id, schedule_id)
    return Response(status_code=204)


@router.post("/{schedule_id}/skip", response_model=ScheduleOut)
async def skip_occurrence(
    schedule_id: uuid.UUID,
    body: SkipIn,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> ScheduleOut:
    """Skip one upcoming run (or bring it back) without touching the rest of the cadence."""
    occurrence = body.occurrence.astimezone(UTC)
    async with tenant_session(ctx.tenant_id) as s:
        sched = await _get(s, schedule_id)
        now = datetime.now(UTC)
        due = [t for t, _ in svc.upcoming(sched, now, occurrence + timedelta(seconds=1))]
        if occurrence not in due:
            raise _unprocessable(["that isn't an upcoming run of this task"])
        iso = occurrence.isoformat()
        skips = [x for x in (sched.skip_occurrences or []) if x != iso and x >= now.isoformat()]
        sched.skip_occurrences = [*skips, iso] if body.skip else skips
        await record_audit(
            s,
            ctx,
            "schedule.skipped" if body.skip else "schedule.unskipped",
            "schedule",
            sched.id,
            after={"occurrence": iso},
        )
        await s.flush()
        out = await _out(s, sched)
    # Not running (disabled)? Then the skip list is simply read when it next starts.
    with contextlib.suppress(Exception):
        await client.get_workflow_handle(svc.scheduler_id(ctx.tenant_id, schedule_id)).signal("refresh")
    return out


@router.post("/{schedule_id}/run-now", response_model=RunNowOut, status_code=202)
async def run_now(
    schedule_id: uuid.UUID,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> RunNowOut:
    """Run the task once, now, outside its cadence. Doesn't count toward max runs."""
    from oryn.orchestration.run_workflow import OrynRunWorkflow

    async with tenant_session(ctx.tenant_id) as s:
        sched = await _get(s, schedule_id)
        prepared = await svc.prepare_run(s, sched, datetime.now(UTC), manual=True, started_by=ctx.user_id)
        if prepared.run_input is None or prepared.workflow_id is None:
            wf = await s.get(Workflow, sched.workflow_id) if sched.workflow_id else None
            why = NOT_STARTED.get(workflow_state(wf) or "", "what it runs no longer exists")
            raise HTTPException(status.HTTP_409_CONFLICT, f"couldn't start it: {why}")
        await record_audit(s, ctx, "schedule.run_now", "schedule", sched.id)
    await client.start_workflow(
        OrynRunWorkflow.run, prepared.run_input, id=prepared.workflow_id, task_queue=get_task_queue()
    )
    return RunNowOut(run_id=prepared.run_input.run_id, outcome=prepared.outcome)


__all__ = ["CadenceError", "router"]
