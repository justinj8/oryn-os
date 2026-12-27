"""Scheduled tasks and the calendar over HTTP."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import (
    DEFAULT_TIMEZONE,
    Approval,
    ApprovalStatus,
    AuditLog,
    Run,
    RunStatus,
    SbCalendarEvent,
    Schedule,
    Tenant,
)
from tests.factories import auth_headers, make_member, make_tenant
from tests.workflow_factory import make_workflow

DAILY_9 = {"kind": "daily", "times": ["09:00"]}
TASK = {
    "name": "Invoice sweep",
    "target": "agent_task",
    "agent_role": "reporting",
    "goal": "Chase overdue invoices",
    "cadence": DAILY_9,
}


async def _h(tenant, role=Role.admin) -> dict:
    return auth_headers(await make_member(tenant, role), tenant)


async def test_create_describes_plans_and_starts_the_scheduler(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    r = await api.post("/api/schedules", headers=h, json={**TASK, "timezone": "America/New_York", "model": "grok-4.7"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["description"] == "Every day at 09:00" and len(body["next_runs"]) == 3
    assert body["model"] == "grok-4.7" and body["overlap"] == "skip" and body["catch_up"] is True
    from oryn.services.schedules import scheduler_id

    info = await temporal_env.client.get_workflow_handle(scheduler_id(tenant.id, uuid.UUID(body["id"]))).describe()
    assert info.status.name == "RUNNING"


async def test_tasks_are_validated(api, tenant) -> None:
    h = await _h(tenant)
    cases = [
        ({**TASK, "cadence": {"kind": "cron", "cron": "0 0 30 2 *"}}, "never runs"),
        ({**TASK, "model": "mystery-9"}, "unknown model"),
        ({**TASK, "target": "workflow"}, "workflow_id"),
        ({**TASK, "goal": " "}, "goal"),
        ({**TASK, "approval_role": "viewer"}, "viewers"),
        ({**TASK, "timezone": "Mars/Base"}, "unknown time zone"),
        ({**TASK, "target": "workflow", "workflow_id": str(uuid.uuid4())}, "doesn't exist"),
    ]
    for body, why in cases:
        r = await api.post("/api/schedules", headers=h, json=body)
        assert r.status_code == 422 and why in r.text, (why, r.text)
    viewer = await _h(tenant, Role.viewer)
    assert (await api.post("/api/schedules", headers=viewer, json=TASK)).status_code == 403


async def test_preview_explains_any_cadence(api, tenant) -> None:
    h = await _h(tenant, Role.viewer)
    r = (
        await api.post(
            "/api/schedules/preview", headers=h, json={"cadence": {"kind": "interval", "every": 15, "unit": "minutes"}}
        )
    ).json()
    assert r["description"] == "Every 15 minutes" and len(r["next_runs"]) == 5 and r["errors"] == []
    bad = (
        await api.post("/api/schedules/preview", headers=h, json={"cadence": DAILY_9, "timezone": "Nope/Nope"})
    ).json()
    assert bad["errors"] == ["unknown time zone 'Nope/Nope'"] and bad["next_runs"] == []


async def test_edit_skip_pause_run_now_and_delete(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    created = (await api.post("/api/schedules", headers=h, json=TASK)).json()
    sid = created["id"]
    first = created["next_runs"][0]

    skipped = await api.post(f"/api/schedules/{sid}/skip", headers=h, json={"occurrence": first})
    assert skipped.status_code == 200 and first not in skipped.json()["next_runs"]
    assert datetime.fromisoformat(first).isoformat() in [
        datetime.fromisoformat(x).isoformat() for x in skipped.json()["skip_occurrences"]
    ]
    not_due = await api.post(f"/api/schedules/{sid}/skip", headers=h, json={"occurrence": "2026-12-01T09:17:00Z"})
    assert not_due.status_code == 422

    edited = (
        await api.patch(
            f"/api/schedules/{sid}",
            headers=h,
            json={"cadence": {"kind": "weekly", "weekdays": [0], "times": ["10:00"]}},
        )
    ).json()
    assert edited["description"] == "Every Monday at 10:00" and edited["skip_occurrences"] == []
    async with owner_session() as s:
        assert (await s.get(Schedule, uuid.UUID(sid))).generation == 2

    paused = (await api.patch(f"/api/schedules/{sid}", headers=h, json={"enabled": False})).json()
    assert paused["enabled"] is False and paused["next_runs"] == []

    op = await _h(tenant, Role.operator)
    run = await api.post(f"/api/schedules/{sid}/run-now", headers=op)
    assert run.status_code == 202, run.text
    async with owner_session() as s:
        row = await s.get(Run, uuid.UUID(run.json()["run_id"]))
        assert (row.kind, row.schedule_id) == ("task", uuid.UUID(sid))
        assert (await s.get(Schedule, uuid.UUID(sid))).run_count == 0

    assert (await api.delete(f"/api/schedules/{sid}", headers=h)).status_code == 204
    assert (await api.get(f"/api/schedules/{sid}", headers=h)).status_code == 404
    async with owner_session() as s:
        actions = (await s.execute(select(AuditLog.action).where(AuditLog.target_type == "schedule"))).scalars().all()
    assert {"schedule.created", "schedule.updated", "schedule.skipped", "schedule.run_now", "schedule.deleted"} <= set(
        actions
    )


async def test_a_skipped_run_stays_skipped_when_something_else_changes(api, tenant, temporal_env) -> None:
    h, op = await _h(tenant), await _h(tenant, Role.operator)
    made = (await api.post("/api/schedules", headers=h, json={**TASK, "timezone": "UTC"})).json()
    holiday = made["next_runs"][0]
    await api.post(f"/api/schedules/{made['id']}/skip", headers=op, json={"occurrence": holiday})
    # The page sends everything it shows, so the cadence and time zone come along unchanged.
    whole = {k: made[k] for k in ("name", "goal", "cadence", "timezone", "starts_at", "ends_at", "max_runs", "overlap")}
    saved = await api.patch(f"/api/schedules/{made['id']}", headers=h, json={**whole, "goal": "Chase, politely"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["goal"] == "Chase, politely" and holiday not in saved.json()["next_runs"]
    assert len(saved.json()["skip_occurrences"]) == 1
    # The same times on another clock are other moments, so nothing skipped is left.
    moved = await api.patch(f"/api/schedules/{made['id']}", headers=h, json={**whole, "timezone": "America/New_York"})
    assert moved.json()["skip_occurrences"] == []


async def test_operators_can_pause_and_resume(api, tenant, temporal_env) -> None:
    from oryn.services.schedules import scheduler_id

    sid = (await api.post("/api/schedules", headers=await _h(tenant), json=TASK)).json()["id"]
    timer = temporal_env.client.get_workflow_handle(scheduler_id(tenant.id, uuid.UUID(sid)))
    op, viewer = await _h(tenant, Role.operator), await _h(tenant, Role.viewer)

    assert (await api.post(f"/api/schedules/{sid}/pause", headers=viewer)).status_code == 403
    paused = await api.post(f"/api/schedules/{sid}/pause", headers=op)
    assert paused.status_code == 200, paused.text
    assert paused.json()["enabled"] is False and paused.json()["next_runs"] == []
    assert (await timer.describe()).status.name != "RUNNING"
    # Pressing it twice changes nothing more.
    assert (await api.post(f"/api/schedules/{sid}/pause", headers=op)).json()["enabled"] is False

    resumed = (await api.post(f"/api/schedules/{sid}/resume", headers=op)).json()
    assert resumed["enabled"] is True and len(resumed["next_runs"]) == 3
    assert (await timer.describe()).status.name == "RUNNING"
    async with owner_session() as s:
        actions = (await s.execute(select(AuditLog.action).order_by(AuditLog.created_at))).scalars().all()
        assert actions == ["schedule.created", "schedule.paused", "schedule.resumed"]
        assert (await s.get(Schedule, uuid.UUID(sid))).generation == 3


async def test_a_schedule_with_no_runs_left_says_why_it_cannot_resume(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    sid = (await api.post("/api/schedules", headers=h, json=TASK)).json()["id"]
    await api.post(f"/api/schedules/{sid}/pause", headers=h)
    async with owner_session() as s:
        (await s.get(Schedule, uuid.UUID(sid))).ends_at = datetime.now(UTC) - timedelta(days=1)
    r = await api.post(f"/api/schedules/{sid}/resume", headers=h)
    assert r.status_code == 422 and r.json()["detail"]["errors"]
    assert (await api.get(f"/api/schedules/{sid}", headers=h)).json()["enabled"] is False


async def test_every_monday_workflows_get_a_schedule(api, tenant) -> None:
    h = await _h(tenant)
    weekly = {
        "name": "KPIs",
        "trigger": {"event": "schedule.weekly"},
        "steps": [{"id": "r", "type": "agent", "role": "reporting", "goal": "Send KPIs"}],
    }
    wid = (await api.post("/api/workflows", headers=h, json={"definition": weekly})).json()["id"]
    listed = (await api.get("/api/schedules", headers=h)).json()
    assert [(s["workflow_id"], s["description"], s["workflow_name"]) for s in listed] == [
        (wid, "Every Monday at 09:00", "KPIs")
    ]
    again = {**weekly, "steps": [{**weekly["steps"][0], "goal": "Send KPIs to the owner"}]}
    await api.post(f"/api/workflows/{wid}/versions", headers=h, json={"definition": again})
    assert len((await api.get("/api/schedules", headers=h)).json()) == 1  # not duplicated


async def test_a_workflow_runs_on_the_days_and_times_it_says_in_the_workspace_zone(api, tenant) -> None:
    async with owner_session() as s:
        (await s.get(Tenant, tenant.id)).settings = {"timezone": "America/Chicago"}
    cadence = {"kind": "weekly", "weekdays": [1], "times": ["16:00"]}
    d = {
        "name": "Tuesday report",
        "trigger": {"event": "schedule.weekly", "cadence": cadence},
        "steps": [{"id": "r", "type": "agent", "role": "reporting", "goal": "Send KPIs"}],
    }
    h = await _h(tenant)
    assert (await api.post("/api/workflows", headers=h, json={"definition": d})).status_code == 201
    (sched,) = (await api.get("/api/schedules", headers=h)).json()
    assert (sched["description"], sched["timezone"]) == ("Every Tuesday at 16:00", "America/Chicago")


REPORT = [{"id": "r", "type": "agent", "role": "reporting", "goal": "Send KPIs"}]


def _every(*weekdays: int, at: str = "09:00", name: str = "Report") -> dict:
    cadence = {"kind": "weekly", "weekdays": list(weekdays), "times": [at]}
    return {"definition": {"name": name, "trigger": {"event": "schedule.weekly", "cadence": cadence}, "steps": REPORT}}


async def test_the_schedule_a_workflow_made_follows_its_timetable(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    wid = (await api.post("/api/workflows", headers=h, json=_every(0))).json()["id"]
    versions = f"/api/workflows/{wid}/versions"

    async def only() -> dict:
        (sched,) = (await api.get("/api/schedules", headers=h)).json()
        return sched

    first = await only()
    assert (await api.post(versions, headers=h, json=_every(1, 3, at="16:00", name="KPIs"))).status_code == 201
    moved = await only()
    assert moved["id"] == first["id"] and moved["name"] == "KPIs"
    assert moved["description"] == "Tuesdays and Thursdays at 16:00"
    async with owner_session() as s:
        assert (await s.get(Schedule, uuid.UUID(first["id"]))).generation == 2  # the old timer can't fire

    # Rolling back moves it back too.
    assert (await api.post(f"/api/workflows/{wid}/rollback", headers=h, json={"version": 1})).status_code == 201
    assert (await only())["description"] == "Every Monday at 09:00"

    # A workflow that now starts on an event has no timetable, and gets it back if it's scheduled again.
    event = {"definition": {"name": "Report", "trigger": {"event": "lead.created"}, "steps": REPORT}}
    await api.post(versions, headers=h, json=event)
    assert (await only())["enabled"] is False
    await api.post(versions, headers=h, json=_every(4))
    back = await only()
    assert (back["enabled"], back["description"]) == (True, "Every Friday at 09:00")


async def test_a_schedule_a_person_changed_is_left_alone(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    wid = (await api.post("/api/workflows", headers=h, json=_every(0))).json()["id"]
    (sched,) = (await api.get("/api/schedules", headers=h)).json()
    url = f"/api/schedules/{sched['id']}"
    await api.patch(url, headers=h, json={"cadence": DAILY_9})
    await api.post(f"/api/workflows/{wid}/versions", headers=h, json=_every(2))
    assert (await api.get(url, headers=h)).json()["description"] == "Every day at 09:00"


async def test_a_paused_schedule_stays_paused_when_its_timetable_changes(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    wid = (await api.post("/api/workflows", headers=h, json=_every(0))).json()["id"]
    (sched,) = (await api.get("/api/schedules", headers=h)).json()
    url = f"/api/schedules/{sched['id']}"
    await api.patch(url, headers=h, json={"enabled": False})
    await api.post(f"/api/workflows/{wid}/versions", headers=h, json=_every(2))
    got = (await api.get(url, headers=h)).json()
    assert (got["enabled"], got["description"]) == (False, "Every Wednesday at 09:00")


async def test_turning_the_workflow_back_on_clears_why_it_did_not_run(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    wid = (await api.post("/api/workflows", headers=h, json=_every(0))).json()["id"]
    (sched,) = (await api.get("/api/schedules", headers=h)).json()
    await api.patch(f"/api/workflows/{wid}", headers=h, json={"enabled": False})
    r = await api.post(f"/api/schedules/{sched['id']}/run-now", headers=h)
    assert r.status_code == 409 and "its workflow is off" in r.text
    async with owner_session() as s:
        (await s.get(Schedule, uuid.UUID(sched["id"]))).last_outcome = "workflow_off"
    await api.patch(f"/api/workflows/{wid}", headers=h, json={"enabled": True})
    assert (await api.get(f"/api/schedules/{sched['id']}", headers=h)).json()["last_outcome"] is None


async def test_a_schedule_whose_workflow_is_off_or_archived_shows_no_runs(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    wid = (await api.post("/api/workflows", headers=h, json=_every(0))).json()["id"]
    (sched,) = (await api.get("/api/schedules", headers=h)).json()
    task = (await api.post("/api/schedules", headers=h, json=TASK)).json()
    assert (sched["workflow_state"], len(sched["next_runs"])) == ("on", 3)
    assert task["workflow_state"] is None
    now = datetime.now(UTC)
    month = {"start": now.isoformat(), "end": (now + timedelta(days=30)).isoformat(), "layers": "scheduled"}

    async def coming_up() -> set[str]:
        items = (await api.get("/api/calendar", headers=h, params=month)).json()["items"]
        return {i["schedule_id"] for i in items}

    assert await coming_up() == {sched["id"], task["id"]}

    await api.patch(f"/api/workflows/{wid}", headers=h, json={"enabled": False})
    off = next(x for x in (await api.get("/api/schedules", headers=h)).json() if x["id"] == sched["id"])
    # Still on itself, so it picks up again with the workflow, but nothing will run until then.
    assert (off["enabled"], off["workflow_state"], off["next_runs"]) == (True, "off", [])
    assert await coming_up() == {task["id"]}

    await api.patch(f"/api/workflows/{wid}", headers=h, json={"archived": True})
    assert [x["id"] for x in (await api.get("/api/schedules", headers=h)).json()] == [task["id"]]
    kept = (await api.get(f"/api/schedules/{sched['id']}", headers=h)).json()
    assert (kept["workflow_state"], kept["next_runs"]) == ("archived", [])
    r = await api.post(f"/api/schedules/{sched['id']}/run-now", headers=h)
    assert r.status_code == 409 and "archived" in r.json()["detail"]
    assert await coming_up() == {task["id"]}
    async with owner_session() as s:
        assert (await s.execute(select(AuditLog).where(AuditLog.action == "schedule.run_now"))).first() is None


async def test_a_timetable_that_never_runs_cannot_be_saved(api, tenant) -> None:
    d = _every(0)
    d["definition"]["trigger"]["cadence"] = {"kind": "cron", "cron": "0 0 30 2 *"}
    r = await api.post("/api/workflows", headers=await _h(tenant), json=d)
    assert r.status_code == 422 and "never runs" in r.text


# ---------------------------------------------------------------- calendar


async def test_calendar_shows_every_layer(api, tenant) -> None:
    h = await _h(tenant)
    now = datetime.now(UTC).replace(microsecond=0)
    sid = (
        await api.post(
            "/api/schedules", headers=h, json={**TASK, "cadence": {"kind": "interval", "every": 6, "unit": "hours"}}
        )
    ).json()["id"]
    wid = await make_workflow(
        tenant, {"name": "w", "trigger": {"event": "e"}, "steps": [{"id": "x", "type": "wait", "seconds": 60}]}
    )
    async with owner_session() as s:
        past = Run(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            temporal_workflow_id="p",
            started_at=now - timedelta(hours=2),
            status=RunStatus.completed,
            schedule_id=uuid.UUID(sid),
            title="Invoice sweep · earlier",
        )
        sleeping = Run(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            workflow_id=wid,
            temporal_workflow_id="z",
            started_at=now,
            status=RunStatus.running,
            wake_at=now + timedelta(hours=3),
            title="Follow-up",
        )
        s.add_all([past, sleeping])
        await s.flush()
        s.add(
            SbCalendarEvent(
                tenant_id=tenant.id,
                title="Consult with Dana",
                starts_at=now + timedelta(hours=5),
                ends_at=now + timedelta(hours=5, minutes=30),
                status="confirmed",
            )
        )
        s.add(
            Approval(
                tenant_id=tenant.id,
                run_id=sleeping.id,
                step_id="x",
                kind="question",
                description="Which invoice?",
                idempotency_key="k",
                min_role=Role.operator,
                status=ApprovalStatus.pending,
                requested_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
    r = await api.get(
        "/api/calendar",
        headers=h,
        params={"start": (now - timedelta(days=1)).isoformat(), "end": (now + timedelta(days=1)).isoformat()},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    kinds = {i["kind"] for i in body["items"]}
    assert kinds == {"scheduled", "run", "booking", "timer", "deadline"}
    assert sum(1 for i in body["items"] if i["kind"] == "scheduled") >= 3
    deadline = next(i for i in body["items"] if i["kind"] == "deadline")
    assert (
        deadline["title"] == "Which invoice?"
        and deadline["href"].startswith("/approvals/")
        and "Escalates" in deadline["subtitle"]
    )
    assert next(i for i in body["items"] if i["kind"] == "timer")["title"] == "Follow-up resumes"
    assert sum(d["runs"] for d in body["days"]) == 2
    only = (
        await api.get(
            "/api/calendar",
            headers=h,
            params={"start": now.isoformat(), "end": (now + timedelta(days=1)).isoformat(), "layers": "bookings"},
        )
    ).json()
    assert {i["kind"] for i in only["items"]} == {"booking"}


async def test_calendar_rejects_bad_ranges(api, tenant) -> None:
    h = await _h(tenant, Role.viewer)
    now = datetime.now(UTC)
    for params in (
        {"start": now.isoformat(), "end": (now - timedelta(hours=1)).isoformat()},
        {"start": now.isoformat(), "end": (now + timedelta(days=90)).isoformat()},
        {"start": now.isoformat(), "end": (now + timedelta(days=1)).isoformat(), "layers": "weather"},
    ):
        assert (await api.get("/api/calendar", headers=h, params=params)).status_code == 422


async def test_blocked_time_is_never_booked(api, tenant) -> None:
    import random

    from oryn.connectors.registry import build_connector_set
    from oryn.core.config import Settings
    from oryn.core.db import tenant_session

    op = await _h(tenant, Role.operator)
    now = datetime.now(UTC)
    start = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    r = await api.post(
        "/api/calendar/blocks",
        headers=op,
        json={
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(days=4)).isoformat(),
            "title": "Team offsite",
        },
    )
    assert r.status_code == 201, r.text
    async with tenant_session(tenant.id) as s:
        cs = await build_connector_set(s, tenant.id, Settings(), now=lambda: now, rng=random.Random(1))
        slots = await cs.calendar.find_slots(30, 6, "any")
    assert slots and all(not (start <= sl.starts_at < start + timedelta(days=4)) for sl in slots)
    async with owner_session() as s:
        booking = SbCalendarEvent(
            tenant_id=tenant.id, title="Consult", starts_at=now, ends_at=now + timedelta(minutes=30), status="confirmed"
        )
        s.add(booking)
    assert (await api.delete(f"/api/calendar/blocks/{booking.id}", headers=op)).status_code == 404  # bookings stay
    assert (await api.delete(f"/api/calendar/blocks/{r.json()['id']}", headers=op)).status_code == 204
    bad = await api.post(
        "/api/calendar/blocks", headers=op, json={"starts_at": start.isoformat(), "ends_at": start.isoformat()}
    )
    assert bad.status_code == 422


async def test_new_tasks_default_to_the_workspace_time_zone(api, tenant) -> None:
    h = await _h(tenant, Role.viewer)
    assert (await api.get("/api/schedules/defaults", headers=h)).json() == {"timezone": "America/New_York"}


async def test_a_workspace_with_no_time_zone_set_uses_the_calendars(api) -> None:
    h = await _h(await make_tenant("plain"), Role.viewer)
    assert (await api.get("/api/schedules/defaults", headers=h)).json() == {"timezone": DEFAULT_TIMEZONE}


async def test_the_calendar_says_when_an_agent_a_task_needs_is_paused(api, tenant, temporal_env) -> None:
    h = await _h(tenant)
    task = (await api.post("/api/schedules", headers=h, json=TASK)).json()
    timetable = _every(0)
    timetable["definition"]["steps"][0] = {"id": "chase", "type": "agent", "role": "reporting", "goal": "Chase"}
    wid = (await api.post("/api/workflows", headers=h, json=timetable)).json()["id"]
    other = (await api.post("/api/schedules", headers=h, json={**TASK, "name": "Leads", "agent_role": "sales"})).json()
    reporting = next(a for a in (await api.get("/api/agents", headers=h)).json() if a["key"] == "reporting")
    now = datetime.now(UTC)
    month = {"start": now.isoformat(), "end": (now + timedelta(days=30)).isoformat(), "layers": "scheduled"}

    async def paused() -> set[str]:
        items = (await api.get("/api/calendar", headers=h, params=month)).json()["items"]
        return {i["schedule_id"] for i in items if i["subtitle"].endswith(f" · {reporting['name']} is paused")}

    assert await paused() == set()
    assert (await api.post(f"/api/agents/{reporting['id']}/pause", headers=h, json={"reason": ""})).status_code == 200
    theirs = next(x["id"] for x in (await api.get("/api/schedules", headers=h)).json() if x["workflow_id"] == wid)
    assert await paused() == {task["id"], theirs} and other["id"] not in await paused()
