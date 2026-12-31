"""Who may decide a request. One rule, used to enforce it and to explain it before anyone clicks.

A person can't sign off on something they set in motion, so whoever started a run can't approve its actions, its
approval steps or more budget for it. They can still help it along: answering its question, choosing what happens to a
failed step and replying to a waiting customer approve nothing. If nobody else in the workspace could decide, the person
may approve their own (otherwise it could only expire), and the audit log records that they did."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.core.tenancy import Role, role_at_least
from oryn.models import Approval, Membership, RequestKind, Run

SIGN_OFFS = frozenset({RequestKind.action, RequestKind.gate, RequestKind.budget})


def is_own_sign_off(kind: RequestKind, started_by: uuid.UUID | None, user_id: uuid.UUID | None) -> bool:
    return kind in SIGN_OFFS and user_id is not None and started_by == user_id


async def deciders(s: AsyncSession) -> dict[uuid.UUID, Role]:
    """Everyone in the workspace and their role, for ``blocked_reason`` (read once per list)."""
    return {u: r for u, r in await s.execute(select(Membership.user_id, Membership.role))}


def blocked_reason(
    a: Approval, run: Run | None, *, user_id: uuid.UUID | None, role: Role, people: dict[uuid.UUID, Role]
) -> str | None:
    """Why this person can't decide this request, or None if they can."""
    if not role_at_least(role, a.min_role):
        return f"this approval requires role {a.min_role.value} or higher"
    if not is_own_sign_off(RequestKind(a.kind), run.started_by_user_id if run else None, user_id):
        return None
    if any(role_at_least(r, a.min_role) for u, r in people.items() if u != user_id):
        return "you started this run, so someone else must approve it"
    return None
