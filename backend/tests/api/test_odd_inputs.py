"""Odd or overlong input is refused with a reason; it never becomes a server error."""

import uuid

import pytest

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentRole
from tests.factories import auth_headers, make_member

LONG = "x" * 100_000
NOW = "2026-01-05T09:00:00"
SPAN = {"start": f"{NOW}Z", "end": "2026-01-06T09:00:00Z"}
GETS = [
    ("/api/runs", {"q": "x" * 5000}),
    ("/api/runs", {"q": "\x00"}),
    ("/api/runs", {"before": NOW}),
    ("/api/runs", {"before": "0001-01-01T00:00:00+14:00"}),
    ("/api/runs", {"before": "not a cursor"}),
    ("/api/runs", {"limit": "-1"}),
    ("/api/runs", {"limit": "99999999999999999999"}),
    ("/api/runs/counts", {"q": "\x00"}),
    ("/api/approvals", {"limit": "-1"}),
    ("/api/search", {"q": "\x00"}),
    ("/api/search", {"q": "x" * 5000}),
    ("/api/activity", {"limit": "0"}),
    ("/api/activity", {"before": NOW}),
    ("/api/activity", {"before": "0001-01-01T00:00:00+14:00"}),
    ("/api/calendar", {**SPAN, "tz": "x" * 5000}),
    ("/api/calendar", {**SPAN, "tz": "\x00"}),
    ("/api/calendar", {**SPAN, "tz": "../../../etc/passwd"}),
    ("/api/calendar", {**SPAN, "layers": "x" * 5000}),
    ("/api/calendar", {"start": "0001-01-01T00:00:00Z", "end": "0001-01-02T00:00:00Z"}),
    ("/api/calendar", {"start": "9999-12-30T00:00:00Z", "end": "9999-12-31T23:59:59Z"}),
]


@pytest.mark.parametrize("path,params", GETS, ids=lambda x: str(x)[:60])
async def test_odd_queries(api, tenant, path, params) -> None:
    viewer = await make_member(tenant, Role.viewer)
    r = await api.get(path, params=params, headers=auth_headers(viewer, tenant))
    assert r.status_code in (200, 422), r.text[:300]


BLOCK = {"starts_at": f"{NOW}Z", "ends_at": "2026-01-05T10:00:00Z"}
DAILY = {"kind": "daily", "times": ["08:30"]}
TASK = {
    "name": "Sweep",
    "target": "agent_task",
    "agent_role": "ops",
    "goal": "Do it",
    "cadence": DAILY,
    "timezone": "UTC",
}
POSTS = [
    ("/api/schedules", TASK),
    ("/api/calendar/blocks", {**BLOCK, "title": LONG}),
    ("/api/calendar/blocks", {**BLOCK, "title": "a\x00b"}),
    ("/api/schedules", {**TASK, "name": LONG}),
    ("/api/schedules", {**TASK, "name": "a\x00b"}),
    ("/api/schedules", {**TASK, "goal": "a\x00b"}),
    ("/api/schedules", {**TASK, "goal": LONG}),
    ("/api/schedules", {**TASK, "timezone": LONG}),
    ("/api/schedules", {**TASK, "timezone": "a\x00b"}),
    ("/api/schedules", {**TASK, "model": LONG}),
    ("/api/schedules", {**TASK, "agent_role": LONG}),
    ("/api/schedules", {**TASK, "overlap": LONG}),
    ("/api/schedules", {**TASK, "max_runs": 10**12}),
    ("/api/schedules", {**TASK, "payload": {"a": "\x00"}}),
    ("/api/schedules", {**TASK, "starts_at": NOW}),
    ("/api/schedules", {**TASK, "starts_at": "9999-12-31T23:00:00Z"}),
    ("/api/schedules/preview", {"cadence": DAILY, "timezone": LONG}),
    ("/api/schedules/preview", {"cadence": DAILY, "timezone": "a\x00b"}),
    ("/api/schedules/preview", {"cadence": DAILY, "starts_at": NOW}),
    ("/api/schedules/preview", {"cadence": {"kind": "once", "at": NOW}}),
    ("/api/schedules/preview", {"cadence": {"kind": "once", "at": "9999-12-31T23:00:00Z"}}),
    (f"/api/approvals/{uuid.uuid4()}/decision", {"approved": True, "comment": LONG}),
    (f"/api/approvals/{uuid.uuid4()}/decision", {"approved": True, "comment": "a\x00b"}),
]


# Text and numbers Postgres can't store, however they are written.
UNSTORABLE = {
    "null": rb'"a\u0000b"',
    "half an emoji": rb'"\ud83d"',
    "half an emoji, raw": b'"\xed\xa0\xbd"',
    "not a number": b"NaN",
    "infinity": b"1e999",
    "in a key": rb'{"\u0000": 1}',
    "nested": rb'[{"a": [["\udc00"]]}]',
}


@pytest.mark.parametrize("value", UNSTORABLE.values(), ids=UNSTORABLE)
@pytest.mark.parametrize(
    "path", ["/api/auth/login", "/api/chat/acme/sessions/abc/messages", "/api/schedules", "/api/simulate/events"]
)
async def test_what_cannot_be_saved_is_refused_everywhere(api, tenant, path, value) -> None:
    admin = await make_member(tenant, Role.admin)
    h = {**auth_headers(admin, tenant), "Content-Type": "application/json"}
    r = await api.post(path, content=b'{"text": %s}' % value, headers=h)
    assert r.status_code == 422 and "can't be saved" in r.json()["detail"]


async def test_ordinary_text_is_untouched(api, tenant) -> None:
    h = auth_headers(await make_member(tenant, Role.admin), tenant)
    title = "Café 🎉 %00 \\u0000"  # an emoji, and text that only looks like an escape
    r = await api.post("/api/calendar/blocks", json={**BLOCK, "title": title}, headers=h)
    assert r.status_code == 201 and r.json()["title"] == title


async def test_a_null_character_in_a_form_or_an_address_is_refused(api, tenant) -> None:
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert (await api.post("/api/webhooks/twilio/acme/sms", content=b"Body=a%00b", headers=form)).status_code == 422
    assert (await api.get("/api/chat/acme/sessions/%00/messages")).status_code == 422
    assert (await api.get(f"/api/chat/acme/sessions/{'x' * 3000}/messages")).status_code == 422


async def test_numbers_past_the_end_are_refused(api, tenant) -> None:
    h = auth_headers(await make_member(tenant, Role.admin), tenant)
    for method, path, body in [
        ("GET", f"/api/workflows/{uuid.uuid4()}/versions/99999999999", None),
        ("POST", f"/api/agents/{uuid.uuid4()}/versions/99999999999/restore", None),
        ("GET", "/api/memories?limit=-1", None),
        ("POST", f"/api/schedules/{uuid.uuid4()}/skip", {"occurrence": "0001-01-01T00:00:00+14:00"}),
        ("POST", f"/api/schedules/{uuid.uuid4()}/skip", {"occurrence": "9999-12-31T23:59:59Z"}),
    ]:
        r = await api.request(method, path, json=body, headers=h)
        assert r.status_code in (404, 422), (path, r.text)


@pytest.mark.parametrize("path,body", POSTS, ids=lambda x: str(x)[:60])
async def test_odd_bodies(api, tenant, temporal_env, path, body) -> None:
    admin = await make_member(tenant, Role.admin)
    async with owner_session() as s:
        s.add(Agent(tenant_id=tenant.id, name="Ops", key="ops", role=AgentRole.ops, model="claude-opus-5-5"))
    r = await api.post(path, json=body, headers=auth_headers(admin, tenant))
    assert r.status_code < 500, r.text[:300]
