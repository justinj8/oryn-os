"""Lessons: what people have taught an agent. Unlike facts, which an agent notes about customers and recalls
when they seem relevant, every lesson is in its instructions on every turn. Only people write them."""

import uuid

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.memory.embeddings import HashingEmbedder
from oryn.models import Memory, MemoryScope

MAX_LESSONS = 30
MAX_LESSON_CHARS = 500


def lessons_of(agent_key: str) -> Select[Memory]:
    """An agent's lessons, newest first."""
    return (
        select(Memory)
        .where(Memory.kind == "lesson", Memory.scope == MemoryScope.agent, Memory.subject_key == agent_key)
        .order_by(Memory.created_at.desc(), Memory.id)
    )


async def load_lessons(s: AsyncSession, agent_key: str) -> list[Memory]:
    return list((await s.execute(lessons_of(agent_key).limit(MAX_LESSONS))).scalars())


def make_lesson(
    tenant_id: uuid.UUID,
    agent_key: str,
    content: str,
    created_by: uuid.UUID | None,
    source_run_id: uuid.UUID | None = None,
) -> Memory:
    return Memory(
        tenant_id=tenant_id,
        scope=MemoryScope.agent,
        subject_key=agent_key,
        kind="lesson",
        content=content,
        embedding=HashingEmbedder().embed([content])[0],
        created_by=created_by,
        source_run_id=source_run_id,
    )


async def copy_lessons(s: AsyncSession, from_key: str, to_key: str) -> int:
    """A copy of an agent knows what the original was taught, and still says who taught it."""
    taught = await load_lessons(s, from_key)
    for m in taught:
        copy = make_lesson(m.tenant_id, to_key, m.content, m.created_by, m.source_run_id)
        copy.created_at = m.created_at  # so they keep their order
        s.add(copy)
    await s.flush()
    return len(taught)
