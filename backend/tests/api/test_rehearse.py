"""Rehearsing a whole workflow over HTTP: start one, read it back, and see that nobody else ever hears of it."""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text
from temporalio.service import RPCError

from oryn.core.db import owner_session, tenant_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Approval, AuditLog, Event, Outcome, Run, RunStatus, SbMessage
from oryn.services import rehearsals
from oryn.services.recovery import recover
from oryn.workflows.dsl import WorkflowDefinition
from tests.agents.conftest import LEAD
from tests.factories import auth_headers, make_member, make_tenant
from tests.orchestration.wf_helpers import worker
from tests.workflow_factory import make_workflow

STEPS = [
    {"id": "qualify", "type": "agent", "role": "sales", "goal": "Qualify the lead"},
    {"id": "big", "type": "condition", "if": "trigger.budget_usd > 5000", "then": "ok", "else": "end"},
    {"id": "ok", "type": "approval", "description": "Send the quote", "min_role": "admin"},
    {"id": "rest", "type": "wait", "seconds": 259200},
    {"id": "thanks", "type": "notify", "channel": "email", "template": "thank_you"},
]
LEADS = {"name": "New leads", "trigger": {"event": "lead.created"}, "steps": STEPS}


async def _admin(tenant) -> dict:
    return auth_headers(await make_member(tenant, Role.admin), tenant)


async def _finished(api, h: dict, run_id: str) -> dict:
    for _ in range(240):  # up to a minute
        r = await api.get(f"/api/workflows/rehearsals/{run_id}", headers=h)
        assert r.status_code == 200, r.text
        if r.json()["ended_at"]:
            return r.json()
        await asyncio.sleep(0.25)
    raise AssertionError("the rehearsal didn't finish")


async def _rehearse(api, h: dict, body: dict, path: str = "/api/workflows/rehearse") -> dict:
    r = await api.post(path, headers=h, json=body)
    assert r.status_code == 202, r.text
    return await _finished(api, h, r.json()["run_id"])


async def _count(model) -> int:
    async with owner_session() as s:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def test_a_draft_can_be_rehearsed_and_read_back_step_by_step(api, temporal_env, tenant, acts) -> None:
    h = await _admin(tenant)
    async with worker(temporal_env.client, acts):
        out = await _rehearse(api, h, {"definition": LEADS, "example": LEAD})

    assert out["status"] == "completed" and out["ending"] == "It ran to the end."
    assert [(s["id"], s["status"]) for s in out["steps"]] == [(s["id"], "done") for s in STEPS], out
    assert out["name"] == "New leads" and out["workflow_id"] is None and out["example"] == LEAD
    thanks = out["steps"][-1]["lines"][0]
    assert thanks["text"] == f"Would email {LEAD['email']}." and thanks["message"]["subject"] == "Thank you!"
    assert out["steps"][3]["lines"][0]["text"] == "Would wait 3 days. Skipped here."
    said = [x["text"] for x in out["steps"][0]["lines"]]
    assert any(x.startswith("Would first ask a manager whether to take ") for x in said), said
    assert any(x.startswith("Would book “") for x in said), said
    assert any("Would report back: " in x for x in said), said
    # No operator works here, only an admin, who can say yes to what a manager can.
    assert out["problems"] == []
    assert float(out["cost_usd"]) > 0 and out["simulated_cost"] is True
    assert any("offline model" in x for x in out["cannot_tell"])
    assert await _count(SbMessage) == 0 and await _count(Approval) == 0 and await _count(Outcome) == 0


async def test_saying_no_up_front_ends_it_where_the_answer_matters(api, temporal_env, tenant, acts) -> None:
    h = await _admin(tenant)
    async with worker(temporal_env.client, acts):
        body = {"definition": {**LEADS, "steps": STEPS[1:]}, "example": LEAD, "if_asked": "decline"}
        out = await _rehearse(api, h, body)
    assert out["if_asked"] == "decline"
    assert out["ending"] == "It ended at “Ask an admin: Send the quote”, because the answer was no."
    assert [s["status"] for s in out["steps"]] == ["done", "done", "not_reached", "not_reached"]


async def test_what_goes_wrong_comes_first(api, temporal_env, tenant, acts) -> None:
    h = await _admin(tenant)
    steps = [{"id": "chase", "type": "agent", "role": "ops", "goal": "Chase the invoice"}, STEPS[-1]]
    async with worker(temporal_env.client, acts):
        out = await _rehearse(api, h, {"definition": {**LEADS, "steps": steps}, "example": LEAD})
    assert out["status"] == "failed" and out["ending"] == "It stopped before the end."
    assert out["problems"][0]["step_id"] == "chase" and "ops" in out["problems"][0]["text"]
    assert [s["status"] for s in out["steps"]] == ["problem", "not_reached"]


async def test_a_saved_workflow_is_rehearsed_and_nothing_counts_it(api, temporal_env, tenant, acts) -> None:
    h = await _admin(tenant)
    wid = await make_workflow(tenant, LEADS)
    async with owner_session() as s:
        sales = (await s.execute(select(Agent.id).where(Agent.key == "sales"))).scalar_one()

    async def everywhere() -> dict:
        async def get(path: str):
            r = await api.get(path, headers=h)
            assert r.status_code == 200, (path, r.text)
            return r.json()

        overview = await get("/api/metrics/overview")
        overview.pop("generated_at", None)
        today = datetime.now(UTC).date().isoformat()
        return {
            "runs": await get("/api/runs"),
            "of this workflow": await get(f"/api/runs?workflow_id={wid}"),
            "counts": await get("/api/runs/counts"),
            "numbers": overview,
            "scorecard": await get(f"/api/agents/{sales}/stats"),
            "activity": await get("/api/activity"),
            "calendar": (await get(f"/api/calendar?start={today}T00:00:00Z&end={today}T23:59:59Z"))["days"],
            "workflows": [w["runs_total"] for w in await get("/api/workflows")],
            "workflow": (await get(f"/api/workflows/{wid}"))["runs_total"],
            "search": [x for x in await get("/api/search?q=New leads") if x["kind"] == "run"],
        }

    before = await everywhere()
    async with worker(temporal_env.client, acts):
        out = await _rehearse(api, h, {"example": LEAD}, f"/api/workflows/{wid}/rehearse")
    assert out["workflow_id"] == str(wid) and out["status"] == "completed"
    after = await everywhere()
    for place, was in before.items():
        if place != "activity":  # the audit log says somebody rehearsed; that belongs there
            assert after[place] == was, place
    assert not [x for x in after["activity"] if "Rehearsal" in str(x)]

    async with owner_session() as s:
        run = await s.get(Run, uuid.UUID(out["run_id"]))
        audit = (await s.execute(select(AuditLog).where(AuditLog.action == "workflow.rehearsed"))).scalar_one()
    assert run.kind == "practice" and run.workflow_id is None and run.trigger_event_id is None
    assert audit.target_id == wid and audit.after["run_id"] == out["run_id"] and audit.after["name"] == "New leads"


async def test_only_admins_rehearse_and_only_what_could_run(api, tenant) -> None:
    h = await _admin(tenant)
    wid = await make_workflow(tenant, LEADS)
    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    for path, body in (
        ("/api/workflows/rehearse", {"definition": LEADS, "example": {}}),
        (f"/api/workflows/{wid}/rehearse", {"example": {}}),
        ("/api/workflows/rehearse/example", {"definition": LEADS}),
    ):
        assert (await api.post(path, headers=op, json=body)).status_code == 403, path
    bad = {**LEADS, "steps": [{**STEPS[3], "next": "nowhere"}]}
    r = await api.post("/api/workflows/rehearse", headers=h, json={"definition": bad, "example": {}})
    assert r.status_code == 422 and "nowhere" in r.text
    big = {"definition": LEADS, "example": {"body": "x" * 60_000}}
    r = await api.post("/api/workflows/rehearse", headers=h, json=big)
    assert r.status_code == 422 and "too long" in r.text
    null = {"example": {"name": "Da\x00na"}}
    for path, body in (
        ("/api/workflows/rehearse", {"definition": LEADS, **null}),
        (f"/api/workflows/{wid}/rehearse", null),
    ):
        r = await api.post(path, headers=h, json=body)
        assert r.status_code == 422 and "null character" in r.text, path
    other = await make_tenant("other")
    theirs = auth_headers(await make_member(other, Role.admin), other)
    r = await api.post(f"/api/workflows/{wid}/rehearse", headers=theirs, json={"example": {}})
    assert r.status_code == 404
    await api.patch(f"/api/workflows/{wid}", headers=h, json={"archived": True})
    r = await api.post(f"/api/workflows/{wid}/rehearse", headers=h, json={"example": {}})
    assert r.status_code == 409 and "archived" in r.text
    assert await _count(Run) == 0


async def test_a_rehearsal_is_only_readable_as_one_and_only_at_home(api, temporal_env, tenant, acts):
    h = await _admin(tenant)
    async with worker(temporal_env.client, acts):
        out = await _rehearse(api, h, {"definition": {**LEADS, "steps": STEPS[3:4]}, "example": {}})
    other = await make_tenant("other")
    theirs = auth_headers(await make_member(other, Role.owner), other)
    assert (await api.get(f"/api/workflows/rehearsals/{out['run_id']}", headers=theirs)).status_code == 404
    viewer = auth_headers(await make_member(tenant, Role.viewer), tenant)
    assert (await api.get(f"/api/workflows/rehearsals/{out['run_id']}", headers=viewer)).status_code == 200
    rid, now = uuid.uuid4(), datetime.now(UTC)
    async with owner_session() as s:  # a run that isn't a rehearsal
        s.add(
            Run(
                id=rid,
                tenant_id=tenant.id,
                temporal_workflow_id=f"wf-{rid}",
                status=RunStatus.completed,
                started_at=now,
            )
        )
    assert (await api.get(f"/api/workflows/rehearsals/{rid}", headers=h)).status_code == 404


async def test_when_it_cant_start_it_says_so_and_leaves_nothing_running(api, tenant, monkeypatch) -> None:
    from temporalio.client import Client

    async def down(*a, **k):
        raise ConnectionError("no engine")

    h = await _admin(tenant)
    monkeypatch.setattr(Client, "start_workflow", down)
    r = await api.post("/api/workflows/rehearse", headers=h, json={"definition": LEADS, "example": {}})
    assert r.status_code == 503 and r.json()["detail"] == "The rehearsal couldn't start. Try again in a minute."
    async with owner_session() as s:
        run = (await s.execute(select(Run))).scalar_one()
    assert run.status == RunStatus.failed and run.ended_at is not None


async def test_the_example_never_shows_a_real_customer_until_somebody_picks_one(api, tenant) -> None:
    h = await _admin(tenant)
    real = {"name": "Marta Quist", "email": "marta@quist.dk", "budget_usd": 9000, "campaign": "spring", "source": "web"}
    async with owner_session() as s:
        for i, payload in enumerate([real, {**real, "name": "Jo Falk", "source": "phone"}]):
            s.add(
                Event(tenant_id=tenant.id, type="lead.created", source="api", idempotency_key=f"k{i}", payload=payload)
            )
        s.add(Event(tenant_id=tenant.id, type="ticket.created", source="api", idempotency_key="t", payload=real))
    filtered = {**LEADS, "trigger": {"event": "lead.created", "filter": {"source": "web"}}}
    r = await api.post("/api/workflows/rehearse/example", headers=h, json={"definition": filtered})
    assert r.status_code == 200, r.text
    out = r.json()
    assert "Quist" not in str(out["example"]) + str(out["fields"]) and "quist" not in str(out["example"])
    assert out["example"]["budget_usd"] > 5000 and out["example"]["source"] == "web"
    assert "campaign" in [f["path"] for f in out["fields"]]
    # Only events that would have started it, newest first, by name.
    assert [(e["label"], e["payload"]) for e in out["past_events"]] == [("Marta Quist", real)]


async def test_a_rehearsal_cannot_be_turned_into_a_real_run(api, temporal_env, tenant, acts):
    """ "Run again" and picking up after a crash both start real runs. Neither may start one from a rehearsal."""
    h = await _admin(tenant)
    wid = await make_workflow(tenant, LEADS)
    async with worker(temporal_env.client, acts):
        out = await _rehearse(api, h, {"example": LEAD}, f"/api/workflows/{wid}/rehearse")
    seen = (await api.get(f"/api/runs/{out['run_id']}", headers=h)).json()
    assert seen["rerunnable"] is False
    assert (await api.post(f"/api/runs/{out['run_id']}/rerun", headers=h, json={})).status_code == 422
    assert await _count(Run) == 1

    async with tenant_session(tenant.id) as s:  # saved, and then the process died before starting it
        lost = rehearsals.begin(s, tenant.id, None, WorkflowDefinition.model_validate(LEADS), LEAD, "approve", wid)
    async with owner_session() as s:
        await s.execute(text("update runs set created_at = created_at - interval '5 minutes'"))
    await recover(temporal_env.client, tenant.id)
    async with owner_session() as s:
        run = await s.get(Run, lost.run_id)
    assert run.status == RunStatus.failed and run.ended_at
    with pytest.raises(RPCError):  # nothing by that id was ever started
        await temporal_env.client.get_workflow_handle(run.temporal_workflow_id).describe()
