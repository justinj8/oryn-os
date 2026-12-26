"""Who can decide: you can't sign off on your own run, but you can help it along."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Approval, AuditLog, RequestKind, Run, Tenant, User
from tests.factories import auth_headers, make_member


async def _request(tenant: Tenant, started_by: User, kind: RequestKind, min_role: Role = Role.operator) -> uuid.UUID:
    now = datetime.now(UTC)
    run_id, approval_id = uuid.uuid4(), uuid.uuid4()
    async with owner_session() as s:
        s.add(
            Run(
                id=run_id,
                tenant_id=tenant.id,
                temporal_workflow_id=f"run-{run_id}",
                started_at=now,
                started_by_user_id=started_by.id,
            )
        )
        await s.flush()
        s.add(
            Approval(
                id=approval_id,
                tenant_id=tenant.id,
                run_id=run_id,
                step_id="ask",
                kind=kind,
                options=["retry", "skip", "stop"] if kind is RequestKind.failure else [],
                idempotency_key=str(approval_id),
                min_role=min_role,
                requested_at=now,
            )
        )
    return approval_id


async def _decide(api, tenant, user, approval_id, **body):
    return await api.post(
        f"/api/approvals/{approval_id}/decision", headers=auth_headers(user, tenant), json={"approved": True, **body}
    )


@pytest.mark.parametrize("kind", [RequestKind.action, RequestKind.gate, RequestKind.budget])
async def test_you_cannot_sign_off_on_a_run_you_started(api, tenant, kind) -> None:
    me = await make_member(tenant, Role.operator, "me@acme.test")
    colleague = await make_member(tenant, Role.operator, "colleague@acme.test")
    approval = await _request(tenant, me, kind)
    r = await _decide(api, tenant, me, approval)
    assert r.status_code == 403
    assert "someone else must approve" in r.json()["detail"]
    assert (await _decide(api, tenant, colleague, approval)).status_code == 200


async def test_you_can_answer_and_retry_your_own_run(api, tenant) -> None:
    me = await make_member(tenant, Role.operator, "me@acme.test")
    await make_member(tenant, Role.operator, "colleague@acme.test")
    question = await _request(tenant, me, RequestKind.question)
    assert (await _decide(api, tenant, me, question, answer="Invoice 1042")).status_code == 200
    failure = await _request(tenant, me, RequestKind.failure)
    assert (await _decide(api, tenant, me, failure, choice="retry")).status_code == 200


async def test_the_only_person_who_could_decide_may_approve_their_own_and_it_is_recorded(api, tenant) -> None:
    owner = await make_member(tenant, Role.owner, "owner@acme.test")
    await make_member(tenant, Role.operator, "operator@acme.test")  # can't decide an owner's approval
    approval = await _request(tenant, owner, RequestKind.action, Role.owner)
    assert (await _decide(api, tenant, owner, approval)).status_code == 200
    async with owner_session() as s:
        entry = (await s.execute(select(AuditLog).where(AuditLog.target_id == approval))).scalar_one()
    assert entry.after["approved_own"] is True


async def test_a_role_below_the_minimum_is_still_refused(api, tenant) -> None:
    owner = await make_member(tenant, Role.owner, "owner@acme.test")
    op = await make_member(tenant, Role.operator, "operator@acme.test")
    approval = await _request(tenant, owner, RequestKind.question, Role.admin)
    r = await _decide(api, tenant, op, approval, answer="yes")
    assert r.status_code == 403 and "requires role admin" in r.json()["detail"]
