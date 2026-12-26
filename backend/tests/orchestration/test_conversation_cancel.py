"""Cancelling a chat stops it: its requests are withdrawn, and the next message starts it afresh."""

import json

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.llm.replay.provider import ReplayProvider
from oryn.models import AgentThread, Approval, Run, SbInvoice, SbMessage
from oryn.orchestration.conversation_workflow import ConversationWorkflow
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
