import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from temporalio.client import Client

from oryn.api.deps import TenantContext, require_role
from oryn.api.routes.runs import ApprovalOut, approvals_out
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Approval, ApprovalStatus, Run
from oryn.orchestration.client import temporal_client
from oryn.services.approvals import DecisionError, decide
from oryn.services.inputs import Plain

router = APIRouter(prefix="/api", tags=["approvals"])


class DecisionIn(BaseModel):
    approved: bool
    comment: str | None = Field(None, max_length=2000)
    # Per request kind (see services/approvals.py): approve-with-edits, an answer, or a chosen option.
    edited_args: dict[str, Any] | None = None
    answer: str | None = Field(None, max_length=5000)
    choice: str | None = Field(None, max_length=100)


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(
    status: ApprovalStatus | None = None,
    limit: int = Query(100, ge=1),
    ctx: TenantContext = Depends(require_role(Role.viewer)),
) -> list[ApprovalOut]:
    q = (
        select(Approval, Run)
        .join(Run, Run.id == Approval.run_id)
        .order_by(Approval.requested_at.desc(), Approval.id.desc())
        .limit(min(limit, 500))
    )
    if status:
        q = q.where(Approval.status == status)
    async with tenant_session(ctx.tenant_id) as s:
        return await approvals_out(s, ctx, [(a, run) for a, run in await s.execute(q)])


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
async def get_approval(approval_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))) -> ApprovalOut:
    """One request, whatever became of it, so a link to a decided one can say who decided."""
    return await _one(ctx, approval_id)


async def _one(ctx: TenantContext, approval_id: uuid.UUID) -> ApprovalOut:
    q = select(Approval, Run).join(Run, Run.id == Approval.run_id).where(Approval.id == approval_id)
    async with tenant_session(ctx.tenant_id) as s:
        row = (await s.execute(q)).first()
        if row is None:
            raise HTTPException(404, "approval not found")
        return (await approvals_out(s, ctx, [(row[0], row[1])]))[0]


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalOut)
async def decide_route(
    approval_id: uuid.UUID,
    body: Annotated[DecisionIn, Plain],
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> ApprovalOut:
    try:
        await decide(
            client,
            ctx,
            approval_id,
            body.approved,
            body.comment,
            edited_args=body.edited_args,
            answer=body.answer,
            choice=body.choice,
        )
    except DecisionError as e:
        raise HTTPException(e.status_code, e.detail) from e
    return await _one(ctx, approval_id)
