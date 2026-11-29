"""In practice a question reaches nobody and a memory isn't saved; the agent carries on."""

import json

from sqlalchemy import func, select

from oryn.agents.runner import run_agent
from oryn.core.db import owner_session
from oryn.models import Memory
from tests.agents.conftest import make_deps
from tests.agents.test_custom_agents import Scripted, _inp
from tests.fakes import FakeSpanSink


async def test_practice_asks_no_one_and_remembers_nothing(world, session_for) -> None:
    t, run_id = world
    llm = Scripted(
        [
            ("control.ask_human", {"question": "Which visit type?", "options": ["Install", "Repair"]}),
            ("control.remember", {"subject_key": "contact:dana@example.com", "fact": "Prefers mornings"}),
            ("control.finish", {"summary": "Done"}),
        ]
    )
    sink = FakeSpanSink()
    cm, s, cs = await session_for(t.id)
    try:
        out = await run_agent(_inp(t, run_id, "sales", practice=True), make_deps(s, cs, llm=llm, sink=sink))
    finally:
        await cm.__aexit__(None, None, None)
    assert out.status == "finished" and out.pending_action is None
    results = [json.loads(m.content) for m in llm.seen[-1][1] if m.role == "tool"]
    assert results[0]["answered"] is False and results[0]["practice"] is True
    assert results[1] == {"ok": True, "practice": True, "note": "Practice run: not saved."}
    assert any(sp["name"] == "practice: would ask a person: Which visit type?" for sp in sink.spans.values())
    async with owner_session() as db:
        assert (await db.execute(select(func.count()).select_from(Memory))).scalar_one() == 0
