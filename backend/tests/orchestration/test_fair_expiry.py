"""Nobody's request is turned down before they could have seen it, and a question is never answered by a timer."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Approval, ApprovalStatus, Run, RunStatus
from oryn.orchestration.models import RequestApprovalInput, RunInput, UpdateApprovalInput
from oryn.orchestration.run_workflow import OrynRunWorkflow
from oryn.workflows.dsl import WorkflowDefinition
from tests.orchestration.test_operator_loop import Roles, agent, decide, flow, last_tool, turns, with_llm
from tests.orchestration.wf_helpers import start, tq, worker

HOUR, DAY = 3600, 86400


def gate(role: str = "operator") -> dict:
    return {"id": "ok", "type": "approval", "description": "Go ahead?", "min_role": role}


def asks_then_finishes(ctx, m):
    if turns(m) == 0:
        return ("control.ask_human", {"question": "Which day suits the installer?"})
    return ("control.finish", {"summary": f"Booked for {last_tool(m).get('answer')}"})


async def _until(level: int) -> Approval:
    """The request, once it has reached this rung."""
    for _ in range(200):
        async with owner_session() as s:
            a = (await s.execute(select(Approval))).scalar_one_or_none()
        if a and a.escalation_level == level:
            return a
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached level {level}")


async def _took(h) -> float:
    d = await h.describe()
    return (d.close_time - d.start_time).total_seconds()


async def test_an_owner_only_request_gives_the_owner_a_day(isolated_temporal_env, tenant, acts) -> None:
    """It used to be turned down after an hour, whatever time of night that was."""
    env = isolated_temporal_env
    async with worker(env.client, acts):
        h, _ = await start(env.client, tenant, flow(gate("owner")))
        a = await _until(0)
        await h.result()
        took = await _took(h)
    assert a.expires_at - a.requested_at == timedelta(days=1)
    assert took >= DAY
    async with owner_session() as s:
        a = (await s.execute(select(Approval))).scalar_one()
    assert a.status == "rejected" and a.decided_by is None


async def test_everyone_on_the_ladder_is_asked_and_the_last_gets_a_day(isolated_temporal_env, tenant, acts) -> None:
    env = isolated_temporal_env
    async with worker(env.client, acts):
        h, _ = await start(env.client, tenant, flow(gate("operator")))
        await h.result()
        took = await _took(h)
    assert 2 * HOUR + DAY <= took < 2 * HOUR + DAY + 600
    async with owner_session() as s:
        a = (await s.execute(select(Approval))).scalar_one()
    assert a.escalation_level == 2 and a.min_role == "owner"
    assert a.expires_at - a.requested_at > timedelta(hours=23)  # the owner's own deadline, for the request screen


async def test_a_question_waits_for_a_person_however_long_that_takes(isolated_temporal_env, tenant, acts) -> None:
    env = isolated_temporal_env
    acts = with_llm(acts, Roles({"sales": asks_then_finishes}))
    async with worker(env.client, acts):
        h, _ = await start(env.client, tenant, flow(agent("work")))
        assert (await _until(0)).expires_at is not None  # who is asked still changes
        await env.sleep(3 * HOUR)
        a = await _until(2)
        assert a.min_role == "owner" and a.expires_at is None
        await env.sleep(10 * DAY)
        assert (await _until(2)).status == "pending"
        await decide(h, a, response={"answer": "Tuesday"})
        res = await h.result()
    assert res.status == RunStatus.completed and "Booked for Tuesday" in res.summary


async def test_a_seeded_question_does_not_wait_forever(isolated_temporal_env, tenant, acts) -> None:
    """History is replayed on a fast clock with nobody there to answer, so it keeps the ladder's own times."""
    env = isolated_temporal_env
    acts = with_llm(acts, Roles({"sales": asks_then_finishes}))
    rid = uuid.uuid4()
    async with owner_session() as s:
        s.add(Run(id=rid, tenant_id=tenant.id, temporal_workflow_id=f"wf-{rid}", started_at=datetime.now(UTC)))
    inp = RunInput(
        tenant_id=tenant.id,
        run_id=rid,
        definition=WorkflowDefinition.model_validate(flow(agent("work"))),
        time_offset_seconds=-5 * DAY,
    )
    async with worker(env.client, acts):
        h = await env.client.start_workflow(OrynRunWorkflow.run, inp, id=f"wf-{rid}", task_queue=tq())
        res = await h.result()
        took = await _took(h)
    assert res.status == RunStatus.completed and took < 5 * HOUR


async def test_moving_up_to_a_wait_without_an_end_clears_the_old_deadline(tenant, run_row, acts) -> None:
    base = {"tenant_id": tenant.id, "run_id": run_row}
    aid = await acts.request_approval(
        RequestApprovalInput(
            **base, step_id="s", tool=None, idempotency_key="k", description="?", min_role=Role.admin, expires_in_s=60
        )
    )
    up = UpdateApprovalInput(
        **base, approval_id=aid, status=ApprovalStatus.pending, min_role=Role.owner, escalation_level=1
    )
    await acts.update_approval_status(up)
    async with owner_session() as s:
        assert (await s.get(Approval, aid)).expires_at is None
