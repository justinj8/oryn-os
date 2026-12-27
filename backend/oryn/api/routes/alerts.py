"""A person's own emails about waiting requests, per workspace. What is sent and when: ``services/alerts.py``."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import select

from oryn.api.deps import TenantContext, tenant_ctx
from oryn.core.config import get_settings
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role, role_at_least
from oryn.models import Membership, Tenant, User
from oryn.observability.bus import get_event_bus
from oryn.services.alerts import Wants, send_test, wants

router = APIRouter(prefix="/api/me/alerts", tags=["alerts"])

TEST_AGAIN_S = 10


class AlertsOut(BaseModel):
    requests: Wants
    email: str  # where they go
    email_on: bool  # a mail server is set up
    can_decide: bool  # a viewer has nothing to be told about


class AlertsIn(BaseModel):
    requests: Wants


class TestEmailOut(BaseModel):
    sent_to: str
    problem: str | None = None  # why it didn't go, in words


def _person(ctx: TenantContext = Depends(tenant_ctx)) -> TenantContext:
    if ctx.user_id is None:
        raise HTTPException(403, "These are a person's own settings, so sign in as one.")
    return ctx


async def _mine(ctx: TenantContext, change: Wants | None = None) -> AlertsOut:
    async with tenant_session(ctx.tenant_id) as s:
        q = select(Membership, User.email).join(User, User.id == Membership.user_id).where(User.id == ctx.user_id)
        m, email = (await s.execute(q)).one()
        if change:
            m.alerts = {**(m.alerts or {}), "requests": change.value}
        return AlertsOut(
            requests=wants(m.alerts),
            email=email,
            email_on=bool(get_settings().smtp_url),
            can_decide=role_at_least(m.role, Role.operator),
        )


@router.get("", response_model=AlertsOut)
async def read(ctx: TenantContext = Depends(_person)) -> AlertsOut:
    return await _mine(ctx)


@router.patch("", response_model=AlertsOut)
async def change(body: AlertsIn, ctx: TenantContext = Depends(_person)) -> AlertsOut:
    return await _mine(ctx, body.requests)


@router.post("/test", response_model=TestEmailOut)
async def test(ctx: TenantContext = Depends(_person)) -> TestEmailOut:
    """Sends the person one email, now, and says how that went: a mail server's refusal is an answer, not an error."""
    try:
        fresh = await get_event_bus().redis.set(f"oryn:alert-test:{ctx.user_id}", 1, nx=True, ex=TEST_AGAIN_S)
    except RedisError:
        fresh = True
    if not fresh:
        raise HTTPException(429, "You just sent one. Wait a few seconds, then try again.")
    async with tenant_session(ctx.tenant_id) as s:
        email = (await s.execute(select(User.email).where(User.id == ctx.user_id))).scalar_one()
        workspace = (await s.execute(select(Tenant.name).where(Tenant.id == ctx.tenant_id))).scalar_one()
    return TestEmailOut(sent_to=email, problem=await send_test(email, workspace, get_settings()))
