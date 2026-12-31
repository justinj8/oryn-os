"""Scheduled tasks end to end: the durable scheduler fires runs on time, and every option holds."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from oryn.core.db import owner_session, tenant_session
from oryn.core.tenancy import Role
from oryn.models import Run, RunStatus, Schedule, Workflow
from oryn.services.schedules import plan, prepare_run, sync
from tests.orchestration.wf_helpers import worker
from tests.workflow_factory import make_workflow

HOURLY = {"kind": "interval", "every": 1, "unit": "hours"}
LEAD_FLOW = {
    "name": "Ping",
    "trigger": {"event": "lead.created"},
    "steps": [{"id": "wait", "type": "wait", "seconds": 86400}],
}


async def make_schedule(tenant, **kw) -> Schedule:
    fields = dict(
        name="Hourly report",
        target="agent_task",
        agent_role="reporting",
        goal="Send the KPI report",
        payload={},
        cadence=HOURLY,
        timezone="UTC",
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
    fields.update(kw)
    sched = Schedule(id=uuid.uuid4(), tenant_id=tenant.id, **fields)
    async with owner_session() as s:
        s.add(sched)
    async with owner_session() as s:
        return await s.get(Schedule, sched.id)


async def test_the_scheduler_fires_each_occurrence_and_stops_at_max_runs(isolated_temporal_env, tenant, acts) -> None:
    env = isolated_temporal_env
    sched = await make_schedule(tenant, max_runs=2, starts_at=datetime.now(UTC))
    async with worker(env.client, acts):
        result = await (await sync(env.client, sched)).result()
        async with owner_session() as s:
            runs = (await s.execute(select(Run).where(Run.schedule_id == sched.id))).scalars().all()
            for r in runs:  # the runs were started as abandoned children; let them finish
                await env.client.get_workflow_handle(r.temporal_workflow_id).result()
    assert result == "finished"
    async with owner_session() as s:
        stored = await s.get(Schedule, sched.id)
        runs = (
            (await s.execute(select(Run).where(Run.schedule_id == sched.id).order_by(Run.started_at))).scalars().all()
        )
    assert stored.run_count == 2 and stored.last_outcome == "started"
    assert [r.kind for r in runs] == ["task", "task"] and all(r.status == RunStatus.completed for r in runs)
    first, second = sorted(r.title for r in runs)
    assert first != second  # one run per occurrence


async def test_an_edited_task_stops_its_old_timer(isolated_temporal_env, tenant, acts) -> None:
    env = isolated_temporal_env
    sched = await make_schedule(tenant)
    async with worker(env.client, acts):
        handle = await sync(env.client, sched)
        async with owner_session() as s:
            (await s.get(Schedule, sched.id)).generation = 2  # an edit elsewhere
        await handle.signal("refresh")
        assert await handle.result() == "stopped"
    async with owner_session() as s:
        assert (await s.execute(select(func.count()).select_from(Run))).scalar_one() == 0


async def _prepare(tenant, sched: Schedule, at: datetime, **kw):
    async with tenant_session(tenant.id) as s:
        row = await s.get(Schedule, sched.id)
        out = await prepare_run(s, row, at, **kw)
        return out, row.run_count, row.last_outcome


async def test_prepare_honours_skips_overlap_missed_and_max_runs(tenant) -> None:
    at = datetime(2026, 12, 1, 9, tzinfo=UTC)
    skipped = await make_schedule(tenant, skip_occurrences=[at.isoformat()])
    assert (await _prepare(tenant, skipped, at))[0].outcome == "skipped"
    done = await make_schedule(tenant, max_runs=1, run_count=1)
    assert (await _prepare(tenant, done, at))[0].outcome == "finished"
    strict = await make_schedule(tenant, catch_up=False)
    out, count, last = await _prepare(tenant, strict, at, late=True)
    assert (out.outcome, count, last) == ("missed", 0, "missed")

    busy = await make_schedule(tenant)
    first, count, _ = await _prepare(tenant, busy, at)
    assert first.outcome == "started" and count == 1  # the run row exists and is 'running'
    second, count, last = await _prepare(tenant, busy, at + timedelta(hours=1))
    assert (second.outcome, count, last) == ("skipped_overlap", 1, "skipped_overlap")
    again, count, _ = await _prepare(tenant, busy, at)  # a retried fire for the same occurrence
    assert again.workflow_id == first.workflow_id and count == 1

    last = await make_schedule(tenant, max_runs=1)
    only, _, _ = await _prepare(tenant, last, at)
    again, count, _ = await _prepare(tenant, last, at)  # retried before the last run allowed had started
    assert (again.outcome, again.workflow_id, count) == ("started", only.workflow_id, 1)


async def test_manual_runs_and_approval_gates(tenant) -> None:
    gated = await make_schedule(tenant, require_approval=True, approval_role=Role.admin, max_runs=1, run_count=1)
    out, count, _ = await _prepare(tenant, gated, datetime.now(UTC), manual=True)
    assert out.outcome == "started" and count == 1  # manual runs don't count toward max runs
    gate = out.run_input.definition.steps[0]
    assert (gate.type, gate.min_role) == ("approval", "admin")


async def test_a_workflow_target_records_its_event(tenant) -> None:
    wid = await make_workflow(tenant, LEAD_FLOW)
    sched = await make_schedule(
        tenant, target="workflow", workflow_id=wid, agent_role=None, goal=None, payload={"source": "cron"}
    )
    out, _, _ = await _prepare(tenant, sched, datetime(2026, 12, 1, 9, tzinfo=UTC))
    assert out.run_input.trigger["source"] == "cron" and out.run_input.trigger["scheduled_for"].startswith("2026-12-01")
    assert out.run_input.trigger_event_id is not None and out.run_input.workflow_version_id is not None


async def test_a_workflow_that_is_off_or_archived_does_not_run_on_its_schedule(tenant) -> None:
    at = datetime(2026, 12, 1, 9, tzinfo=UTC)
    wid = await make_workflow(tenant, LEAD_FLOW)
    sched = await make_schedule(tenant, target="workflow", workflow_id=wid, agent_role=None, goal=None)
    first, _, _ = await _prepare(tenant, sched, at)

    async def switch(**fields) -> None:
        async with owner_session() as s:
            wf = await s.get(Workflow, wid)
            for k, v in fields.items():
                setattr(wf, k, v)

    await switch(enabled=False)
    out, count, last = await _prepare(tenant, sched, at + timedelta(hours=1))
    assert (out.outcome, out.run_input, count, last) == ("workflow_off", None, 1, "workflow_off")
    assert (await _prepare(tenant, sched, at, manual=True))[0].outcome == "workflow_off"
    again, _, _ = await _prepare(tenant, sched, at)  # a retried fire: that run had already started
    assert again.workflow_id == first.workflow_id
    await switch(enabled=True, archived_at=at)
    assert (await _prepare(tenant, sched, at + timedelta(hours=2)))[0].outcome == "workflow_off"


async def test_turning_a_workflow_back_on_waits_for_the_next_occurrence(tenant) -> None:
    fired = datetime(2026, 12, 1, 9, tzinfo=UTC)
    sched = await make_schedule(tenant, last_fired_at=fired, starts_at=fired - timedelta(days=1))
    status, occurrence, _ = plan(sched, 1, fired + timedelta(days=3, minutes=20))  # three days off
    assert (status, occurrence) == ("active", fired + timedelta(days=3, hours=1))


async def test_runs_left_are_counted_from_now_not_from_the_range_shown(tenant) -> None:
    from oryn.services.schedules import upcoming

    sched = await make_schedule(tenant, cadence={"kind": "interval", "every": 1, "unit": "minutes"}, max_runs=2)
    now = datetime.now(UTC)
    next_week = now + timedelta(days=7)
    assert upcoming(sched, next_week, next_week + timedelta(days=1), now=now) == []
    assert len(upcoming(sched, now, now + timedelta(hours=1), now=now)) == 2
