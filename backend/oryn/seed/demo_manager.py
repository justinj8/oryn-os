"""A scripted 'manager' who answers approvals during the history backfill, through the same
decision path (and audit trail) a person uses in the dashboard."""

import random
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from temporalio.client import Client

from oryn.api.deps import TenantContext
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role, role_at_least
from oryn.models import Approval, ApprovalStatus, Event, Membership, RequestKind, Run, User
from oryn.policies.approval import WorkflowPolicies
from oryn.services.approvals import DecisionError, decide


@dataclass
class DemoDecision:
    approved: bool
    comment: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)  # edited_args / answer / choice


def demo_decision(a: Approval, rng: random.Random, approve_rate: float = 0.8) -> DemoDecision:
    """What the scripted manager says to a request, by kind, so the history shows every kind of
    decision a person makes: approvals (sometimes with an edit), answers, and failure choices."""
    kind = RequestKind(a.kind)
    if kind is RequestKind.question:
        if rng.random() < 0.15:
            return DemoDecision(False, "Not sure — use your judgment.")
        if "invoice" in a.description.lower():
            return DemoDecision(True, extra={"answer": f"It should be INV-{rng.randint(1001, 1006)}."})
        options = list(a.options or [])
        return DemoDecision(True, extra={"answer": rng.choice(options) if options else "Yes, go ahead."})
    if kind is RequestKind.failure:
        choice = rng.choices(["retry", "skip", "stop"], weights=[5, 3, 2])[0]
        return DemoDecision(
            choice != "stop",
            "Try again with the contact's billing email." if choice == "retry" else None,
            {"choice": choice},
        )
    approved = rng.random() < approve_rate
    if not approved:
        return DemoDecision(False, "Not this time.")
    limit = WorkflowPolicies().discount_pct_over
    pct = (a.action_args or {}).get("discount_pct")
    over_limit = kind is RequestKind.action and a.action_tool == "crm.apply_discount" and pct and float(pct) > limit
    if over_limit and rng.random() < 0.35:  # "yes, but at the policy limit"
        return DemoDecision(True, f"Approved at {limit:g}%.", {"edited_args": {**a.action_args, "discount_pct": limit}})
    return DemoDecision(True)


async def manager_context(tenant_id: uuid.UUID, slug: str) -> TenantContext:
    async with tenant_session(tenant_id) as s:
        row = (
            await s.execute(
                select(User.id, Membership.role)
                .join(Membership, Membership.user_id == User.id)
                .where(User.email == f"demo.manager@{slug}.test")
            )
        ).one()
    return TenantContext(tenant_id=tenant_id, user_id=row[0], role=Role(row[1]), via="user")


async def decide_pending(client: Client, ctx: TenantContext, rng: random.Random, approve_rate: float = 0.8) -> int:
    async with tenant_session(ctx.tenant_id) as s:
        # Only approvals on runs the backfill started: live demo approvals belong to the people using it.
        pending = (
            (
                await s.execute(
                    select(Approval)
                    .join(Run, Run.id == Approval.run_id)
                    .join(Event, Event.id == Run.trigger_event_id)
                    .where(Approval.status == ApprovalStatus.pending, Event.source == "backfill")
                )
            )
            .scalars()
            .all()
        )
    decided = 0
    for a in pending:
        if not role_at_least(ctx.role, a.min_role):
            continue  # above the manager's pay grade: let it escalate (and possibly time out)
        d = demo_decision(a, rng, approve_rate)
        when = a.requested_at + timedelta(minutes=rng.randint(2, 45))
        try:
            await decide(client, ctx, a.id, d.approved, d.comment, decided_at=when, **d.extra)
            decided += 1
        except DecisionError:
            pass  # already decided or timed out meanwhile
    return decided
