import asyncio
import secrets
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from oryn.api.deps import TenantContext, current_user, issue_stream_ticket, tenant_ctx
from oryn.core import throttle
from oryn.core.audit import record_audit
from oryn.core.db import system_session, tenant_session
from oryn.core.security import (
    DEVICE_DAYS,
    create_access_token,
    create_device_token,
    hash_invite_token,
    hash_password,
    read_device_token,
    verify_password,
)
from oryn.core.tenancy import Role
from oryn.models import Invite, Membership, User

router = APIRouter(prefix="/api", tags=["auth"])
DEVICE_COOKIE = "oryn_device"
# Checked when nobody has the email, so an unknown one takes as long to refuse as a wrong password.
_NOBODY = hash_password(secrets.token_hex())
MIN_PASSWORD, MAX_PASSWORD = 10, 200
NewPassword = Annotated[str, StringConstraints(min_length=MIN_PASSWORD, max_length=MAX_PASSWORD)]


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=1000)


class UserOut(BaseModel):
    id: str
    email: str
    name: str


class MembershipOut(BaseModel):
    tenant_id: str
    slug: str
    name: str
    role: str


class SessionOut(BaseModel):
    access_token: str
    user: UserOut
    memberships: list[MembershipOut]


async def _memberships(user: User) -> list[MembershipOut]:
    async with system_session() as s:
        rows = (await s.execute(text("select * from user_memberships(:u)"), {"u": user.id})).mappings()
        return [
            MembershipOut(tenant_id=str(r["tenant_id"]), slug=r["slug"], name=r["name"], role=r["role"]) for r in rows
        ]


def _user_out(u: User) -> UserOut:
    return UserOut(id=str(u.id), email=u.email, name=u.name)


async def check_password(request: Request, response: Response, email: str, password: str) -> User:
    """Whose email and password these are, or 401 (429 after too many tries). Every place that takes a password uses
    this, so none of them is a way around the limits."""
    email = email.strip().lower()
    device = read_device_token(request.cookies.get(DEVICE_COOKIE), email)
    try:
        counted = await throttle.begin(email, request.client.host if request.client else "unknown", device)
    except throttle.TooManyTries as e:
        minutes = -(-e.retry_after_s // 60)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many tries. Wait {minutes} minute{'s' if minutes != 1 else ''}, then try again.",
            headers={"Retry-After": str(e.retry_after_s)},
        ) from e
    async with system_session() as s:
        user = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
    # In a thread: hashing takes long enough to hold up every other request.
    right = await asyncio.to_thread(verify_password, password, user.password_hash if user else _NOBODY)
    if not user or not right:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "That email and password don't match. Check them and try again."
        )
    await throttle.succeeded(counted)
    if not device:
        remember_browser(request, response, email)
    return user


def remember_browser(request: Request, response: Response, email: str) -> None:
    response.set_cookie(
        DEVICE_COOKIE,
        create_device_token(email),
        max_age=DEVICE_DAYS * 86400,
        path="/api/auth",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )


@router.post("/auth/login", response_model=SessionOut)
async def login(body: LoginIn, request: Request, response: Response) -> SessionOut:
    user = await check_password(request, response, body.email, body.password)
    return SessionOut(
        access_token=create_access_token(user.id), user=_user_out(user), memberships=await _memberships(user)
    )


@router.get("/auth/me", response_model=SessionOut)
async def me(user: User = Depends(current_user)) -> SessionOut:
    return SessionOut(access_token="", user=_user_out(user), memberships=await _memberships(user))


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=1000)
    new_password: NewPassword


class PasswordOut(BaseModel):
    access_token: str


@router.post("/auth/password", response_model=PasswordOut)
async def change_password(
    body: PasswordIn, request: Request, response: Response, user: User = Depends(current_user)
) -> PasswordOut:
    """Ends every other sign-in. The new token keeps this one going."""
    try:
        await check_password(request, response, user.email, body.current_password)
    except HTTPException as e:
        if e.status_code != status.HTTP_401_UNAUTHORIZED:
            raise
        # Not a 401: that would tell the app the person's session is over.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That isn't your current password.") from e
    if body.new_password == body.current_password:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose a password that's different from your current one."
        )
    new_hash = await asyncio.to_thread(hash_password, body.new_password)
    at = datetime.now(UTC)
    async with system_session() as s:
        changed = await s.execute(
            update(User)
            .where(User.id == user.id, User.password_hash == user.password_hash)
            .values(password_hash=new_hash, password_changed_at=at)
            .returning(User.id)
        )
        if changed.first() is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "Your password was just changed somewhere else.")
    for m in await _memberships(user):
        ctx = TenantContext(uuid.UUID(m.tenant_id), user_id=user.id, role=Role(m.role), via="user")
        async with tenant_session(ctx.tenant_id) as s:
            await record_audit(s, ctx, "password.changed", "user", user.id)
    return PasswordOut(access_token=create_access_token(user.id, at))


class InviteToken(BaseModel):
    # In the body, never the address: addresses end up in access logs.
    token: str = Field(max_length=200)


class InviteView(BaseModel):
    workspace: str
    email: str
    role: Role
    expires_at: datetime
    has_account: bool  # sign in to accept, rather than choosing a password


class AcceptIn(InviteToken):
    password: str | None = Field(None, max_length=1000)
    name: str | None = Field(None, max_length=200)  # for a new account


class JoinedOut(SessionOut):
    tenant_id: str


def _check_usable(accepted_at: datetime | None, revoked_at: datetime | None, expires_at: datetime) -> None:
    why = None
    if accepted_at:
        why = "This invite has already been used. If you used it, sign in."
    elif revoked_at:
        why = "This invite was withdrawn. Ask for a new one."
    elif expires_at <= datetime.now(UTC):
        why = "This invite has expired. Ask for a new one."
    if why:
        raise HTTPException(status.HTTP_410_GONE, why)


async def _find_invite(token: str) -> tuple[uuid.UUID, uuid.UUID, InviteView]:
    async with system_session() as s:
        q = text("select * from resolve_invite(:h)")
        row = (await s.execute(q, {"h": hash_invite_token(token)})).mappings().first()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "This invite link isn't valid. Ask for a new one.")
        _check_usable(row["accepted_at"], row["revoked_at"], row["expires_at"])
        known = (await s.execute(select(User.id).where(User.email == row["email"]))).first() is not None
    view = InviteView(
        workspace=row["tenant_name"],
        email=row["email"],
        role=row["role"],
        expires_at=row["expires_at"],
        has_account=known,
    )
    return row["id"], row["tenant_id"], view


@router.post("/auth/invites/open", response_model=InviteView)
async def open_invite(body: InviteToken) -> InviteView:
    """What the link is for, before deciding to accept."""
    return (await _find_invite(body.token))[2]


@router.post("/auth/invites/accept", response_model=JoinedOut)
async def accept_invite(
    body: AcceptIn, request: Request, response: Response, authorization: str | None = Header(default=None)
) -> JoinedOut:
    """Joins the workspace and signs in. Someone with an account proves it's theirs (their password, or being signed
    in already) and it is left as it is; someone new chooses a name and a password."""
    invite_id, tenant_id, invite = await _find_invite(body.token)
    user: User | None = None
    new_hash = ""
    if not body.password:
        user = await current_user(authorization)
        if user.email != invite.email:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"This invite is for {invite.email}, and you're signed in as {user.email}. "
                "Sign out, then open the link again.",
            )
    elif invite.has_account:
        user = await check_password(request, response, invite.email, body.password)
    else:
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Enter your name.")
        if not MIN_PASSWORD <= len(body.password) <= MAX_PASSWORD:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"Use a password of at least {MIN_PASSWORD} characters."
            )
        new_hash = await asyncio.to_thread(hash_password, body.password)
    async with tenant_session(tenant_id) as s:
        # Locked and checked again: a link works once, however many times it is sent at the same moment.
        inv = await s.get(Invite, invite_id, with_for_update=True)
        if inv is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "This invite link isn't valid. Ask for a new one.")
        _check_usable(inv.accepted_at, inv.revoked_at, inv.expires_at)
        if user is None:
            user = User(email=invite.email, name=name, password_hash=new_hash)
            s.add(user)
            try:
                await s.flush()
            except IntegrityError as e:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "This email has an account now. Open the link again and sign in."
                ) from e
        inv.accepted_at, inv.accepted_by = datetime.now(UTC), user.id
        if (await s.execute(select(Membership.id).where(Membership.user_id == user.id))).first() is None:
            s.add(Membership(tenant_id=tenant_id, user_id=user.id, role=inv.role))
            ctx = TenantContext(tenant_id, user_id=user.id, role=inv.role, via="user")
            await record_audit(s, ctx, "member.joined", "user", user.id, after={"role": inv.role.value})
    return JoinedOut(
        access_token=create_access_token(user.id),
        user=_user_out(user),
        memberships=await _memberships(user),
        tenant_id=str(tenant_id),
    )


class TicketOut(BaseModel):
    ticket: str


@router.post("/events/ticket", response_model=TicketOut)
async def events_ticket(ctx: TenantContext = Depends(tenant_ctx)) -> TicketOut:
    """Opens ``GET /api/events/stream?ticket=…`` once, within a minute."""
    if ctx.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Live events are for people who are signed in, not API keys.")
    return TicketOut(ticket=await issue_stream_ticket(ctx))


@router.get("/health/tenant", tags=["system"])
async def whoami(ctx: TenantContext = Depends(tenant_ctx)) -> dict[str, str]:
    return {"tenant_id": str(ctx.tenant_id), "role": ctx.role.value, "via": ctx.via}
