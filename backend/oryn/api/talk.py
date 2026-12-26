"""One message from another system to an agent, and its reply (``/v1`` and inbound email)."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select, update
from temporalio.client import Client, WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError
from temporalio.service import RPCError

from oryn.api.deps import TenantContext
from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.models import Conversation, Run
from oryn.orchestration.conversation_workflow import AgentReply, UserMessage
from oryn.services.conversations import send_message

# Shorter than the two minutes the web proxy waits, so the caller gets our answer rather than the proxy's.
REPLY_WAIT_S = 100.0


async def talk(
    client: Client,
    ctx: TenantContext,
    channel: str,
    external_id: str,
    msg: UserMessage,
    *,
    contact: dict[str, Any] | None = None,
    address: str | None = None,
    agent_key: str | None = None,
    session_id: str | None = None,
) -> tuple[AgentReply, uuid.UUID]:
    """The agent's reply and the run it is part of. Without a reply it is a 503 that says how to get one."""
    began = datetime.now(UTC)
    reply: AgentReply | None = None
    why = ""
    try:
        async with asyncio.timeout(REPLY_WAIT_S):
            reply = await send_message(
                client,
                ctx.tenant_id,
                channel,
                external_id,
                msg,
                contact=contact,
                address=address,
                agent_role=agent_key,
                started_by_user_id=ctx.user_id,
            )
    except WorkflowUpdateFailedError as e:
        if "conversation is closed" in str(e.cause):
            raise HTTPException(status.HTTP_409_CONFLICT, "This conversation has just ended. Send it again.") from e
        why = "The agent couldn't answer. Try again in a minute, with the same message_id."
        log.warning("talk.failed", channel=channel, error=type(e.cause).__name__)
    except (TimeoutError, WorkflowUpdateRPCTimeoutOrCancelledError) as e:
        why = (
            "The agent hasn't replied yet. Its reply will join this conversation when it's ready. Sending the same "
            "message_id again waits for that reply; it doesn't ask twice."
        )
        log.warning("talk.no_reply", channel=channel, error=type(e).__name__)
    except RPCError as e:
        why = "Agents can't be reached right now. Try again in a minute, with the same message_id."
        log.warning("talk.unreachable", channel=channel, error=str(e.status))
    run_id = await _run_of(ctx, channel, external_id, began)
    if reply is None or run_id is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {
                "message": why,
                "message_id": msg.message_id,
                **({"session_id": session_id} if session_id else {}),
                "run_id": str(run_id) if run_id else None,
            },
            headers={"Retry-After": "10"},
        )
    return reply, run_id


async def _run_of(ctx: TenantContext, channel: str, external_id: str, began: datetime) -> uuid.UUID | None:
    async with tenant_session(ctx.tenant_id) as s:
        run_id = (
            await s.execute(
                select(Conversation.run_id).where(
                    Conversation.channel == channel, Conversation.external_id == external_id
                )
            )
        ).scalar_one_or_none()
        if run_id and ctx.api_key_id:  # only the message that began the conversation names its key on the run
            await s.execute(
                update(Run)
                .where(Run.id == run_id, Run.started_at >= began, Run.started_by_api_key_id.is_(None))
                .values(started_by_api_key_id=ctx.api_key_id)
            )
    return run_id
