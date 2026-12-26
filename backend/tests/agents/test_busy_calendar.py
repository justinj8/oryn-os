"""Many agents after the same slot at the same moment: every customer gets their own time."""

import asyncio
import uuid

from sqlalchemy import select

from oryn.agents.runner import AgentStepInput, AgentStepOutput, run_agent
from oryn.core.db import owner_session
from oryn.models import AgentRole, Run, SbCalendarEvent, SbMessage
from tests.agents.conftest import NOW, make_deps


async def test_agents_booking_at_once_never_share_a_slot(world, session_for) -> None:
    t, _ = world
    leads = [(uuid.uuid4(), f"Lead {i}", f"lead{i}@example.com") for i in range(6)]
    async with owner_session() as s:
        s.add_all(
            Run(id=rid, tenant_id=t.id, temporal_workflow_id=f"wf-{rid}", started_at=NOW, title=name)
            for rid, name, _ in leads
        )

    async def book(rid: uuid.UUID, name: str, email: str) -> AgentStepOutput:
        cm, s, cs = await session_for(t.id)
        try:
            inp = AgentStepInput(
                tenant_id=t.id,
                run_id=rid,
                step_key="book",
                agent_role=AgentRole.scheduler,
                goal="Book a consultation and confirm by email.",
                trigger={"name": name, "email": email},
            )
            return await run_agent(inp, make_deps(s, cs))
        finally:
            await cm.__aexit__(None, None, None)

    outs = await asyncio.gather(*(book(*lead) for lead in leads))
    async with owner_session() as s:
        starts = list((await s.execute(select(SbCalendarEvent.starts_at))).scalars())
        emailed = list((await s.execute(select(SbMessage.to_addr))).scalars())
    booked = [o for o in outs if o.status == "finished"]
    assert len(booked) >= 4  # the rest ran out of tries and went to a person, which is fine
    assert all(o.status == "escalated" for o in outs if o not in booked)
    assert len(starts) == len(set(starts)) == len(booked) == len(set(emailed))
