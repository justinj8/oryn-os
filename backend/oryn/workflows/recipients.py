"""Who a workflow's message goes to when it goes to the team, and what a team update says."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.core.tenancy import Role
from oryn.models import Membership, Run, Span, SpanKind, User
from oryn.orchestration.templates import team_update

REHEARSAL = "Rehearsal: "  # how a rehearsal's title starts
ROLE_WORDS = {Role.viewer: "a viewer", Role.operator: "a manager", Role.admin: "an admin", Role.owner: "an owner"}


async def members_with(s: AsyncSession, role: Role) -> list[User]:
    """Everyone in the workspace with exactly this role. ``s`` is tenant-scoped."""
    q = select(User).join(Membership, Membership.user_id == User.id).where(Membership.role == role).order_by(User.email)
    return list((await s.execute(q)).scalars())


async def team_scope(s: AsyncSession, run_id: uuid.UUID, trigger: dict[str, Any]) -> dict[str, Any]:
    """What the 'team_update' message can say: the run's title, what came in, and each agent's latest report."""
    run = await s.get(Run, run_id)
    spans = await s.execute(
        select(Span.name, Span.output)
        .where(Span.run_id == run_id, Span.kind == SpanKind.agent, Span.output.is_not(None))
        .order_by(Span.started_at)
    )
    latest: dict[str, str] = {}
    for name, output in spans:  # "Sales · qualify": one line per agent and step
        if summary := (output or {}).get("summary"):
            latest[name] = str(summary)
    done = [(name.split(" · ")[0], summary) for name, summary in latest.items()]
    title = (run.title if run else "").removeprefix(REHEARSAL)  # a rehearsal shows the message a real run would send
    return {"run_title": title or "An update on a workflow", "update": team_update(trigger, done)}
