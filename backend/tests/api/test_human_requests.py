"""Typed human requests: each kind accepts exactly the decision fields that make sense for it."""

import uuid
from datetime import UTC, datetime

import pytest

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentRole, Approval, ApprovalStatus, Autonomy, Run
from tests.factories import auth_headers, make_member

DEAL = str(uuid.uuid4())
INVOICE = str(uuid.uuid4())


async def _request(tenant, kind: str, *, tool=None, args=None, options=None, min_role=Role.operator) -> Approval:
    rid = uuid.uuid4()
    async with owner_session() as s:
        agent = Agent(tenant_id=tenant.id, name="Ops", role=AgentRole.ops, autonomy=Autonomy.autonomous)
        s.add(agent)
        s.add(Run(id=rid, tenant_id=tenant.id, temporal_workflow_id=f"wf-{rid}", started_at=datetime.now(UTC)))
        await s.flush()
        a = Approval(
            tenant_id=tenant.id,
            run_id=rid,
            step_id="s",
            kind=kind,
            action_tool=tool,
            action_args=args or {},
            options=options or [],
            description="d",
            idempotency_key=f"k-{rid}",
            min_role=min_role,
            status=ApprovalStatus.pending,
            requested_at=datetime.now(UTC),
            requested_by_agent_id=agent.id,
        )
        s.add(a)
    return a


async def _decide(api, tenant, a: Approval, role: Role = Role.operator, **body):
    who = await make_member(tenant, role)
    return await api.post(
        f"/api/approvals/{a.id}/decision", headers=auth_headers(who, tenant), json={"approved": True, **body}
    )


async def _stored(a: Approval) -> Approval:
    async with owner_session() as s:
        return await s.get(Approval, a.id)


async def test_question_needs_an_answer(api, tenant) -> None:
    a = await _request(tenant, "question")
    r = await _decide(api, tenant, a)
    assert r.status_code == 422 and "answer" in r.text
    assert (await _stored(a)).status == ApprovalStatus.pending
    r = await _decide(api, tenant, a, answer="  Yes, Tuesday at 3pm works.  ")
    assert r.status_code == 200, r.text
    stored = await _stored(a)
    assert stored.status == ApprovalStatus.approved
    assert stored.response == {"answer": "Yes, Tuesday at 3pm works."}


async def test_question_can_be_dismissed_without_an_answer(api, tenant) -> None:
    a = await _request(tenant, "question")
    r = await _decide(api, tenant, a, approved=False, comment="not sure, carry on")
    assert r.status_code == 200, r.text
    assert (await _stored(a)).status == ApprovalStatus.rejected


async def test_question_rejects_fields_of_other_kinds(api, tenant) -> None:
    a = await _request(tenant, "question")
    assert (await _decide(api, tenant, a, answer="x", choice="retry")).status_code == 422
    assert (await _decide(api, tenant, a, answer="x", edited_args={"a": 1})).status_code == 422
    assert (await _decide(api, tenant, a, answer="x" * 2001)).status_code == 422


async def test_failure_choice_must_be_an_offered_option(api, tenant) -> None:
    a = await _request(tenant, "failure", options=["retry", "skip", "stop"])
    assert (await _decide(api, tenant, a)).status_code == 422
    assert (await _decide(api, tenant, a, choice="explode")).status_code == 422
    r = await _decide(api, tenant, a, choice="retry", comment="Use the billing email instead.")
    assert r.status_code == 200, r.text
    stored = await _stored(a)
    assert stored.status == ApprovalStatus.approved and stored.response == {"choice": "retry"}
    assert stored.comment == "Use the billing email instead."


async def test_failure_stop_is_recorded_as_rejected(api, tenant) -> None:
    a = await _request(tenant, "failure", options=["retry", "skip", "stop"])
    r = await _decide(api, tenant, a, choice="stop")
    assert r.status_code == 200, r.text
    assert (await _stored(a)).status == ApprovalStatus.rejected


async def test_budget_takes_a_plain_yes_or_no(api, tenant) -> None:
    a = await _request(tenant, "budget")
    assert (await _decide(api, tenant, a, choice="retry")).status_code == 422
    assert (await _decide(api, tenant, a)).status_code == 200


async def test_action_edit_is_stored_and_listed(api, tenant) -> None:
    a = await _request(tenant, "action", tool="crm.apply_discount", args={"deal_id": DEAL, "discount_pct": 15})
    viewer = await make_member(tenant, Role.viewer)
    listed = (await api.get("/api/approvals?status=pending", headers=auth_headers(viewer, tenant))).json()
    assert listed[0]["kind"] == "action" and listed[0]["editable_fields"] == ["discount_pct"]
    r = await _decide(api, tenant, a, edited_args={"deal_id": DEAL, "discount_pct": 10})
    assert r.status_code == 200, r.text
    stored = await _stored(a)
    assert stored.response == {"edited_args": {"deal_id": DEAL, "discount_pct": 10}}
    assert stored.action_args == {"deal_id": DEAL, "discount_pct": 15}  # the request itself is never rewritten


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        ({"deal_id": str(uuid.uuid4()), "discount_pct": 10}, "deal_id"),  # can't redirect to another record
        ({"deal_id": DEAL, "discount_pct": 10, "note": "x"}, "note"),  # can't add arguments
        ({"deal_id": DEAL, "discount_pct": 140}, "invalid"),  # must pass the tool's schema
    ],
)
async def test_action_edits_are_constrained(api, tenant, edit, why) -> None:
    a = await _request(tenant, "action", tool="crm.apply_discount", args={"deal_id": DEAL, "discount_pct": 15})
    r = await _decide(api, tenant, a, edited_args=edit)
    assert r.status_code == 422 and why in r.text
    assert (await _stored(a)).status == ApprovalStatus.pending


async def test_action_edit_only_when_approving(api, tenant) -> None:
    a = await _request(tenant, "action", tool="crm.apply_discount", args={"deal_id": DEAL, "discount_pct": 15})
    r = await _decide(api, tenant, a, approved=False, edited_args={"deal_id": DEAL, "discount_pct": 10})
    assert r.status_code == 422


async def test_edit_that_needs_a_more_senior_role_is_refused(api, tenant) -> None:
    a = await _request(tenant, "action", tool="billing.issue_refund", args={"invoice_id": INVOICE, "amount_usd": 300})
    r = await _decide(api, tenant, a, edited_args={"invoice_id": INVOICE, "amount_usd": 800})
    assert r.status_code == 403 and "admin" in r.text
    r = await _decide(api, tenant, a, role=Role.admin, edited_args={"invoice_id": INVOICE, "amount_usd": 800})
    assert r.status_code == 200, r.text


async def test_gate_accepts_no_extra_fields(api, tenant) -> None:
    a = await _request(tenant, "gate")
    assert (await _decide(api, tenant, a, answer="ok")).status_code == 422
    assert (await _decide(api, tenant, a)).status_code == 200


EMAIL = {"to": "dana@example.com", "subject": "Your quote", "body": "Hi Dana, here is your quote."}


async def test_a_held_message_can_be_reworded_but_not_sent_somewhere_else(api, tenant) -> None:
    a = await _request(tenant, "action", tool="messaging.send_email", args=EMAIL)
    viewer = await make_member(tenant, Role.viewer)
    listed = (await api.get("/api/approvals?status=pending", headers=auth_headers(viewer, tenant))).json()
    assert sorted(listed[0]["editable_fields"]) == ["body", "subject"]
    redirected = await _decide(api, tenant, a, edited_args={**EMAIL, "to": "someone.else@example.com"})
    assert redirected.status_code == 422 and "to" in redirected.text
    assert (await _stored(a)).status == ApprovalStatus.pending
    reworded = await _decide(api, tenant, a, edited_args={**EMAIL, "body": "Hi Dana, your quote is attached."})
    assert reworded.status_code == 200, reworded.text


def test_recipients_and_contact_details_are_locked_like_ids() -> None:
    from oryn.policies.edits import editable_fields

    assert editable_fields({"to": "+15550101", "body": "On my way"}) == ["body"]
    assert editable_fields({"name": "Dana", "email": "d@x.com", "phone": "+1555", "company": "Reyes"}) == [
        "name",
        "company",
    ]
    assert editable_fields({"reply_to": "a@x.com", "cc": "b@x.com", "ip_address": "1.2.3.4", "title": "t"}) == ["title"]
