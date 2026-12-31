"""A slow model gives way to the backup, and half an answer is never sent."""

import asyncio

import pytest

from oryn.agents import model_call
from oryn.agents.runner import AgentDeps, run_agent
from oryn.core.db import owner_session
from oryn.llm.types import LLMResult, ToolCall, Usage
from oryn.models import Agent, AgentThread
from oryn.orchestration.retry import AGENT_START_TO_CLOSE, HEARTBEAT
from tests.agents.conftest import make_deps
from tests.agents.test_agent_loop_extras import _inp
from tests.fakes import FakeSpanSink


class Turns:
    """Plays one result per call; a result is text, a tool call, or either of them cut off."""

    def __init__(self, *turns: LLMResult) -> None:
        self.turns, self.asked = iter(turns), []

    async def complete(self, **kw) -> LLMResult:
        self.asked.append(kw)
        return next(self.turns)


def say(text: str = "", *calls: ToolCall, cut_off: bool = False) -> LLMResult:
    return LLMResult(
        text=text,
        tool_calls=list(calls),
        usage=Usage(input_tokens=10, output_tokens=10),
        model="claude-opus-5-5",
        simulated=False,
        stop_reason="max_tokens" if cut_off else "end_turn",
        raw=[{"type": "text", "text": text}],
    )


async def _run(session_for, t, inp, llm, heartbeat=lambda: None, sink=None):
    cm, s, cs = await session_for(t.id)
    try:
        deps: AgentDeps = make_deps(s, cs, llm=llm, sink=sink)
        deps.heartbeat = heartbeat
        return await run_agent(inp, deps)
    finally:
        await cm.__aexit__(None, None, None)


class Slow:
    """The named model takes far too long; every other model answers at once."""

    def __init__(self, slow: str, seconds: float = 30) -> None:
        self.slow, self.seconds, self.asked = slow, seconds, []

    async def complete(self, *, model: str, **_) -> LLMResult:
        self.asked.append(model)
        if model == self.slow:
            await asyncio.sleep(self.seconds)
        return say("Hello.").model_copy(update={"model": model})


async def _with_backup(t, model: str) -> None:
    async with owner_session() as s:
        for a in (await s.execute(Agent.__table__.select())).all():
            await s.execute(Agent.__table__.update().where(Agent.id == a.id).values(fallback_models=[model]))


async def test_a_slow_model_gives_the_backup_its_turn(world, session_for, monkeypatch) -> None:
    t, run_id = world
    await _with_backup(t, "grok-4.7")
    monkeypatch.setattr(model_call, "seconds_to_answer", lambda model, last: 0.05)
    llm, sink = Slow("claude-opus-5-5"), FakeSpanSink()
    out = await _run(session_for, t, _inp(t, run_id), llm, sink=sink)
    assert out.status == "finished" and llm.asked == ["claude-opus-5-5", "grok-4.7"]
    failed = next(s for s in sink.spans.values() if s["status"] == "error")
    assert "didn't answer within" in failed["output"]["error"]


async def test_a_call_in_flight_keeps_the_step_alive(world, session_for, monkeypatch) -> None:
    t, run_id = world
    beats: list[int] = []
    monkeypatch.setattr(model_call, "HEARTBEAT_EVERY", 0.01)
    await _run(session_for, t, _inp(t, run_id), Slow("claude-opus-5-5", 0.2), heartbeat=lambda: beats.append(1))
    assert len(beats) >= 5


async def test_cancelling_the_step_stops_the_call_and_its_heartbeat(monkeypatch) -> None:
    beats: list[int] = []
    monkeypatch.setattr(model_call, "HEARTBEAT_EVERY", 0.01)
    call = asyncio.create_task(
        model_call.within_time(asyncio.sleep(30), "claude-opus-5-5", True, lambda: beats.append(1))
    )
    await asyncio.sleep(0.05)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    n = len(beats)
    await asyncio.sleep(0.05)
    assert n and len(beats) == n


def test_the_step_has_time_for_several_slow_calls() -> None:
    first, last = model_call.seconds_to_answer("claude-opus-5-5", False), model_call.seconds_to_answer("grok-4.7", True)
    assert AGENT_START_TO_CLOSE.total_seconds() >= 3 * (first + last)
    assert HEARTBEAT.total_seconds() >= 3 * model_call.HEARTBEAT_EVERY
    assert model_call.seconds_to_answer("grok-4.7", False) < first  # Claude thinks before it answers


async def test_a_budget_a_person_extended_can_be_used(world, session_for) -> None:
    t, run_id = world
    looks = [ToolCall(id=f"c{i}", name="crm.find_contact", arguments={"email": f"d{i}@example.com"}) for i in range(23)]
    llm = Turns(*(say("", c) for c in looks), say("Found them."))
    out = await _run(session_for, t, _inp(t, run_id, budget_extensions=2), llm)
    assert out.status == "finished" and out.iterations == 24


# ---------------------------------------------------------------- cut off at the output limit


async def test_a_cut_off_reply_is_finished_before_it_is_sent(world, session_for) -> None:
    t, run_id = world
    llm = Turns(say("We install heat pumps in ", cut_off=True), say("two days."))
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "finished" and out.reply_text == "We install heat pumps in two days."
    assert llm.asked[0]["max_tokens"] > 4096
    assert [m.role for m in llm.asked[1]["messages"][-2:]] == ["assistant", "user"]
    assert out.usage.input_tokens + out.usage.output_tokens == 40  # both calls count
    async with owner_session() as s:
        saved = (await s.execute(AgentThread.__table__.select())).one().messages
    assert [m["role"] for m in saved] == ["user", "assistant"]  # one answer, not a conversation about it
    assert saved[-1]["content"] == out.reply_text


async def test_half_an_answer_is_never_sent(world, session_for) -> None:
    t, run_id = world
    llm = Turns(say("One. ", cut_off=True), say("Two. ", cut_off=True))
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "escalated" and out.reply_text is None and "too long" in out.summary
    assert len(llm.asked) == 2


async def test_a_cut_off_tool_call_never_runs(world, session_for) -> None:
    t, run_id = world
    half = ToolCall(id="c1", name="crm.upsert_contact", arguments={"name": "Dana", "email": "dana@exam"})
    whole = ToolCall(
        id="c2", name="crm.upsert_contact", arguments={"name": "Dana", "email": "dana@example.com", "company": "R"}
    )
    llm = Turns(say("Saving.", half, cut_off=True), say("", whole), say("Saved."))
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "finished" and out.reply_text == "Saved."
    assert [a.idempotency_key.rsplit(":", 1)[1] for a in out.executed_actions] == ["c2"]
    assert not any(c.id == "c1" for m in llm.asked[1]["messages"] for c in m.tool_calls)
