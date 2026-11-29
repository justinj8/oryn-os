"""Practice runs: the agent works for real, but nothing it would change is changed."""

import asyncio

from sqlalchemy import func, select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Memory, Outcome, Run, RunStatus, SbCalendarEvent, SbContact, SbDeal, SbMessage, Span
from tests.agents.conftest import LEAD
from tests.factories import auth_headers, make_member


async def _counts() -> dict[str, int]:
    async with owner_session() as s:
        return {
            m.__name__: (await s.execute(select(func.count()).select_from(m))).scalar_one()
            for m in (SbCalendarEvent, SbContact, SbDeal, SbMessage, Memory, Outcome)
        }


async def _finished(run_id: str) -> Run:
    for _ in range(240):  # up to a minute
        async with owner_session() as s:
            run = await s.get(Run, run_id)
            if run and run.status not in (RunStatus.running, RunStatus.waiting_approval):
                return run
        await asyncio.sleep(0.25)
    raise AssertionError("practice run didn't finish")


async def test_a_practice_run_changes_nothing_and_shows_what_it_would_have_done(
    api, temporal_env, tenant, acts
) -> None:
    from tests.orchestration.wf_helpers import worker

    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    async with owner_session() as s:
        sales = (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one()
        sales_id = sales.id
    before = await _counts()
    async with worker(temporal_env.client, acts):
        r = await api.post(
            f"/api/agents/{sales_id}/practice",
            headers=op,
            json={"goal": "Qualify the lead and propose a quote", "details": LEAD},
        )
        assert r.status_code == 202, r.text
        run = await _finished(r.json()["run_id"])

    assert run.kind == "practice" and run.title == "Practice: Sales"
    assert run.status == RunStatus.completed, run.outcome_summary
    assert await _counts() == before  # nothing booked, sent, created, remembered or counted
    async with owner_session() as s:
        spans = (await s.execute(select(Span).where(Span.run_id == run.id).order_by(Span.started_at))).scalars().all()
    names = [sp.name for sp in spans]
    assert any(n.startswith("practice: would ask an operator to approve crm.apply_discount") for n in names), names
    booked = next(sp for sp in spans if sp.name == "calendar.book")
    assert booked.output["practice"] is True and booked.output["performed"] is False
    assert any(n.startswith("Scheduler · ") for n in names)  # the hand-off ran in practice too


async def test_practice_needs_an_operator_and_an_agent_thats_on(api, tenant) -> None:
    viewer = auth_headers(await make_member(tenant, Role.viewer), tenant)
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    async with owner_session() as s:
        sales = (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one()
        sales.enabled = False
        sales_id = sales.id
    body = {"goal": "Qualify the lead"}
    assert (await api.post(f"/api/agents/{sales_id}/practice", headers=viewer, json=body)).status_code == 403
    off = await api.post(f"/api/agents/{sales_id}/practice", headers=admin, json=body)
    assert off.status_code == 409 and "turned off" in off.text
