"""Pausing and resuming agents over the API: who may, what everyone sees, and that it's on the record."""

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Span, SpanKind
from tests.factories import auth_headers, make_member, make_membership, make_tenant, make_user


@pytest.fixture
async def operator(tenant) -> dict:
    user = await make_user("priya@acme.test", name="Priya Shah")
    await make_membership(tenant, user, Role.operator)
    return auth_headers(user, tenant)


async def _sales(tenant):
    async with owner_session() as s:
        return (await s.execute(select(Agent).where(Agent.tenant_id == tenant.id, Agent.key == "sales"))).scalar_one()


async def _audit(client, tenant) -> list[str]:
    admin = auth_headers(await make_member(tenant, Role.admin, email="audit@acme.test"), tenant)
    items = (await client.get("/api/audit", headers=admin)).json()["items"]
    return [i["what"] for i in items][::-1]


async def test_an_operator_pauses_and_resumes_an_agent(api, tenant, operator, run_row) -> None:
    a = await _sales(tenant)
    r = await api.post(f"/api/agents/{a.id}/pause", headers=operator, json={"reason": " Wrong prices "})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["paused_at"] and (got["paused_by"], got["paused_reason"]) == ("Priya Shah", "Wrong prices")
    assert got["enabled"]  # paused isn't off
    assert got["updated_at"] == a.updated_at.isoformat().replace("+00:00", "Z")  # nobody changed its settings
    more = [api.post(f"/api/agents/{a.id}/pause", headers=operator, json={"reason": "Else"}) for _ in range(3)]
    for again in await asyncio.gather(*more):
        assert again.json() == got  # it was already paused: who did it, and why, stay as they were

    async with owner_session() as s:
        now = datetime.now(UTC)
        wait = Span(tenant_id=tenant.id, run_id=run_row, agent_id=a.id, kind=SpanKind.wait, name="w", started_at=now)
        s.add(wait)
    seen = {x["key"]: x for x in (await api.get("/api/agents", headers=operator)).json()}
    assert seen["sales"]["paused_reason"] == "Wrong prices" and seen["sales"]["waiting_runs"] == 1
    assert seen["support"]["paused_at"] is None and seen["support"]["waiting_runs"] == 0

    r = await api.post(f"/api/agents/{a.id}/resume", headers=operator)
    assert r.status_code == 200 and r.json()["paused_at"] is None and r.json()["paused_reason"] == ""
    assert (await api.post(f"/api/agents/{a.id}/resume", headers=operator)).status_code == 200
    assert await _audit(api, tenant) == ["paused Sales: “Wrong prices”", "resumed Sales"]


async def test_who_may_pause(api, tenant, operator) -> None:
    a = await _sales(tenant)
    viewer = auth_headers(await make_member(tenant, Role.viewer), tenant)
    other = await make_tenant("other")
    stranger = auth_headers(await make_member(other, Role.owner), other)
    for headers, code in ((viewer, 403), (stranger, 404)):
        assert (await api.post(f"/api/agents/{a.id}/pause", headers=headers, json={})).status_code == code
        assert (await api.post(f"/api/agents/{a.id}/resume", headers=headers)).status_code == code
    assert (await _sales(tenant)).paused_at is None
    long = await api.post(f"/api/agents/{a.id}/pause", headers=operator, json={"reason": "x" * 301})
    assert long.status_code == 422


async def test_an_admin_pauses_and_resumes_everyone(api, tenant, operator) -> None:
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    a = await _sales(tenant)
    await api.post(f"/api/agents/{a.id}/pause", headers=operator, json={"reason": "Wrong prices"})
    assert (await api.post("/api/agents/pause", headers=operator, json={})).status_code == 403
    r = await api.post("/api/agents/pause", headers=admin, json={"reason": "Something is off"})
    assert r.status_code == 200 and all(x["paused_at"] for x in r.json())
    reasons = {x["key"]: x["paused_reason"] for x in (await api.get("/api/agents", headers=admin)).json()}
    assert reasons["sales"] == "Wrong prices" and reasons["support"] == "Something is off"
    r = await api.post("/api/agents/resume", headers=admin)
    assert len(r.json()) == len(reasons)
    assert not any(x["paused_at"] for x in (await api.get("/api/agents", headers=admin)).json())
