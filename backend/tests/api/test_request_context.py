"""Everything a person needs to decide is in the request itself: who it's for, what they wrote, what it touches."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import event as sa_event
from sqlalchemy import select

from oryn.core.db import app_engine, owner_session
from oryn.core.tenancy import Role
from oryn.models import (
    Agent,
    Approval,
    ApprovalStatus,
    Conversation,
    Event,
    RequestKind,
    Run,
    SbContact,
    SbDeal,
    SbInvoice,
    SbMessage,
    Workflow,
    WorkflowVersion,
)
from tests.factories import auth_headers, make_member, make_tenant

TICKET = {"name": "Ann Lee", "email": "Ann@example.com", "subject": "Refund", "body": "Please refund $300 on INV-1001"}


async def _request(tenant, *, payload=None, source="api", blackboard=None, run=None, **approval) -> uuid.UUID:
    now = datetime.now(UTC)
    approval_id, run_id = uuid.uuid4(), uuid.uuid4()
    async with owner_session() as s:
        event_id = None
        if payload is not None:
            e = Event(
                tenant_id=tenant.id, type="ticket.created", source=source, payload=payload, idempotency_key=str(run_id)
            )
            e.received_at = now
            s.add(e)
            await s.flush()
            event_id = e.id
        s.add(
            Run(
                id=run_id,
                tenant_id=tenant.id,
                title="Ticket for Ann Lee",
                temporal_workflow_id=f"run-{run_id}",
                started_at=now,
                trigger_event_id=event_id,
                blackboard=blackboard or {},
                **(run or {}),
            )
        )
        await s.flush()
        fields = {"kind": RequestKind.action, "min_role": Role.operator, "requested_at": now, **approval}
        s.add(
            Approval(
                id=approval_id,
                tenant_id=tenant.id,
                run_id=run_id,
                step_id="ask",
                idempotency_key=str(approval_id),
                **fields,
            )
        )
    return approval_id


async def _get(api, tenant, user, approval_id) -> dict:
    r = await api.get(f"/api/approvals/{approval_id}", headers=auth_headers(user, tenant))
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_request_says_who_wrote_what_and_which_record_it_touches(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    async with owner_session() as s:
        support = (await s.execute(select(Agent).where(Agent.name == "Support"))).scalar_one()
    a = await _request(
        tenant,
        payload=TICKET,
        action_tool="billing.issue_refund",
        action_args={"invoice_id": str(invoice), "amount_usd": 300},
        requested_by_agent_id=support.id,
        context={"agent_note": "Ann asked within 30 days, so the refund policy covers it."},
    )
    got = await _get(api, tenant, op, a)
    assert got["customer"] == {"name": "Ann Lee", "company": None, "email": "Ann@example.com", "phone": "+15550199"}
    assert got["customer_message"] == "Refund\nPlease refund $300 on INV-1001"
    assert got["about"] == "Invoice INV-1001, $300.00 open"
    assert got["agent_name"] == "Support" and got["agent_id"]
    assert got["agent_note"] == "Ann asked within 30 days, so the refund policy covers it."
    assert got["can_decide"] is True and got["blocked_reason"] is None
    listed = (await api.get("/api/approvals?status=pending", headers=auth_headers(op, tenant))).json()
    assert listed == [got]  # the list says exactly the same, so opening a request never changes it


async def test_a_record_that_belongs_to_someone_else_says_so(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    a = await _request(
        tenant,
        payload={**TICKET, "name": "Sam Patel", "email": "sam@example.com"},
        action_tool="billing.issue_refund",
        action_args={"invoice_id": str(invoice), "amount_usd": 300},
    )
    got = await _get(api, tenant, op, a)
    assert got["customer"]["name"] == "Sam Patel"
    assert got["about"] == "Invoice INV-1001 for Ann Lee, $300.00 open"


async def test_giving_a_customers_name_does_not_fill_in_their_details(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    a = await _request(tenant, payload={"name": "Ann Lee"}, action_args={"invoice_id": str(invoice)}, action_tool="x")
    got = await _get(api, tenant, op, a)
    assert got["customer"] == {"name": "Ann Lee", "company": None, "email": None, "phone": None}
    assert got["about"] == "Invoice INV-1001 for Ann Lee, $300.00 open"


async def test_a_deal_is_described_and_unknown_or_broken_ids_are_left_out(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    async with owner_session() as s:
        contact = (await s.execute(select(SbContact))).scalar_one()
        deal = SbDeal(tenant_id=tenant.id, contact_id=contact.id, title="Heat pump install", amount_usd=8200)
        s.add(deal)
        await s.flush()
        paid = await s.get(SbInvoice, invoice)
        paid.status, paid.refunded_usd = "paid", 50
    discount = await _request(
        tenant,
        payload=TICKET,
        action_tool="crm.apply_discount",
        action_args={"deal_id": str(deal.id), "discount_pct": 15},
    )
    assert (await _get(api, tenant, op, discount))["about"] == "Deal “Heat pump install”, $8,200.00"
    refund = await _request(tenant, payload=TICKET, action_args={"invoice_id": str(invoice)}, action_tool="x")
    assert (await _get(api, tenant, op, refund))["about"] == "Invoice INV-1001, $300.00 paid, $50.00 already refunded"
    for bad in ("not-an-id", str(uuid.uuid4()), 7, None):
        a = await _request(tenant, payload=TICKET, action_args={"invoice_id": bad}, action_tool="x")
        assert (await _get(api, tenant, op, a))["about"] is None


async def test_a_step_request_uses_what_the_run_already_knows(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    a = await _request(tenant, kind=RequestKind.gate, blackboard={"invoice_id": str(invoice)})
    got = await _get(api, tenant, op, a)
    assert got["about"] == "Invoice INV-1001, $300.00 open" and got["customer"]["name"] == "Ann Lee"
    assert got["customer_message"] is None


async def test_words_from_a_schedule_are_not_shown_as_a_customers(api, tenant) -> None:
    op = await make_member(tenant, Role.operator)
    a = await _request(tenant, payload={"message": "Weekly digest", "name": "Digest"}, source="schedule")
    got = await _get(api, tenant, op, a)
    assert got["customer_message"] is None and got["customer"] is None


async def test_odd_payloads_never_break_the_list(api, tenant) -> None:
    op = await make_member(tenant, Role.operator)
    await _request(tenant, payload={"name": {"x": 1}, "email": ["a"], "phone": 5550101, "body": None})
    await _request(tenant, payload={"message": "x" * 50_000})
    r = await api.get("/api/approvals", headers=auth_headers(op, tenant))
    assert r.status_code == 200
    long, odd = r.json()
    assert odd["customer"] == {"name": None, "company": None, "email": None, "phone": "5550101"}
    assert len(long["customer_message"]) <= 4001 and long["customer_message"].endswith("…")


async def test_a_chat_shows_the_last_thing_the_customer_wrote(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    a = await _request(
        tenant,
        run={"kind": "conversation"},
        action_tool="billing.issue_refund",
        action_args={"invoice_id": str(invoice)},
    )
    t0 = datetime.now(UTC)
    async with owner_session() as s:
        run = (await s.execute(select(Run))).scalar_one()
        run.title = "Texts with +15550142"
        conv = Conversation(
            tenant_id=tenant.id, channel="sms", external_id="+15550142", run_id=run.id, temporal_workflow_id="c"
        )
        s.add(conv)
        await s.flush()
        for i, (direction, body) in enumerate(
            [("in", "I want my money back"), ("out", "Let me check"), ("in", "Actually keep it, just rebook me")]
        ):
            s.add(
                SbMessage(
                    tenant_id=tenant.id,
                    channel="sms",
                    direction=direction,
                    from_addr="+15550142" if direction == "in" else None,
                    body=body,
                    conversation_id=conv.id,
                    sent_at=t0 + timedelta(seconds=i),
                )
            )
    got = await _get(api, tenant, op, a)
    assert got["customer_message"] == "Actually keep it, just rebook me"
    # The invoice is Ann's and the texts aren't from Ann's number: both facts are on the screen.
    assert got["customer"] == {"name": None, "company": None, "email": None, "phone": "+15550142"}
    assert got["about"] == "Invoice INV-1001 for Ann Lee, $300.00 open"


async def test_an_unknown_visitor_is_not_shown_as_the_invoices_owner(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    args = {"action_tool": "billing.issue_refund", "action_args": {"invoice_id": str(invoice)}}
    a = await _request(tenant, run={"kind": "conversation"}, **args)
    got = await _get(api, tenant, op, a)
    assert got["customer"] is None and got["about"] == "Invoice INV-1001 for Ann Lee, $300.00 open"


async def test_who_can_decide_and_why_not(api, tenant) -> None:
    me = await make_member(tenant, Role.operator, "me@acme.test")
    colleague = await make_member(tenant, Role.operator, "colleague@acme.test")
    viewer = await make_member(tenant, Role.viewer)
    a = await _request(tenant, payload=TICKET, run={"started_by_user_id": me.id})
    mine = await _get(api, tenant, me, a)
    assert mine["can_decide"] is False and "someone else must approve" in mine["blocked_reason"]
    assert (await _get(api, tenant, colleague, a))["can_decide"] is True
    assert (await _get(api, tenant, viewer, a))["can_decide"] is False
    key = (
        await api.post(
            "/api/api-keys", headers=auth_headers(await make_member(tenant, Role.owner), tenant), json={"name": "x"}
        )
    ).json()["key"]
    r = await api.get(f"/api/approvals/{a}", headers={"Authorization": f"Bearer {key}"})
    assert r.json()["can_decide"] is False and "person signed in" in r.json()["blocked_reason"]


async def test_a_decided_request_can_still_be_opened_and_says_who_decided(api, tenant) -> None:
    op = await make_member(tenant, Role.operator)
    a = await _request(
        tenant, payload=TICKET, status=ApprovalStatus.approved, decided_by=op.id, decided_at=datetime.now(UTC)
    )
    got = await _get(api, tenant, op, a)
    assert (got["status"], got["decided_by_name"], got["can_decide"], got["blocked_reason"]) == (
        "approved",
        "User",
        False,
        None,
    )
    run = (await api.get(f"/api/runs/{got['run_id']}", headers=auth_headers(op, tenant))).json()
    assert run["approvals"] == [got]


async def test_an_unknown_or_foreign_request_is_not_found(api, tenant) -> None:
    other = await make_tenant("other")
    op = await make_member(tenant, Role.operator)
    foreign = await _request(other, payload=TICKET)
    for i in (foreign, uuid.uuid4()):
        r = await api.get(f"/api/approvals/{i}", headers=auth_headers(op, tenant))
        assert r.status_code == 404 and r.json()["detail"] == "approval not found"


async def test_what_happens_if_nobody_decides(api, tenant) -> None:
    op = await make_member(tenant, Role.operator)
    async with owner_session() as s:
        wf = Workflow(tenant_id=tenant.id, name="Ops only", trigger_event="ticket.created")
        s.add(wf)
        await s.flush()
        v = WorkflowVersion(
            tenant_id=tenant.id,
            workflow_id=wf.id,
            version=1,
            definition={"policies": {"escalation": {"ladder": ["operator"]}}},
        )
        s.add(v)
        await s.flush()
    usual = await _request(tenant, payload=TICKET)
    ops_only = await _request(tenant, payload=TICKET, run={"workflow_id": wf.id, "workflow_version_id": v.id})
    last = await _request(tenant, payload=TICKET, min_role=Role.owner)
    assert (await _get(api, tenant, op, usual))["escalates_to"] == "admin"
    assert (await _get(api, tenant, op, ops_only))["escalates_to"] is None
    assert (await _get(api, tenant, op, last))["escalates_to"] is None


async def test_the_list_takes_the_same_number_of_queries_however_long_it_is(api, tenant, invoice) -> None:
    op = await make_member(tenant, Role.operator)
    args = {"action_tool": "billing.issue_refund", "action_args": {"invoice_id": str(invoice)}}
    seen: list[str] = []

    def note(_conn, _cur, statement, *_rest) -> None:
        seen.append(statement)

    async def count() -> int:
        seen.clear()
        assert (await api.get("/api/approvals", headers=auth_headers(op, tenant))).status_code == 200
        return len(seen)

    engine = app_engine().sync_engine
    sa_event.listen(engine, "before_cursor_execute", note)
    try:
        await _request(tenant, payload=TICKET, **args)
        one = await count()
        for _ in range(8):
            await _request(tenant, payload=TICKET, **args)
        assert await count() == one
    finally:
        sa_event.remove(engine, "before_cursor_execute", note)


async def test_a_nonsense_limit_is_refused(api, tenant) -> None:
    op = await make_member(tenant, Role.operator)
    for url in ("/api/approvals?limit=-1", "/api/runs?limit=-1", "/api/approvals?limit=0"):
        assert (await api.get(url, headers=auth_headers(op, tenant))).status_code == 422, url


async def test_the_longest_waiting_is_never_the_one_left_out(api, tenant) -> None:
    op = await make_member(tenant, Role.operator)
    now = datetime.now(UTC)
    old, mid, new = [await _request(tenant, requested_at=now - timedelta(days=d)) for d in (9, 5, 1)]
    decided = await _request(tenant, requested_at=now, status=ApprovalStatus.approved, decided_at=now)

    async def ids(query: str) -> list[str]:
        r = await api.get(f"/api/approvals?{query}", headers=auth_headers(op, tenant))
        return [a["id"] for a in r.json()]

    assert await ids("status=pending&limit=2") == [str(old), str(mid)]
    assert await ids("limit=2") == [str(decided), str(new)]  # everything together: the latest
