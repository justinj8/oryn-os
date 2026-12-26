"""The agent loop asks instead of dying: questions, repeat detection, budget pauses, operator notes."""

import json
import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import select

from oryn.agents.graph import MAX_QUESTIONS_PER_STEP, REPEAT_STUCK_AT, REPEAT_WARN_AT
from oryn.agents.runner import ActionOutcome, AgentStepInput, run_agent
from oryn.core.db import owner_session
from oryn.llm.types import ChatMessage, LLMResult, ToolCall, Usage
from oryn.models import Agent, AgentRole, AgentThread, MemoryScope
from oryn.policies.approval import WorkflowPolicies
from tests.agents.conftest import LEAD, make_deps
from tests.fakes import FakeSpanSink

FIND = ("crm.find_contact", {"email": "dana@example.com"})
FINISH = ("control.finish", {"summary": "done"})


class ScriptLLM:
    """Plays a fixed list of moves; each move is (tool, args) or a callable of the messages."""

    def __init__(self, moves: list, usage: int = 10) -> None:
        self.moves, self.usage, self.seen = moves, usage, []

    async def complete(self, **kw) -> LLMResult:
        messages: list[ChatMessage] = kw["messages"]
        self.seen.append(messages)
        n = sum(1 for m in messages if m.role == "assistant")
        mv = self.moves[min(n, len(self.moves) - 1)]
        name, args = mv(messages) if callable(mv) else mv
        return LLMResult(
            text="",
            tool_calls=[ToolCall(id=f"c{len(messages)}", name=name, arguments=args)],
            usage=Usage(input_tokens=self.usage, output_tokens=self.usage),
            model="m",
            simulated=True,
            stop_reason="tool_use",
        )


def _inp(t, run_id, **kw) -> AgentStepInput:
    return AgentStepInput(
        tenant_id=t.id,
        run_id=run_id,
        step_key=kw.pop("step_key", "s1"),
        agent_role=AgentRole.sales,
        goal="Qualify the lead",
        trigger=LEAD,
        subject_keys=[(MemoryScope.contact, "contact:dana@example.com")],
        policies=WorkflowPolicies(),
        **kw,
    )


async def _run(session_for, t, inp, llm, sink=None):
    cm, s, cs = await session_for(t.id)
    try:
        return await run_agent(inp, make_deps(s, cs, llm=llm, sink=sink))
    finally:
        await cm.__aexit__(None, None, None)


def _last_tool_payload(messages: list[ChatMessage]) -> dict:
    return json.loads([m for m in messages if m.role == "tool"][-1].content)


def ask(q: str, options: list[str] | None = None) -> tuple[str, dict]:
    return ("control.ask_human", {"question": q, **({"options": options} if options else {})})


# ---------------------------------------------------------------- questions


async def test_ask_human_pauses_with_a_question(world, session_for) -> None:
    t, run_id = world
    llm = ScriptLLM([FIND, ask("Is a Tuesday install OK?", ["Yes", "No"]), FINISH])
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "pending_action"
    p = out.pending_action
    assert p.kind == "question" and p.question == "Is a Tuesday install OK?" and p.options == ["Yes", "No"]
    assert p.requirement.min_role == "operator"
    assert p.idempotency_key.startswith(f"{run_id}:s1:")


async def test_answer_is_handed_back_and_the_agent_continues(world, session_for) -> None:
    t, run_id = world
    llm = ScriptLLM([FIND, ask("Is a Tuesday install OK?"), FINISH])
    first = await _run(session_for, t, _inp(t, run_id), llm)
    answer = ActionOutcome(kind="question", approved=True, answer="Yes", tool_call_id=first.pending_action.tool_call_id)
    out = await _run(session_for, t, _inp(t, run_id, resume_with=answer), llm)
    assert out.status == "finished"
    assert _last_tool_payload(llm.seen[-1]) == {"answered": True, "answer": "Yes"}


async def test_unanswered_question_tells_the_agent_to_use_judgment(world, session_for) -> None:
    t, run_id = world
    llm = ScriptLLM([ask("Tuesday?"), FINISH])
    first = await _run(session_for, t, _inp(t, run_id), llm)
    none = ActionOutcome(
        kind="question", approved=False, comment="no decision", tool_call_id=first.pending_action.tool_call_id
    )
    await _run(session_for, t, _inp(t, run_id, resume_with=none), llm)
    payload = _last_tool_payload(llm.seen[-1])
    assert payload["answered"] is False and "judgment" in payload["note"]


async def test_identical_answered_question_reuses_the_answer(world, session_for) -> None:
    t, run_id = world
    llm = ScriptLLM([ask("Tuesday?"), ask("  tuesday? "), FINISH])
    first = await _run(session_for, t, _inp(t, run_id), llm)
    answer = ActionOutcome(kind="question", approved=True, answer="Yes", tool_call_id=first.pending_action.tool_call_id)
    out = await _run(session_for, t, _inp(t, run_id, resume_with=answer), llm)
    assert out.status == "finished"  # no second request
    reused = _last_tool_payload(llm.seen[-1])
    assert reused["answered"] is True and reused["answer"] == "Yes" and reused["reused"] is True


async def test_question_limit_per_step(world, session_for) -> None:
    t, run_id = world
    moves = [ask(f"Question {i}?") for i in range(MAX_QUESTIONS_PER_STEP + 1)] + [FINISH]
    llm = ScriptLLM(moves)
    out = await _run(session_for, t, _inp(t, run_id), llm)
    for _ in range(MAX_QUESTIONS_PER_STEP):
        assert out.status == "pending_action"
        resume = ActionOutcome(
            kind="question", approved=True, answer="ok", tool_call_id=out.pending_action.tool_call_id
        )
        out = await _run(session_for, t, _inp(t, run_id, resume_with=resume), llm)
    assert out.status == "finished"
    refused = _last_tool_payload(llm.seen[-1])
    assert "error" in refused and str(MAX_QUESTIONS_PER_STEP) in refused["error"]


# ---------------------------------------------------------------- approve with edits


async def test_edited_action_is_reported_to_the_agent(world, session_for) -> None:
    t, run_id = world
    deal = str(uuid.uuid4())
    llm = ScriptLLM([("crm.apply_discount", {"deal_id": deal, "discount_pct": 15}), FINISH])
    out = await _run(session_for, t, _inp(t, run_id), llm)
    resume = ActionOutcome(
        approved=True,
        result={"deal": {"discount_pct": 10}},
        tool_call_id=out.pending_action.tool_call_id,
        original_args={"deal_id": deal, "discount_pct": 15},
        applied_args={"deal_id": deal, "discount_pct": 10},
    )
    await _run(session_for, t, _inp(t, run_id, resume_with=resume), llm)
    payload = _last_tool_payload(llm.seen[-1])
    assert payload["approved"] is True and payload["edited_by_human"] is True
    assert payload["applied_args"]["discount_pct"] == 10 and payload["requested_args"]["discount_pct"] == 15


# ---------------------------------------------------------------- repeats


async def test_repeated_identical_call_is_not_executed(world, session_for) -> None:
    t, run_id = world
    sink = FakeSpanSink()
    llm = ScriptLLM([FIND] * REPEAT_WARN_AT + [FINISH])
    out = await _run(session_for, t, _inp(t, run_id), llm, sink=sink)
    assert out.status == "finished"
    blocked = _last_tool_payload(llm.seen[-1])
    assert "same arguments" in blocked["error"] and "control.ask_human" in blocked["error"]
    tool_spans = [s for s in sink.spans.values() if s["kind"] == "tool_call"]
    assert len(tool_spans) == REPEAT_WARN_AT - 1
    assert any("repeat" in s["name"] for s in sink.spans.values())


async def test_looking_again_after_an_action_is_not_a_repeat(world, session_for) -> None:
    t, run_id = world
    note = [("crm.upsert_contact", {"name": "Dana", "email": "dana@example.com", "company": f"C{i}"}) for i in range(3)]
    llm = ScriptLLM([FIND, note[0], FIND, note[1], FIND, note[2], FINISH])
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "finished"
    assert not any("same arguments" in m.content for m in llm.seen[-1])


async def test_an_agent_that_keeps_repeating_is_stuck(world, session_for) -> None:
    t, run_id = world
    out = await _run(session_for, t, _inp(t, run_id), ScriptLLM([FIND]))
    assert out.status == "escalated"
    assert "stuck" in out.summary.lower() and "crm.find_contact" in out.summary
    assert out.iterations == REPEAT_STUCK_AT


# ---------------------------------------------------------------- budgets


async def _cap_tokens(n: int) -> None:
    async with owner_session() as s:
        a = (await s.execute(select(Agent).where(Agent.role == AgentRole.sales))).scalar_one()
        a.max_tokens_per_run = n


def _distinct_finds(count: int) -> list[Callable]:
    return [(lambda m, i=i: ("crm.find_contact", {"email": f"p{i}@example.com"})) for i in range(count)]


async def test_budget_cap_pauses_with_usage(world, session_for) -> None:
    t, run_id = world
    await _cap_tokens(500)
    llm = ScriptLLM([*_distinct_finds(40), FINISH], usage=100)  # 200 tokens per step
    out = await _run(session_for, t, _inp(t, run_id), llm)
    assert out.status == "over_budget"
    assert out.budget is not None and out.budget.reason == "tokens"
    assert out.budget.tokens >= 500 and out.budget.max_tokens == 500


async def test_allowing_more_budget_continues_the_same_thread(world, session_for) -> None:
    t, run_id = world
    await _cap_tokens(500)
    llm = ScriptLLM([*_distinct_finds(4), FINISH], usage=100)
    first = await _run(session_for, t, _inp(t, run_id), llm)
    assert first.status == "over_budget"
    out = await _run(session_for, t, _inp(t, run_id, budget_extensions=1), llm)
    assert out.status == "finished"
    async with owner_session() as s:
        threads = (await s.execute(select(AgentThread))).scalars().all()
    assert len(threads) == 1  # same conversation with the model, not a restart


async def test_iteration_cap_pauses(world, session_for) -> None:
    t, run_id = world
    out = await _run(session_for, t, _inp(t, run_id), ScriptLLM(_distinct_finds(40)))
    assert out.status == "over_budget" and out.budget.reason == "iterations"


# ---------------------------------------------------------------- notes


async def test_notes_are_part_of_the_first_message(world, session_for) -> None:
    t, run_id = world
    llm = ScriptLLM([FINISH])
    notes = ["Operator: use the billing email.", "Already done: crm.create_deal (deal 42)."]
    await _run(session_for, t, _inp(t, run_id, notes=notes), llm)
    first = llm.seen[0][0].content
    assert "use the billing email" in first and "crm.create_deal (deal 42)" in first


# ---------------------------------------------------------------- models


class ModelOutage:
    """Fails for one model, answers for any other; remembers which models it was asked for."""

    def __init__(self, down: str) -> None:
        self.down, self.asked = down, []

    async def complete(self, **kw) -> LLMResult:
        self.asked.append(kw["model"])
        if kw["model"] == self.down:
            raise ConnectionError(f"{self.down} is down")
        call = ToolCall(id=f"c{len(kw['messages'])}", name="control.finish", arguments={"summary": "done"})
        return LLMResult(
            text="", tool_calls=[call], usage=Usage(), model=kw["model"], simulated=False, stop_reason="tool_use"
        )


async def _set_sales(**fields) -> None:
    async with owner_session() as s:
        agent = (await s.execute(select(Agent).where(Agent.role == AgentRole.sales))).scalar_one()
        for k, v in fields.items():
            setattr(agent, k, v)


async def test_a_failing_model_falls_back_to_the_next_one(world, session_for) -> None:
    t, run_id = world
    await _set_sales(model="claude-opus-5-5", fallback_models=["gpt-6-luna", "grok-4.3"])
    llm, sink = ModelOutage("claude-opus-5-5"), FakeSpanSink()
    out = await _run(session_for, t, _inp(t, run_id), llm, sink=sink)
    assert out.status == "finished" and llm.asked == ["claude-opus-5-5", "gpt-6-luna"]
    assert any(s["name"] == "model fallback: claude-opus-5-5 → gpt-6-luna" for s in sink.spans.values())


async def test_the_step_model_overrides_the_agents_and_keeps_its_fallbacks(world, session_for) -> None:
    t, run_id = world
    await _set_sales(model="claude-opus-5-5", fallback_models=["claude-opus-5-5", "gpt-6-luna"])
    llm = ModelOutage("grok-4.7")
    out = await _run(session_for, t, _inp(t, run_id, model="grok-4.7"), llm)
    assert out.status == "finished" and llm.asked == ["grok-4.7", "claude-opus-5-5"]


async def test_when_every_model_fails_the_step_fails(world, session_for) -> None:
    t, run_id = world
    await _set_sales(model="claude-opus-5-5", fallback_models=[])
    with pytest.raises(ConnectionError):
        await _run(session_for, t, _inp(t, run_id), ModelOutage("claude-opus-5-5"))


# ---------------------------------------------------------------- limits per conversation turn


def look(n: int) -> tuple[str, dict]:
    return ("crm.find_contact", {"email": f"p{n}@x.co"})


async def test_a_resume_counts_against_the_turn_that_asked(world, session_for) -> None:
    """A turn that paused for a person has used some of its limit; earlier turns' use doesn't count."""
    t, run_id = world
    looks = [look(n) for n in range(20)]
    llm = ScriptLLM([*looks[:5], FINISH, *looks[5:10], FINISH, *looks[10:14], ask("Tuesday?"), *looks[14:]])

    async def turn(**kw):
        return await _run(session_for, t, _inp(t, run_id, conversation_id=uuid.uuid4(), **kw), llm)

    for _ in range(2):  # twelve steps in earlier turns, more than one turn may use
        assert (await turn(inbound_message="hi")).status == "finished"
    held = await turn(inbound_message="book me in")
    out = await turn(
        resume_with=ActionOutcome(
            kind="question", approved=True, answer="Yes", tool_call_id=held.pending_action.tool_call_id
        )
    )
    assert out.status == "over_budget" and out.budget.iterations == 8  # five before the pause, three after
    assert len(llm.seen) == 6 + 6 + 8
