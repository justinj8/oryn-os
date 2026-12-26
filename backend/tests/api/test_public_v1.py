import asyncio
import uuid

import pytest
from sqlalchemy import select
from temporalio.service import RPCError, RPCStatusCode

from oryn.api import talk as talk_module
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentRole, Span
from oryn.services import conversations
from tests.factories import auth_headers, make_api_key, make_member, make_tenant
from tests.orchestration.wf_helpers import worker


async def _key(api, tenant) -> str:
    o = await make_member(tenant, Role.owner)
    return (await api.post("/api/api-keys", headers=auth_headers(o, tenant), json={"name": "sdk"})).json()["key"]


async def _agent_id(role: AgentRole):
    async with owner_session() as s:
        return (await s.execute(select(Agent.id).where(Agent.role == role))).scalar_one()


async def test_invoke_requires_api_key(api, tenant) -> None:
    r = await api.post(f"/v1/agents/{await _agent_id(AgentRole.support)}/invoke", json={"input": "hi"})
    assert r.status_code == 401


async def test_invoke_returns_reply_and_session(api, temporal_env, tenant, acts) -> None:
    key = await _key(api, tenant)
    aid = await _agent_id(AgentRole.support)
    async with worker(temporal_env.client, acts):
        r = await api.post(
            f"/v1/agents/{aid}/invoke",
            json={"input": "What is your refund policy?"},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "ok" and "30 days" in body["text"] and body["session_id"]
        again = await api.post(
            f"/v1/agents/{aid}/invoke",
            json={"input": "thanks!", "session_id": body["session_id"]},
            headers={"Authorization": f"Bearer {key}"},
        )
    assert again.json()["session_id"] == body["session_id"]


async def test_invoke_unknown_agent_404(api, tenant) -> None:
    key = await _key(api, tenant)
    r = await api.post(
        f"/v1/agents/{uuid.uuid4()}/invoke", json={"input": "hi"}, headers={"Authorization": f"Bearer {key}"}
    )
    assert r.status_code == 404


async def _send(api, headers, agent_id, text="What is your refund policy?", **body):
    return await api.post(f"/v1/agents/{agent_id}/invoke", json={"input": text, **body}, headers=headers)


async def test_the_agent_you_name_is_the_one_that_answers(api, temporal_env, tenant, acts) -> None:
    """Two agents can share a role. The call used to go to whichever had it first."""
    _, key = await make_api_key(tenant)
    async with owner_session() as s:
        robin = Agent(tenant_id=tenant.id, name="Robin", key="robin", role=AgentRole.support, allowed_tools=["docs.*"])
        s.add(robin)
        await s.flush()
        robin_id = robin.id
    async with worker(temporal_env.client, acts):
        r = await _send(api, key, robin_id)
    assert r.status_code == 200, r.text
    async with owner_session() as s:
        q = select(Span.agent_id).where(Span.run_id == uuid.UUID(r.json()["run_id"]), Span.agent_id.is_not(None))
        assert set((await s.execute(q)).scalars()) == {robin_id}


async def test_the_whole_conversation_can_be_read_back(api, temporal_env, tenant, acts) -> None:
    _, key = await make_api_key(tenant)
    aid = await _agent_id(AgentRole.support)
    async with worker(temporal_env.client, acts):
        first = (await _send(api, key, aid, session_id="s1")).json()
        await _send(api, key, aid, "thanks!", session_id="s1")
    r = await api.get("/v1/sessions/s1/messages", headers=key)
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["session_id"], got["agent_id"], got["run_id"]) == ("s1", str(aid), first["run_id"])
    assert [m["direction"] for m in got["messages"]] == ["in", "out", "in", "out"]
    assert got["messages"][0]["text"] == "What is your refund policy?" and "30 days" in got["messages"][1]["text"]
    later = await api.get(f"/v1/sessions/s1/messages?after={got['messages'][1]['id']}", headers=key)
    assert later.json()["messages"] == got["messages"][2:]
    assert (await api.get("/v1/sessions/s1/messages?limit=1", headers=key)).json()["messages"] == got["messages"][:1]
    run = await api.get(f"/v1/runs/{first['run_id']}", headers=key)
    assert run.status_code == 200


async def test_a_session_id_used_with_two_agents_needs_the_agent_named(api, temporal_env, tenant, acts) -> None:
    _, key = await make_api_key(tenant)
    ids = [await _agent_id(AgentRole.support), await _agent_id(AgentRole.sales)]
    async with worker(temporal_env.client, acts):
        for aid in ids:
            await _send(api, key, aid, session_id="shared")
    r = await api.get("/v1/sessions/shared/messages", headers=key)
    assert r.status_code == 409 and "agent_id" in r.json()["detail"]
    for aid in ids:
        r = await api.get(f"/v1/sessions/shared/messages?agent_id={aid}", headers=key)
        assert r.json()["agent_id"] == str(aid)


async def test_a_session_is_only_readable_from_its_own_workspace(api, temporal_env, tenant, acts) -> None:
    _, key = await make_api_key(tenant)
    async with worker(temporal_env.client, acts):
        await _send(api, key, await _agent_id(AgentRole.support), session_id="s1")
    _, other = await make_api_key(await make_tenant("other-co"))
    assert (await api.get("/v1/sessions/s1/messages", headers=other)).status_code == 404
    assert (await api.get("/v1/sessions/s1/messages")).status_code == 401
    assert (await api.get("/v1/sessions/nope/messages", headers=key)).status_code == 404


@pytest.mark.parametrize("bad", ["limit=0", "limit=201", "after=x", "agent_id=x"])
async def test_nonsense_paging_is_refused(api, tenant, bad) -> None:
    _, key = await make_api_key(tenant)
    assert (await api.get(f"/v1/sessions/s1/messages?{bad}", headers=key)).status_code == 422


async def test_a_slow_reply_is_a_503_that_says_where_to_find_it(api, temporal_env, tenant, acts, monkeypatch) -> None:
    _, key = await make_api_key(tenant)
    aid, real, working = await _agent_id(AgentRole.support), talk_module.send_message, []

    async def slow(*args, **kw):
        working.append(asyncio.create_task(real(*args, **kw)))
        await asyncio.sleep(60)

    monkeypatch.setattr(talk_module, "send_message", slow)
    monkeypatch.setattr(talk_module, "REPLY_WAIT_S", 1.0)
    async with worker(temporal_env.client, acts):
        r = await _send(api, key, aid)
        await working[0]
    assert r.status_code == 503 and int(r.headers["retry-after"]) > 0
    late = r.json()["detail"]
    assert "hasn't replied yet" in late["message"] and late["message_id"]
    got = (await api.get(f"/v1/sessions/{late['session_id']}/messages", headers=key)).json()
    assert got["run_id"] == late["run_id"] and "30 days" in got["messages"][-1]["text"]


async def test_nobody_answering_is_a_503_too(api, tenant, monkeypatch) -> None:
    """Through the real ``send_message``, whichever of the two waits gives up first."""
    monkeypatch.setattr(conversations, "REPLY_TIMEOUT_S", 1.0, raising=False)
    monkeypatch.setattr(talk_module, "REPLY_WAIT_S", 3.0)
    _, key = await make_api_key(tenant)
    r = await _send(api, key, await _agent_id(AgentRole.support))  # no worker is running
    assert r.status_code == 503 and r.json()["detail"]["session_id"]


async def test_an_outage_is_a_503_in_plain_words(api, tenant, monkeypatch) -> None:
    async def down(*args, **kw):
        raise RPCError("tcp connect error", RPCStatusCode.UNAVAILABLE, b"")

    monkeypatch.setattr(talk_module, "send_message", down)
    _, key = await make_api_key(tenant)
    r = await _send(api, key, await _agent_id(AgentRole.support))
    assert r.status_code == 503 and "tcp" not in r.text and "same message_id" in r.json()["detail"]["message"]


async def test_a_blank_message_is_refused(api, tenant) -> None:
    _, key = await make_api_key(tenant)
    assert (await _send(api, key, await _agent_id(AgentRole.support), "   ")).status_code == 422
    email = {"from": "a@x.test", "to": "b@x.test", "text": " ", "message_id": "m1"}
    r = await api.post(f"/api/webhooks/{tenant.slug}/email/inbound", json=email, headers=key)
    assert r.status_code == 422 and "no text" in r.json()["detail"]
