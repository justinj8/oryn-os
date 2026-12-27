"""One search box for the whole workspace: what the dashboard's command palette queries."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select, true

from oryn.api.deps import TenantContext, require_role
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Approval, ApprovalStatus, Run, Schedule, Workflow
from oryn.services.inputs import Plain
from oryn.services.run_search import run_matches, text_matches
from oryn.services.schedules import describe_schedule

router = APIRouter(prefix="/api", tags=["search"])


class SearchHit(BaseModel):
    kind: Literal["approval", "run", "agent", "workflow", "schedule"]
    id: str
    title: str
    subtitle: str
    href: str


@router.get("/search", response_model=list[SearchHit])
async def search(
    q: Annotated[str, Query(max_length=200), Plain] = "",
    limit: int = Query(5, ge=1, le=20, description="Maximum hits per kind"),
    ctx: TenantContext = Depends(require_role(Role.viewer)),
) -> list[SearchHit]:
    """Pending requests first (they need a person), then runs, agents, workflows and schedules. RLS scopes it all."""
    if not q.strip():
        return []
    hits: list[SearchHit] = []
    async with tenant_session(ctx.tenant_id) as s:
        approvals = await s.execute(
            select(Approval)
            .join(Run, Run.id == Approval.run_id)
            .where(
                Approval.status == ApprovalStatus.pending, or_(text_matches(Approval.description, q), run_matches(q))
            )
            .order_by(Approval.requested_at.desc())
            .limit(limit)
        )
        hits += [
            SearchHit(
                kind="approval",
                id=str(a.id),
                title=a.description,
                subtitle=f"Waiting for {a.min_role.value} approval",
                href=f"/approvals/{a.id}",
            )
            for a in approvals.scalars()
        ]
        runs = await s.execute(
            select(Run).where(run_matches(q), Run.kind != "practice").order_by(Run.started_at.desc()).limit(limit)
        )
        hits += [
            SearchHit(
                kind="run",
                id=str(r.id),
                title=r.title or "Untitled run",
                subtitle=r.status.value.replace("_", " ").capitalize(),
                href=f"/runs/{r.id}",
            )
            for r in runs.scalars()
        ]
        agents = await s.execute(select(Agent).where(text_matches(Agent.name, q)).order_by(Agent.name).limit(limit))
        hits += [
            SearchHit(
                kind="agent",
                id=str(a.id),
                title=a.name,
                subtitle=f"{a.role.value.capitalize()} agent",
                href=f"/agents/{a.id}",
            )
            for a in agents.scalars()
        ]
        workflows = await s.execute(
            select(Workflow)
            .where(text_matches(Workflow.name, q), Workflow.archived_at.is_(None))
            .order_by(Workflow.name)
            .limit(limit)
        )
        hits += [
            SearchHit(
                kind="workflow",
                id=str(w.id),
                title=w.name,
                subtitle=f"Runs on {w.trigger_event}" if w.enabled else "Turned off",
                href=f"/workflows/{w.id}",
            )
            for w in workflows.scalars()
        ]
        schedules = await s.execute(
            select(Schedule, func.coalesce(Workflow.enabled, true()))
            .outerjoin(Workflow, Workflow.id == Schedule.workflow_id)
            .where(text_matches(Schedule.name, q), Workflow.archived_at.is_(None))
            .order_by(Schedule.name)
            .limit(limit)
        )
        hits += [
            SearchHit(
                kind="schedule",
                id=str(t.id),
                title=t.name,
                subtitle="Paused" if not t.enabled else describe_schedule(t) if runs else "Its workflow is off",
                href=f"/schedules/{t.id}",
            )
            for t, runs in schedules.tuples()
        ]
    return hits
