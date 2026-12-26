"""Starting and talking to conversations. Uses Temporal update-with-start so one call either
creates the conversation workflow or reuses the running one, then returns the agent's reply."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from temporalio.client import Client, WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.service import RPCError, RPCStatusCode

from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.models import Conversation, Run, RunStatus, Tenant
from oryn.orchestration.client import get_task_queue
from oryn.orchestration.conversation_workflow import AgentReply, ConversationInput, ConversationWorkflow, UserMessage

CHANNEL_TITLES = {
    "chat": "Chat with",
    "sms": "Texts with",
    "voice": "Call from",
    "email": "Email from",
    "api": "API session with",
}
DEFAULT_CHANNEL_AGENTS = {
    "chat": "support",
    "sms": "support",
    "voice": "scheduler",
    "email": "support",
    "api": "support",
}


# How long a message waits for its answer. An agent's turn takes seconds; past this something is wrong,
# and the person waiting is better off being told.
REPLY_TIMEOUT_S = 90.0


class ConversationUnavailable(Exception):
    """No answer came in time, or the conversation couldn't be reached. Its text can be shown to the
    customer. Sending the message again with the same id is safe: if the first one is still being
    answered, the second gets that answer."""

    def __init__(self) -> None:
        super().__init__("We can't answer right now. Please try again in a minute.")


async def get_or_create_conversation(
    tenant_id: uuid.UUID,
    channel: str,
    external_id: str,
    contact: dict[str, Any] | None = None,
    agent_role: str | None = None,
    started_by_user_id: uuid.UUID | None = None,
) -> tuple[Conversation, Run, str]:
    async with tenant_session(tenant_id) as s:
        tenant = await s.get(Tenant, tenant_id)
        agents = {**DEFAULT_CHANNEL_AGENTS, **((tenant.settings or {}).get("channel_agents", {}) if tenant else {})}
        role = agent_role or str(agents.get(channel, "support"))
        existing = select(Conversation).where(Conversation.channel == channel, Conversation.external_id == external_id)
        conv = (await s.execute(existing)).scalar_one_or_none()
        if conv is None:
            conv_id, run_id = uuid.uuid4(), uuid.uuid4()
            wf_id = f"{tenant_id}:conv:{conv_id}"
            c = contact or {}
            anonymous = {"chat": "a website visitor", "api": "an API client"}.get(channel, external_id)
            who = c.get("name") or c.get("email") or c.get("phone") or anonymous
            # The conversation first: when two first messages arrive together only one of them creates it,
            # and only that one creates its run.
            created = await s.execute(
                insert(Conversation)
                .values(
                    id=conv_id,
                    tenant_id=tenant_id,
                    channel=channel,
                    external_id=external_id,
                    run_id=run_id,
                    temporal_workflow_id=wf_id,
                    status="open",
                )
                .on_conflict_do_nothing()
                .returning(Conversation.id)
            )
            if created.first() is not None:
                s.add(
                    Run(
                        id=run_id,
                        tenant_id=tenant_id,
                        kind="conversation",
                        title=f"{CHANNEL_TITLES.get(channel, 'Conversation with')} {who}"[:300],
                        temporal_workflow_id=wf_id,
                        status=RunStatus.running,
                        started_by_user_id=started_by_user_id,
                        started_at=datetime.now(UTC),
                    )
                )
                await s.flush()
            conv = (await s.execute(existing)).scalar_one()
        run = await s.get(Run, conv.run_id)
        assert run
        return conv, run, role


def _just_ended(e: Exception) -> bool:
    """The message met a conversation in the moment it was closing, and was never looked at."""
    if isinstance(e, WorkflowUpdateFailedError):
        return "conversation is closed" in str(e.cause)
    return isinstance(e, RPCError) and e.status == RPCStatusCode.NOT_FOUND


async def send_message(
    client: Client,
    tenant_id: uuid.UUID,
    channel: str,
    external_id: str,
    msg: UserMessage,
    contact: dict[str, Any] | None = None,
    address: str | None = None,
    agent_role: str | None = None,
    started_by_user_id: uuid.UUID | None = None,
) -> AgentReply:
    conv, run, role = await get_or_create_conversation(
        tenant_id, channel, external_id, contact, agent_role, started_by_user_id=started_by_user_id
    )
    try:
        async with asyncio.timeout(REPLY_TIMEOUT_S):
            while True:
                # Start-or-reuse, then update. (Equivalent to update-with-start, which the local test server lacks.)
                await client.start_workflow(
                    ConversationWorkflow.run,
                    ConversationInput(
                        tenant_id=tenant_id,
                        conversation_id=conv.id,
                        run_id=run.id,
                        channel=channel,
                        agent_role=role,
                        contact=contact or {},
                        address=address,
                    ),
                    id=conv.temporal_workflow_id,
                    task_queue=get_task_queue(),
                    id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                )
                # By id alone: a long chat carries on in a new execution, and the message goes to that one.
                handle = client.get_workflow_handle_for(ConversationWorkflow.run, conv.temporal_workflow_id)
                try:
                    return await handle.execute_update(ConversationWorkflow.send, msg)
                except (WorkflowUpdateFailedError, RPCError) as e:
                    if not _just_ended(e):
                        raise
                await asyncio.sleep(0.2)  # the next start opens it afresh
    except (TimeoutError, WorkflowUpdateRPCTimeoutOrCancelledError, WorkflowUpdateFailedError, RPCError) as e:
        log.warning("conversation.unavailable", conversation_id=str(conv.id), error=str(e.__cause__ or e))
        raise ConversationUnavailable() from e
