"""Members, invites, API keys and the audit log."""

import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.api.deps import TenantContext, require_role
from oryn.core.audit import record_audit
from oryn.core.audit_words import describe
from oryn.core.db import tenant_session
from oryn.core.security import generate_api_key, generate_invite_token
from oryn.core.tenancy import Role, role_at_least
from oryn.models import (
    Agent,
    AgentTest,
    ApiKey,
    Approval,
    AuditLog,
    Connector,
    Invite,
    Membership,
    Run,
    Schedule,
    User,
    Workflow,
)

router = APIRouter(prefix="/api", tags=["admin"])
INVITE_LIFE = timedelta(days=7)


class MemberOut(BaseModel):
    user_id: str
    email: str
    name: str
    role: Role


class MemberPatch(BaseModel):
    role: Role


@router.get("/members", response_model=list[MemberOut])
async def list_members(ctx: TenantContext = Depends(require_role(Role.viewer))) -> list[MemberOut]:
    async with tenant_session(ctx.tenant_id) as s:
        rows = await s.execute(
            select(User, Membership.role).join(Membership, Membership.user_id == User.id).order_by(User.name)
        )
        return [MemberOut(user_id=str(u.id), email=u.email, name=u.name, role=r) for u, r in rows]


async def _member_in_reach(s: AsyncSession, ctx: TenantContext, user_id: uuid.UUID) -> Membership:
    """The person to change or remove. Nobody acts on themselves or on someone above them, so an owner can only be
    removed by another owner and a workspace always keeps one."""
    if user_id == ctx.user_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You can't change or remove yourself. Ask another owner.")
    # Both rows are locked and read again: of two owners removing each other at once, only the first succeeds.
    rows = await s.execute(
        select(Membership)
        .where(Membership.user_id.in_([user_id, ctx.user_id]))
        .order_by(Membership.id)
        .with_for_update()
    )
    found = {m.user_id: m for m in rows.scalars()}
    me = found.get(ctx.user_id) if ctx.user_id else None
    if me is None or not role_at_least(me.role, Role.admin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You're no longer an admin of this workspace.")
    member = found.get(user_id)
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This person isn't in the workspace any more.")
    _check_reach(me.role, member.role, f"Only an {member.role.value} can change or remove an {member.role.value}.")
    return member


def _check_reach(mine: Role, theirs: Role, why: str) -> None:
    if not role_at_least(mine, theirs):
        raise HTTPException(status.HTTP_403_FORBIDDEN, why)


async def _revoke_links_beyond(s: AsyncSession, ctx: TenantContext, user_id: uuid.UUID, role: Role | None) -> None:
    """Open invites this person made and, with this role (None once removed), no longer could."""
    q = select(Invite).where(Invite.created_by == user_id, *_open_invites())
    for inv in (await s.execute(q)).scalars():
        if role is None or not role_at_least(role, Role.admin) or not role_at_least(role, inv.role):
            inv.revoked_at = datetime.now(UTC)
            await record_audit(s, ctx, "invite.revoked", "invite", inv.id, before=_invite_facts(inv))


@router.patch("/members/{user_id}", response_model=MemberOut)
async def change_role(
    user_id: uuid.UUID, body: MemberPatch, ctx: TenantContext = Depends(require_role(Role.admin))
) -> MemberOut:
    async with tenant_session(ctx.tenant_id) as s:
        m = await _member_in_reach(s, ctx, user_id)
        _check_reach(ctx.role, body.role, "You can only give roles up to your own.")
        before, m.role = m.role, body.role
        user = await s.get(User, user_id)
        assert user
        if before != body.role:
            await _revoke_links_beyond(s, ctx, user_id, body.role)
            await record_audit(
                s, ctx, "member.role_changed", "user", user_id, {"role": before.value}, {"role": body.role.value}
            )
        return MemberOut(user_id=str(user.id), email=user.email, name=user.name, role=body.role)


@router.delete("/members/{user_id}", status_code=204)
async def remove_member(user_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.admin))) -> Response:
    """They lose this workspace at once. Their account, and any other workspace they're in, stays as it is."""
    async with tenant_session(ctx.tenant_id) as s:
        m = await _member_in_reach(s, ctx, user_id)
        await _revoke_links_beyond(s, ctx, user_id, None)
        await record_audit(s, ctx, "member.removed", "user", user_id, before={"role": m.role.value})
        await s.delete(m)
    return Response(status_code=204)


class InviteIn(BaseModel):
    # Plain pattern on purpose: demo tenants use reserved .test domains that EmailStr rejects.
    email: str = Field(pattern=r"^[^@\s,;<>]+@[^@\s,;<>.]+(\.[^@\s,;<>.]+)+$", max_length=320)
    role: Role


class InviteOut(BaseModel):
    id: str
    email: str
    role: Role
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


class InviteCreated(InviteOut):
    path: str  # the page the link opens, on whatever address the app is served from; shown this once


def _open_invites() -> tuple:
    return (Invite.accepted_at.is_(None), Invite.revoked_at.is_(None))


def _invite_facts(inv: Invite) -> dict[str, str]:
    return {"email": inv.email, "role": inv.role.value}


@router.get("/invites", response_model=list[InviteOut])
async def list_invites(ctx: TenantContext = Depends(require_role(Role.admin))) -> list[InviteOut]:
    """Links nobody has used yet, newest first."""
    async with tenant_session(ctx.tenant_id) as s:
        rows = await s.execute(
            select(Invite, User.name)
            .outerjoin(User, User.id == Invite.created_by)
            .where(*_open_invites())
            .order_by(Invite.created_at.desc(), Invite.id)
        )
        return [
            InviteOut(
                id=str(i.id),
                email=i.email,
                role=i.role,
                invited_by=by,
                created_at=i.created_at,
                expires_at=i.expires_at,
            )
            for i, by in rows
        ]


@router.post("/invites", response_model=InviteCreated, status_code=201)
async def create_invite(body: InviteIn, ctx: TenantContext = Depends(require_role(Role.admin))) -> InviteCreated:
    """Makes a one-time link for this person. Nothing sends it: whoever makes it passes it on. Nobody becomes a
    member until the invited person opens it and proves who they are."""
    _check_reach(ctx.role, body.role, "You can only invite people up to your own role.")
    email = body.email.lower()
    token, token_hash = generate_invite_token()
    async with tenant_session(ctx.tenant_id) as s:
        member = select(User.id).join(Membership, Membership.user_id == User.id).where(User.email == email)
        if (await s.execute(member)).first():
            raise HTTPException(status.HTTP_409_CONFLICT, f"{email} is already in this workspace.")
        for old in (await s.execute(select(Invite).where(Invite.email == email, *_open_invites()))).scalars():
            _check_reach(
                ctx.role, old.role, f"There's already an open invite for {email} that only an owner can replace."
            )
            old.revoked_at = datetime.now(UTC)
        inv = Invite(
            tenant_id=ctx.tenant_id,
            email=email,
            role=body.role,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + INVITE_LIFE,
            created_by=ctx.user_id,
        )
        s.add(inv)
        await s.flush()
        await s.refresh(inv)
        await record_audit(s, ctx, "invite.created", "invite", inv.id, after=_invite_facts(inv))
        me = await s.get(User, ctx.user_id)
        return InviteCreated(
            id=str(inv.id),
            email=email,
            role=inv.role,
            invited_by=me.name if me else None,
            created_at=inv.created_at,
            expires_at=inv.expires_at,
            path=f"/invite/{token}",
        )


@router.delete("/invites/{invite_id}", status_code=204)
async def revoke_invite(invite_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.admin))) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        inv = await s.get(Invite, invite_id, with_for_update=True)
        if inv is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "invite not found")
        _check_reach(ctx.role, inv.role, "Only an owner can revoke an owner's invite.")
        if inv.accepted_at:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{inv.email} has already joined. Remove them instead.")
        if not inv.revoked_at:
            inv.revoked_at = datetime.now(UTC)
            await record_audit(s, ctx, "invite.revoked", "invite", inv.id, before=_invite_facts(inv))
    return Response(status_code=204)


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ApiKeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    key: str


def _key_out(k: ApiKey) -> dict:
    return {
        "id": str(k.id),
        "name": k.name,
        "prefix": k.prefix,
        "created_at": k.created_at,
        "last_used_at": k.last_used_at,
        "revoked_at": k.revoked_at,
    }


@router.get("/api-keys", response_model=list[ApiKeyOut])
async def list_keys(ctx: TenantContext = Depends(require_role(Role.owner))) -> list[dict]:
    async with tenant_session(ctx.tenant_id) as s:
        keys = (await s.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))).scalars().all()
        return [_key_out(k) for k in keys]


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201)
async def create_key(body: ApiKeyIn, ctx: TenantContext = Depends(require_role(Role.owner))) -> dict:
    full, prefix, key_hash = generate_api_key()
    async with tenant_session(ctx.tenant_id) as s:
        k = ApiKey(tenant_id=ctx.tenant_id, name=body.name, prefix=prefix, key_hash=key_hash, created_by=ctx.user_id)
        s.add(k)
        await s.flush()
        await s.refresh(k)
        await record_audit(s, ctx, "api_key.created", "api_key", k.id, after={"name": body.name})
        return {**_key_out(k), "key": full}


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_key(key_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.owner))) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        k = await s.get(ApiKey, key_id)
        if not k:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "api key not found")
        k.revoked_at = datetime.now(UTC)
        await record_audit(s, ctx, "api_key.revoked", "api_key", k.id)
    return Response(status_code=204)


class AuditAbout(StrEnum):
    people = "people"
    approvals = "approvals"
    agents = "agents"
    workflows = "workflows"
    runs = "runs"
    connections = "connections"


_ABOUT = {
    AuditAbout.people: ("member", "invite", "password"),
    AuditAbout.approvals: ("approval", "customer"),
    AuditAbout.agents: ("agent", "agent_test", "memory"),
    AuditAbout.workflows: ("workflow", "schedule", "calendar"),
    AuditAbout.runs: ("run",),
    AuditAbout.connections: ("api_key", "mcp", "connector"),
}
# Where to find what the thing an entry is about is called.
_NAMES: dict[str, Any] = {
    "agent": Agent.name,
    "agent_test": AgentTest.name,
    "api_key": ApiKey.name,
    "approval": Approval.description,
    "connector": Connector.name,
    "run": Run.title,
    "schedule": Schedule.name,
    "user": User.name,
    "workflow": Workflow.name,
}


class AuditOut(BaseModel):
    id: str
    who: str
    what: str  # completes the sentence that starts with ``who``
    action: str
    actor_user_id: str | None
    actor_api_key_id: str | None
    target_type: str
    target_id: str | None
    before: dict | None
    after: dict | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditOut]
    next_cursor: str | None


def _after_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    at, _, last = cursor.partition("_")
    try:
        return datetime.fromisoformat(at), uuid.UUID(last)
    except ValueError as e:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "cursor must be a next_cursor from an earlier page"
        ) from e


@router.get("/audit", response_model=AuditPage)
async def list_audit(
    about: AuditAbout | None = None,
    who: uuid.UUID | None = Query(None, description="A person's id or an API key's"),
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    ctx: TenantContext = Depends(require_role(Role.admin)),
) -> AuditPage:
    """Who did what, newest first."""
    q = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit + 1)
    if about:
        q = q.where(or_(*(AuditLog.action.startswith(f"{thing}.", autoescape=True) for thing in _ABOUT[about])))
    if who:
        q = q.where(or_(AuditLog.actor_user_id == who, AuditLog.actor_api_key_id == who))
    if cursor:
        q = q.where(tuple_(AuditLog.created_at, AuditLog.id) < _after_cursor(cursor))
    async with tenant_session(ctx.tenant_id) as s:
        found = list((await s.execute(q)).scalars())
        rows = found[:limit]
        wanted: dict[str, set[uuid.UUID]] = {}
        for a in rows:
            for kind, id_ in ((a.target_type, a.target_id), ("user", a.actor_user_id), ("api_key", a.actor_api_key_id)):
                if id_ and kind in _NAMES:
                    wanted.setdefault(kind, set()).add(id_)
        names: dict[uuid.UUID | None, str] = {}
        for kind, ids in wanted.items():
            name = _NAMES[kind]
            for id_, called in await s.execute(select(name.class_.id, name).where(name.class_.id.in_(ids))):
                names[id_] = called
    return AuditPage(
        items=[
            AuditOut(
                id=str(a.id),
                who=_actor(a, names),
                what=describe(a.action, names.get(a.target_id), a.before, a.after),
                action=a.action,
                actor_user_id=str(a.actor_user_id) if a.actor_user_id else None,
                actor_api_key_id=str(a.actor_api_key_id) if a.actor_api_key_id else None,
                target_type=a.target_type,
                target_id=str(a.target_id) if a.target_id else None,
                before=a.before,
                after=a.after,
                created_at=a.created_at,
            )
            for a in rows
        ],
        next_cursor=f"{rows[-1].created_at.isoformat()}_{rows[-1].id}" if len(found) > limit else None,
    )


def _actor(a: AuditLog, names: dict[uuid.UUID | None, str]) -> str:
    if a.actor_user_id:
        return names.get(a.actor_user_id, "Someone")
    if a.actor_api_key_id:
        return f"{names.get(a.actor_api_key_id, 'Unknown')} (API key)"
    return "Another system"
