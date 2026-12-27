"""Pausing an agent: its steps wait instead of failing, and carry on by themselves once it's resumed."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from oryn.agents.state import AgentStepInput
from oryn.core.db import owner_session, tenant_session
from oryn.llm.types import LLMResult, ToolCall, Usage
from oryn.models import (
    Agent,
    AgentThread,
    Approval,
    Conversation,
    RequestKind,
    Run,
    SbInvoice,
    SbMessage,
    Schedule,
    Span,
    SpanKind,
)
from oryn.orchestration.activities import OrynActivities
from oryn.orchestration.conversation_workflow import CONNECTING
from oryn.orchestration.models import RunInput
from oryn.orchestration.run_workflow import OrynRunWorkflow
from oryn.services import pausing
from oryn.services.approvals import DecisionError, decide
from oryn.services.recovery import recover
from oryn.services.schedules import prepare_run
from oryn.workflows.dsl import WorkflowDefinition
from tests.fakes import PairedLLM
from tests.orchestration.test_conversation_decisions import say
from tests.orchestration.test_operator_loop import FINISH, Roles, agent, flow, with_llm
from tests.orchestration.wf_helpers import start, tq, worker

TEXT = ("messaging.send_sms", {"to": "+15550101", "body": "Hi Dana"})


async def _set(tenant, role: str, paused: bool, reason: str = "") -> str:
    async with owner_session() as s:
        a = (await s.execute(select(Agent).where(Agent.tenant_id == tenant.id, Agent.key == role))).scalar_one()
        a.paused_at, a.paused_reason = (datetime.now(UTC) if paused else None), reason
        return a.name


async def _resume(client, tenant, role: str) -> None:
    await _set(tenant, role, False)
    await pausing.wake_up(client, tenant.id)


async def _says(run_id: uuid.UUID, text: str | None, within: float = 20) -> None:
    async def poll() -> None:
        while True:
            async with owner_session() as s:
                said = (await s.get(Run, run_id)).outcome_summary
            if said == text:
                return
            await asyncio.sleep(0.05)

    await asyncio.wait_for(poll(), within)


async def _texts() -> int:
    async with owner_session() as s:
        return (await s.execute(select(func.count()).select_from(SbMessage))).scalar_one()


async def test_a_paused_agents_step_waits_and_then_carries_on(temporal_env, tenant, acts) -> None:
    name = await _set(tenant, "sales", True, "Wrong prices")
    c = temporal_env.client
    async with worker(c, with_llm(acts, Roles({"sales": lambda ctx, m: FINISH}))):
        h, run_id = await start(c, tenant, flow(agent("one"), agent("two", "scheduler")))
        await _says(run_id, f"Waiting for {name} to be resumed.")
        async with owner_session() as s:
            assert (await s.get(Run, run_id)).status == "running"
            asked = select(func.count()).select_from(Span).where(Span.kind == SpanKind.llm_call)
            assert (await s.execute(asked)).scalar_one() == 0
        await h.signal(OrynRunWorkflow.agent_resumed)  # told by mistake: it is still paused, so it goes on waiting
        await _resume(c, tenant, "sales")
        assert (await h.result()).status == "completed"
    async with owner_session() as s:
        wait = (await s.execute(select(Span).where(Span.kind == SpanKind.wait))).scalar_one()
        assert wait.name == f"Waiting for {name} to be resumed" and wait.output == {"resumed": True}
        assert wait.input == {"step": "one", "reason": "Wrong prices"}
        assert "Waiting" not in (await s.get(Run, run_id)).outcome_summary


async def test_paused_while_it_thinks_it_does_nothing_more(temporal_env, tenant, acts) -> None:
    asked = 0

    async def scheduler(ctx, messages):
        nonlocal asked
        asked += 1
        if asked == 1:
            await _set(tenant, "scheduler", True)
            return TEXT
        return TEXT if messages[-1].role == "user" else FINISH

    c = temporal_env.client
    async with worker(c, with_llm(acts, PairedLLM(Roles({"scheduler": scheduler})))):
        h, run_id = await start(c, tenant, flow(agent("one", "scheduler")))
        await _says(run_id, "Waiting for Scheduler to be resumed.")
        assert await _texts() == 0  # it had decided to text the customer, and didn't
        await _resume(c, tenant, "scheduler")
        assert (await h.result()).status == "completed"
        assert await _texts() == 1 and asked == 3
        async with owner_session() as s:
            assert (await s.get(Run, run_id)).total_input_tokens == 30  # what it thought before still counts


async def test_cancel_ends_the_wait(temporal_env, tenant, acts) -> None:
    name = await _set(tenant, "sales", True)
    c = temporal_env.client
    async with worker(c, acts):
        h, run_id = await start(c, tenant, flow(agent("one")))
        await _says(run_id, f"Waiting for {name} to be resumed.")
        await h.signal(OrynRunWorkflow.cancel)
        res = await asyncio.wait_for(h.result(), 20)
    assert res.status == "cancelled" and res.summary == "Run cancelled while waiting for a paused agent."
    async with owner_session() as s:
        wait = (await s.execute(select(Span).where(Span.kind == SpanKind.wait))).scalar_one()
        assert wait.status == "ok" and wait.output == {"resumed": False}


async def test_an_approved_action_runs_even_if_the_agent_was_paused_meanwhile(
    temporal_env, tenant, acts, invoice, priya
) -> None:

    def support(ctx, messages):
        if messages[-1].role == "user":
            return "billing.issue_refund", {"invoice_id": str(invoice), "amount_usd": 250}
        return FINISH

    c = temporal_env.client
    llm = PairedLLM(Roles({"support": support}))
    async with worker(c, with_llm(acts, llm)):
        h, run_id = await start(c, tenant, flow(agent("one", "support")))

        async def request() -> uuid.UUID:
            while True:
                async with owner_session() as s:
                    if found := (await s.execute(select(Approval.id))).scalar_one_or_none():
                        return found
                await asyncio.sleep(0.05)

        request_id = await asyncio.wait_for(request(), 20)
        name = await _set(tenant, "support", True)
        await decide(c, priya, request_id, True, None)
        await _says(run_id, f"Waiting for {name} to be resumed.")
        async with owner_session() as s:
            assert (await s.execute(select(SbInvoice.refunded_usd))).scalar_one() == 250
        await _resume(c, tenant, "support")
        assert (await h.result()).status == "completed"
    assert llm.problems == []  # it heard the decision once, before it was asked for anything else


async def test_two_agents_paused_in_parallel_are_both_named(temporal_env, tenant, acts) -> None:
    sales, scheduler = await _set(tenant, "sales", True), await _set(tenant, "scheduler", True)
    c = temporal_env.client
    script = {"sales": lambda ctx, m: FINISH, "scheduler": lambda ctx, m: FINISH}
    async with worker(c, with_llm(acts, Roles(script))):
        both = {"id": "both", "type": "parallel", "branches": [agent("a"), agent("b", "scheduler")]}
        h, run_id = await start(c, tenant, flow(both))
        first, second = sorted([sales, scheduler])
        await _says(run_id, f"Waiting for {first} and {second} to be resumed.")
        await _resume(c, tenant, "sales")
        await _says(run_id, f"Waiting for {scheduler} to be resumed.")
        await _resume(c, tenant, "scheduler")
        assert (await h.result()).status == "completed"


async def test_a_handoff_to_a_paused_agent_waits_for_it(temporal_env, tenant, acts) -> None:
    await _set(tenant, "scheduler", True)
    c = temporal_env.client
    script = {
        "sales": lambda ctx, m: ("control.handoff", {"role": "scheduler", "goal": "Book a visit"}),
        "scheduler": lambda ctx, m: FINISH,
    }
    async with worker(c, with_llm(acts, Roles(script))):
        h, run_id = await start(c, tenant, flow(agent("one")))
        await _says(run_id, "Waiting for Scheduler to be resumed.")
        await _resume(c, tenant, "scheduler")
        assert (await h.result()).status == "completed"


async def test_a_wake_up_that_got_lost_is_made_up_for(temporal_env, tenant, acts) -> None:
    name = await _set(tenant, "sales", True)
    c = temporal_env.client
    async with worker(c, with_llm(acts, Roles({"sales": lambda ctx, m: FINISH}))):
        h, run_id = await start(c, tenant, flow(agent("one")))
        await _says(run_id, f"Waiting for {name} to be resumed.")
        await _set(tenant, "sales", False)  # resumed, but Temporal couldn't be reached to say so
        await recover(c, tenant.id)
        assert (await asyncio.wait_for(h.result(), 20)).status == "completed"


async def test_a_customer_of_a_paused_agent_gets_a_person(temporal_env, tenant, acts, priya) -> None:

    name = await _set(tenant, "support", True, "Trying new instructions")
    c = temporal_env.client
    seen: list[str] = []

    def support(ctx, messages):
        seen.append(messages[-1].content)
        return "control.finish", {"summary": "s", "reply": "We open at nine."}

    async with worker(c, with_llm(acts, PairedLLM(Roles({"support": support})))):
        reply = await say(temporal_env, tenant, "what are your hours?")
        assert reply.status == "escalated" and reply.text == CONNECTING
        async with owner_session() as s:
            a = (await s.execute(select(Approval).where(Approval.kind == RequestKind.customer))).scalar_one()
        assert a.risk_reasons == [f"{name} is paused: Trying new instructions"]
        with pytest.raises(DecisionError, match=f"{name} is paused: Trying new instructions. Resume it first"):
            await decide(c, priya, a.id, True, None, choice="hand_back")
        assert seen == []
        await _resume(c, tenant, "support")
        await decide(c, priya, a.id, True, None, choice="hand_back")

        async def answered() -> None:
            while True:
                async with owner_session() as s:
                    if (await s.execute(select(SbMessage.id).where(SbMessage.body == "We open at nine."))).first():
                        return
                await asyncio.sleep(0.05)

        await asyncio.wait_for(answered(), 20)
        assert seen == ["what are your hours?"]


async def test_the_customer_hears_a_decision_even_if_the_agent_is_paused(
    temporal_env, tenant, acts, invoice, priya
) -> None:

    def support(ctx, messages):
        return "billing.issue_refund", {"invoice_id": str(invoice), "amount_usd": 250}

    c = temporal_env.client
    async with worker(c, with_llm(acts, PairedLLM(Roles({"support": support})))):
        refund = (await say(temporal_env, tenant, "refund me")).approval_id
        await _set(tenant, "support", True)
        await decide(c, priya, refund, True, None)

        async def told() -> None:
            while True:
                async with owner_session() as s:
                    said = (await s.execute(select(SbMessage.body))).scalars().all()
                if any("approved and it's done" in m for m in said):
                    return
                await asyncio.sleep(0.05)

        await asyncio.wait_for(told(), 20)
    async with owner_session() as s:
        assert (await s.execute(select(SbInvoice.refunded_usd))).scalar_one() == 250
        waiting = select(Approval.status).where(Approval.kind == RequestKind.customer)
        assert (await s.execute(waiting)).scalar_one() == "pending"
        assert (await s.execute(select(Conversation.status))).scalar_one() == "needs_human"


async def test_practice_works_while_paused(temporal_env, tenant, acts) -> None:
    await _set(tenant, "sales", True)
    run_id = uuid.uuid4()
    async with owner_session() as s:
        s.add(
            Run(
                id=run_id,
                tenant_id=tenant.id,
                temporal_workflow_id=f"wf-{run_id}",
                started_at=datetime.now(UTC),
                title="Practice",
                kind="practice",
            )
        )
    inp = RunInput(
        tenant_id=tenant.id,
        run_id=run_id,
        definition=WorkflowDefinition.model_validate(flow(agent("one"))),
        practice=True,
    )
    c = temporal_env.client
    async with worker(c, with_llm(acts, Roles({"sales": lambda ctx, m: FINISH}))):
        res = await c.execute_workflow(OrynRunWorkflow.run, inp, id=f"wf-{run_id}", task_queue=tq())
    assert res.status == "completed"


async def test_one_waiting_run_per_schedule_is_enough(tenant) -> None:
    name = await _set(tenant, "sales", True)
    due = datetime.now(UTC).replace(microsecond=0)
    async with tenant_session(tenant.id) as s:
        sched = Schedule(
            tenant_id=tenant.id,
            name="Morning calls",
            target="agent_task",
            agent_role="sales",
            goal="Call the leads",
            cadence={"kind": "daily", "time": "09:00"},
            overlap="allow",
            enabled=True,
            generation=1,
            payload={},
        )
        s.add(sched)
        await s.flush()
        first = await prepare_run(s, sched, due)
        assert first.outcome == "started" and first.run_input
        assert (await prepare_run(s, sched, due + timedelta(days=1))).outcome == "started"  # nothing waits yet
        agent_id = await s.scalar(select(Agent.id).where(Agent.key == "sales"))
        s.add(
            Span(
                tenant_id=tenant.id,
                run_id=first.run_input.run_id,
                agent_id=agent_id,
                kind=SpanKind.wait,
                name=f"Waiting for {name} to be resumed",
                input={"step": "task"},
                started_at=due,
            )
        )
        await s.flush()
        assert (await prepare_run(s, sched, due + timedelta(days=2))).outcome == "agent_paused"
        assert sched.last_outcome == "agent_paused"
        assert (await prepare_run(s, sched, due, manual=True)).outcome == "started"  # a person asked for it
        await s.execute(update(Run).where(Run.id == first.run_input.run_id).values(status="cancelled"))
        assert (await prepare_run(s, sched, due + timedelta(days=3))).outcome == "started"


async def test_paused_between_two_calls_of_one_turn(tenant, run_row, acts) -> None:
    """What it had already done stays done, the rest waits, and it is told so."""

    class Two:
        def __init__(self) -> None:
            self.asked = 0

        async def complete(self, **kw) -> LLMResult:
            self.asked += 1
            add = {"contact_id": str(uuid.uuid4()), "text": "x"}
            calls = [ToolCall(id=f"c{i}", name="crm.add_note", arguments=add) for i in range(2)]
            finish = [ToolCall(id="f", name="control.finish", arguments={"summary": "done"})]
            usage = Usage(input_tokens=1, output_tokens=1)
            calls = calls if self.asked == 1 else finish
            return LLMResult(
                text="", tool_calls=calls, usage=usage, model=kw["model"], simulated=True, stop_reason="tool_use"
            )

    class PausesOnFirstCall:
        def __init__(self, inner) -> None:
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        async def invoke(self, *a, **kw):
            await _set(tenant, "sales", True)
            return await self.inner.invoke(*a, **kw)

    step = AgentStepInput(tenant_id=tenant.id, run_id=run_row, step_key="one", agent_role="sales", goal="g")
    acts = OrynActivities(PairedLLM(Two()), acts.memory, acts.bus, PausesOnFirstCall(acts.registry), acts.settings)
    out = await acts.run_agent_step(step)
    assert out.status == "paused" and out.summary == "Sales is paused."
    async with owner_session() as s:
        thread = (await s.execute(select(AgentThread))).scalar_one()
        results = [json.loads(m["content"]) for m in thread.messages if m["role"] == "tool"]
        assert len(results) == 2 and "skipped" not in results[0] and "you were paused" in results[1]["reason"]
    assert (await acts.run_agent_step(step)).status == "paused"  # asking again changes nothing
    await _set(tenant, "sales", False)
    assert (await acts.run_agent_step(step)).status == "finished"
    assert acts.llm.problems == []
