"""Picks up what a crash or an outage left hanging.

Runs as a small loop inside the worker, like the traffic simulator. Once a minute it looks at every run that
says it is still going and asks Temporal whether that is true:

* it never started (the process died between saving the run and starting it): start it;
* its workflow has finished or is gone: end the run with a plain reason and withdraw its requests;
* a person decided something, or resumed an agent, and the workflow never heard: tell it again.

Several workers can do this at once: a workflow id starts once, a run ends once, and a workflow ignores a
decision it already has."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from oryn.core.db import system_session, tenant_session
from oryn.core.logging import log
from oryn.models import Approval, ApprovalStatus, Event, Run, RunStatus, Schedule, Span, Tenant, WorkflowVersion
from oryn.observability.bus import LiveEvent, get_event_bus
from oryn.orchestration.client import get_task_queue
from oryn.orchestration.models import ApprovalDecisionSignal, RunInput
from oryn.services import pausing, schedules
from oryn.services.run_records import OPEN, end_run
from oryn.workflows.dsl import WorkflowDefinition

EVERY_S = 60.0
SETTLE = timedelta(minutes=2)  # younger runs may simply be starting
HEARD = timedelta(seconds=30)  # a decision's signal normally lands well within this
START_WITHIN = timedelta(days=1)  # older than this, starting it now would surprise people more than help
ASK = timedelta(seconds=10)

NEVER_STARTED = "Never started."
STOPPED = "Stopped before it finished."
WHY_NOT_STARTED = {
    "conversation": "The chat stopped before the agent could answer. It starts again when the customer writes.",
    "mcp_action": "The request never got through, so nobody was asked and nothing was done. Send it again.",
    "practice": "The practice run never started. Try it again.",
}
TOO_LATE = "Something went wrong before this run could start. Run it again if it's still needed."
INTERRUPTED = (
    "Something interrupted this run and it can't be picked up again. "
    "Check what it had done, then run it again if it's still needed."
)


async def recovery_loop(client: Client, every_s: float = EVERY_S) -> None:
    while True:
        await asyncio.sleep(every_s)  # first, so a worker that just started can get going on its own
        try:
            async with system_session() as s:
                tenants = (await s.execute(select(Tenant.id))).scalars().all()
            for tenant_id in tenants:
                await recover(client, tenant_id)
        except Exception as e:  # e.g. Temporal is unreachable: conclude nothing, look again next time
            log.warning("recovery.tick_failed", error=str(e))


async def recover(client: Client, tenant_id: uuid.UUID) -> None:
    async with tenant_session(tenant_id) as s:
        # Created rather than started: a seeded run's start is in the simulated past. Those are the seed's
        # own to look after, on its own queue and clock.
        runs = (
            await s.execute(
                select(Run)
                .outerjoin(Event, Event.id == Run.trigger_event_id)
                .where(
                    Run.ended_at.is_(None),
                    Run.status.in_(OPEN),
                    Run.created_at < datetime.now(UTC) - SETTLE,
                    Event.source.is_distinct_from("backfill"),
                )
            )
        ).scalars()
        found = list(runs)
    for run in found:
        working = await _working(client, run.temporal_workflow_id)
        try:
            if working:
                await _tell_again(client, run)
            elif working is None and not await _has_run(run):
                await _start_or_end(client, run)
            else:
                await _end(run, STOPPED, INTERRUPTED)
        except Exception as e:  # one run's trouble must not keep the others waiting
            log.warning("recovery.run_failed", run_id=str(run.id), error=str(e))
    await pausing.wake_up(client, tenant_id)


async def _working(client: Client, workflow_id: str) -> bool | None:
    """Is this workflow still going? None if Temporal has never heard of it (or no longer remembers)."""
    try:
        seen = await client.get_workflow_handle(workflow_id).describe(rpc_timeout=ASK)
    except RPCError as e:
        # A missing namespace is "not found" too, but that says nothing about the run.
        if e.status == RPCStatusCode.NOT_FOUND and not str(e).lower().startswith("namespace"):
            return None
        raise
    return seen.status == WorkflowExecutionStatus.RUNNING


async def _has_run(run: Run) -> bool:
    if run.wake_at is not None:
        return True
    async with tenant_session(run.tenant_id) as s:
        for trace in (
            select(Span.id).where(Span.run_id == run.id),
            select(Approval.id).where(Approval.run_id == run.id),
        ):
            if (await s.execute(trace.limit(1))).first():
                return True
    return False


async def _end(run: Run, summary: str, why: str) -> None:
    if run.status == RunStatus.escalated:  # a chat already handed to a person: that is still how it ended
        ended = await end_run(run.tenant_id, run.id, run.status, run.outcome_summary or "", seen=run.updated_at)
    else:
        ended = await end_run(run.tenant_id, run.id, RunStatus.failed, summary, why, seen=run.updated_at)
    if ended:
        log.warning("recovery.run_ended", run_id=str(run.id), reason=summary)


# ------------------------------------------------------------------ never started
async def _start_or_end(client: Client, run: Run) -> None:
    from oryn.orchestration.run_workflow import OrynRunWorkflow

    if run.kind not in ("workflow", "task"):
        # Whoever asked was told it failed, and may have asked again: starting it now could do it twice.
        await _end(run, NEVER_STARTED, WHY_NOT_STARTED.get(run.kind, TOO_LATE))
        return
    inp = None
    if run.created_at > datetime.now(UTC) - START_WITHIN:
        async with tenant_session(run.tenant_id) as s:
            inp = await _input_for(s, run)
    if inp is None:
        await _end(run, NEVER_STARTED, TOO_LATE)
        return
    try:
        await client.start_workflow(
            OrynRunWorkflow.run,
            inp,
            id=run.temporal_workflow_id,
            task_queue=get_task_queue(),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
    except WorkflowAlreadyStartedError:
        return  # another worker, or whoever was starting it, got there first
    log.info("recovery.run_started", run_id=str(run.id))
    await get_event_bus().publish(
        LiveEvent(type="run.started", tenant_id=run.tenant_id, run_id=run.id, data={"title": run.title})
    )


async def _input_for(s: AsyncSession, run: Run) -> RunInput | None:
    """What the run was going to be started with; None if that can't be worked out any more."""
    if run.schedule_id:
        sched = await s.get(Schedule, run.schedule_id)
        if sched is None:
            return None
        when = run.temporal_workflow_id.split(f"{sched.id}:", 1)[-1]
        occurrence = run.started_at if when.startswith("manual:") else datetime.fromisoformat(when)
        try:
            return (await schedules._prepared(s, sched, run, occurrence)).run_input
        except LookupError:  # its workflow has been deleted since
            return None
    event = await s.get(Event, run.trigger_event_id) if run.trigger_event_id else None
    version = await s.get(WorkflowVersion, run.workflow_version_id) if run.workflow_version_id else None
    if event is None or version is None:
        return None
    return RunInput(
        tenant_id=run.tenant_id,
        run_id=run.id,
        workflow_version_id=version.id,
        definition=WorkflowDefinition.model_validate(version.definition),
        trigger=event.payload,
        trigger_event_id=event.id,
        started_by_user_id=run.started_by_user_id,
    )


# ------------------------------------------------------------------ decided, but the workflow never heard
async def _tell_again(client: Client, run: Run) -> None:
    async with tenant_session(run.tenant_id) as s:
        q = select(Approval).where(
            Approval.run_id == run.id,
            Approval.status.in_((ApprovalStatus.approved, ApprovalStatus.rejected)),
            Approval.updated_at < datetime.now(UTC) - HEARD,
        )
        decided = (await s.execute(q)).scalars().all()
    if not decided:
        return
    handle = client.get_workflow_handle(run.temporal_workflow_id)
    waiting = set(await handle.query("pending_approval_ids", rpc_timeout=ASK))
    for a in decided:
        if str(a.id) not in waiting:
            continue
        log.info("recovery.decision_sent_again", approval_id=str(a.id), run_id=str(run.id))
        await handle.signal(
            "decide_approval",
            ApprovalDecisionSignal(
                approval_id=a.id,
                approved=a.status == ApprovalStatus.approved,
                decided_by=a.decided_by,
                comment=a.comment,
                response=a.response,
            ),
        )
