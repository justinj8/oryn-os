import fnmatch
import uuid
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from temporalio.client import Client

from oryn.agents.drafting import AgentDraftResult, draft_agent
from oryn.agents.templates import TEMPLATES
from oryn.api.deps import TenantContext, require_role
from oryn.core.audit import record_audit
from oryn.core.config import get_settings
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.llm.catalog import CATALOG, PROVIDER_LABEL, PROVIDER_SETTING, UnknownModel, require
from oryn.models import (
    Agent,
    AgentKey,
    AgentRole,
    AgentVersion,
    Autonomy,
    Memory,
    MemoryScope,
    Run,
    RunStatus,
    User,
    agent_key_from,
)
from oryn.orchestration.client import get_task_queue, temporal_client
from oryn.services import agents as svc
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
    updated_at: datetime

    @classmethod
    def of(cls, a: Agent) -> "AgentOut":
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
            updated_at=a.updated_at,
        )


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    key: AgentKey | None = None  # made from the name when left out
    role: AgentRole  # what it's built on
    description: str = Field("", max_length=300)
    note: str = Field("", max_length=200)  # for the history: "From the Collections template", …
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
        return [AgentOut.of(a) for a in (await s.execute(select(Agent).order_by(Agent.name))).scalars()]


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
        return AgentOut.of(a)


@router.post("/agents", response_model=AgentOut, status_code=201)
async def create_agent(body: AgentIn, ctx: TenantContext = Depends(require_role(Role.admin))) -> AgentOut:
    async with tenant_session(ctx.tenant_id) as s:
        taken = set((await s.execute(select(Agent.key))).scalars())
        key = body.key or agent_key_from(body.name, taken)
        if key in taken:
            raise HTTPException(status.HTTP_409_CONFLICT, f"there's already an agent called '{key}'")
        a = Agent(
            tenant_id=ctx.tenant_id,
            **body.model_dump(exclude={"model", "key", "note"}),
            key=key,
            model=body.model or get_settings().default_model,
            enabled=True,
        )
        s.add(a)
        await s.flush()
        await s.refresh(a)
        await svc.record_version(s, a, ctx.user_id, body.note or "Created")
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
        return AgentOut.of(a)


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
        await s.execute(delete(Memory).where(Memory.scope == MemoryScope.agent, Memory.subject_key == f"agent:{a.key}"))
        await s.delete(a)
        await record_audit(s, ctx, "agent.deleted", "agent", agent_id, before={"name": a.name, "key": a.key})
    return Response(status_code=204)


async def _agent(s, agent_id: uuid.UUID) -> Agent:
    a = await s.get(Agent, agent_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
    return a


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
            (
                await s.execute(
                    select(AgentVersion, User.name)
                    .outerjoin(User, User.id == AgentVersion.created_by)
                    .where(AgentVersion.agent_id == agent_id)
                    .order_by(AgentVersion.version)
                )
            )
            .tuples()
            .all()
        )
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
        return AgentOut.of(a)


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
            description=t.description,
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
    q = select(Memory).order_by(Memory.created_at.desc()).limit(min(limit, 500))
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
    from datetime import UTC, datetime

    from oryn.orchestration.models import RunInput
    from oryn.orchestration.run_workflow import OrynRunWorkflow
    from oryn.workflows.dsl import AgentStep, Trigger, WorkflowDefinition

    run_id = uuid.uuid4()
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        if not a.enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{a.name} is turned off; turn it on to try it")
        definition = WorkflowDefinition(
            name=f"Practice: {a.name}",
            trigger=Trigger(event="practice"),
            steps=[AgentStep(id="practice", role=a.key, goal=body.goal)],
        )
        s.add(
            Run(
                id=run_id,
                tenant_id=ctx.tenant_id,
                kind=svc.PRACTICE,
                title=f"Practice: {a.name}",
                temporal_workflow_id=f"{ctx.tenant_id}:practice:{run_id}",
                status=RunStatus.running,
                started_by_user_id=ctx.user_id,
                started_at=datetime.now(UTC),
            )
        )
        await record_audit(s, ctx, "agent.practiced", "agent", a.id, after={"goal": body.goal[:200]})
    await client.start_workflow(
        OrynRunWorkflow.run,
        RunInput(
            tenant_id=ctx.tenant_id,
            run_id=run_id,
            definition=definition,
            trigger=body.details,
            started_by_user_id=ctx.user_id,
            practice=True,
        ),
        id=f"{ctx.tenant_id}:practice:{run_id}",
        task_queue=get_task_queue(),
    )
    return PracticeOut(run_id=run_id)
