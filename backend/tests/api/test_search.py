"""Run search, per-status counts and the command palette's search endpoint."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import (
    Agent,
    AgentRole,
    Approval,
    ApprovalStatus,
    Conversation,
    Event,
    Run,
    RunStatus,
    SbContact,
    Workflow,
)
from tests.factories import auth_headers, make_member, make_tenant
from tests.orchestration.wf_helpers import GOLDEN
from tests.workflow_factory import make_workflow


async def _run(tenant, title: str, status: RunStatus = RunStatus.completed, minutes_ago: int = 0) -> uuid.UUID:
    rid = uuid.uuid4()
    async with owner_session() as s:
        s.add(
            Run(
                id=rid,
                tenant_id=tenant.id,
                title=title,
                status=status,
                temporal_workflow_id=f"t-{rid}",
                started_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
            )
        )
    return rid


async def test_runs_can_be_searched_by_title(api, tenant) -> None:
    await _run(tenant, "Lead: Dana Reyes")
    await _run(tenant, "Ticket: refund for Ann Lee")
    viewer = await make_member(tenant, Role.viewer)
    r = await api.get("/api/runs", params={"q": "dana"}, headers=auth_headers(viewer, tenant))
    assert r.status_code == 200
    assert [x["title"] for x in r.json()["items"]] == ["Lead: Dana Reyes"]


async def test_run_search_treats_wildcards_literally(api, tenant) -> None:
    await _run(tenant, "Discount 100% off")
    await _run(tenant, "Discount 15 off")
    viewer = await make_member(tenant, Role.viewer)
    r = await api.get("/api/runs", params={"q": "100%"}, headers=auth_headers(viewer, tenant))
    assert [x["title"] for x in r.json()["items"]] == ["Discount 100% off"]


async def test_run_counts_by_status(api, tenant) -> None:
    await _run(tenant, "a", RunStatus.completed)
    await _run(tenant, "b", RunStatus.completed)
    await _run(tenant, "c", RunStatus.failed)
    await _run(tenant, "d", RunStatus.waiting_approval)
    viewer = await make_member(tenant, Role.viewer)
    r = await api.get("/api/runs/counts", headers=auth_headers(viewer, tenant))
    assert r.status_code == 200
    body = r.json()
    assert body["all"] == 4
    assert body["completed"] == 2 and body["failed"] == 1 and body["waiting_approval"] == 1
    assert body["running"] == 0  # every status is present, so the UI never has to guess


async def test_run_counts_follow_the_search(api, tenant) -> None:
    await _run(tenant, "Lead: Dana", RunStatus.completed)
    await _run(tenant, "Lead: Sam", RunStatus.failed)
    await _run(tenant, "Ticket: Ann", RunStatus.failed)
    viewer = await make_member(tenant, Role.viewer)
    body = (await api.get("/api/runs/counts", params={"q": "lead"}, headers=auth_headers(viewer, tenant))).json()
    assert body["all"] == 2 and body["failed"] == 1


async def test_counts_and_search_stay_inside_the_tenant(api, tenant) -> None:
    other = await make_tenant("other")
    await _run(other, "Lead: someone else's")
    viewer = await make_member(tenant, Role.viewer)
    h = auth_headers(viewer, tenant)
    assert (await api.get("/api/runs/counts", headers=h)).json()["all"] == 0
    assert (await api.get("/api/search", params={"q": "lead"}, headers=h)).json() == []


async def test_search_finds_runs_and_pending_approvals(api, tenant) -> None:
    rid = await _run(tenant, "Lead: Dana Reyes", RunStatus.waiting_approval)
    async with owner_session() as s:
        s.add(
            Approval(
                tenant_id=tenant.id,
                run_id=rid,
                step_id="sales",
                action_tool="crm.apply_discount",
                action_args={"discount_pct": 15},
                description="Apply a 15.0% discount for Dana",
                risk_reasons=["over the 10% policy"],
                min_role=Role.admin,
                status=ApprovalStatus.pending,
                requested_at=datetime.now(UTC),
                idempotency_key=f"{rid}:sales:discount",
            )
        )
    viewer = await make_member(tenant, Role.viewer)
    hits = (await api.get("/api/search", params={"q": "dana"}, headers=auth_headers(viewer, tenant))).json()
    kinds = {h["kind"]: h for h in hits}
    assert kinds["run"]["href"] == f"/runs/{rid}"
    async with owner_session() as s:
        approval = (await s.execute(select(Approval.id))).scalar_one()
    assert kinds["approval"]["href"] == f"/approvals/{approval}"  # the request itself, not the list
    assert kinds["approval"]["title"].startswith("Apply a 15.0% discount")


async def test_search_requires_a_query(api, tenant) -> None:
    viewer = await make_member(tenant, Role.viewer)
    r = await api.get("/api/search", params={"q": " "}, headers=auth_headers(viewer, tenant))
    assert r.status_code == 200 and r.json() == []


# ---- finding a run by who it was for ------------------------------------------------------------


async def _for(tenant, title: str, payload: dict, minutes_ago: int = 0) -> uuid.UUID:
    """A run set off by an event with these details."""
    rid = await _run(tenant, title, minutes_ago=minutes_ago)
    async with owner_session() as s:
        ev = Event(tenant_id=tenant.id, type="ticket.created", source="web", idempotency_key=str(rid), payload=payload)
        s.add(ev)
        await s.flush()
        (await s.get(Run, rid)).trigger_event_id = ev.id
    return rid


async def _found(api, tenant, q: str) -> set[str]:
    h = auth_headers(await make_member(tenant, Role.viewer, email=f"{uuid.uuid4().hex}@v.test"), tenant)
    page = (await api.get("/api/runs", params={"q": q}, headers=h)).json()
    counts = (await api.get("/api/runs/counts", params={"q": q}, headers=h)).json()
    hits = (await api.get("/api/search", params={"q": q, "limit": 20}, headers=h)).json()
    titles = {r["title"] for r in page["items"]}
    # The list, its counts and the command menu all agree.
    assert counts["all"] == len(titles)
    assert {x["title"] for x in hits if x["kind"] == "run"} == titles
    return titles


async def test_runs_are_found_by_customer_name_email_and_phone(api, tenant) -> None:
    await _for(tenant, "One", {"name": "Ann Lee", "email": "ann.lee@example.com", "phone": "+1 (555) 010-1999"})
    await _for(tenant, "Two", {"email": "ANN.LEE@example.com"})  # only an address, but we know whose it is
    await _for(tenant, "Three", {"name": "Sam Patel", "email": "sam@example.com", "company": "Patel Dental"})
    async with owner_session() as s:
        contact = SbContact(tenant_id=tenant.id, name="Ann Lee", email="ann.lee@example.com", phone="+15550101999")
        s.add(contact)
        await s.flush()
        rid = uuid.uuid4()
        s.add(
            Run(
                id=rid,
                tenant_id=tenant.id,
                title="Four",
                kind="conversation",
                status=RunStatus.completed,
                temporal_workflow_id="c",
                started_at=datetime.now(UTC),
            )
        )
        s.add(
            Conversation(
                tenant_id=tenant.id, channel="sms", external_id="+15550101999", run_id=rid, temporal_workflow_id="c"
            )
        )
    assert await _found(api, tenant, "ann lee") == {"One", "Two", "Four"}
    assert await _found(api, tenant, "ann.lee@example.com") == {"One", "Two", "Four"}
    assert await _found(api, tenant, "555-010-1999") == {"One", "Two", "Four"}  # however it is written
    assert await _found(api, tenant, "patel dental") == {"Three"}
    assert await _found(api, tenant, "nobody") == set()


async def test_finding_people_stays_inside_the_tenant(api, tenant) -> None:
    other = await make_tenant("other")
    await _for(other, "Theirs", {"name": "Ann Lee", "email": "ann@example.com"})
    assert await _found(api, tenant, "ann") == set()


async def test_a_pending_request_is_found_by_customer(api, tenant) -> None:
    rid = await _for(tenant, "Ticket", {"name": "Ann Lee"})
    async with owner_session() as s:
        a = Approval(
            tenant_id=tenant.id,
            run_id=rid,
            step_id="s",
            action_args={},
            description="Refund $750.00",
            risk_reasons=[],
            min_role=Role.operator,
            status=ApprovalStatus.pending,
            requested_at=datetime.now(UTC),
            idempotency_key="k",
        )
        s.add(a)
        await s.flush()
        href = f"/approvals/{a.id}"
    h = auth_headers(await make_member(tenant, Role.viewer), tenant)
    hits = (await api.get("/api/search", params={"q": "ann"}, headers=h)).json()
    assert [x["href"] for x in hits if x["kind"] == "approval"] == [href]


async def test_an_agent_hit_opens_that_agent(api, tenant) -> None:
    async with owner_session() as s:
        a = Agent(tenant_id=tenant.id, name="Billing ops", key="ops", role=AgentRole.ops, model="claude-opus-5-5")
        s.add(a)
        await s.flush()
        href = f"/agents/{a.id}"
    h = auth_headers(await make_member(tenant, Role.viewer), tenant)
    assert [x["href"] for x in (await api.get("/api/search", params={"q": "billing"}, headers=h)).json()] == [href]


# ---- paging -------------------------------------------------------------------------------------


async def test_archived_workflows_and_their_schedules_are_left_out(api, tenant) -> None:
    h = auth_headers(await make_member(tenant, Role.admin), tenant)
    body = {**GOLDEN, "name": "Invoice sweep"}
    wid = await make_workflow(tenant, body)
    cadence = {"kind": "daily", "times": ["09:00"]}
    task = {"name": "Invoice sweep at nine", "target": "workflow", "workflow_id": str(wid), "cadence": cadence}
    assert (await api.post("/api/schedules", headers=h, json=task)).status_code == 201

    async def found() -> list[tuple[str, str]]:
        hits = (await api.get("/api/search", params={"q": "invoice"}, headers=h)).json()
        return [(x["kind"], x["subtitle"]) for x in hits]

    assert await found() == [("workflow", "Runs on lead.created"), ("schedule", "Every day at 09:00")]
    async with owner_session() as s:
        (await s.get(Workflow, wid)).enabled = False
    assert await found() == [("workflow", "Turned off"), ("schedule", "Its workflow is off")]
    async with owner_session() as s:
        (await s.get(Workflow, wid)).archived_at = datetime.now(UTC)
    assert await found() == []


async def test_paging_never_skips_runs_that_started_together(api, tenant) -> None:
    at = datetime.now(UTC)
    async with owner_session() as s:
        for i in range(7):
            s.add(
                Run(tenant_id=tenant.id, title=str(i), temporal_workflow_id=f"p{i}", started_at=at, status="completed")
            )
    h = auth_headers(await make_member(tenant, Role.viewer), tenant)
    seen, cursor = [], None
    for _ in range(10):
        params = {"limit": 3} | ({"before": cursor} if cursor else {})
        page = (await api.get("/api/runs", params=params, headers=h)).json()
        seen += [r["title"] for r in page["items"]]
        if not (cursor := page["next_cursor"]):
            break
    assert sorted(seen) == [str(i) for i in range(7)]


async def test_a_plain_time_still_pages(api, tenant) -> None:
    await _run(tenant, "old", minutes_ago=60)
    await _run(tenant, "new")
    h = auth_headers(await make_member(tenant, Role.viewer), tenant)
    before = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    page = (await api.get("/api/runs", params={"before": before}, headers=h)).json()
    assert [r["title"] for r in page["items"]] == ["old"]
    assert (await api.get("/api/runs", params={"before": "yesterday"}, headers=h)).status_code == 422
