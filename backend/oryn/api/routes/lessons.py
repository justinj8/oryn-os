"""Teaching an agent: notes from people that are in its instructions from its next turn on."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.api.deps import TenantContext, require_role
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role, role_at_least
from oryn.memory.embeddings import HashingEmbedder
from oryn.memory.lessons import MAX_LESSON_CHARS, MAX_LESSONS, lessons_of, load_lessons, make_lesson
from oryn.models import Agent, Memory, Run, User

router = APIRouter(prefix="/api/agents/{agent_id}/lessons", tags=["agents"])


class LessonPatch(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_LESSON_CHARS)

    @field_validator("content")
    @classmethod
    def _one_line(cls, v: str) -> str:
        """A lesson is one line of the agent's instructions."""
        v = " ".join(v.split())
        if not v:
            raise ValueError("write what it should remember")
        return v


class LessonIn(LessonPatch):
    source_run_id: uuid.UUID | None = None


class LessonOut(BaseModel):
    id: uuid.UUID
    content: str
    created_by_name: str | None  # None when it came through an API key, or the person has left
    created_at: datetime
    source_run_id: uuid.UUID | None
    can_change: bool  # whether the person asking may reword or remove it


async def _agent(s: AsyncSession, agent_id: uuid.UUID) -> Agent:
    a = await s.get(Agent, agent_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
    return a


def _may_change(m: Memory, ctx: TenantContext) -> bool:
    """An admin, or whoever taught it."""
    if role_at_least(ctx.role, Role.admin):
        return True
    return role_at_least(ctx.role, Role.operator) and ctx.user_id is not None and m.created_by == ctx.user_id


async def _lesson(s: AsyncSession, a: Agent, lesson_id: uuid.UUID, ctx: TenantContext) -> Memory:
    """The lesson, if this person may change it."""
    m = (await s.execute(lessons_of(a.key).where(Memory.id == lesson_id))).scalar_one_or_none()
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "lesson not found")
    if not _may_change(m, ctx):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only an admin or the person who taught it can change this")
    return m


async def _out(s: AsyncSession, ctx: TenantContext, lessons: list[Memory]) -> list[LessonOut]:
    ids = {m.created_by for m in lessons if m.created_by}
    names = {i: n for i, n in await s.execute(select(User.id, User.name).where(User.id.in_(ids)))} if ids else {}
    return [
        LessonOut(
            id=m.id,
            content=m.content,
            created_by_name=names.get(m.created_by) if m.created_by else None,
            created_at=m.created_at,
            source_run_id=m.source_run_id,
            can_change=_may_change(m, ctx),
        )
        for m in lessons
    ]


@router.get("", response_model=list[LessonOut])
async def list_lessons(agent_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[LessonOut]:
    async with tenant_session(ctx.tenant_id) as s:
        return await _out(s, ctx, await load_lessons(s, (await _agent(s, agent_id)).key))


@router.post("", response_model=LessonOut, status_code=201)
async def teach(
    agent_id: uuid.UUID, body: LessonIn, ctx: TenantContext = Depends(require_role(Role.operator))
) -> LessonOut:
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        if body.source_run_id and await s.get(Run, body.source_run_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
        known = (await s.execute(lessons_of(a.key).where(Memory.content == body.content))).scalars().first()
        if known:  # sent twice: it already knows
            return (await _out(s, ctx, [known]))[0]
        count = await s.scalar(select(func.count()).select_from(lessons_of(a.key).subquery()))
        if (count or 0) >= MAX_LESSONS:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{a.name} already has {MAX_LESSONS} lessons, the most it can keep in mind. "
                "Remove or combine some first.",
            )
        m = make_lesson(ctx.tenant_id, a.key, body.content, ctx.user_id, body.source_run_id)
        s.add(m)
        await s.flush()
        await s.refresh(m)
        await record_audit(s, ctx, "agent.taught", "agent", a.id, after={"lesson": m.content})
        return (await _out(s, ctx, [m]))[0]


@router.patch("/{lesson_id}", response_model=LessonOut)
async def reword(
    agent_id: uuid.UUID,
    lesson_id: uuid.UUID,
    body: LessonPatch,
    ctx: TenantContext = Depends(require_role(Role.operator)),
) -> LessonOut:
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        m = await _lesson(s, a, lesson_id, ctx)
        before = m.content
        m.content = body.content
        m.embedding = HashingEmbedder().embed([body.content])[0]
        await s.flush()
        await record_audit(
            s, ctx, "agent.lesson_changed", "agent", a.id, before={"lesson": before}, after={"lesson": m.content}
        )
        return (await _out(s, ctx, [m]))[0]


@router.delete("/{lesson_id}", status_code=204)
async def unteach(
    agent_id: uuid.UUID, lesson_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.operator))
) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        m = await _lesson(s, a, lesson_id, ctx)
        await s.delete(m)
        await record_audit(s, ctx, "agent.lesson_removed", "agent", a.id, before={"lesson": m.content})
    return Response(status_code=204)
