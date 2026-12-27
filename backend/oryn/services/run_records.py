"""What a run's row says about it: what it had already done when it was stopped, and how it ended when its
workflow is no longer there to say so."""

import uuid
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.core.db import tenant_session
from oryn.models import Approval, ApprovalStatus, Run, RunStatus, SbActionLog, Span, SpanKind
from oryn.observability.bus import EventBus, LiveEvent, get_event_bus

# A run in one of these has not ended: an escalated chat stays open for the person it was handed to.
OPEN = (RunStatus.running, RunStatus.waiting_approval, RunStatus.escalated)

# What people are told about actions a stopped run leaves behind: (one of them, several of them).
DONE = {
    "messaging.send_email": ("email was already sent", "emails were already sent"),
    "messaging.send_sms": ("text was already sent", "texts were already sent"),
    "calendar.book": ("meeting was already booked", "meetings were already booked"),
    "calendar.cancel": ("meeting was already cancelled", "meetings were already cancelled"),
    "billing.issue_refund": ("refund was already made", "refunds were already made"),
    "billing.create_invoice": ("invoice was already created", "invoices were already created"),
    "crm.create_deal": ("deal was already created", "deals were already created"),
    "crm.apply_discount": ("discount was already applied", "discounts were already applied"),
}
DELIVERED = {"delivered:smtp": "messaging.send_email", "delivered:twilio": "messaging.send_sms"}
NUMBERS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


async def already_done(s: AsyncSession, run_id: uuid.UUID) -> str:
    """ "One email was already sent." — everything this run did that was not undone; empty if nothing.

    Read from the action log, which commits with each action, so a step that was rolled back and retried
    isn't counted twice. (The log keys start with the run's id.)"""
    rows = await s.execute(
        select(SbActionLog.tool, SbActionLog.idempotency_key).where(
            or_(
                SbActionLog.idempotency_key.startswith(f"{run_id}:"),
                SbActionLog.idempotency_key.startswith(f"mcp:{run_id}"),
            )
        )
    )
    by_key = {key: tool for tool, key in rows}
    for key in [k for k in by_key if k.endswith(":compensate")]:  # a booking the run took back itself
        del by_key[key]
        by_key.pop(key.removesuffix(":compensate"), None)
    for key in [k for k in by_key if k.endswith(":delivered")]:
        # Sent for real, but the step that sent it never finished: the delivery is all there is.
        by_key.setdefault(key.removesuffix(":delivered"), DELIVERED.get(by_key[key], ""))
    counts = Counter(tool for tool in by_key.values() if tool in DONE)
    parts = []
    for tool, n in counts.items():
        many = NUMBERS[n].capitalize() if n < len(NUMBERS) else str(n)
        parts.append(f"{many} {DONE[tool][0 if n == 1 else 1]}.")
    return " ".join(sorted(parts))


async def add_up(s: AsyncSession, run: Run) -> None:
    """Set the run's tokens and cost so far, from its model calls."""
    q = select(
        func.coalesce(func.sum(Span.input_tokens), 0),
        func.coalesce(func.sum(Span.output_tokens), 0),
        func.coalesce(func.sum(Span.cost_usd), 0),
        func.coalesce(func.bool_and(Span.simulated), true()),
    ).where(Span.run_id == run.id, Span.kind == SpanKind.llm_call)
    total = (await s.execute(q)).one()
    run.total_input_tokens, run.total_output_tokens, run.total_cost_usd, run.simulated_cost = total


async def withdraw_requests(s: AsyncSession, run_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
    """A run that has ended waits for nobody, so what it was asking people is withdrawn. Returns those requests."""
    withdrawn = await s.execute(
        update(Approval)
        .where(Approval.run_id == run_id, Approval.status == ApprovalStatus.pending)
        .values(status=ApprovalStatus.cancelled, decided_at=now, comment="the run ended")
        .returning(Approval.id)
    )
    return list(withdrawn.scalars())


async def tell_withdrawn(bus: EventBus, tenant_id: uuid.UUID, run_id: uuid.UUID, approval_ids: list[uuid.UUID]) -> None:
    for approval_id in approval_ids:
        await bus.publish(
            LiveEvent(
                type="approval.decided",
                tenant_id=tenant_id,
                run_id=run_id,
                data={"approval_id": str(approval_id), "status": ApprovalStatus.cancelled.value},
            )
        )


async def end_run(
    tenant_id: uuid.UUID,
    run_id: uuid.UUID,
    status: RunStatus,
    summary: str,
    error: str | None = None,
    seen: datetime | None = None,
) -> bool:
    """End a run whose workflow is gone, and withdraw what it was asking people. False if it had already
    ended (whoever ends a run first wins), or has changed since ``seen``, the ``updated_at`` it had when the
    caller decided to end it."""
    now = datetime.now(UTC)
    async with tenant_session(tenant_id) as s:
        done = await already_done(s, run_id)
        ended = await s.execute(
            update(Run)
            .where(
                Run.id == run_id,
                Run.ended_at.is_(None),
                Run.status.in_(OPEN),
                Run.updated_at == seen if seen else true(),
            )
            .values(status=status, outcome_summary=f"{summary} {done}".strip(), error=error, ended_at=now, wake_at=None)
            .returning(Run.id)
        )
        if ended.first() is None:
            return False
        if (run := await s.get(Run, run_id)) is not None:
            await add_up(s, run)
        withdrawn = await withdraw_requests(s, run_id, now)
    bus = get_event_bus()
    await tell_withdrawn(bus, tenant_id, run_id, withdrawn)
    await bus.publish(
        LiveEvent(
            type="run.updated", tenant_id=tenant_id, run_id=run_id, data={"status": status.value, "summary": summary}
        )
    )
    return True
