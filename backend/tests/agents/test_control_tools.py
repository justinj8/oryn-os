"""A model talks to the platform through control tools. It decides what to say, never whose record it goes on."""

import json

import pytest
from sqlalchemy import select

from oryn.agents.runner import run_agent
from oryn.core.db import owner_session
from oryn.llm.types import ChatMessage
from oryn.models import AgentThread, Memory, MemoryScope
from tests.agents.conftest import make_deps
from tests.agents.test_agent_loop_extras import FINISH, ScriptLLM, _inp


async def _run(session_for, t, inp, llm):
    cm, s, cs = await session_for(t.id)
    try:
        return await run_agent(inp, make_deps(s, cs, llm=llm))
    finally:
        await cm.__aexit__(None, None, None)


async def _saved() -> list[tuple[str, str, str]]:
    async with owner_session() as s:
        rows = (await s.execute(select(Memory))).scalars()
        return [(m.scope.value, m.subject_key, m.content) for m in rows]


def _result(messages: list[ChatMessage]) -> dict:
    return json.loads([m for m in messages if m.role == "tool"][-1].content)


@pytest.mark.parametrize(
    "claimed",
    [
        {},
        {"scope": "agent", "subject_key": "agent:sales"},
        {"scope": "agent", "subject_key": "sales"},
        {"scope": "tenant", "subject_key": "tenant"},
        {"scope": "contact", "subject_key": "contact:someone-else@example.com"},
        {"scope": "nonsense", "subject_key": None},
    ],
)
async def test_a_memory_always_goes_on_this_runs_customer(world, session_for, claimed) -> None:
    t, run_id = world
    llm = ScriptLLM([("control.remember", {"fact": "Prefers mornings.", **claimed}), FINISH])
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "finished"
    assert await _saved() == [("contact", "contact:dana@example.com", "Prefers mornings.")]


async def test_with_no_customer_on_the_run_nothing_is_saved_and_the_agent_is_told(world, session_for) -> None:
    t, run_id = world
    llm = ScriptLLM([("control.remember", {"fact": "Prefers mornings."}), FINISH])
    for keys in ([], [(MemoryScope.agent, "agent:sales"), (MemoryScope.tenant, "tenant")]):
        inp = _inp(t, run_id).model_copy(update={"subject_keys": keys, "step_key": f"s{len(keys)}"})
        out = await _run(session_for, t, inp, llm)
        assert out.status == "finished" and "no customer" in _result(llm.seen[-1])["error"]
    assert await _saved() == []


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("control.remember", {}),
        ("control.finish", {"summary": "done", "outcome": "world_peace"}),
        ("control.finish", {"summary": "done", "outcome_value_usd": "lots"}),
        ("control.handoff", {"role": "scheduler"}),
        ("control.handoff", {"role": "NOT A KEY", "goal": "book"}),
        ("control.update_blackboard", {"facts": "Dana likes mornings"}),
        ("control.finish", {"_unparsed": '{"summary": "do'}),
        ("crm.find_contact", {"_unparsed": '{"email": "dana'}),
    ],
)
async def test_bad_arguments_go_back_to_the_model(world, session_for, tool, args) -> None:
    t, run_id = world
    llm = ScriptLLM([(tool, args), FINISH])
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "finished" and out.summary == "done"
    told = _result(llm.seen[-1])
    assert told["class"] == "non_retryable" and tool in told["error"]


async def test_what_a_step_did_not_get_to_says_why(world, session_for) -> None:
    t, run_id = world

    class Both(ScriptLLM):
        async def complete(self, **kw):
            res = await super().complete(**kw)
            more = res.tool_calls[0].model_copy(update={"id": "late", "name": "crm.find_contact", "arguments": {}})
            return res.model_copy(update={"tool_calls": [*res.tool_calls, more]})

    await _run(session_for, t, _inp(t, run_id), Both([FINISH]))
    async with owner_session() as s:
        thread = (await s.execute(select(AgentThread))).scalar_one()
    late = next(m for m in thread.messages if m["tool_call_id"] == "late")
    assert json.loads(late["content"])["skipped"] is True
    assert "control.finish" in json.loads(late["content"])["reason"]
