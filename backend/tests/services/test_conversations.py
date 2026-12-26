"""Reaching a conversation: first messages arriving together, a chat that is just ending, no answer."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from oryn.core.db import owner_session
from oryn.models import Conversation, Run
from oryn.orchestration.conversation_workflow import ConversationWorkflow, UserMessage
from oryn.services import conversations
from oryn.services.conversations import ConversationUnavailable, get_or_create_conversation, send_message


async def test_two_first_messages_together_make_one_run(tenant) -> None:
    """The one that lost the race left a run behind that said "running" for good."""
    got = await asyncio.gather(*(get_or_create_conversation(tenant.id, "sms", "+15550101") for _ in range(6)))
    async with owner_session() as s:
        assert await s.scalar(select(func.count()).select_from(Conversation)) == 1
        assert await s.scalar(select(func.count()).select_from(Run)) == 1
    assert len({(conv.id, run.id) for conv, run, _ in got}) == 1


async def test_a_message_that_meets_a_closing_chat_starts_it_afresh(temporal_env, tenant) -> None:
    client = temporal_env.client
    assert (await send_message(client, tenant.id, "chat", "s1", UserMessage(text="hello", message_id="a"))).text
    async with owner_session() as s:
        wf_id = (await s.execute(select(Conversation.temporal_workflow_id))).scalar_one()
    handle = client.get_workflow_handle_for(ConversationWorkflow.run, wf_id)
    first = (await handle.describe()).run_id
    await handle.signal(ConversationWorkflow.close)
    reply = await send_message(client, tenant.id, "chat", "s1", UserMessage(text="one more thing", message_id="b"))
    assert reply.status == "ok" and (await handle.describe()).run_id != first


async def test_no_answer_in_time_is_a_clear_error(api, temporal_env, tenant, monkeypatch) -> None:
    """With no worker the request used to wait for ever."""
    monkeypatch.setattr(conversations, "REPLY_TIMEOUT_S", 0.5)
    monkeypatch.setattr(conversations, "get_task_queue", lambda: "nobody-listens")
    with pytest.raises(ConversationUnavailable):
        await send_message(
            temporal_env.client, tenant.id, "chat", "s2", UserMessage(text="hello", message_id=uuid.uuid4().hex)
        )
    r = await api.post(f"/api/chat/{tenant.slug}/sessions/s2/messages", json={"text": "hello", "message_id": "m1"})
    assert r.status_code == 503
    assert r.json()["detail"] == "We can't answer right now. Please try again in a minute."
    async with owner_session() as s:
        ids = (await s.execute(select(Conversation.temporal_workflow_id))).scalars().all()
    for wf_id in ids:  # nobody will ever pick these up, and the server can't skip time while they wait
        await temporal_env.client.get_workflow_handle(wf_id).terminate("test over")
