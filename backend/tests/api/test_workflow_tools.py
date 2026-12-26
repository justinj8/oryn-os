"""Builder tools over HTTP: check, preview, version history, diff and rollback."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentRole, AuditLog, Event, Run, RunStatus
from tests.builder.goldens import GOLDENS
from tests.factories import auth_headers, make_member
from tests.workflow_factory import make_workflow

LEAD = GOLDENS[0][1]
TICKET = GOLDENS[1][1]


async def _admin(tenant) -> dict:
    return auth_headers(await make_member(tenant, Role.admin), tenant)


async def test_check_reports_missing_agents_duplicate_triggers_and_unanswerable_approvals(client, tenant) -> None:
    h = await _admin(tenant)
    async with owner_session() as s:
        for a in (await s.execute(select(Agent).where(Agent.role == AgentRole.scheduler))).scalars():
            a.enabled = False
    await make_workflow(tenant, LEAD)
    gated = {
        **LEAD,
        "steps": [
            {"id": "gate", "type": "approval", "description": "Owner sign-off", "min_role": "owner"},
            *LEAD["steps"],
        ],
    }
    r = await client.post("/api/workflows/check", headers=h, json={"definition": gated})
    assert r.status_code == 200, r.text
    body = r.json()
    msgs = [f["message"] for f in body["findings"]]
    assert body["errors"] == []
    assert any("no enabled scheduler agent" in m for m in msgs)
    assert any("also starts on lead.created" in m for m in msgs)
    assert any("No one in this workspace is an owner" in m and "'Owner sign-off'" in m for m in msgs)


async def test_check_ignores_the_workflow_being_edited(client, tenant) -> None:
    h = await _admin(tenant)
    wid = await make_workflow(tenant, LEAD)
    r = await client.post("/api/workflows/check", headers=h, json={"definition": LEAD, "workflow_id": str(wid)})
    assert not any("also starts" in f["message"] for f in r.json()["findings"])


async def test_check_returns_validation_errors_instead_of_failing(client, tenant) -> None:
    h = await _admin(tenant)
    bad = {"name": "x", "trigger": {"event": "e"}, "steps": [{"id": "a", "type": "wait", "seconds": 5, "next": "zz"}]}
    r = await client.post("/api/workflows/check", headers=h, json={"definition": bad})
    assert r.status_code == 200 and r.json()["errors"] == ["step 'a' points to unknown step 'zz'"]
    r = await client.post("/api/workflows/check", headers=h, json={"definition": {"name": "x"}})
    assert r.status_code == 200 and any("trigger" in e for e in r.json()["errors"])


async def test_draft_includes_findings(client, tenant) -> None:
    h = await _admin(tenant)
    await make_workflow(tenant, LEAD)
    draft = (await client.post("/api/workflows/draft", headers=h, json={"text": GOLDENS[0][0]})).json()
    assert any("also starts on lead.created" in f["message"] for f in draft["findings"])


async def test_draft_and_check_read_the_workflow_back(client, tenant) -> None:
    h = await _admin(tenant)
    text = "When a new lead arrives, have the sales agent qualify it. Then email me a summary. Do a backflip."
    draft = (await client.post("/api/workflows/draft", headers=h, json={"text": text})).json()
    assert draft["explanation"][0] == "When a new lead comes in, Sales is asked to qualify it."
    assert "is emailed a summary" in draft["explanation"][1] and "@" in draft["explanation"][1]  # "me" is an address
    assert [x["text"] for x in draft["left_out"]] == ["Do a backflip"]
    checked = await client.post("/api/workflows/check", headers=h, json={"definition": draft["definition"]})
    assert checked.json()["explanation"] == draft["explanation"]
    broken = await client.post(
        "/api/workflows/check", headers=h, json={"definition": {**draft["definition"], "steps": []}}
    )
    assert broken.json()["explanation"] == []


async def test_a_very_long_request_is_refused_not_read(client, tenant) -> None:
    r = await client.post("/api/workflows/draft", headers=await _admin(tenant), json={"text": "When " * 1000})
    assert r.status_code == 422


async def test_check_uses_recent_events_and_who_is_in_the_workspace(client, tenant) -> None:
    h = await _admin(tenant)
    for i in range(3):
        await _event(tenant, {"name": str(i)}, None)
    steps = [
        {"id": "big", "type": "condition", "if": "trigger.budget_usd > 100", "then": "tell", "else": "end"},
        {"id": "tell", "type": "notify", "channel": "email", "to": "role:owner", "message": "A big one"},
    ]
    body = {"definition": {"name": "x", "trigger": {"event": "lead.created"}, "steps": steps}}
    found = {
        f["step_id"]: f["message"]
        for f in (await client.post("/api/workflows/check", headers=h, json=body)).json()["findings"]
    }
    assert "None of the last 3 lead.created events had 'budget_usd'" in found["big"]
    assert found["tell"] == "No one in this workspace is an owner, so this email has no one to go to."


async def test_two_schedules_are_not_reported_as_the_same_trigger(client, tenant) -> None:
    h = await _admin(tenant)
    weekly = {**LEAD, "trigger": {"event": "schedule.weekly"}}
    await make_workflow(tenant, weekly)
    r = await client.post("/api/workflows/check", headers=h, json={"definition": weekly})
    assert not any("also starts" in f["message"] for f in r.json()["findings"])


async def _event(tenant, payload: dict, blackboard: dict | None) -> uuid.UUID:
    eid = uuid.uuid4()
    async with owner_session() as s:
        s.add(
            Event(
                id=eid, tenant_id=tenant.id, type="lead.created", source="t", idempotency_key=str(eid), payload=payload
            )
        )
        await s.flush()
        if blackboard is not None:
            rid = uuid.uuid4()
            s.add(
                Run(
                    id=rid,
                    tenant_id=tenant.id,
                    temporal_workflow_id=f"wf-{rid}",
                    trigger_event_id=eid,
                    started_at=datetime.now(UTC),
                    status=RunStatus.completed,
                    blackboard=blackboard,
                )
            )
    return eid


async def test_preview_uses_recent_events_and_their_runs(client, tenant) -> None:
    h = auth_headers(await make_member(tenant, Role.viewer), tenant)
    await _event(tenant, {"name": "a"}, {"qualified": True})
    await _event(tenant, {"name": "b"}, {"qualified": True})
    await _event(tenant, {"name": "c"}, {"qualified": False})
    await _event(tenant, {"name": "d"}, None)  # never ran: decided without the agents' facts
    r = await client.post("/api/workflows/preview", headers=h, json={"definition": LEAD, "limit": 10})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sampled"] == 4
    ends = {p["steps"][-1]: p["count"] for p in body["paths"]}
    assert ends == {"scheduler": 2, "notify_email": 2}
    assert sum(p["guessed"] for p in body["paths"]) == 1


async def test_preview_rejects_invalid_definitions(client, tenant) -> None:
    h = await _admin(tenant)
    r = await client.post("/api/workflows/preview", headers=h, json={"definition": {"name": "x"}})
    assert r.status_code == 422


async def test_history_diff_and_rollback(client, tenant) -> None:
    h = await _admin(tenant)
    wid = (await client.post("/api/workflows", headers=h, json={"definition": LEAD})).json()["id"]
    changed = {**LEAD, "steps": [{**LEAD["steps"][0], "goal": "Qualify only"}, *LEAD["steps"][1:]]}
    assert (
        await client.post(f"/api/workflows/{wid}/versions", headers=h, json={"definition": changed})
    ).status_code == 201

    v1 = (await client.get(f"/api/workflows/{wid}/versions/1", headers=h)).json()
    assert v1["version"] == 1 and v1["definition"]["steps"][0]["goal"] == LEAD["steps"][0]["goal"]
    assert (await client.get(f"/api/workflows/{wid}/versions/9", headers=h)).status_code == 404

    diff = (await client.get(f"/api/workflows/{wid}/diff", headers=h)).json()  # defaults: previous → current
    assert (diff["from_version"], diff["to_version"]) == (1, 2)
    assert [c["path"] for c in diff["changes"]] == ["steps.sales.goal"]
    assert (await client.get(f"/api/workflows/{wid}/diff?from_version=1&to_version=7", headers=h)).status_code == 404

    r = await client.post(f"/api/workflows/{wid}/rollback", headers=h, json={"version": 1})
    assert r.status_code == 201, r.text
    detail = r.json()
    assert detail["current_version"] == 3 and detail["definition"]["steps"][0]["goal"] == LEAD["steps"][0]["goal"]
    assert detail["source_text"] == "Rolled back to version 1."
    async with owner_session() as s:
        actions = (await s.execute(select(AuditLog).where(AuditLog.action == "workflow.rolled_back"))).all()
    assert len(actions) == 1


async def test_rollback_to_the_current_definition_is_refused(client, tenant) -> None:
    h = await _admin(tenant)
    wid = (await client.post("/api/workflows", headers=h, json={"definition": LEAD})).json()["id"]
    r = await client.post(f"/api/workflows/{wid}/rollback", headers=h, json={"version": 1})
    assert r.status_code == 409


async def test_saving_an_unchanged_version_is_refused(client, tenant) -> None:
    h = await _admin(tenant)
    wid = (await client.post("/api/workflows", headers=h, json={"definition": LEAD})).json()["id"]
    r = await client.post(f"/api/workflows/{wid}/versions", headers=h, json={"definition": LEAD})
    assert r.status_code == 409 and "no changes" in r.text


async def test_operators_cannot_roll_back(client, tenant) -> None:
    wid = await make_workflow(tenant, TICKET)
    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    assert (await client.post(f"/api/workflows/{wid}/rollback", headers=op, json={"version": 1})).status_code == 403
