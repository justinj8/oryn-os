"""What a person sees when a customer is waiting: what was said, by whom, and what the agent had been doing.

A customer's words are untrusted: they are passed on as plain text and never interpreted."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.models import Approval, ApprovalStatus, Conversation, RequestKind, SbMessage, Span, SpanKind
from oryn.services.handovers import authors

STEPS_SHOWN = 8


class ChatLine(BaseModel):
    id: uuid.UUID
    said_by: Literal["customer", "agent", "person"]
    name: str | None = None  # of the person
    text: str
    sent_at: datetime


class AgentStep(BaseModel):
    what: str
    ok: bool
    at: datetime


class WaitingChat(BaseModel):
    conversation_id: uuid.UUID
    channel: str  # chat | sms | voice | email | api
    address: str | None  # the number or email they wrote or called from
    can_reply: bool  # False on a call, and once the request is settled
    owes_reply: bool  # the customer is waiting for someone to answer
    agent_did: list[AgentStep]  # the latest things it did before it asked for a person, oldest first
    messages: list[ChatLine]  # oldest first
    more: bool  # there are earlier ones: ask again with before=<the first id here>


def _usd(args: dict[str, Any]) -> str:
    try:
        return f"${float(args['amount_usd']):,.2f}"
    except (KeyError, TypeError, ValueError):
        return "an amount"


_DID: dict[str, Callable[[dict[str, Any]], str]] = {
    "docs.search": lambda a: f"Searched your documents for “{str(a.get('query') or '')[:120]}”",
    "db.query": lambda a: "Looked something up in your records",
    "crm.find_contact": lambda a: "Looked up the customer",
    "crm.get_contact": lambda a: "Looked up the customer",
    "crm.list_deals": lambda a: "Looked at their deals",
    "crm.upsert_contact": lambda a: "Saved the customer's details",
    "crm.add_note": lambda a: "Added a note about the customer",
    "crm.create_deal": lambda a: "Created a deal",
    "crm.apply_discount": lambda a: f"Applied a discount of {a.get('discount_pct')}%",
    "billing.list_overdue": lambda a: "Looked at overdue invoices",
    "billing.create_invoice": lambda a: f"Created an invoice for {_usd(a)}",
    "billing.issue_refund": lambda a: f"Refunded {_usd(a)}",
    "calendar.find_slots": lambda a: "Looked for open times",
    "calendar.book": lambda a: "Booked an appointment",
    "calendar.cancel": lambda a: "Cancelled an appointment",
    "messaging.send_email": lambda a: "Sent an email",
    "messaging.send_sms": lambda a: "Sent a text",
}


def _step(span: Span) -> AgentStep:
    tool = span.name.partition(" ")[0]  # "billing.issue_refund (approved)"
    words = _DID.get(tool)
    return AgentStep(
        what=words(span.input or {}) if words else f"Used {tool}", ok=span.status == "ok", at=span.started_at
    )


async def waiting_chat(
    s: AsyncSession, a: Approval, conv: Conversation, before: uuid.UUID | None, limit: int
) -> WaitingChat:
    said = select(SbMessage).where(SbMessage.conversation_id == conv.id)
    if before and (first := await s.scalar(said.where(SbMessage.id == before))):
        said = said.where(tuple_(SbMessage.sent_at, SbMessage.id) < (first.sent_at, first.id))
    page = list(
        (await s.execute(said.order_by(SbMessage.sent_at.desc(), SbMessage.id.desc()).limit(limit + 1))).scalars()
    )
    messages = page[:limit][::-1]
    signed = await authors(s, messages)
    did = (
        select(Span)
        .where(Span.run_id == a.run_id, Span.kind == SpanKind.tool_call, Span.started_at <= a.requested_at)
        .order_by(Span.started_at.desc())
        .limit(STEPS_SHOWN)
    )
    pending = a.status == ApprovalStatus.pending
    return WaitingChat(
        conversation_id=conv.id,
        channel=conv.channel,
        address=(a.context or {}).get("address"),
        can_reply=pending and conv.channel != "voice",
        owes_reply=pending and await _owes_reply(s, a, conv),
        agent_did=[_step(x) for x in reversed((await s.execute(did)).scalars().all())],
        messages=[
            ChatLine(
                id=m.id,
                said_by="customer" if m.direction == "in" else "person" if m.id in signed else "agent",
                name=signed[m.id].name if m.id in signed else None,
                text=m.body,
                sent_at=m.sent_at,
            )
            for m in messages
        ],
        more=len(page) > limit,
    )


async def _owes_reply(s: AsyncSession, a: Approval, conv: Conversation) -> bool:
    since = select(SbMessage).where(SbMessage.conversation_id == conv.id, SbMessage.sent_at >= a.requested_at)
    out = (await s.execute(since.where(SbMessage.direction == "out"))).scalars().all()
    signed = await authors(s, out)
    answered = max((m.sent_at for m in out if m.id in signed), default=None)
    if answered is None:
        return True
    wrote = await s.scalar(
        select(func.max(SbMessage.sent_at)).where(SbMessage.conversation_id == conv.id, SbMessage.direction == "in")
    )
    return wrote is not None and wrote > answered


async def chat_of(s: AsyncSession, request_id: uuid.UUID) -> tuple[Approval, Conversation] | None:
    q = (
        select(Approval, Conversation)
        .join(Conversation, Conversation.id == Approval.conversation_id)
        .where(Approval.id == request_id, Approval.kind == RequestKind.customer)
    )
    return (await s.execute(q)).tuples().first()
