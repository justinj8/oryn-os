"""A person writing to a customer whose chat they have. It goes through the chat's own workflow, so it is delivered on
the customer's channel, in order with what they write, and once however often it is sent."""

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowUpdateFailedError, WorkflowUpdateRPCTimeoutOrCancelledError
from temporalio.service import RPCError, RPCStatusCode

from oryn.api.deps import TenantContext
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.models import Approval, ApprovalStatus, Run, SbActionLog, User
from oryn.orchestration.models import PersonReply, SaidBy
from oryn.services.approvals import PEOPLE_ONLY, DecisionError
from oryn.services.decision_rules import blocked_reason, deciders
from oryn.services.waiting_chat import chat_of

CONFIRM_WITHIN = timedelta(seconds=30)
NO_CUSTOMER = "There's no customer on this request."
NOT_SURE = "We couldn't confirm that your reply was sent. Try again: it won't be sent twice."
FAILED = "Your reply wasn't sent, because it couldn't be delivered. Try again, or reach them another way."


async def reply_to_customer(
    client: Client, ctx: TenantContext, request_id: uuid.UUID, text: str, message_id: str
) -> Approval:
    if ctx.via == "api_key":
        raise DecisionError(403, PEOPLE_ONLY)
    async with tenant_session(ctx.tenant_id) as s:
        if (found := await chat_of(s, request_id)) is None:
            raise DecisionError(404, NO_CUSTOMER)
        a, conv = found
        run = await s.get(Run, a.run_id)
        if reason := blocked_reason(a, run, user_id=ctx.user_id, role=ctx.role, people=await deciders(s)):
            raise DecisionError(403, reason)
        if conv.channel == "voice":
            at = f" on {number}" if (number := (a.context or {}).get("address")) else ""
            raise DecisionError(422, f"A phone call can't be answered in writing. Call them{at}.")
        key = f"conv:{conv.id}:out:person:{message_id}"
        if (await s.execute(select(SbActionLog.id).where(SbActionLog.idempotency_key == key))).first():
            return a  # sent already
        if a.status != ApprovalStatus.pending:
            raise DecisionError(409, await _too_late(s, a))
        user = await s.get(User, ctx.user_id) if ctx.user_id else None
        said_by = SaidBy(user_id=ctx.user_id, name=user.name if user else "Someone from the team")
        workflow_id = conv.temporal_workflow_id
    try:
        sent = await client.get_workflow_handle(workflow_id).execute_update(
            "person_reply",
            PersonReply(approval_id=request_id, text=text, message_id=message_id, said_by=said_by),
            result_type=bool,
            rpc_timeout=CONFIRM_WITHIN,
        )
    except WorkflowUpdateFailedError as e:
        log.warning("reply.failed", approval_id=str(request_id), error=str(e.cause))
        raise DecisionError(502, FAILED) from e
    except RPCError as e:
        if e.status == RPCStatusCode.NOT_FOUND:
            raise DecisionError(409, "This chat has ended, so your reply wasn't sent.") from e
        raise DecisionError(503, NOT_SURE) from e
    except (WorkflowUpdateRPCTimeoutOrCancelledError, TimeoutError) as e:
        raise DecisionError(503, NOT_SURE) from e
    async with tenant_session(ctx.tenant_id) as s:
        a = await s.get_one(Approval, request_id)
        if not sent:
            raise DecisionError(409, await _too_late(s, a))
        await record_audit(s, ctx, "customer.replied", "approval", request_id, after={"text": text})
        return a


async def _too_late(s: AsyncSession, a: Approval) -> str:
    """Why this chat can't be written to from this request any more."""
    who = await s.scalar(select(User.name).where(User.id == a.decided_by)) if a.decided_by else None
    if (a.response or {}).get("choice") == "hand_back":
        return f"{who or 'Someone'} has just handed this chat back to the agent, so your reply wasn't sent."
    if who:
        return f"{who} has just closed this chat, so your reply wasn't sent."
    return f"{a.comment or 'This chat has ended.'} Your reply wasn't sent."
