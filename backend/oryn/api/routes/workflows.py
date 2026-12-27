import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func, select, update

from oryn.api.deps import TenantContext, require_role
from oryn.builder.check import CheckResult, Finding, check_definition, definition_errors
from oryn.builder.diff import Change, diff_definitions
from oryn.builder.drafts import draft_workflow
from oryn.builder.examples import EXAMPLES
from oryn.builder.grammar import DraftResult
from oryn.builder.preview import PreviewResult, Sample, preview_paths
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Event, Run, Schedule, User, Workflow, WorkflowVersion
from oryn.orchestration.client import LazyClient, get_task_queue, lazy_temporal_client
from oryn.orchestration.templates import TEAM_TEMPLATES, TEMPLATES
from oryn.services import rehearsals
from oryn.services.inputs import Plain
from oryn.services.schedules import ensure_default_schedule, follow_workflow, sync, tenant_timezone
from oryn.workflows.dsl import WorkflowDefinition

router = APIRouter(prefix="/api/workflows", tags=["workflows"])
MAX_EXAMPLE = 50_000  # characters, as JSON


class DraftIn(BaseModel):
    text: str = Field(max_length=4000)
    workflow_id: uuid.UUID | None = None  # when drafting a new version of an existing workflow


class DraftOut(DraftResult):
    findings: list[Finding] = []
    explanation: list[str] = []  # the draft read back in plain sentences


class CheckIn(BaseModel):
    definition: dict[str, Any]
    workflow_id: uuid.UUID | None = None


class PreviewIn(BaseModel):
    definition: dict[str, Any]
    limit: int = Field(50, ge=1, le=200)


class RehearseSavedIn(BaseModel):
    example: dict[str, Any]  # what came in
    if_asked: rehearsals.Answer = "approve"  # what people say to everything they'd have been asked

    @field_validator("example")
    @classmethod
    def _short_enough(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v)) > MAX_EXAMPLE:
            raise ValueError("this example is too long; keep it under 50,000 characters")
        return v


class RehearseIn(RehearseSavedIn):
    definition: dict[str, Any]
    workflow_id: uuid.UUID | None = None  # when these are unsaved changes to a workflow


class RehearseExampleIn(BaseModel):
    definition: dict[str, Any]


class RehearsalStarted(BaseModel):
    run_id: uuid.UUID


class RollbackIn(BaseModel):
    version: int = Field(ge=1)


class VersionDetail(BaseModel):
    version: int
    created_at: datetime
    source_text: str | None
    definition: dict[str, Any]


class DiffOut(BaseModel):
    from_version: int
    to_version: int
    changes: list[Change]


class DefinitionIn(BaseModel):
    definition: dict[str, Any]
    source_text: str | None = None


class WorkflowPatch(BaseModel):
    enabled: bool | None = None
    archived: bool | None = None


class ReadyMessage(BaseModel):
    """A message a step can send as it is. ``{{first_name}}`` and the like are filled in when it's sent."""

    template: str
    subject: str
    body: str
    for_team: bool  # written to people in the workspace, not to a customer


class WorkflowOut(BaseModel):
    id: uuid.UUID
    name: str
    trigger_event: str
    enabled: bool
    current_version: int | None
    runs_total: int = 0
    updated_at: datetime
    archived_at: datetime | None = None


class VersionOut(BaseModel):
    id: uuid.UUID
    version: int
    created_at: datetime
    source_text: str | None


class WorkflowDetail(WorkflowOut):
    definition: dict[str, Any] | None
    source_text: str | None
    versions: list[VersionOut]


def _messages(e: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]


def _validated(body: DefinitionIn) -> WorkflowDefinition:
    try:
        d = WorkflowDefinition.model_validate(body.definition)
    except ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"errors": _messages(e)}) from e
    if errors := definition_errors(d):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, {"errors": errors})
    return d


async def _detail(s, wid: uuid.UUID) -> WorkflowDetail:
    wf = await s.get(Workflow, wid)
    if wf is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "workflow not found")
    await s.refresh(wf)  # pick up server-side updated_at after a write
    versions = (
        (
            await s.execute(
                select(WorkflowVersion)
                .where(WorkflowVersion.workflow_id == wid)
                .order_by(WorkflowVersion.version.desc())
            )
        )
        .scalars()
        .all()
    )
    current = next((v for v in versions if v.id == wf.current_version_id), None)
    mine = (Run.workflow_id == wid, Run.kind != "practice")
    runs = (await s.execute(select(func.count()).select_from(Run).where(*mine))).scalar_one()
    return WorkflowDetail(
        id=wf.id,
        name=wf.name,
        trigger_event=wf.trigger_event,
        enabled=wf.enabled,
        current_version=current.version if current else None,
        runs_total=runs,
        updated_at=wf.updated_at,
        archived_at=wf.archived_at,
        definition=current.definition if current else None,
        source_text=current.source_text if current else None,
        versions=[
            VersionOut(id=v.id, version=v.version, created_at=v.created_at, source_text=v.source_text) for v in versions
        ],
    )


@router.get("", response_model=list[WorkflowOut])
async def list_workflows(
    archived: bool = False, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> list[WorkflowOut]:
    """The workflows in use, or with ``archived`` the ones put away."""
    async with tenant_session(ctx.tenant_id) as s:
        counted = select(Run.workflow_id, func.count()).where(Run.kind != "practice").group_by(Run.workflow_id)
        runs = dict((await s.execute(counted)).all())
        rows = await s.execute(
            select(Workflow, WorkflowVersion.version)
            .outerjoin(WorkflowVersion, WorkflowVersion.id == Workflow.current_version_id)
            .where(Workflow.archived_at.is_not(None) if archived else Workflow.archived_at.is_(None))
            .order_by(Workflow.name)
        )
        return [
            WorkflowOut(
                id=w.id,
                name=w.name,
                trigger_event=w.trigger_event,
                enabled=w.enabled,
                current_version=v,
                runs_total=runs.get(w.id, 0),
                updated_at=w.updated_at,
                archived_at=w.archived_at,
            )
            for w, v in rows
        ]


@router.get("/examples", response_model=list[str])
async def examples(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[str]:
    return EXAMPLES


@router.get("/messages", response_model=list[ReadyMessage])
async def ready_messages(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[ReadyMessage]:
    """The ready-made messages a 'send an email or text' step can use."""
    return [
        ReadyMessage(template=name, subject=subject, body=body, for_team=name in TEAM_TEMPLATES)
        for name, (subject, body) in TEMPLATES.items()
    ]


@router.post("/draft", response_model=DraftOut)
async def draft(body: DraftIn, ctx: TenantContext = Depends(require_role(Role.admin))) -> DraftOut:
    async with tenant_session(ctx.tenant_id) as s:
        rows = await s.execute(select(Agent.key, Agent.name, Agent.description).order_by(Agent.name))
        agents = [(k, n, d) for k, n, d in rows]
        me = (await s.execute(select(User.email).where(User.id == ctx.user_id))).scalar_one_or_none()
    result = await draft_workflow(body.text, agents=agents, me=me)
    out = DraftOut(**result.model_dump())
    out.definition = result.definition
    if result.definition is not None and not result.errors:
        async with tenant_session(ctx.tenant_id) as s:
            tz = await tenant_timezone(s, ctx.tenant_id)
            checked = await check_definition(s, result.definition, body.workflow_id, tz)
        out.findings, out.explanation = checked.findings, checked.explanation
    return out


@router.post("/check", response_model=CheckResult)
async def check(body: CheckIn, ctx: TenantContext = Depends(require_role(Role.viewer))) -> CheckResult:
    """What would go wrong if this ran: blocking errors, and findings that are worth a look."""
    try:
        d = WorkflowDefinition.model_validate(body.definition)
    except ValidationError as e:
        return CheckResult(errors=_messages(e))
    async with tenant_session(ctx.tenant_id) as s:
        return await check_definition(s, d, body.workflow_id, await tenant_timezone(s, ctx.tenant_id))


@router.post("/preview", response_model=PreviewResult)
async def preview(body: PreviewIn, ctx: TenantContext = Depends(require_role(Role.viewer))) -> PreviewResult:
    """Which path the definition would take for recent real events. Starts nothing, writes nothing."""
    d = _validated(DefinitionIn(definition=body.definition))
    async with tenant_session(ctx.tenant_id) as s:
        events = (
            (
                await s.execute(
                    select(Event)
                    .where(Event.type == d.trigger.event)
                    .order_by(Event.received_at.desc())
                    .limit(body.limit)
                )
            )
            .scalars()
            .all()
        )
        runs: dict[uuid.UUID, Run] = {}
        if events:
            rows = await s.execute(
                select(Run).where(Run.trigger_event_id.in_([e.id for e in events])).order_by(Run.started_at.desc())
            )
            for run in rows.scalars():
                if run.trigger_event_id is not None:
                    runs.setdefault(run.trigger_event_id, run)  # the latest run of each event
    samples = [
        Sample(
            event_id=e.id,
            trigger=e.payload or {},
            blackboard=(runs[e.id].blackboard or {}) if e.id in runs else {},
            run_id=runs[e.id].id if e.id in runs else None,
        )
        for e in events
    ]
    return preview_paths(d, samples)


async def _rehearse(
    ctx: TenantContext,
    temporal: LazyClient,
    d: WorkflowDefinition,
    body: RehearseSavedIn,
    workflow_id: uuid.UUID | None,
) -> RehearsalStarted:
    async with tenant_session(ctx.tenant_id) as s:
        inp = rehearsals.begin(s, ctx.tenant_id, ctx.user_id, d, body.example, body.if_asked, workflow_id)
        about = {"name": d.name, "run_id": str(inp.run_id), "if_asked": body.if_asked}
        await record_audit(s, ctx, "workflow.rehearsed", "workflow", workflow_id, after=about)
    if not await rehearsals.start(temporal, inp, get_task_queue()):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The rehearsal couldn't start. Try again in a minute.")
    return RehearsalStarted(run_id=inp.run_id)


@router.post("/rehearse", response_model=RehearsalStarted, status_code=202)
async def rehearse(
    body: Annotated[RehearseIn, Plain],
    ctx: TenantContext = Depends(require_role(Role.admin)),
    temporal: LazyClient = Depends(lazy_temporal_client),
) -> RehearsalStarted:
    """Run a workflow that isn't saved yet on an example. It reads real data and decides for real, but sends, books,
    changes, remembers and counts nothing, and asks nobody."""
    d = _validated(DefinitionIn(definition=body.definition))
    if body.workflow_id:
        async with tenant_session(ctx.tenant_id) as s:
            await _workflow(s, body.workflow_id)
    return await _rehearse(ctx, temporal, d, body, body.workflow_id)


@router.post("/rehearse/example", response_model=rehearsals.ExampleOut)
async def rehearsal_example(
    body: Annotated[RehearseExampleIn, Plain], ctx: TenantContext = Depends(require_role(Role.admin))
) -> rehearsals.ExampleOut:
    """Something to rehearse this workflow on: an invented example, and recent real events to pick instead."""
    d = _validated(DefinitionIn(definition=body.definition))
    async with tenant_session(ctx.tenant_id) as s:
        return await rehearsals.example(s, ctx.tenant_id, d)


@router.get("/rehearsals/{run_id}", response_model=rehearsals.RehearsalOut)
async def rehearsal(
    run_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> rehearsals.RehearsalOut:
    """What each step did or would have done, so far if it's still running."""
    async with tenant_session(ctx.tenant_id) as s:
        found = await rehearsals.result(s, ctx.tenant_id, run_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rehearsal not found")
    return found


@router.get("/{workflow_id}", response_model=WorkflowDetail)
async def get_workflow(workflow_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))):
    async with tenant_session(ctx.tenant_id) as s:
        return await _detail(s, workflow_id)


@router.post("", response_model=WorkflowDetail, status_code=201)
async def create_workflow(
    body: DefinitionIn,
    ctx: TenantContext = Depends(require_role(Role.admin)),
    temporal: LazyClient = Depends(lazy_temporal_client),
):
    d = _validated(body)
    async with tenant_session(ctx.tenant_id) as s:
        wf = Workflow(tenant_id=ctx.tenant_id, name=d.name, trigger_event=d.trigger.event, enabled=True)
        s.add(wf)
        await s.flush()
        v = WorkflowVersion(
            tenant_id=ctx.tenant_id,
            workflow_id=wf.id,
            version=1,
            definition=d.model_dump(mode="json", by_alias=True),
            source_text=body.source_text,
            created_by=ctx.user_id,
        )
        s.add(v)
        await s.flush()
        wf.current_version_id = v.id
        await record_audit(s, ctx, "workflow.created", "workflow", wf.id, after={"name": d.name})
        await s.flush()
        sched = await ensure_default_schedule(s, ctx.tenant_id, wf)
        detail = await _detail(s, wf.id)
    if sched is not None:  # 'Every Monday …' now actually runs every Monday
        await sync(await temporal(), sched)
    return detail


async def _version(s, workflow_id: uuid.UUID, version: int) -> WorkflowVersion:
    v = (
        await s.execute(
            select(WorkflowVersion).where(
                WorkflowVersion.workflow_id == workflow_id, WorkflowVersion.version == version
            )
        )
    ).scalar_one_or_none()
    if v is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"version {version} not found")
    return v


async def _add_version(
    s, ctx: TenantContext, wf: Workflow, d: WorkflowDefinition, source_text: str | None, action: str, **audit
) -> list[Schedule]:
    """Append a version and make it current. History is never rewritten, even by a rollback.
    Returns the schedules that changed with it, to be synced once this is committed."""
    _in_use(wf)
    dumped = d.model_dump(mode="json", by_alias=True)
    current = await s.get(WorkflowVersion, wf.current_version_id) if wf.current_version_id else None
    if current is not None and WorkflowDefinition.model_validate(current.definition) == d:
        raise HTTPException(status.HTTP_409_CONFLICT, "no changes: this is already the current version")
    latest = (
        await s.execute(select(func.max(WorkflowVersion.version)).where(WorkflowVersion.workflow_id == wf.id))
    ).scalar_one() or 0
    v = WorkflowVersion(
        tenant_id=ctx.tenant_id,
        workflow_id=wf.id,
        version=latest + 1,
        definition=dumped,
        source_text=source_text,
        created_by=ctx.user_id,
    )
    s.add(v)
    await s.flush()
    previous_id, was_called = wf.current_version_id, wf.name
    wf.current_version_id, wf.name, wf.trigger_event = v.id, d.name, d.trigger.event
    await record_audit(s, ctx, action, "workflow", wf.id, after={"version": v.version, **audit})
    await s.flush()
    return await follow_workflow(s, ctx.tenant_id, wf, previous_id, was_called)


def _in_use(wf: Workflow) -> None:
    if wf.archived_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This workflow is archived. Bring it back first.")


async def _workflow(s, workflow_id: uuid.UUID) -> Workflow:
    wf = await s.get(Workflow, workflow_id)
    if wf is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "workflow not found")
    return wf


@router.post("/{workflow_id}/rehearse", response_model=RehearsalStarted, status_code=202)
async def rehearse_saved(
    workflow_id: uuid.UUID,
    body: Annotated[RehearseSavedIn, Plain],
    ctx: TenantContext = Depends(require_role(Role.admin)),
    temporal: LazyClient = Depends(lazy_temporal_client),
) -> RehearsalStarted:
    """The same for a saved workflow, on its current version. It doesn't have to be turned on."""
    async with tenant_session(ctx.tenant_id) as s:
        wf = await _workflow(s, workflow_id)
        if wf.archived_at is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{wf.name} is archived. Bring it back to rehearse it.")
        current = await s.get(WorkflowVersion, wf.current_version_id) if wf.current_version_id else None
        if current is None:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{wf.name} has no saved version to rehearse yet.")
        d = _validated(DefinitionIn(definition=current.definition))
    return await _rehearse(ctx, temporal, d, body, workflow_id)


@router.post("/{workflow_id}/versions", response_model=WorkflowDetail, status_code=201)
async def new_version(
    workflow_id: uuid.UUID,
    body: DefinitionIn,
    ctx: TenantContext = Depends(require_role(Role.admin)),
    temporal: LazyClient = Depends(lazy_temporal_client),
):
    d = _validated(body)
    async with tenant_session(ctx.tenant_id) as s:
        wf = await _workflow(s, workflow_id)
        schedules = await _add_version(s, ctx, wf, d, body.source_text, "workflow.versioned")
        detail = await _detail(s, wf.id)
    for sched in schedules:
        await sync(await temporal(), sched)
    return detail


@router.get("/{workflow_id}/versions/{version}", response_model=VersionDetail)
async def get_version(
    workflow_id: uuid.UUID, version: int, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> VersionDetail:
    async with tenant_session(ctx.tenant_id) as s:
        await _workflow(s, workflow_id)
        v = await _version(s, workflow_id, version)
        return VersionDetail(
            version=v.version, created_at=v.created_at, source_text=v.source_text, definition=v.definition
        )


@router.get("/{workflow_id}/diff", response_model=DiffOut)
async def diff(
    workflow_id: uuid.UUID,
    from_version: int | None = None,
    to_version: int | None = None,
    ctx: TenantContext = Depends(require_role(Role.viewer)),
) -> DiffOut:
    """What changed between two versions (by default, the previous one and the current one)."""
    async with tenant_session(ctx.tenant_id) as s:
        wf = await _workflow(s, workflow_id)
        current = await s.get(WorkflowVersion, wf.current_version_id) if wf.current_version_id else None
        to_v = await _version(s, workflow_id, to_version) if to_version else current
        if to_v is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "this workflow has no versions")
        from_number = from_version or max(1, to_v.version - 1)
        from_v = await _version(s, workflow_id, from_number)
        return DiffOut(
            from_version=from_v.version,
            to_version=to_v.version,
            changes=diff_definitions(from_v.definition, to_v.definition),
        )


@router.post("/{workflow_id}/rollback", response_model=WorkflowDetail, status_code=201)
async def rollback(
    workflow_id: uuid.UUID,
    body: RollbackIn,
    ctx: TenantContext = Depends(require_role(Role.admin)),
    temporal: LazyClient = Depends(lazy_temporal_client),
) -> WorkflowDetail:
    """Make an earlier version current again, as a new version. Runs in progress keep theirs."""
    async with tenant_session(ctx.tenant_id) as s:
        wf = await _workflow(s, workflow_id)
        old = await _version(s, workflow_id, body.version)
        d = WorkflowDefinition.model_validate(old.definition)
        schedules = await _add_version(
            s, ctx, wf, d, f"Rolled back to version {old.version}.", "workflow.rolled_back", restored=old.version
        )
        detail = await _detail(s, wf.id)
    for sched in schedules:
        await sync(await temporal(), sched)
    return detail


@router.patch("/{workflow_id}", response_model=WorkflowDetail)
async def update_workflow(
    workflow_id: uuid.UUID, body: WorkflowPatch, ctx: TenantContext = Depends(require_role(Role.admin))
):
    """Turn a workflow on or off, or put it away. Archiving turns it off; bringing it back leaves it off,
    so nothing starts until someone says so."""
    async with tenant_session(ctx.tenant_id) as s:
        wf = await _workflow(s, workflow_id)
        if body.archived is not None and body.archived != (wf.archived_at is not None):
            wf.archived_at = datetime.now(UTC) if body.archived else None
            wf.enabled = False
            action = "workflow.archived" if body.archived else "workflow.restored"
            await record_audit(s, ctx, action, "workflow", wf.id, after={"name": wf.name})
        if body.enabled is not None and body.enabled != wf.enabled:
            if body.enabled:
                _in_use(wf)
                # "Didn't run: its workflow is off" stops being true now, not at the next run.
                await s.execute(
                    update(Schedule)
                    .where(Schedule.workflow_id == wf.id, Schedule.last_outcome == "workflow_off")
                    .values(last_outcome=None)
                )
            wf.enabled = body.enabled
            before, after = {"enabled": not body.enabled}, {"enabled": body.enabled}
            await record_audit(s, ctx, "workflow.toggled", "workflow", wf.id, before, after)
        await s.flush()
        return await _detail(s, wf.id)
