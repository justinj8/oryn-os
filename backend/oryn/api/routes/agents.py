import fnmatch
import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client

from oryn.agents.drafting import AgentDraftResult, draft_agent
from oryn.agents.templates import TEMPLATES
from oryn.api.deps import TenantContext, require_role
from oryn.core.audit import record_audit
from oryn.core.config import get_settings
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.llm.catalog import CATALOG, PROVIDER_LABEL, PROVIDER_SETTING, UnknownModel, require
from oryn.memory.lessons import copy_lessons
from oryn.models import (
    Agent,
    AgentKey,
    AgentRole,
    AgentVersion,
    Autonomy,
    Memory,
    MemoryScope,
    User,
    agent_key_from,
)
from oryn.observability.bus import LiveEvent, get_event_bus
from oryn.orchestration.client import get_task_queue, temporal_client
from oryn.services import agents as svc
from oryn.services import pausing
from oryn.services.inputs import Plain
from oryn.tools.registry import default_registry

router = APIRouter(prefix="/api", tags=["agents"])


def _check_tools(patterns: list[str]) -> list[str]:
    names = [s.name for s in default_registry().all_specs() if not s.is_control]
    bad = [p for p in patterns if not any(fnmatch.fnmatchcase(n, p) for n in names)]
    if bad:
        raise ValueError(f"unknown tools: {', '.join(bad)}")
    return patterns


def _check_model(v: str | None) -> str | None:
    if v is None:
        return None
    try:
        return require(v).id
    except UnknownModel as e:
        raise ValueError(str(e)) from e


def _check_models(v: list[str] | None) -> list[str] | None:
    if v is None:
        return None
    if len(v) > 5:
        raise ValueError("at most 5 fallback models")
    return [m for m in dict.fromkeys(_check_model(x) or x for x in v)]


class AgentOut(BaseModel):
    id: uuid.UUID
    name: str
    key: str  # what workflows, schedules and hand-offs call it
    role: AgentRole  # what it's built on
    description: str = ""
    channels: list[str]
    model: str
    fallback_models: list[str] = []
    system_prompt: str
    allowed_tools: list[str]
    autonomy: Autonomy
    max_tokens_per_run: int
    max_cost_usd_per_run: Decimal
    enabled: bool
    # While it's paused its steps wait, and customers in a chat with it go to a person.
    paused_at: datetime | None = None
    paused_by: str | None = None  # their name
    paused_reason: str = ""
    waiting_runs: int = 0  # how many runs are waiting for it to be resumed
    updated_at: datetime

    @classmethod
    def of(cls, a: Agent, paused_by: str | None = None, waiting_runs: int = 0) -> "AgentOut":
        return cls(
            id=a.id,
            name=a.name,
            key=a.key,
            role=a.role,
            description=a.description or "",
            channels=a.channels or [],
            model=a.model,
            fallback_models=list(a.fallback_models or []),
            system_prompt=a.system_prompt,
            allowed_tools=a.allowed_tools or [],
            autonomy=a.autonomy,
            max_tokens_per_run=a.max_tokens_per_run,
            max_cost_usd_per_run=a.max_cost_usd_per_run,
            enabled=a.enabled,
            paused_at=a.paused_at,
            paused_by=paused_by,
            paused_reason=a.paused_reason or "",
            waiting_runs=waiting_runs,
            updated_at=a.updated_at,
        )


async def _agents_out(s: AsyncSession, agents: Sequence[Agent]) -> list[AgentOut]:
    who = {a.paused_by for a in agents if a.paused_by}
    names = dict((await s.execute(select(User.id, User.name).where(User.id.in_(who)))).tuples().all()) if who else {}
    waiting = await pausing.runs_waiting(s)
    return [AgentOut.of(a, names.get(a.paused_by) if a.paused_by else None, waiting.get(a.id, 0)) for a in agents]


async def _agent_out(s: AsyncSession, a: Agent) -> AgentOut:
    return (await _agents_out(s, [a]))[0]


class PauseIn(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300), Plain] = ""


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    key: AgentKey | None = None  # made from the name when left out
    role: AgentRole  # what it's built on
    description: str = Field("", max_length=300)
    note: str = Field("", max_length=200)  # for the history: "From the Collections template", …
    copied_from: uuid.UUID | None = None  # the agent this is a copy of: it starts with the same lessons
    channels: list[str] = []
    model: str | None = None
    fallback_models: list[str] = []
    system_prompt: str = ""
    allowed_tools: list[str] = []
    autonomy: Autonomy = Autonomy.act_with_approval
    max_tokens_per_run: int = Field(20000, ge=500, le=1_000_000)
    max_cost_usd_per_run: Decimal = Field(Decimal("0.50"), ge=0, le=100)

    @field_validator("allowed_tools")
    @classmethod
    def _tools(cls, v: list[str]) -> list[str]:
        return _check_tools(v)

    @field_validator("model")
    @classmethod
    def _model(cls, v: str | None) -> str | None:
        return _check_model(v)

    @field_validator("fallback_models")
    @classmethod
    def _fallbacks(cls, v: list[str] | None) -> list[str] | None:
        return _check_models(v)


class AgentPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=300)
    note: str = Field("", max_length=200)
    system_prompt: str | None = None
    allowed_tools: list[str] | None = None
    autonomy: Autonomy | None = None
    model: str | None = None
    fallback_models: list[str] | None = None
    max_tokens_per_run: int | None = Field(None, ge=500, le=1_000_000)
    max_cost_usd_per_run: Decimal | None = Field(None, ge=0, le=100)
    enabled: bool | None = None

    @field_validator("allowed_tools")
    @classmethod
    def _tools(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _check_tools(v)

    @field_validator("model")
    @classmethod
    def _model(cls, v: str | None) -> str | None:
        return _check_model(v)

    @field_validator("fallback_models")
    @classmethod
    def _fallbacks(cls, v: list[str] | None) -> list[str] | None:
        return _check_models(v)


class ModelOut(BaseModel):
    id: str
    provider: str
    provider_label: str
    label: str
    context_tokens: int
    input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal
    vision: bool
    open_weights: bool
    note: str
    # live: calls go to the provider · offline: the Replay model stands in (no key, or LLM_PROVIDER=replay)
    status: str
    setting: str  # what to set to make it live


class ToolOut(BaseModel):
    name: str
    description: str
    risk: str
    side_effect: bool
    connector: str | None


class MemoryOut(BaseModel):
    id: uuid.UUID
    scope: str
    subject_key: str
    content: str
    source_run_id: uuid.UUID | None
    created_at: datetime


class TemplateOut(BaseModel):
    id: str
    name: str
    role: AgentRole
    description: str
    allowed_tools: list[str]
    autonomy: Autonomy
    instructions: str
    example_goal: str


class DraftIn(BaseModel):
    text: str = Field(min_length=3, max_length=2000)


class PracticeIn(BaseModel):
    goal: str = Field(min_length=3, max_length=1000)
    details: dict = Field(default_factory=dict)  # what came in, as the trigger would carry it


class PracticeOut(BaseModel):
    run_id: uuid.UUID


class AgentVersionOut(BaseModel):
    version: int
    created_at: datetime
    created_by: str | None
    note: str
    changes: list[str]
    config: dict


@router.get("/agents", response_model=list[AgentOut])
async def list_agents(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[AgentOut]:
    async with tenant_session(ctx.tenant_id) as s:
        return await _agents_out(s, (await s.execute(select(Agent).order_by(Agent.name))).scalars().all())


@router.get("/agents/templates", response_model=list[TemplateOut])
async def agent_templates(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[TemplateOut]:
    return [
        TemplateOut(
            id=t.id,
            name=t.name,
            role=t.role,
            description=t.description,
            allowed_tools=list(t.allowed_tools),
            autonomy=t.autonomy,
            instructions=t.instructions,
            example_goal=t.example_goal,
        )
        for t in TEMPLATES
    ]


@router.post("/agents/draft", response_model=AgentDraftResult)
async def draft(body: DraftIn, ctx: TenantContext = Depends(require_role(Role.admin))) -> AgentDraftResult:
    """A starting point from plain words. Nothing is saved: a person reviews it first."""
    async with tenant_session(ctx.tenant_id) as s:
        taken = set((await s.execute(select(Agent.key))).scalars())
    return await draft_agent(body.text, taken)


@router.get("/agents/{agent_id}", response_model=AgentOut)
async def get_agent(agent_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))) -> AgentOut:
    async with tenant_session(ctx.tenant_id) as s:
        a = await s.get(Agent, agent_id)
        if a is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
        return await _agent_out(s, a)


@router.post("/agents", response_model=AgentOut, status_code=201)
async def create_agent(body: AgentIn, ctx: TenantContext = Depends(require_role(Role.admin))) -> AgentOut:
    async with tenant_session(ctx.tenant_id) as s:
        taken = set((await s.execute(select(Agent.key))).scalars())
        key = body.key or agent_key_from(body.name, taken)
        if key in taken:
            raise HTTPException(status.HTTP_409_CONFLICT, f"there's already an agent called '{key}'")
        a = Agent(
            tenant_id=ctx.tenant_id,
            **body.model_dump(exclude={"model", "key", "note", "copied_from"}),
            key=key,
            model=body.model or get_settings().default_model,
            enabled=True,
        )
        s.add(a)
        await s.flush()
        await s.refresh(a)
        await svc.record_version(s, a, ctx.user_id, body.note or "Created")
        if body.copied_from:
            await copy_lessons(s, (await _agent(s, body.copied_from)).key, a.key)
        after = {"name": a.name, "key": a.key, "role": a.role.value}
        await record_audit(s, ctx, "agent.created", "agent", a.id, after=after)
        return AgentOut.of(a)


@router.patch("/agents/{agent_id}", response_model=AgentOut)
async def update_agent(
    agent_id: uuid.UUID, body: AgentPatch, ctx: TenantContext = Depends(require_role(Role.admin))
) -> AgentOut:
    changes = body.model_dump(exclude_none=True, exclude={"note"})
    async with tenant_session(ctx.tenant_id) as s:
        a = await s.get(Agent, agent_id)
        if a is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
        before = {k: str(getattr(a, k)) for k in changes}
        for k, v in changes.items():
            setattr(a, k, v)
        await record_audit(s, ctx, "agent.updated", "agent", a.id, before, {k: str(v) for k, v in changes.items()})
        await s.flush()
        await s.refresh(a)
        await svc.record_version(s, a, ctx.user_id, body.note)
        return await _agent_out(s, a)


@router.delete("/agents/{agent_id}", status_code=204)
async def delete_agent(agent_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.admin))) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        if used := await svc.usage(s, a.key):
            names = ", ".join(u.name for u in used[:3]) + (" and more" if len(used) > 3 else "")
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "message": f"{a.name} is still used by {names}. Change those first, or turn it off instead.",
                    "used_by": [u.model_dump(mode="json") for u in used],
                },
            )
        # What it noted and what it was taught: a new agent with the same key starts from nothing.
        own = Memory.subject_key.in_([f"agent:{a.key}", a.key])
        await s.execute(delete(Memory).where(Memory.scope == MemoryScope.agent, own))
        await s.delete(a)
        await record_audit(s, ctx, "agent.deleted", "agent", agent_id, before={"name": a.name, "key": a.key})
    return Response(status_code=204)


async def _agent(s, agent_id: uuid.UUID) -> Agent:
    a = await s.get(Agent, agent_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
    return a


async def _changed(ctx: TenantContext, agents: Sequence[AgentOut]) -> None:
    for a in agents:
        data = {"agent_id": str(a.id), "paused": a.paused_at is not None}
        await get_event_bus().publish(LiveEvent(type="agent.updated", tenant_id=ctx.tenant_id, data=data))


@router.post("/agents/{agent_id}/pause", response_model=AgentOut)
async def pause_agent(
    agent_id: uuid.UUID, body: PauseIn, ctx: TenantContext = Depends(require_role(Role.operator))
) -> AgentOut:
    """Stop it before its next action. Its work waits, customers go to a person, and practice still works."""
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        await pausing.pause(s, ctx, a, body.reason)
        await s.flush()
        await s.refresh(a)
        out = await _agent_out(s, a)
    await _changed(ctx, [out])
    return out


@router.post("/agents/{agent_id}/resume", response_model=AgentOut)
async def resume_agent(
    agent_id: uuid.UUID,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> AgentOut:
    """What was waiting for it carries on by itself."""
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        await pausing.resume(s, ctx, a)
        await s.flush()
        await s.refresh(a)
        out = await _agent_out(s, a)
    await pausing.wake_up(client, ctx.tenant_id)
    await _changed(ctx, [out])
    return out


@router.post("/agents/pause", response_model=list[AgentOut])
async def pause_every_agent(body: PauseIn, ctx: TenantContext = Depends(require_role(Role.admin))) -> list[AgentOut]:
    async with tenant_session(ctx.tenant_id) as s:
        agents = (await s.execute(select(Agent).where(Agent.enabled.is_(True)).order_by(Agent.name))).scalars().all()
        for a in agents:
            await pausing.pause(s, ctx, a, body.reason)
        await s.flush()
        for a in agents:
            await s.refresh(a)
        out = await _agents_out(s, agents)
    await _changed(ctx, out)
    return out


@router.post("/agents/resume", response_model=list[AgentOut])
async def resume_every_agent(
    ctx: TenantContext = Depends(require_role(Role.admin)), client: Client = Depends(temporal_client)
) -> list[AgentOut]:
    async with tenant_session(ctx.tenant_id) as s:
        paused = select(Agent).where(Agent.paused_at.is_not(None)).order_by(Agent.name)
        agents = (await s.execute(paused)).scalars().all()
        for a in agents:
            await pausing.resume(s, ctx, a)
        await s.flush()
        for a in agents:
            await s.refresh(a)
        out = await _agents_out(s, agents)
    await pausing.wake_up(client, ctx.tenant_id)
    await _changed(ctx, out)
    return out


@router.get("/agents/{agent_id}/usage", response_model=list[svc.AgentUsage])
async def agent_usage(
    agent_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> list[svc.AgentUsage]:
    async with tenant_session(ctx.tenant_id) as s:
        return await svc.usage(s, (await _agent(s, agent_id)).key)


@router.get("/agents/{agent_id}/stats", response_model=svc.AgentStats)
async def agent_stats(
    agent_id: uuid.UUID, days: int = 30, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> svc.AgentStats:
    async with tenant_session(ctx.tenant_id) as s:
        return await svc.stats(s, await _agent(s, agent_id), max(1, min(days, 365)))


@router.get("/agents/{agent_id}/versions", response_model=list[AgentVersionOut])
async def agent_versions(
    agent_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> list[AgentVersionOut]:
    async with tenant_session(ctx.tenant_id) as s:
        await _agent(s, agent_id)
        rows = (
            await s.execute(
                select(AgentVersion, User.name)
                .outerjoin(User, User.id == AgentVersion.created_by)
                .where(AgentVersion.agent_id == agent_id)
                .order_by(AgentVersion.version)
            )
        ).all()
    out, before = [], None
    for v, who in rows:
        out.append(
            AgentVersionOut(
                version=v.version,
                created_at=v.created_at,
                created_by=who,
                note=v.note,
                changes=svc.describe_changes(before, v.config),
                config=v.config,
            )
        )
        before = v.config
    return out[::-1]


@router.post("/agents/{agent_id}/versions/{version}/restore", response_model=AgentOut)
async def restore_version(
    agent_id: uuid.UUID, version: int, ctx: TenantContext = Depends(require_role(Role.admin))
) -> AgentOut:
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        v = (
            await s.execute(select(AgentVersion).where(AgentVersion.agent_id == a.id, AgentVersion.version == version))
        ).scalar_one_or_none()
        if v is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
        try:
            restored = AgentPatch.model_validate(v.config)
        except ValueError as e:  # a tool or model it used no longer exists
            raise HTTPException(status.HTTP_409_CONFLICT, f"version {version} can't be restored: {e}") from e
        for k, val in restored.model_dump(exclude_none=True, exclude={"note"}).items():
            setattr(a, k, val)
        await s.flush()
        await s.refresh(a)
        if await svc.record_version(s, a, ctx.user_id, f"Restored version {version}") is None:
            raise HTTPException(status.HTTP_409_CONFLICT, f"it's already the same as version {version}")
        await record_audit(s, ctx, "agent.restored", "agent", a.id, after={"version": version})
        return await _agent_out(s, a)


@router.get("/models", response_model=list[ModelOut])
async def list_models(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[ModelOut]:
    """Every model agents can run on, and whether calls to it are live or simulated right now."""
    settings = get_settings()
    live = settings.effective_llm_provider == "live"
    return [
        ModelOut(
            id=m.id,
            provider=m.provider,
            provider_label=PROVIDER_LABEL[m.provider],
            label=m.label,
            context_tokens=m.context_tokens,
            input_usd_per_mtok=m.input_usd,
            output_usd_per_mtok=m.output_usd,
            vision=m.vision,
            open_weights=m.open_weights,
            note=m.note,
            status="live" if live and settings.provider_configured(m.provider) else "offline",
            setting=PROVIDER_SETTING[m.provider],
        )
        for m in CATALOG
    ]


@router.get("/tools", response_model=list[ToolOut])
async def list_tools(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[ToolOut]:
    return [
        ToolOut(
            name=t.name,
            description=t.description.partition("\n")[0],  # the rest is how-to for the model
            risk=t.risk.value,
            side_effect=t.side_effect,
            connector=t.connector.value if t.connector else None,
        )
        for t in default_registry().all_specs()
        if not t.is_control
    ]


@router.get("/memories", response_model=list[MemoryOut])
async def list_memories(
    subject_key: str | None = None, limit: int = 200, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> list[MemoryOut]:
    # What agents noted; what people taught them is on the agent (routes/lessons.py).
    q = select(Memory).where(Memory.kind == "fact").order_by(Memory.created_at.desc()).limit(min(limit, 500))
    if subject_key:
        q = q.where(Memory.subject_key == subject_key)
    async with tenant_session(ctx.tenant_id) as s:
        return [
            MemoryOut(
                id=m.id,
                scope=m.scope.value,
                subject_key=m.subject_key,
                content=m.content,
                source_run_id=m.source_run_id,
                created_at=m.created_at,
            )
            for m in (await s.execute(q)).scalars()
        ]


@router.delete("/memories/{memory_id}", status_code=204)
async def delete_memory(memory_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.admin))) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        gone = (await s.execute(delete(Memory).where(Memory.id == memory_id).returning(Memory.content))).first()
        if not gone:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "memory not found")
        await record_audit(s, ctx, "memory.deleted", "memory", memory_id, before={"content": gone[0]})
    return Response(status_code=204)


@router.post("/agents/{agent_id}/practice", response_model=PracticeOut, status_code=202)
async def practice(
    agent_id: uuid.UUID,
    body: PracticeIn,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> PracticeOut:
    """Run the agent once on a goal. It reads real data; anything it would change is only simulated."""
    from oryn.services import agent_tests

    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        if not a.enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{a.name} is turned off; turn it on to try it")
        inp = agent_tests.practice_run(
            s, a, goal=body.goal, details=body.details, title=f"Practice: {a.name}", user_id=ctx.user_id
        )
        await record_audit(s, ctx, "agent.practiced", "agent", a.id, after={"goal": body.goal[:200]})
    await agent_tests.start(client, [inp], get_task_queue())
    return PracticeOut(run_id=inp.run_id)
