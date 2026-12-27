"""Scheduled tasks: validation, planning the next run, preparing a run, and keeping the durable
scheduler workflow for each task in step with its row.

One ``OrynScheduleWorkflow`` per task sleeps until the task is due. Edits bump ``generation`` and
restart that workflow, so an older timer can never fire a stale version of the task."""

import contextlib
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.core.tenancy import Role
from oryn.core.times import said
from oryn.llm.catalog import UnknownModel, require
from oryn.models import DEFAULT_TIMEZONE, AgentKey, Event, Run, RunStatus, Schedule, Tenant, Workflow, WorkflowVersion
from oryn.orchestration.models import PreparedRun, RunInput
from oryn.scheduling.cadence import Cadence, describe, next_occurrence, occurrences, validate
from oryn.services.inputs import Moment
from oryn.services.pausing import schedule_is_waiting
from oryn.workflows.dsl import AgentStep, ApprovalStep, FailurePolicy, Trigger, WorkflowDefinition

MAX_SCAN = 2000
LATE_AFTER = timedelta(minutes=5)  # a fire this late counts as missed (downtime), see catch_up


class ScheduleSpec(BaseModel):
    """Everything about a scheduled task. Only a name, a target and a cadence are required."""

    name: str = Field(min_length=1, max_length=200)
    target: Literal["workflow", "agent_task"] = "workflow"
    workflow_id: uuid.UUID | None = None
    payload: dict[str, Any] = {}
    agent_role: AgentKey | None = None
    goal: str | None = Field(None, max_length=2000)
    model: str | None = None
    on_failure: FailurePolicy | None = None
    cadence: Cadence
    timezone: str | None = None  # default: the workspace's time zone
    starts_at: Moment | None = None
    ends_at: Moment | None = None
    max_runs: int | None = Field(None, ge=1, le=1_000_000)
    overlap: Literal["skip", "allow"] = "skip"
    catch_up: bool = True
    jitter_seconds: int = Field(0, ge=0, le=3600)
    require_approval: bool = False
    approval_role: Role = Role.operator
    enabled: bool = True

    @model_validator(mode="after")
    def _target(self) -> "ScheduleSpec":
        if self.target == "workflow" and self.workflow_id is None:
            raise ValueError("a workflow task needs workflow_id")
        if self.target == "agent_task" and (self.agent_role is None or not (self.goal or "").strip()):
            raise ValueError("an agent task needs agent_role and a goal")
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        if self.approval_role is Role.viewer:
            raise ValueError("viewers can't approve; use operator or above")
        if self.model:
            try:
                self.model = require(self.model).id
            except UnknownModel as e:
                raise ValueError(str(e)) from e
        return self


def cadence_of(s: Schedule) -> Cadence:
    return Cadence.model_validate(s.cadence)


def window(s: Schedule) -> dict[str, Any]:
    return {"anchor": s.starts_at or s.created_at, "starts_at": s.starts_at, "ends_at": s.ends_at}


def upcoming(
    s: Schedule, after: datetime, until: datetime, limit: int = 500, now: datetime | None = None
) -> list[tuple[datetime, bool]]:
    """Occurrences in (after, until] as (instant, skipped), honouring the window and max runs.

    Runs left under ``max_runs`` are counted from ``now`` (default: ``after``), so a task capped at
    two more runs shows those two runs, not two runs at the start of whatever range is asked for."""
    origin = min(now, after) if now is not None and s.max_runs is not None else after
    left = None if s.max_runs is None else max(0, s.max_runs - s.run_count)
    skipped = set(s.skip_occurrences or [])
    out = []
    for t in occurrences(cadence_of(s), s.timezone, origin, until=until, limit=MAX_SCAN, **window(s)):
        is_skipped = t.isoformat() in skipped
        if left is not None and not is_skipped:
            if left == 0:
                break
            left -= 1
        if t > after:
            out.append((t, is_skipped))
            if len(out) >= limit:
                break
    return out


def jitter(s: Schedule, at: datetime) -> timedelta:
    if not s.jitter_seconds:
        return timedelta(0)
    h = int(hashlib.sha256(f"{s.id}:{at.isoformat()}".encode()).hexdigest()[:8], 16)
    return timedelta(seconds=h % (s.jitter_seconds + 1))


def plan(s: Schedule | None, generation: int, now: datetime) -> tuple[str, datetime | None, datetime | None]:
    """(status, occurrence, fire_at): what the scheduler workflow should do next."""
    if s is None or s.generation != generation or not s.enabled:
        return "stopped", None, None
    if s.max_runs is not None and s.run_count >= s.max_runs:
        return "finished", None, None
    after = max(now, s.last_fired_at) if s.last_fired_at else now
    skipped = set(s.skip_occurrences or [])
    for _ in range(1000):
        nxt = next_occurrence(cadence_of(s), s.timezone, after, **window(s))
        if nxt is None:
            return "finished", None, None
        if nxt.isoformat() not in skipped:
            return "active", nxt, nxt + jitter(s, nxt)
        after = nxt
    return "finished", None, None


def describe_schedule(s: Schedule) -> str:
    return describe(cadence_of(s))


def validation_errors(spec: ScheduleSpec, tz: str, now: datetime) -> list[str]:
    return validate(spec.cadence, tz, now, starts_at=spec.starts_at, ends_at=spec.ends_at, anchor=spec.starts_at or now)


async def tenant_timezone(s: AsyncSession, tenant_id: uuid.UUID) -> str:
    t = await s.get(Tenant, tenant_id)
    return t.timezone if t else DEFAULT_TIMEZONE


# ------------------------------------------------------------------ preparing a run
def _gate(s: Schedule, occurrence: datetime) -> ApprovalStep:
    return ApprovalStep(
        id="scheduled_run_ok",
        description=f"Go ahead with the scheduled '{s.name}' ({said(occurrence, s.timezone)})?",
        min_role=s.approval_role,
    )


async def _definition(s: AsyncSession, sched: Schedule, occurrence: datetime) -> tuple[WorkflowDefinition, Any]:
    if sched.target == "workflow":
        wf = await s.get(Workflow, sched.workflow_id) if sched.workflow_id else None
        version = await s.get(WorkflowVersion, wf.current_version_id) if wf and wf.current_version_id else None
        if wf is None or version is None:
            raise LookupError("its workflow no longer exists")
        d = WorkflowDefinition.model_validate(version.definition)
        ctx: Any = (wf, version)
    else:
        if not sched.agent_role:
            raise LookupError("it has no agent to run")
        d = WorkflowDefinition(
            name=sched.name,
            trigger=Trigger(event="schedule.task"),
            steps=[
                AgentStep(
                    id="task",
                    role=sched.agent_role,
                    goal=sched.goal or sched.name,
                    model=sched.model,
                    on_failure=FailurePolicy.model_validate(sched.on_failure) if sched.on_failure else None,
                )
            ],
        )
        ctx = None
    if sched.require_approval:
        d = d.model_copy(update={"steps": [_gate(sched, occurrence), *d.steps]})
    return d, ctx


async def prepare_run(
    s: AsyncSession,
    sched: Schedule,
    occurrence: datetime,
    *,
    manual: bool = False,
    late: bool = False,
    started_by: uuid.UUID | None = None,
    once: str | None = None,
) -> PreparedRun:
    """Create the run row (and its event) for one occurrence, idempotently. Returns what to start, or
    why nothing should start (its workflow is off, skipped, overlapping, missed, finished).

    A ``manual`` run is a new one each time, unless it is asked for under the same ``once``."""

    def outcome(o: str) -> PreparedRun:
        if not manual:
            sched.last_outcome = o
        return PreparedRun(outcome=o)

    iso = occurrence.isoformat()
    key = f"schedule:{sched.id}:{once or 'manual:' + uuid.uuid4().hex if manual else iso}"
    temporal_id = f"{sched.tenant_id}:{key}"
    existing = (await s.execute(select(Run).where(Run.temporal_workflow_id == temporal_id))).scalar_one_or_none()
    if existing is not None:
        # A retried activity, perhaps of the last run allowed: start the same run (the id makes it a no-op if live).
        again = await _prepared(s, sched, existing, occurrence)
        return again.model_copy(update={"outcome": "already_started"}) if manual else again
    if not manual:
        if iso in (sched.skip_occurrences or []):
            return outcome("skipped")
        if sched.max_runs is not None and sched.run_count >= sched.max_runs:
            return outcome("finished")
        if late and not sched.catch_up:
            return outcome("missed")
    if sched.target == "workflow" and sched.workflow_id:
        wf = await s.get(Workflow, sched.workflow_id)
        if wf is not None and (not wf.enabled or wf.archived_at is not None):
            # The timer keeps going, so turning the workflow back on picks up at the next occurrence.
            return outcome("workflow_off")
    if not manual and sched.overlap == "skip" and sched.last_run_id:
        last = await s.get(Run, sched.last_run_id)
        if last is not None and last.status in (RunStatus.running, RunStatus.waiting_approval):
            return outcome("skipped_overlap")
    if not manual and await schedule_is_waiting(s, sched.id):
        return outcome("agent_paused")  # one run waiting for a paused agent is enough, whatever the overlap
    try:
        definition, ctx = await _definition(s, sched, occurrence)
    except LookupError as e:
        log.warning("schedule.no_target", schedule=str(sched.id), reason=str(e))
        return outcome("no_target")
    payload = {**(sched.payload or {}), "scheduled_for": iso, "schedule": sched.name}
    event_id = None
    if ctx is not None:
        event_id = (
            await s.execute(
                insert(Event)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=sched.tenant_id,
                    type=definition.trigger.event,
                    source="schedule",
                    idempotency_key=key,
                    payload=payload,
                    received_at=datetime.now(UTC),
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
                .returning(Event.id)
            )
        ).scalar_one_or_none()
    run = Run(
        id=uuid.uuid4(),
        tenant_id=sched.tenant_id,
        workflow_id=ctx[0].id if ctx else None,
        workflow_version_id=ctx[1].id if ctx else None,
        kind="workflow" if ctx else "task",
        title=f"{sched.name} · {'run now' if manual else said(occurrence, sched.timezone)}"[:300],
        temporal_workflow_id=temporal_id,
        status=RunStatus.running,
        trigger_event_id=event_id,
        started_by_user_id=started_by,
        started_at=datetime.now(UTC),
        schedule_id=sched.id,
    )
    s.add(run)
    await s.flush()
    if not manual:
        sched.run_count += 1
        sched.last_fired_at = occurrence
        sched.last_outcome = "started"
    sched.last_run_id = run.id
    return PreparedRun(
        outcome="started",
        workflow_id=temporal_id,
        run_input=RunInput(
            tenant_id=sched.tenant_id,
            run_id=run.id,
            workflow_version_id=run.workflow_version_id,
            definition=definition,
            trigger=payload,
            trigger_event_id=event_id,
            started_by_user_id=started_by,
        ),
    )


async def run_now(
    client: Client, tenant_id: uuid.UUID, schedule_id: uuid.UUID, by: uuid.UUID | None, *, once: str | None = None
) -> tuple[Run, bool] | None:
    """Run what a schedule runs, now, outside its cadence. None if there is nothing to run: its workflow is off
    or gone. Asked twice under the same ``once``, it runs once: the second time gives that run, and False."""
    from oryn.orchestration.client import get_task_queue
    from oryn.orchestration.run_workflow import OrynRunWorkflow

    async with tenant_session(tenant_id) as s:
        # Locked, so a double click under one ``once`` finds the first click's run.
        sched = await s.get(Schedule, schedule_id, with_for_update={"key_share": True})
        if sched is None:
            return None
        prepared = await prepare_run(s, sched, datetime.now(UTC), manual=True, started_by=by, once=once)
        if prepared.run_input is None or prepared.workflow_id is None:
            return None
        run = await s.get_one(Run, prepared.run_input.run_id)
    with contextlib.suppress(WorkflowAlreadyStartedError):
        await client.start_workflow(
            OrynRunWorkflow.run,
            prepared.run_input,
            id=prepared.workflow_id,
            task_queue=get_task_queue(),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
    return run, prepared.outcome == "started"


async def _prepared(s: AsyncSession, sched: Schedule, run: Run, occurrence: datetime) -> PreparedRun:
    definition, _ = await _definition(s, sched, occurrence)
    return PreparedRun(
        outcome="started",
        workflow_id=run.temporal_workflow_id,
        run_input=RunInput(
            tenant_id=sched.tenant_id,
            run_id=run.id,
            workflow_version_id=run.workflow_version_id,
            definition=definition,
            trigger={**(sched.payload or {}), "scheduled_for": occurrence.isoformat(), "schedule": sched.name},
            trigger_event_id=run.trigger_event_id,
            started_by_user_id=run.started_by_user_id,
        ),
    )


# ------------------------------------------------------------------ the durable scheduler workflow
def scheduler_id(tenant_id: uuid.UUID, schedule_id: uuid.UUID) -> str:
    return f"schedule:{tenant_id}:{schedule_id}"


async def stop(client: Client, tenant_id: uuid.UUID, schedule_id: uuid.UUID) -> None:
    try:
        await client.get_workflow_handle(scheduler_id(tenant_id, schedule_id)).terminate("schedule changed")
    except RPCError as e:
        if e.status != RPCStatusCode.NOT_FOUND:
            raise


async def sync(client: Client, sched: Schedule, *, restart: bool = True) -> WorkflowHandle | None:
    """Make the scheduler workflow match the row: running at this generation when enabled, else stopped."""
    from oryn.orchestration.client import get_task_queue
    from oryn.orchestration.models import ScheduleInput
    from oryn.orchestration.schedule_workflow import OrynScheduleWorkflow

    if not sched.enabled or restart:
        await stop(client, sched.tenant_id, sched.id)
    if not sched.enabled:
        return None
    # Terminate-then-start rather than an id-conflict policy: same effect, and it works on every server.
    with contextlib.suppress(WorkflowAlreadyStartedError):
        return await client.start_workflow(
            OrynScheduleWorkflow.run,
            ScheduleInput(tenant_id=sched.tenant_id, schedule_id=sched.id, generation=sched.generation),
            id=scheduler_id(sched.tenant_id, sched.id),
            task_queue=get_task_queue(),
        )
    return None


async def resync_all(client: Client) -> int:
    """On worker start: make sure every enabled task has its scheduler (e.g. after a Temporal reset)."""
    from oryn.core.db import owner_session

    async with owner_session() as s:
        rows = (await s.execute(select(Schedule).where(Schedule.enabled.is_(True)))).scalars().all()
    for sched in rows:
        try:
            await sync(client, sched, restart=False)
        except Exception as e:  # one bad row must not stop the worker
            log.warning("schedule.resync_failed", schedule=str(sched.id), error=str(e))
    return len(rows)


async def _runs_on(s: AsyncSession, version_id: uuid.UUID | None) -> Cadence | None:
    version = await s.get(WorkflowVersion, version_id) if version_id else None
    return WorkflowDefinition.model_validate(version.definition).trigger.runs_on if version else None


async def follow_workflow(
    s: AsyncSession, tenant_id: uuid.UUID, wf: Workflow, previous_id: uuid.UUID | None, was_called: str
) -> list[Schedule]:
    """After a new version: move the task the builder made to the timetable the workflow now says.
    Returns what to ``sync``. A task a person made, or whose timetable a person changed, is theirs."""
    before, now = await _runs_on(s, previous_id), await _runs_on(s, wf.current_version_id)
    made = select(Schedule).where(Schedule.workflow_id == wf.id, Schedule.created_by.is_(None)).with_for_update()
    changed: list[Schedule] = []
    for sched in (await s.execute(made)).scalars():
        if sched.name == was_called:
            sched.name = wf.name
        if before == now or (before is not None and cadence_of(sched) != before):
            continue
        if now is None:  # it starts on an event now
            sched.enabled = False
        else:
            sched.cadence = now.model_dump(mode="json", exclude_none=True)
            sched.skip_occurrences = []  # skipped instants belong to the old cadence
            sched.enabled = sched.enabled or before is None
        sched.generation += 1
        changed.append(sched)
    await s.flush()
    created = await ensure_default_schedule(s, tenant_id, wf)
    return [*changed, *([created] if created else [])]


async def ensure_default_schedule(s: AsyncSession, tenant_id: uuid.UUID, wf: Workflow) -> Schedule | None:
    """A workflow that says 'Every Monday …' gets a task that actually runs it, unless it has one."""
    cadence = await _runs_on(s, wf.current_version_id)
    if cadence is None:
        return None
    has = (await s.execute(select(Schedule.id).where(Schedule.workflow_id == wf.id).limit(1))).first()
    if has:
        return None
    sched = Schedule(
        tenant_id=tenant_id,
        name=wf.name,
        target="workflow",
        workflow_id=wf.id,
        payload={},
        cadence=cadence.model_dump(mode="json", exclude_none=True),
        timezone=await tenant_timezone(s, tenant_id),
        skip_occurrences=[],
        run_count=0,
        generation=1,
        enabled=True,
        overlap="skip",
        catch_up=True,
        jitter_seconds=0,
        require_approval=False,
        approval_role=Role.operator,
    )
    s.add(sched)
    await s.flush()
    return sched
