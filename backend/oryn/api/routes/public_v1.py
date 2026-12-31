"""Public, API-key authenticated agent API: talk to any agent from your own systems."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select, tuple_
from temporalio.client import Client

from oryn.api.deps import TenantContext, require_role, tenant_ctx
from oryn.api.routes.runs import RunOut
from oryn.api.talk import talk
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Conversation, Run, SbMessage
from oryn.orchestration.client import temporal_client
from oryn.orchestration.conversation_workflow import AgentReply, UserMessage
from oryn.services.handovers import authors

router = APIRouter(prefix="/v1", tags=["public api"])


class InvokeIn(BaseModel):
    input: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    session_id: str | None = Field(None, min_length=1, max_length=100)  # leave out to start a new conversation
    message_id: str | None = Field(None, max_length=100)  # send the same one again to retry without asking twice


class InvokeOut(AgentReply):
    session_id: str
    run_id: uuid.UUID


@router.post("/agents/{agent_id}/invoke", response_model=InvokeOut)
async def invoke(
    agent_id: uuid.UUID,
    body: InvokeIn,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> InvokeOut:
    async with tenant_session(ctx.tenant_id) as s:
        agent = (
            await s.execute(select(Agent).where(Agent.id == agent_id, Agent.enabled.is_(True)))
        ).scalar_one_or_none()
    if agent is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
    session_id = body.session_id or uuid.uuid4().hex
    reply, run_id = await talk(
        client,
        ctx,
        "api",
        f"{agent_id}:{session_id}",
        UserMessage(text=body.input, message_id=body.message_id or uuid.uuid4().hex),
        agent_key=agent.key,
        session_id=session_id,
    )
    return InvokeOut(**reply.model_dump(), session_id=session_id, run_id=run_id)


class MessageOut(BaseModel):
    id: uuid.UUID
    direction: Literal["in", "out"]  # in: what you sent; out: what the agent, or a person, said
    from_person: bool = False  # someone from the team wrote it, not the agent
    text: str
    sent_at: datetime


class SessionMessagesOut(BaseModel):
    session_id: str
    agent_id: uuid.UUID
    run_id: uuid.UUID | None
    status: str  # "open", or "needs_human" while a person has the conversation
    messages: list[MessageOut]


@router.get("/sessions/{session_id}/messages", response_model=SessionMessagesOut)
async def session_messages(
    session_id: str = Path(max_length=100),
    agent_id: uuid.UUID | None = Query(None, description="Only needed if you used this session id with several agents"),
    after: uuid.UUID | None = Query(None, description="The id of the last message you have"),
    limit: int = Query(50, ge=1, le=200),
    ctx: TenantContext = Depends(tenant_ctx),
) -> SessionMessagesOut:
    """What was said in a session, oldest first. Replies that come later, such as after a person approves something,
    appear here."""
    async with tenant_session(ctx.tenant_id) as s:
        q = select(Conversation).where(Conversation.channel == "api")
        if agent_id:
            q = q.where(Conversation.external_id == f"{agent_id}:{session_id}")
        else:  # stored as "<agent id>:<session id>", and an id is 36 characters
            q = q.where(func.substr(Conversation.external_id, 38) == session_id)
        found = list((await s.execute(q.limit(2))).scalars())
        if not found:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "session not found")
        if len(found) > 1:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "You used this session id with more than one agent. Add ?agent_id= to choose one.",
            )
        (conv,) = found
        said = select(SbMessage).where(SbMessage.conversation_id == conv.id)
        if after:
            last = (await s.execute(said.where(SbMessage.id == after))).scalar_one_or_none()
            if last is None:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "after must be a message in this session")
            said = said.where(tuple_(SbMessage.sent_at, SbMessage.id) > (last.sent_at, last.id))
        messages = (await s.execute(said.order_by(SbMessage.sent_at, SbMessage.id).limit(limit))).scalars().all()
        people = await authors(s, messages)
        return SessionMessagesOut(
            session_id=session_id,
            agent_id=uuid.UUID(conv.external_id[:36]),
            run_id=conv.run_id,
            status=conv.status,
            messages=[
                MessageOut(id=m.id, direction=m.direction, from_person=m.id in people, text=m.body, sent_at=m.sent_at)
                for m in messages
            ],
        )


@router.get("/runs/{run_id}", response_model=RunOut)
async def get_run(run_id: uuid.UUID, ctx: TenantContext = Depends(tenant_ctx)) -> RunOut:
    async with tenant_session(ctx.tenant_id) as s:
        run = await s.get(Run, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return RunOut.of(run)
