"""Starting work from outside (webhooks, inbound email, /v1) takes an operator or a key, and says who it was."""

import uuid

import pytest
from sqlalchemy import func, select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentRole, Event, Run
from tests.factories import auth_headers, make_api_key, make_member
from tests.orchestration.wf_helpers import GOLDEN, LEAD, wait_state, worker
from tests.workflow_factory import make_workflow

EMAIL = {"from": "ann@example.com", "to": "help@acme.test", "subject": "Hi", "text": "hello", "message_id": "<m1@mail>"}


async def _doors(tenant) -> list[tuple[str, dict, dict]]:
    async with owner_session() as s:
        agent = (await s.execute(select(Agent.id).where(Agent.role == AgentRole.support))).scalar_one()
    return [
        (f"/api/webhooks/{tenant.slug}/events/lead.created", LEAD, {"Idempotency-Key": "k1"}),
        (f"/api/webhooks/{tenant.slug}/email/inbound", EMAIL, {}),
        (f"/v1/agents/{agent}/invoke", {"input": "hello"}, {}),
    ]


async def test_a_viewer_cannot_start_work_through_any_door(api, tenant) -> None:
    await make_workflow(tenant, GOLDEN)
    viewer = await make_member(tenant, Role.viewer)
    for path, body, headers in await _doors(tenant):
        r = await api.post(path, json=body, headers={**auth_headers(viewer, tenant), **headers})
        assert r.status_code == 403, path
    async with owner_session() as s:
        assert (await s.execute(select(func.count()).select_from(Run))).scalar_one() == 0
        assert (await s.execute(select(func.count()).select_from(Event))).scalar_one() == 0


async def test_an_operator_can_and_the_runs_carry_their_name(api, tenant, temporal_env, acts) -> None:
    await make_workflow(tenant, GOLDEN)
    op = await make_member(tenant, Role.operator)
    async with worker(temporal_env.client, acts):
        for path, body, headers in await _doors(tenant):
            r = await api.post(path, json=body, headers={**auth_headers(op, tenant), **headers})
            assert r.status_code in (200, 202), r.text
    async with owner_session() as s:
        runs = (await s.execute(select(Run))).scalars().all()
    assert len(runs) == 3
    assert {(r.started_by_user_id, r.started_by_api_key_id) for r in runs} == {(op.id, None)}


async def test_a_key_can_and_the_runs_name_the_key(api, tenant, temporal_env, acts) -> None:
    await make_workflow(tenant, GOLDEN)
    key_id, key = await make_api_key(tenant)
    async with worker(temporal_env.client, acts):
        for path, body, headers in await _doors(tenant):
            r = await api.post(path, json=body, headers={**key, **headers})
            assert r.status_code in (200, 202), r.text
    async with owner_session() as s:
        runs = (await s.execute(select(Run))).scalars().all()
    assert len(runs) == 3
    assert {(r.started_by_user_id, r.started_by_api_key_id) for r in runs} == {(None, key_id)}


async def test_a_later_message_does_not_change_who_started_a_conversation(api, tenant, temporal_env, acts) -> None:
    op = await make_member(tenant, Role.operator)
    _, key = await make_api_key(tenant)
    path = f"/api/webhooks/{tenant.slug}/email/inbound"
    async with worker(temporal_env.client, acts):
        assert (await api.post(path, json=EMAIL, headers=auth_headers(op, tenant))).status_code == 200
        assert (await api.post(path, json={**EMAIL, "message_id": "<m2@mail>"}, headers=key)).status_code == 200
    async with owner_session() as s:
        run = (await s.execute(select(Run))).scalar_one()
    assert (run.started_by_user_id, run.started_by_api_key_id) == (op.id, None)


async def test_whoever_starts_a_run_by_webhook_cannot_approve_it(api, tenant, temporal_env, acts) -> None:
    from oryn.orchestration.run_workflow import OrynRunWorkflow

    await make_workflow(tenant, GOLDEN)
    starter, colleague = await make_member(tenant, Role.operator), await make_member(tenant, Role.operator)
    async with worker(temporal_env.client, acts):
        fired = await api.post(
            f"/api/webhooks/{tenant.slug}/events/lead.created",
            json=LEAD,
            headers={**auth_headers(starter, tenant), "Idempotency-Key": "k1"},
        )
        async with owner_session() as s:
            run = await s.get(Run, uuid.UUID(fired.json()["run_ids"][0]))
        h = temporal_env.client.get_workflow_handle_for(OrynRunWorkflow.run, run.temporal_workflow_id)
        await wait_state(h, "waiting_approval")
        waiting = (await api.get("/api/approvals?status=pending", headers=auth_headers(starter, tenant))).json()
        url = f"/api/approvals/{waiting[0]['id']}/decision"
        own = await api.post(url, headers=auth_headers(starter, tenant), json={"approved": True})
        assert own.status_code == 403 and "someone else" in own.json()["detail"]
        other = await api.post(url, headers=auth_headers(colleague, tenant), json={"approved": True})
        assert other.status_code == 200, other.text
        await h.result()


@pytest.mark.parametrize("event_type,listening", [("lead.created", 1), ("lead.craeted", 0)])
async def test_an_event_says_how_many_workflows_listen_for_it(
    api, tenant, temporal_env, acts, event_type, listening
) -> None:
    await make_workflow(tenant, GOLDEN)
    await make_workflow(tenant, {**GOLDEN, "name": "Turned off"}, enabled=False)
    _, key = await make_api_key(tenant)
    async with worker(temporal_env.client, acts):
        for _delivery in ("first", "again"):  # a repeated delivery gives the same answer
            r = await api.post(
                f"/api/webhooks/{tenant.slug}/events/{event_type}", json=LEAD, headers={**key, "Idempotency-Key": "k1"}
            )
            assert r.status_code == 202
            assert (r.json()["listening"], len(r.json()["run_ids"])) == (listening, listening)


async def test_overlong_event_names_and_keys_are_refused_not_crashed(api, tenant) -> None:
    _, key = await make_api_key(tenant)
    base = f"/api/webhooks/{tenant.slug}/events"
    long_type = await api.post(f"{base}/{'x' * 65}", json=LEAD, headers={**key, "Idempotency-Key": "k"})
    long_key = await api.post(f"{base}/lead.created", json=LEAD, headers={**key, "Idempotency-Key": "k" * 201})
    long_from = await api.post(
        f"/api/webhooks/{tenant.slug}/email/inbound", json={**EMAIL, "from": "a" * 400 + "@example.com"}, headers=key
    )
    assert [r.status_code for r in (long_type, long_key, long_from)] == [422, 422, 422]


async def test_the_audit_log_names_the_key_that_did_the_work(api, tenant) -> None:
    from oryn.models import AuditLog

    key_id, key = await make_api_key(tenant)
    block = {"title": "Closed", "starts_at": "2027-03-01T09:00:00Z", "ends_at": "2027-03-01T10:00:00Z"}
    r = await api.post("/api/calendar/blocks", json=block, headers=key)
    assert r.status_code == 201, r.text
    async with owner_session() as s:
        row = (await s.execute(select(AuditLog))).scalar_one()
    assert (row.actor_user_id, row.actor_api_key_id) == (None, key_id)
