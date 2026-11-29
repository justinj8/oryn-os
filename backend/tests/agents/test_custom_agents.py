"""Agents made by people: called by their key, built on one of the five kinds, aware of teammates."""

import json

from oryn.agents.prompts import system_prompt
from oryn.agents.runner import AgentStepInput, run_agent
from oryn.core.db import owner_session
from oryn.llm.types import LLMResult, ToolCall, Usage
from oryn.models import Agent, AgentRole, Autonomy, MemoryScope, agent_key_from
from oryn.policies.approval import WorkflowPolicies
from tests.agents.conftest import LEAD, make_deps
from tests.fakes import FakeSpanSink


def _inp(t, run_id, key: str, **kw) -> AgentStepInput:
    return AgentStepInput(
        tenant_id=t.id,
        run_id=run_id,
        step_key="qualify",
        agent_role=key,
        goal="Qualify the lead and propose a quote",
        trigger=LEAD,
        subject_keys=[(MemoryScope.contact, "contact:dana@example.com")],
        policies=WorkflowPolicies(),
        **kw,
    )


async def _add(t, **kw) -> None:
    async with owner_session() as s:
        s.add(Agent(tenant_id=t.id, autonomy=Autonomy.autonomous, **kw))


class Scripted:
    """An LLM that plays a fixed list of tool calls and records what it was shown."""

    def __init__(self, calls: list[tuple[str, dict]]) -> None:
        self.calls, self.seen = calls, []

    async def complete(self, *, model, system, messages, tools, response_schema=None, max_tokens=4096, context=None):
        self.seen.append((system, list(messages)))
        name, args = self.calls[min(len(self.seen) - 1, len(self.calls) - 1)]
        return LLMResult(
            text="",
            tool_calls=[ToolCall(id=f"c{len(self.seen)}", name=name, arguments=args)],
            usage=Usage(input_tokens=10, output_tokens=5),
            model=model,
            simulated=True,
            stop_reason="tool_use",
        )


async def test_a_custom_agent_is_called_by_its_key_and_behaves_like_what_its_built_on(world, session_for) -> None:
    t, run_id = world
    await _add(t, name="Closer", key="closer", role=AgentRole.sales, allowed_tools=["crm.*"])
    sink = FakeSpanSink()
    cm, s, cs = await session_for(t.id)
    try:
        out = await run_agent(_inp(t, run_id, "closer"), make_deps(s, cs, sink=sink))
    finally:
        await cm.__aexit__(None, None, None)
    # Offline it follows the sales script: qualify, then ask before the oversized discount.
    assert out.status == "pending_action" and out.pending_action.tool == "crm.apply_discount"
    assert any(sp["name"].startswith("Closer · ") for sp in sink.spans.values())


async def test_a_handoff_to_someone_who_isnt_a_teammate_goes_back_to_the_model(world, session_for) -> None:
    t, run_id = world
    llm = Scripted(
        [
            ("control.handoff", {"role": "wizard", "goal": "Do magic"}),
            ("control.handoff", {"role": "scheduler", "goal": "Book a visit"}),
        ]
    )
    cm, s, cs = await session_for(t.id)
    try:
        out = await run_agent(_inp(t, run_id, "sales"), make_deps(s, cs, llm=llm))
    finally:
        await cm.__aexit__(None, None, None)
    assert out.status == "handoff" and out.handoff.role == "scheduler"
    assert out.summary == "Handed off to Scheduler: Book a visit"
    tool_results = [json.loads(m.content) for m in llm.seen[1][1] if m.role == "tool"]
    assert "no teammate called 'wizard'" in tool_results[-1]["error"]
    assert "scheduler" in tool_results[-1]["error"]


async def test_a_turned_off_agent_is_not_a_teammate(world, session_for) -> None:
    t, run_id = world
    await _add(t, name="Closer", key="closer", role=AgentRole.sales, enabled=False)
    llm = Scripted([("control.finish", {"summary": "ok"})])
    cm, s, cs = await session_for(t.id)
    try:
        await run_agent(_inp(t, run_id, "sales"), make_deps(s, cs, llm=llm))
    finally:
        await cm.__aexit__(None, None, None)
    system = llm.seen[0][0]
    assert "- scheduler: Scheduler" in system and "closer" not in system


def test_the_system_prompt_names_the_job_and_the_teammates() -> None:
    me = Agent(name="Collections", key="collections", role=AgentRole.ops, description="Chases overdue invoices.")
    me.system_prompt = "Be warm."
    mate = Agent(name="Sales", key="sales", role=AgentRole.sales, description="Qualifies leads.")
    text = system_prompt(me, "Northwind", [mate])
    assert text.startswith("You are Collections, the ops agent of Northwind on Oryn OS.")
    assert "Your job: Chases overdue invoices." in text
    assert "- sales: Sales — Qualifies leads." in text
    assert text.endswith("Be warm.")


def test_keys_are_made_from_names_and_never_collide() -> None:
    assert agent_key_from("Collections (west)") == "collections_west"
    assert agent_key_from("Sales", {"sales"}) == "sales_2"
    assert agent_key_from("Sales", {"sales", "sales_2"}) == "sales_3"
    assert agent_key_from("24/7 desk") == "agent_24_7_desk"
    assert agent_key_from("") == "agent"
    assert len(agent_key_from("x" * 80)) <= 32


def test_the_prompt_mentions_no_teammates_when_there_are_none() -> None:
    a = Agent(name="Solo", key="solo", role=AgentRole.support, description="")
    a.system_prompt = ""
    assert "teammates" not in system_prompt(a, "Acme", [])
