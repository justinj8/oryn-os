"""Cancelling a chat stops it: its requests are withdrawn, and the next message starts it afresh."""

import json

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.llm.replay.provider import ReplayProvider
from oryn.models import AgentThread, Approval, Run, SbInvoice, SbMessage
from oryn.orchestration.client import get_task_queue
from oryn.orchestration.conversation_workflow import ConversationInput, ConversationWorkflow
from oryn.services.conversations import get_or_create_conversation
from tests.fakes import PairedLLM
from tests.orchestration.test_conversation_decisions import REFUND, conversation, handle, say
from tests.orchestration.test_operator_loop import with_llm
from tests.orchestration.wf_helpers import worker


async def test_cancel_withdraws_the_request_and_ends_the_chat(temporal_env, tenant, acts, invoice) -> None:
    llm = PairedLLM(ReplayProvider())
    async with worker(temporal_env.client, with_llm(acts, llm)):
        held = await say(temporal_env, tenant, REFUND)
        h = await handle(temporal_env)
        await h.signal(ConversationWorkflow.cancel)
        run_id = (await h.describe()).run_id
        assert await temporal_env.client.get_workflow_handle(h.id, run_id=run_id).result() == "ended"
        async with owner_session() as s:
            assert (await s.get(Approval, held.approval_id)).status == "cancelled"
            run = await s.get(Run, (await conversation()).run_id)
            assert run.status == "cancelled" and run.outcome_summary.startswith("Conversation cancelled")
            sent = (await s.execute(select(SbMessage.body).where(SbMessage.direction == "out"))).scalars().all()
            assert len(sent) == 1  # only the holding reply: nobody declined anything, so nothing says so

        again = await say(temporal_env, tenant, "hello")
        assert again.status == "ok"
    assert llm.problems == []
    async with owner_session() as s:
        run = await s.get(Run, run.id)
        assert run.status == "running" and run.ended_at is None
        thread = (await s.execute(select(AgentThread))).scalar_one()
        assert (await s.execute(select(SbInvoice.refunded_usd))).scalar_one() == 0
    # The agent knows that request is gone, so it doesn't promise an answer that will never come.
    told = [json.loads(m["content"]) for m in thread.messages if m["role"] == "tool"]
    assert any(t.get("approved") is False and "withdrawn" in t["comment"] for t in told)


async def test_a_long_chat_can_be_cancelled_too(temporal_env, tenant, acts, invoice) -> None:
    """Waiting on a person at 50 turns, it used to start its history over instead, and forget it was cancelled."""
    conv, run, role = await get_or_create_conversation(tenant.id, "chat", "s1")
    async with worker(temporal_env.client, with_llm(acts, PairedLLM(ReplayProvider()))):
        h = await temporal_env.client.start_workflow(
            ConversationWorkflow.run,
            ConversationInput(
                tenant_id=tenant.id, conversation_id=conv.id, run_id=run.id, channel="chat", agent_role=role, turns=49
            ),
            id=conv.temporal_workflow_id,
            task_queue=get_task_queue(),
        )
        await say(temporal_env, tenant, REFUND)
        await h.signal(ConversationWorkflow.cancel)
        assert await h.result() == "ended"
    async with owner_session() as s:
        assert (await s.get(Run, run.id)).status == "cancelled"
