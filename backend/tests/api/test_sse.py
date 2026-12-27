import asyncio

import pytest
from redis.asyncio import Redis

from oryn.api.deps import stream_tenant
from oryn.api.routes.events import stream_events
from oryn.core.security import create_access_token
from oryn.core.tenancy import Role
from oryn.observability.bus import LiveEvent, get_event_bus
from tests.factories import auth_headers, make_api_key, make_member, make_membership, make_tenant


@pytest.fixture(autouse=True)
async def _no_leftover_tickets():
    await get_event_bus().redis.flushdb()


class _Req:
    async def is_disconnected(self) -> bool:
        return False


async def test_sse_streams_tenant_events() -> None:
    t = await make_tenant("acme")
    gen = stream_events(get_event_bus(), t.id, _Req())
    # The stream says it is listening at once, and nothing published after that is missed.
    assert (await asyncio.wait_for(anext(gen), 5))["event"] == "ready"
    await get_event_bus().publish(LiveEvent(type="run.updated", tenant_id=t.id, run_id=None, data={"n": 1}))
    item = await asyncio.wait_for(anext(gen), 5)
    assert item["event"] == "run.updated" and '"n": 1' in item["data"]
    await gen.aclose()


async def _ticket(client, tenant, user) -> str:
    r = await client.post("/api/events/ticket", headers=auth_headers(user, tenant))
    assert r.status_code == 200, r.text
    return r.json()["ticket"]


async def test_a_ticket_opens_the_stream_of_its_own_workspace_once(client) -> None:
    a, b = await make_tenant("alpha"), await make_tenant("beta")
    u = await make_member(a, Role.viewer)
    await make_membership(b, u, Role.viewer)
    ticket = await _ticket(client, a, u)
    assert await stream_tenant(ticket) == a.id
    r = await client.get("/api/events/stream", params={"ticket": ticket, "tenant_id": str(b.id)})
    assert r.status_code == 401


async def test_sse_rejects_foreign_tenant(client) -> None:
    a, b = await make_tenant("alpha"), await make_tenant("beta")
    u = await make_member(a, Role.viewer)
    r = await client.post("/api/events/ticket", headers=auth_headers(u, b))
    assert r.status_code == 403
    assert (await client.post("/api/events/ticket")).status_code == 401
    _, key = await make_api_key(a)
    assert (await client.post("/api/events/ticket", headers=key)).status_code == 403


async def test_sse_rejects_bad_token(client) -> None:
    a = await make_tenant("alpha")
    u = await make_member(a, Role.viewer)
    assert (await client.get("/api/events/stream", params={"ticket": "nope"})).status_code == 401
    # A sign-in token in the address used to work. It ended up in access logs, so it no longer does.
    signed_in = {"tenant_id": str(a.id), "token": create_access_token(u.id)}
    assert (await client.get("/api/events/stream", params=signed_in)).status_code == 422


async def test_a_ticket_is_no_use_after_a_minute_or_once_the_person_is_removed(client) -> None:
    t = await make_tenant("alpha")
    owner, u = await make_member(t, Role.owner), await make_member(t, Role.viewer)
    ticket = await _ticket(client, t, u)
    (key,) = [k async for k in get_event_bus().redis.scan_iter("oryn:ticket:*")]
    assert ticket not in key and 0 < await get_event_bus().redis.ttl(key) <= 60
    assert (await client.delete(f"/api/members/{u.id}", headers=auth_headers(owner, t))).status_code == 204
    assert (await client.get("/api/events/stream", params={"ticket": ticket})).status_code == 403


async def test_no_live_updates_while_redis_is_down_but_a_plain_answer(client, monkeypatch) -> None:
    t = await make_tenant("alpha")
    u = await make_member(t, Role.viewer)
    monkeypatch.setattr("oryn.api.deps._redis", lambda: Redis.from_url("redis://localhost:1/0"))
    r = await client.post("/api/events/ticket", headers=auth_headers(u, t))
    assert r.status_code == 503 and "Live updates" in r.json()["detail"]
