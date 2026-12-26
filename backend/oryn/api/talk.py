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
from oryn.services.conversations import ConversationUnavailable, send_message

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
    except (TimeoutError, WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError, RPCError) as e:
        why = _why(e)
    except ConversationUnavailable as e:
        why = _why(e.__cause__ or e)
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


def _why(e: BaseException) -> str:
    """Why there is no reply, and what to do about it."""
    log.warning("talk.no_reply", error=type(e).__name__, detail=str(e)[:200])
    if isinstance(e, WorkflowUpdateFailedError):
        if "conversation is closed" in str(e.cause):
            raise HTTPException(status.HTTP_409_CONFLICT, "This conversation has just ended. Send it again.") from e
        return "The agent couldn't answer. Try again in a minute, with the same message_id."
    if isinstance(e, RPCError):
        return "Agents can't be reached right now. Try again in a minute, with the same message_id."
    return (
        "The agent hasn't replied yet. If its reply comes later, it joins this conversation. Sending the same "
        "message_id again is safe: the agent isn't asked twice."
    )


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
