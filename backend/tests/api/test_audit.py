"""The audit log says who did what in words, a page at a time."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import oryn
from oryn.core.audit_words import _WORDS, describe
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentRole, AuditLog
from tests.factories import auth_headers, make_api_key, make_member, make_tenant


async def _lines(client, headers, **params) -> list[tuple[str, str]]:
    r = await client.get("/api/audit", headers=headers, params=params)
    assert r.status_code == 200, r.text
    return [(i["who"], i["what"]) for i in r.json()["items"]]


def test_everything_that_is_logged_has_words() -> None:
    code = "\n".join(p.read_text() for p in Path(oryn.__file__).parent.rglob("*.py"))
    logged = set(re.findall(r"""record_audit\([^"]*?"([a-z_]+\.[a-z_]+)\"""", code))
    assert len(logged) > 25 and logged - set(_WORDS) == set()


async def test_it_reads_as_sentences(client) -> None:
    t = await make_tenant("alpha")
    owner, pat = await make_member(t, Role.owner), await make_member(t, Role.operator)
    h = auth_headers(owner, t)
    _, key = await make_api_key(t, "CRM webhook")
    await client.post("/api/invites", headers=h, json={"email": "nia@x.test", "role": "operator"})
    await client.patch(f"/api/members/{pat.id}", headers=h, json={"role": "admin"})
    await client.post("/api/api-keys", headers=h, json={"name": "Zapier"})
    block = {"title": "Closed", "starts_at": "2027-03-01T09:00:00Z", "ends_at": "2027-03-01T10:00:00Z"}
    await client.post("/api/calendar/blocks", json=block, headers=key)
    await client.delete(f"/api/members/{pat.id}", headers=h)
    assert await _lines(client, h) == [
        (owner.name, f"removed {pat.name}"),
        ("CRM webhook (API key)", "blocked out time: Closed"),
        (owner.name, "created the API key Zapier"),
        (owner.name, f"changed {pat.name} from operator to admin"),
        (owner.name, "invited nia@x.test as an operator"),
    ]


async def test_it_names_what_was_changed_and_copes_with_what_is_gone(client) -> None:
    t = await make_tenant("alpha")
    owner = await make_member(t, Role.owner)
    async with owner_session() as s:
        a = Agent(tenant_id=t.id, name="Riley", key="riley", role=AgentRole.sales, model="m", system_prompt="p")
        s.add(a)
        await s.flush()
        for i, (action, target, before, after) in enumerate(
            [
                ("agent.updated", a.id, {"model": "a", "system_prompt": "x"}, {"model": "b", "system_prompt": "y"}),
                ("agent.deleted", None, {"name": "Old one"}, None),
                ("agent.restored", None, None, {"version": 3}),
            ]
        ):
            at = datetime.now(UTC) - timedelta(minutes=i)
            row = AuditLog(tenant_id=t.id, action=action, target_type="agent", target_id=target, created_at=at)
            row.before, row.after = before, after
            s.add(row)
    assert await _lines(client, auth_headers(owner, t)) == [
        ("Another system", "changed Riley's model and instructions"),
        ("Another system", "deleted the agent Old one"),
        ("Another system", "put an agent back to version 3"),
    ]


async def test_pages_cover_everything_once_even_at_the_same_instant(client) -> None:
    t = await make_tenant("alpha")
    owner = await make_member(t, Role.owner)
    at = datetime.now(UTC)
    async with owner_session() as s:
        for i in range(7):
            s.add(
                AuditLog(tenant_id=t.id, action="memory.deleted", target_type="memory", created_at=at, before={"n": i})
            )
    h, seen, cursor = auth_headers(owner, t), [], None
    for _ in range(4):
        page = (
            await client.get("/api/audit", headers=h, params={"limit": 3, **({"cursor": cursor} if cursor else {})})
        ).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 7


async def test_filters_by_subject_and_by_who_did_it(client) -> None:
    t = await make_tenant("alpha")
    owner, admin = await make_member(t, Role.owner), await make_member(t, Role.admin)
    h, key_id = auth_headers(owner, t), (await make_api_key(t))[0]
    await client.post("/api/api-keys", headers=h, json={"name": "Zapier"})
    await client.post("/api/invites", headers=auth_headers(admin, t), json={"email": "nia@x.test", "role": "viewer"})
    people, keys = "invited nia@x.test as a viewer", "created the API key Zapier"
    assert await _lines(client, h, about="people") == [(admin.name, people)]
    assert await _lines(client, h, about="connections") == [(owner.name, keys)]
    assert await _lines(client, h, who=str(owner.id)) == [(owner.name, keys)]
    assert await _lines(client, h, who=str(key_id)) == []


@pytest.mark.parametrize("bad", [{"limit": 0}, {"limit": 201}, {"about": "everything"}, {"cursor": "x"}, {"who": "me"}])
async def test_nonsense_is_refused(client, bad) -> None:
    t = await make_tenant("alpha")
    h = auth_headers(await make_member(t, Role.owner), t)
    assert (await client.get("/api/audit", headers=h, params=bad)).status_code == 422


async def test_only_admins_of_this_workspace_can_read_it(client) -> None:
    ours, theirs = await make_tenant("alpha"), await make_tenant("beta")
    await client.post(
        "/api/api-keys", headers=auth_headers(await make_member(ours, Role.owner), ours), json={"name": "K"}
    )
    assert await _lines(client, auth_headers(await make_member(theirs, Role.owner), theirs)) == []
    assert (
        await client.get("/api/audit", headers=auth_headers(await make_member(ours, Role.operator), ours))
    ).status_code == 403


def test_an_action_nobody_has_words_for_is_still_readable() -> None:
    assert describe("workflow_note.was_added", "Lead intake", {}, {}) == "workflow note was added: Lead intake"
    assert describe("robot.danced", None, None, None) == "robot danced"


@pytest.mark.parametrize(
    ("action", "before", "after", "words"),
    [
        ("approval.approved", {}, {"comment": "ok this once"}, "approved “Refund $480”, saying “ok this once”"),
        ("approval.rejected", {}, {"comment": None}, "turned down “Refund $480”"),
        ("approval.approved", {}, {"response": {"edited_args": {}}}, "approved “Refund $480”"),
        ("approval.approved", {}, {"response": {"edited_args": {"a": 1}}}, "approved “Refund $480” with changes"),
        ("approval.approved", {}, {"response": {"answer": "INV-1003"}}, "answered “Refund $480”: “INV-1003”"),
        ("approval.approved", {}, {"response": {"choice": "skip"}}, "chose to skip the step after “Refund $480”"),
        ("approval.rejected", {}, {"kind": "budget"}, "chose to stop the run after “Refund $480”"),
        ("approval.rejected", {}, {"kind": "question"}, "left it to the agent: “Refund $480”"),
        ("mcp.tool_used", {}, {"tool": "crm.find_contact"}, "used the tool crm.find_contact"),
        ("password.changed", {}, {}, "changed their password"),
        ("member.joined", {}, {"role": "owner"}, "joined as an owner"),
        ("workflow.toggled", {}, {"enabled": False}, "turned off Refund $480"),
    ],
)
def test_the_words(action, before, after, words) -> None:
    assert describe(action, "Refund $480", before, after) == words
