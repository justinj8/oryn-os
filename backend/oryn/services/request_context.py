"""What a person needs to know to decide a request, gathered in one place.

Who the customer is, what they wrote, which record the action touches, which agent is asking, who decided, and what
happens if nobody does. Everything is read in batches: a list of a hundred requests takes as many queries as one.

A customer's words and details are untrusted: they are passed on as plain text and never interpreted."""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.core.tenancy import Role
from oryn.core.times import said
from oryn.models import (
    Agent,
    Approval,
    ApprovalStatus,
    Conversation,
    Event,
    RequestKind,
    Run,
    SbCalendarEvent,
    SbContact,
    SbDeal,
    SbInvoice,
    SbMessage,
    User,
    WorkflowVersion,
)
from oryn.policies.escalation import EscalationPolicy, next_escalation
from oryn.services.schedules import tenant_timezone

MAX_MESSAGE_CHARS = 4000


class CustomerOut(BaseModel):
    name: str | None = None
    company: str | None = None
    email: str | None = None
    phone: str | None = None


@dataclass
class RequestContext:
    customer: CustomerOut | None = None
    customer_message: str | None = None  # their own words: plain text, whatever is in it
    about: str | None = None  # the record this touches, e.g. "Invoice INV-1042, $655.00 open"
    agent_id: uuid.UUID | None = None  # who to teach when the request shows it got something wrong
    agent_name: str | None = None
    agent_note: str | None = None
    decided_by_name: str | None = None
    escalates_to: Role | None = None  # who it goes to if nobody decides in time; None means it is turned down


@dataclass
class _Records:
    contacts: dict[uuid.UUID | None, SbContact] = field(default_factory=dict)
    invoices: dict[uuid.UUID | None, SbInvoice] = field(default_factory=dict)
    deals: dict[uuid.UUID | None, SbDeal] = field(default_factory=dict)
    bookings: dict[uuid.UUID | None, SbCalendarEvent] = field(default_factory=dict)


def _id(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _text(value: Any, limit: int = 320) -> str | None:
    """A short piece of text from a payload that could hold anything."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    text = str(value).strip()
    return (text[:limit].rstrip() + "…" if len(text) > limit else text) or None


def _usd(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _ids(a: Approval, run: Run, event: Event | None) -> dict[str, uuid.UUID]:
    """Ids of the records behind a request: the action's own arguments, or what the run knows when it has none."""
    known = a.action_args or {}
    if a.kind != RequestKind.action:
        known = {**(event.payload if event else {}), **(run.blackboard or {}), **known}
    names = ("contact_id", "invoice_id", "deal_id", "booking_id")
    return {n: i for n in names if (i := _id(known.get(n))) is not None}


def _message(event: Event) -> str | None:
    p = event.payload
    body = next(
        (t for k in ("body", "message", "text", "notes", "need") if (t := _text(p.get(k), MAX_MESSAGE_CHARS))), None
    )
    subject = _text(p.get("subject"))
    return "\n".join(t for t in (subject, body) if t) or None


def _from_a_person(event: Event) -> bool:
    """A schedule's payload is what the workspace typed in, not something a customer sent (also when run again)."""
    return event.source != "schedule" and "scheduled_for" not in event.payload


def _same_person(c: SbContact, who: CustomerOut) -> bool:
    """By address only: anyone can write in under somebody else's name."""
    if who.email and c.email:
        return who.email.lower() == c.email.lower()
    return bool(who.phone) and who.phone == c.phone


def _known(who: CustomerOut) -> bool:
    return any(who.model_dump().values())


def _contact_out(c: SbContact) -> CustomerOut:
    return CustomerOut(name=c.name, company=c.company, email=c.email, phone=c.phone)


def _customer(sender: CustomerOut | None, owner: SbContact | None, contacts: Iterable[SbContact]) -> CustomerOut | None:
    """Whoever wrote in, filled in from the CRM. The record's owner only when nobody wrote in: someone asking about
    another customer's invoice must not be shown as that customer."""
    if sender is None:
        return _contact_out(owner) if owner else None
    match = next((c for c in contacts if _same_person(c, sender)), None)
    if match is None:
        return sender
    return CustomerOut(**{k: v or getattr(match, k) for k, v in sender.model_dump().items()})


async def request_contexts(s: AsyncSession, rows: Sequence[tuple[Approval, Run]]) -> dict[uuid.UUID, RequestContext]:
    if not rows:
        return {}

    async def by_id(model: Any, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID | None, Any]:
        wanted = {i for i in ids if i is not None}
        found = (await s.execute(select(model).where(model.id.in_(wanted)))).scalars() if wanted else ()
        return {r.id: r for r in found}

    events = await by_id(Event, (r.trigger_event_id for _, r in rows))
    agents = await by_id(Agent, (a.requested_by_agent_id for a, _ in rows))
    people = await by_id(User, (a.decided_by for a, _ in rows))
    ids = {a.id: _ids(a, r, events.get(r.trigger_event_id)) for a, r in rows}
    records = _Records(
        invoices=await by_id(SbInvoice, (i.get("invoice_id") for i in ids.values())),
        deals=await by_id(SbDeal, (i.get("deal_id") for i in ids.values())),
        bookings=await by_id(SbCalendarEvent, (i.get("booking_id") for i in ids.values())),
    )
    said = await _last_words(s, rows)
    senders = {a.id: _sender(r, events.get(r.trigger_event_id), said.get(a.id)) for a, r in rows}
    owners = {a.id: _owner_id(ids[a.id], records) for a, _ in rows}
    known = [x for x in senders.values() if x]
    emails = {x.email.lower() for x in known if x.email}
    phones = {x.phone for x in known if x.phone}
    wanted = {o for o in owners.values() if o}
    if emails or phones or wanted:
        match = or_(SbContact.id.in_(wanted), func.lower(SbContact.email).in_(emails), SbContact.phone.in_(phones))
        records.contacts = {c.id: c for c in (await s.execute(select(SbContact).where(match))).scalars()}
    policies = await _policies(s, rows)
    tz = ZoneInfo(await tenant_timezone(s, rows[0][0].tenant_id)) if records.bookings else ZoneInfo("UTC")

    out: dict[uuid.UUID, RequestContext] = {}
    for a, run in rows:
        event = events.get(run.trigger_event_id)
        owner = records.contacts.get(owners[a.id])
        customer = _customer(senders[a.id], owner, records.contacts.values())
        note = (a.context or {}).get("agent_note")
        words = said.get(a.id)
        agent = agents.get(a.requested_by_agent_id)
        person = people.get(a.decided_by)
        step = next_escalation(
            a.min_role, a.escalation_level, policies.get(run.workflow_version_id, EscalationPolicy())
        )
        out[a.id] = RequestContext(
            customer=customer if customer and _known(customer) else None,
            customer_message=_text(words.body, MAX_MESSAGE_CHARS)
            if words
            else _message(event)
            if event and _from_a_person(event)
            else None,
            about=_about(ids[a.id], records, owner, customer, tz),
            agent_id=agent.id if agent else None,
            agent_name=agent.name if agent else None,
            agent_note=note if isinstance(note, str) and note.strip() else None,
            decided_by_name=person.name if person else None,
            # A waiting customer stays open to everyone who can answer, for as long as it takes.
            escalates_to=step.next_role
            if a.status == ApprovalStatus.pending and a.kind != RequestKind.customer
            else None,
        )
    return out


async def _last_words(s: AsyncSession, rows: Sequence[tuple[Approval, Run]]) -> dict[uuid.UUID, SbMessage]:
    """The customer's latest message in each request's chat, or the latest before it was decided."""
    chats = [a.id for a, r in rows if a.conversation_id or r.kind == "conversation"]
    if not chats:
        return {}
    chat = or_(Conversation.id == Approval.conversation_id, Conversation.run_id == Approval.run_id)
    q = (
        select(Approval.id, SbMessage)
        .join(Conversation, chat)
        .join(SbMessage, SbMessage.conversation_id == Conversation.id)
        .where(Approval.id.in_(chats), SbMessage.direction == "in")
        .where(SbMessage.sent_at <= func.coalesce(Approval.decided_at, datetime.max.replace(tzinfo=UTC)))
        .distinct(Approval.id)
        .order_by(Approval.id, SbMessage.sent_at.desc())
    )
    return {approval_id: m for approval_id, m in await s.execute(q)}


def _sender(run: Run, event: Event | None, words: SbMessage | None) -> CustomerOut | None:
    """Who set this off, as far as they said: the event's payload, or the address a chat comes from."""
    if run.kind == "conversation" and words is None:
        return CustomerOut()
    if words is not None:
        address = _text(words.from_addr)
        at = "email" if address and "@" in address else "phone"
        # Chats are titled after whoever is writing ("Chat with Dana Reyes"); a visitor or a number is not a name.
        who = run.title.partition(" with ")[2].strip() if words.channel in ("chat", "sms") else ""
        name = who if who and who != "a website visitor" and "@" not in who and not who.startswith("+") else None
        # Nobody known is still somebody: the record's owner is not who is writing.
        return CustomerOut(name=name, **({at: address} if address else {}))
    if event is None or not _from_a_person(event):
        return None
    said = CustomerOut(**{k: _text(event.payload.get(k)) for k in ("name", "company", "email", "phone")})
    return said if _known(said) else None


def _owner_id(ids: dict[str, uuid.UUID], records: _Records) -> uuid.UUID | None:
    for key, found in (("invoice_id", records.invoices), ("deal_id", records.deals), ("booking_id", records.bookings)):
        if (i := ids.get(key)) and (record := found.get(i)) is not None:
            return record.contact_id
    return ids.get("contact_id")


def _about(
    ids: dict[str, uuid.UUID], records: _Records, owner: SbContact | None, customer: CustomerOut | None, tz: ZoneInfo
) -> str | None:
    theirs = owner and customer and (_same_person(owner, customer) or customer == _contact_out(owner))
    whose = f" for {owner.name}" if owner and not theirs else ""
    if inv := records.invoices.get(ids.get("invoice_id")):
        refunded = f", {_usd(inv.refunded_usd)} already refunded" if inv.refunded_usd else ""
        return f"Invoice {inv.number}{whose}, {_usd(inv.amount_usd)} {inv.status}{refunded}"
    if deal := records.deals.get(ids.get("deal_id")):
        discount = f", already {deal.discount_pct:g}% off" if deal.discount_pct else ""
        return f"Deal “{deal.title}”{whose}, {_usd(deal.amount_usd)}{discount}"
    if booking := records.bookings.get(ids.get("booking_id")):
        return f"Appointment “{booking.title}”{whose}, {said(booking.starts_at, tz)}"
    return f"Customer record{whose}" if whose else None


async def _policies(s: AsyncSession, rows: Sequence[tuple[Approval, Run]]) -> dict[uuid.UUID | None, EscalationPolicy]:
    versions = {r.workflow_version_id for a, r in rows if r.workflow_version_id and a.status == ApprovalStatus.pending}
    if not versions:
        return {}
    escalation = WorkflowVersion.definition["policies"]["escalation"]
    out: dict[uuid.UUID | None, EscalationPolicy] = {}
    for version_id, raw in await s.execute(
        select(WorkflowVersion.id, escalation).where(WorkflowVersion.id.in_(versions))
    ):
        try:
            out[version_id] = EscalationPolicy.model_validate(raw or {})
        except ValidationError:
            continue  # an unreadable policy falls back to the usual one
    return out
