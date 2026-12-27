import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from temporalio.client import Client

from oryn.api.deps import TenantContext, require_role
from oryn.api.routes.runs import ApprovalOut, approvals_out
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Approval, ApprovalStatus, Run
from oryn.orchestration.client import temporal_client
from oryn.services.approvals import DecisionError, decide
from oryn.services.replies import NO_CUSTOMER, reply_to_customer
from oryn.services.waiting_chat import WaitingChat, chat_of, waiting_chat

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
    q = select(Approval, Run).join(Run, Run.id == Approval.run_id).limit(min(limit, 500))
    if status == ApprovalStatus.pending:  # the longest waiting first, so a long list never leaves those out
        q = q.order_by(Approval.requested_at, Approval.id)
    else:
        q = q.order_by(Approval.requested_at.desc(), Approval.id.desc())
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
    body: DecisionIn,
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


# ------------------------------------------------------------------ a customer waiting for a person
class ReplyIn(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    # Made by the page once per reply, so pressing send twice, or again after a lost connection, sends it once.
    message_id: str = Field(min_length=1, max_length=100)


@router.get("/approvals/{approval_id}/conversation", response_model=WaitingChat)
async def conversation(
    approval_id: uuid.UUID,
    before: uuid.UUID | None = Query(None, description="The first message you have, to get the ones before it"),
    limit: int = Query(50, ge=1, le=200),
    ctx: TenantContext = Depends(require_role(Role.viewer)),
) -> WaitingChat:
    async with tenant_session(ctx.tenant_id) as s:
        found = await chat_of(s, approval_id)
        if found is None:
            raise HTTPException(http.HTTP_404_NOT_FOUND, NO_CUSTOMER)
        return await waiting_chat(s, *found, before, limit)


@router.post("/approvals/{approval_id}/reply", status_code=http.HTTP_204_NO_CONTENT)
async def reply(
    approval_id: uuid.UUID,
    body: ReplyIn,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> None:
    """Answer a waiting customer, on the channel they used. The chat stays with people until the request is decided."""
    try:
        await reply_to_customer(client, ctx, approval_id, body.text, body.message_id)
    except DecisionError as e:
        raise HTTPException(e.status_code, e.detail) from e
