"""The customer always hears what was decided, from the agent that asked, whatever happened meanwhile."""

import asyncio
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import func, select
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus

from oryn.connectors.errors import NonRetryableConnectorError
from oryn.core.db import owner_session
from oryn.llm.replay.provider import ReplayProvider
from oryn.models import AgentThread, Approval, Conversation, RequestKind, Run, SbInvoice, SbMessage
from oryn.orchestration.activities import OrynActivities
from oryn.orchestration.client import get_task_queue
from oryn.orchestration.conversation_workflow import ConversationInput, ConversationWorkflow, UserMessage
from oryn.orchestration.models import ApprovalDecisionSignal, ExecuteActionInput
from oryn.services.conversations import get_or_create_conversation, send_message
from tests.fakes import PairedLLM
from tests.orchestration.test_operator_loop import Roles, last_tool, with_llm
from tests.orchestration.wf_helpers import worker

REFUND = "I want a refund of $250 for invoice INV-1001"


@pytest.fixture
def llm():
    return PairedLLM(ReplayProvider())


async def say(env, tenant, text: str):
    return await send_message(env.client, tenant.id, "chat", "s1", UserMessage(text=text, message_id=uuid.uuid4().hex))


async def conversation() -> Conversation:
    async with owner_session() as s:
        return (await s.execute(select(Conversation))).scalar_one()


async def handle(env):
    return env.client.get_workflow_handle((await conversation()).temporal_workflow_id)


async def decide(h, approval_id, approved: bool = True, comment: str | None = None) -> None:
    await h.signal(
        ConversationWorkflow.decide_approval,
        ApprovalDecisionSignal(approval_id=approval_id, approved=approved, comment=comment),
    )


async def hears(text: str, within: float = 15) -> str:
    async def poll() -> str:
        while True:
            async with owner_session() as s:
                bodies = (await s.execute(select(SbMessage.body).where(SbMessage.direction == "out"))).scalars().all()
            if found := [b for b in bodies if text in b]:
                return found[-1]
            await asyncio.sleep(0.05)

    try:
        return await asyncio.wait_for(poll(), within)
    except TimeoutError:
        pytest.fail(f"the customer never heard {text!r}")


async def refunded() -> tuple[float, int]:
    async with owner_session() as s:
        asked = select(func.count()).select_from(Approval).where(Approval.kind == RequestKind.action)
        n = (await s.execute(asked)).scalar_one()
        return float((await s.execute(select(SbInvoice.refunded_usd))).scalar_one()), n


async def test_customer_writes_while_a_person_decides(temporal_env, tenant, acts, invoice, llm) -> None:
    async with worker(temporal_env.client, with_llm(acts, llm)):
        held = await say(temporal_env, tenant, REFUND)
        between = await say(temporal_env, tenant, "What is your refund policy?")
        assert between.status == "ok" and "30 days" in between.text
        await decide(await handle(temporal_env), held.approval_id)
        await hears("Your refund of $250.00 for INV-1001 has been processed.")
        after = await say(temporal_env, tenant, "thanks, bye")
        assert after.status == "ok"
    assert llm.problems == [] and await refunded() == (250, 1)


async def test_the_agent_that_asked_gives_the_answer(temporal_env, tenant, acts, invoice, llm) -> None:
    async with worker(temporal_env.client, with_llm(acts, llm)):
        held = await say(temporal_env, tenant, REFUND)
        await say(temporal_env, tenant, "Meanwhile I'd like to book an appointment")
        h = await handle(temporal_env)
        await decide(h, held.approval_id, approved=False, comment="outside the 30 days")
        await hears("couldn't approve it: outside the 30 days")
        assert (await h.query(ConversationWorkflow.state))["role"] == "scheduler"  # still talking to them
        booked = await say(temporal_env, tenant, "the first one works")
        assert "booked" in booked.text.lower()
    assert llm.problems == [] and await refunded() == (0, 1)


async def test_a_decision_after_a_long_chat_is_not_over_the_limit(temporal_env, tenant, acts, invoice) -> None:
    """The limits are per turn: a decision used to count every turn since the chat began."""

    def support(ctx, m):
        said = next(x.content for x in reversed(m) if x.role == "user")
        if m[-1].role == "user" and "refund" in said:
            return ("billing.issue_refund", {"invoice_id": str(invoice), "amount_usd": 20})
        if m[-1].role == "user":
            return ("docs.search", {"query": said})
        if "invoice" in last_tool(m):
            return ("control.finish", {"summary": "s", "reply": "Refunded."})
        return ("control.finish", {"summary": "s", "reply": "Here you go."})

    llm = PairedLLM(Roles({"support": support}))
    async with worker(temporal_env.client, with_llm(acts, llm)):
        for i in range(5):
            assert (await say(temporal_env, tenant, f"question {i}")).status == "ok"
        held = await say(temporal_env, tenant, "refund me")
        await decide(await handle(temporal_env), held.approval_id)
        await hears("Refunded.")
    assert llm.problems == [] and await refunded() == (20, 1)


async def test_continue_as_new_waits_for_the_approved_action(temporal_env, tenant, acts, invoice, llm) -> None:
    """At 50 turns the chat restarts its history. It used to do that between the approval and the action."""

    @dataclass
    class SlowAfterDecision(OrynActivities):
        @activity.defn(name="execute_action")
        async def execute_action(self, inp: ExecuteActionInput) -> dict:
            await asyncio.sleep(1)
            return await OrynActivities.execute_action(self, inp)

    slow = SlowAfterDecision(llm, acts.memory, acts.bus, acts.registry, acts.settings)
    conv, run, role = await get_or_create_conversation(tenant.id, "chat", "s1")
    async with worker(temporal_env.client, slow):
        h = await temporal_env.client.start_workflow(
            ConversationWorkflow.run,
            ConversationInput(
                tenant_id=tenant.id, conversation_id=conv.id, run_id=run.id, channel="chat", agent_role=role, turns=49
            ),
            id=conv.temporal_workflow_id,
            task_queue=get_task_queue(),
        )
        first = (await h.describe()).run_id
        held = await say(temporal_env, tenant, REFUND)
        await decide(h, held.approval_id)
        await hears("has been processed")
        assert (await say(temporal_env, tenant, "thanks, bye")).status == "ok"
        assert (await h.describe()).run_id != first  # and it did restart once that was done
    assert await refunded() == (250, 1)


async def test_a_request_made_while_the_chat_restarts_is_still_answered(temporal_env, tenant, acts, invoice) -> None:
    """Two messages close together at the limit: the second asked for something after the restart was due."""

    async def support(ctx, m):
        said = next(x.content for x in reversed(m) if x.role == "user")
        if m[-1].role == "user" and "refund" in said:
            return ("billing.issue_refund", {"invoice_id": str(invoice), "amount_usd": 250})
        await asyncio.sleep(0.5)  # long enough for the second message to be waiting its turn
        return ("control.finish", {"summary": "s", "reply": "Refunded." if m[-1].role == "tool" else "Hi."})

    conv, run, role = await get_or_create_conversation(tenant.id, "chat", "s1")
    async with worker(temporal_env.client, with_llm(acts, PairedLLM(Roles({"support": support})))):
        h = await temporal_env.client.start_workflow(
            ConversationWorkflow.run,
            ConversationInput(
                tenant_id=tenant.id, conversation_id=conv.id, run_id=run.id, channel="chat", agent_role=role, turns=49
            ),
            id=conv.temporal_workflow_id,
            task_queue=get_task_queue(),
        )
        first = (await h.describe()).run_id
        last = asyncio.create_task(say(temporal_env, tenant, "hello"))
        await asyncio.sleep(0.2)
        held = await say(temporal_env, tenant, "refund me")
        assert (await last).text == "Hi." and held.status == "pending_approval"
        await decide(await handle(temporal_env), held.approval_id)
        await hears("Refunded.")
        await say(temporal_env, tenant, "thanks")
        assert (await h.describe()).run_id != first  # it did restart, once that was done
    assert await refunded() == (250, 1)


async def test_a_chat_handed_to_a_person_ends_escalated(isolated_temporal_env, tenant, acts) -> None:
    env = isolated_temporal_env
    async with worker(env.client, acts):
        await say(env, tenant, "blorp zzzt")
        assert (await say(env, tenant, "qwfp arst")).status == "escalated"
        await env.sleep(3700)  # nobody writes for an hour, but someone still owes the customer an answer
        h = await handle(env)
        assert (await h.describe()).status == WorkflowExecutionStatus.RUNNING
        await h.signal(ConversationWorkflow.close)
        assert await h.result() == "ended"
    async with owner_session() as s:
        run = (await s.execute(select(Run))).scalar_one()
    assert run.status == "escalated" and run.ended_at is not None
    assert "Could not understand" in run.outcome_summary


async def test_the_customer_hears_even_if_the_agent_fails(temporal_env, tenant, acts, invoice) -> None:
    class DiesOnDecision:
        inner = ReplayProvider()

        async def complete(self, **kw):
            if any('"approved": true' in m.content for m in kw["messages"]):
                raise NonRetryableConnectorError("model retired", provider="test", status_code=404)
            return await self.inner.complete(**kw)

    async with worker(temporal_env.client, with_llm(acts, DiesOnDecision())):
        held = await say(temporal_env, tenant, REFUND)
        await decide(await handle(temporal_env), held.approval_id)
        await hears("approved and it's done")
    assert await refunded() == (250, 1)
    assert (await conversation()).status == "needs_human"


async def test_a_new_segment_does_not_lose_the_decision(temporal_env, tenant, acts, invoice, llm) -> None:
    async with worker(temporal_env.client, with_llm(acts, llm)):
        held = await say(temporal_env, tenant, REFUND)
        for _ in range(15):  # the agent starts a fresh thread after 15 turns
            assert (await say(temporal_env, tenant, "hello")).status == "ok"
        await decide(await handle(temporal_env), held.approval_id)
        await hears("has been processed")
    async with owner_session() as s:
        threads = {t.step_key: t for t in (await s.execute(select(AgentThread))).scalars()}
    told = [
        k for k, t in threads.items() if any("team_update" in m["content"] and m["role"] == "user" for m in t.messages)
    ]
    assert told == ["conv-support"] and "conv-support-1" in threads
    assert llm.problems == []
