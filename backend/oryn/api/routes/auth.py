import asyncio
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from oryn.api.deps import TenantContext, current_user, tenant_ctx
from oryn.core import throttle
from oryn.core.db import system_session
from oryn.core.security import (
    DEVICE_DAYS,
    create_access_token,
    create_device_token,
    hash_password,
    read_device_token,
    verify_password,
)
from oryn.models import User

router = APIRouter(prefix="/api", tags=["auth"])
DEVICE_COOKIE = "oryn_device"
# Checked when nobody has the email, so an unknown one takes as long to refuse as a wrong password.
_NOBODY = hash_password(secrets.token_hex())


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
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid email or password")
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


@router.get("/health/tenant", tags=["system"])
async def whoami(ctx: TenantContext = Depends(tenant_ctx)) -> dict[str, str]:
    return {"tenant_id": str(ctx.tenant_id), "role": ctx.role.value, "via": ctx.via}
