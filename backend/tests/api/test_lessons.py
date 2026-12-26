"""Teaching an agent: who may, what it keeps, and that it's in the agent's instructions from the next turn on."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from oryn.agents.runner import run_agent
from oryn.core.db import owner_session, tenant_session
from oryn.core.tenancy import Role
from oryn.memory.embeddings import HashingEmbedder
from oryn.memory.lessons import MAX_LESSONS
from oryn.memory.store import MemoryStore
from oryn.models import AuditLog, MemoryScope, Run
from tests.agents.conftest import make_deps, session_for, world  # noqa: F401
from tests.agents.test_agent_loop_extras import FINISH, ScriptLLM, _inp
from tests.factories import auth_headers, make_member, make_tenant

RULE = "Never offer a visit on a Sunday."


async def _people(tenant) -> dict[Role, dict]:
    return {r: auth_headers(await make_member(tenant, r), tenant) for r in (Role.viewer, Role.operator, Role.admin)}


async def _agent_id(client, h, key: str = "sales") -> str:
    return next(a["id"] for a in (await client.get("/api/agents", headers=h)).json() if a["key"] == key)


async def _run(tenant, title: str = "Lead: Dana") -> uuid.UUID:
    run_id = uuid.uuid4()
    async with owner_session() as s:
        s.add(
            Run(
                id=run_id,
                tenant_id=tenant.id,
                temporal_workflow_id=f"wf-{run_id}",
                started_at=datetime.now(UTC),
                title=title,
            )
        )
    return run_id


async def test_an_operator_teaches_and_everyone_can_read_it(client, tenant) -> None:
    h = await _people(tenant)
    url = f"/api/agents/{await _agent_id(client, h[Role.viewer])}/lessons"
    run_id = await _run(tenant)
    assert (await client.get(url, headers=h[Role.viewer])).json() == []
    assert (await client.post(url, headers=h[Role.viewer], json={"content": RULE})).status_code == 403

    r = await client.post(url, headers=h[Role.operator], json={"content": f"  {RULE}\n ", "source_run_id": str(run_id)})
    assert r.status_code == 201, r.text
    assert r.json()["content"] == RULE and r.json()["created_by_name"] == "User"
    assert r.json()["source_run_id"] == str(run_id)
    twice = await client.post(url, headers=h[Role.operator], json={"content": RULE})
    assert twice.json()["id"] == r.json()["id"]
    assert r.json()["can_change"] is True
    seen = (await client.get(url, headers=h[Role.viewer])).json()
    assert seen == [{**r.json(), "can_change": False}]
    # It's a lesson, not one of the facts agents noted.
    assert (await client.get("/api/memories", headers=h[Role.viewer])).json() == []


async def test_what_cannot_be_taught(client, tenant) -> None:
    h = (await _people(tenant))[Role.operator]
    url = f"/api/agents/{await _agent_id(client, h)}/lessons"
    for bad in ("", "   ", "x" * 501):
        assert (await client.post(url, headers=h, json={"content": bad})).status_code == 422
    elsewhere = await _run(await make_tenant("other"))
    r = await client.post(url, headers=h, json={"content": RULE, "source_run_id": str(elsewhere)})
    assert r.status_code == 404
    assert (await client.get(f"/api/agents/{uuid.uuid4()}/lessons", headers=h)).status_code == 404

    for i in range(MAX_LESSONS):
        assert (await client.post(url, headers=h, json={"content": f"Rule {i}"})).status_code == 201
    full = await client.post(url, headers=h, json={"content": "One more"})
    assert full.status_code == 409 and "Remove or combine some first" in full.json()["detail"]
    assert [m["content"] for m in (await client.get(url, headers=h)).json()][:2] == ["Rule 29", "Rule 28"]


async def test_only_an_admin_or_its_author_changes_a_lesson(client, tenant) -> None:
    h = await _people(tenant)
    colleague = auth_headers(await make_member(tenant, Role.operator), tenant)
    url = f"/api/agents/{await _agent_id(client, colleague)}/lessons"
    lesson = (await client.post(url, headers=h[Role.operator], json={"content": RULE})).json()
    one = f"{url}/{lesson['id']}"

    assert (await client.patch(one, headers=colleague, json={"content": "Sundays are fine."})).status_code == 403
    assert (await client.delete(one, headers=colleague)).status_code == 403
    mine = await client.patch(one, headers=h[Role.operator], json={"content": "No Sunday visits."})
    assert mine.status_code == 200 and mine.json()["content"] == "No Sunday visits."
    boss = await client.patch(one, headers=h[Role.admin], json={"content": "No weekend visits."})
    assert boss.json()["content"] == "No weekend visits." and boss.json()["created_by_name"] == "User"
    # Another agent's page can't reach it.
    support = f"/api/agents/{await _agent_id(client, colleague, 'support')}/lessons/{lesson['id']}"
    assert (await client.delete(support, headers=h[Role.admin])).status_code == 404
    assert (await client.delete(one, headers=h[Role.admin])).status_code == 204
    assert (await client.get(url, headers=colleague)).json() == []

    async with owner_session() as s:
        log = (await s.execute(select(AuditLog).where(AuditLog.action.like("agent.%")))).scalars().all()
    assert [a.action for a in sorted(log, key=lambda a: a.created_at)] == [
        "agent.taught",
        "agent.lesson_changed",
        "agent.lesson_changed",
        "agent.lesson_removed",
    ]
    assert all(a.actor_user_id for a in log)


async def test_an_api_key_can_teach_but_not_rewrite_what_keys_taught(client, tenant) -> None:
    owner = auth_headers(await make_member(tenant, Role.owner), tenant)
    key = (await client.post("/api/api-keys", headers=owner, json={"name": "ci"})).json()["key"]
    k = {"Authorization": f"Bearer {key}"}
    url = f"/api/agents/{await _agent_id(client, owner)}/lessons"
    made = await client.post(url, headers=k, json={"content": RULE})
    assert made.status_code == 201 and made.json()["created_by_name"] is None
    assert (await client.delete(f"{url}/{made.json()['id']}", headers=k)).status_code == 403


async def test_a_copy_starts_with_the_same_lessons_and_a_deleted_agent_takes_its_own(client, tenant) -> None:
    h = (await _people(tenant))[Role.admin]
    new = {"name": "Collections", "role": "ops", "allowed_tools": ["billing.list_overdue"]}
    a = (await client.post("/api/agents", headers=h, json=new)).json()
    for rule in ("Old rule", "New rule"):
        await client.post(f"/api/agents/{a['id']}/lessons", headers=h, json={"content": rule})
    b = (await client.post("/api/agents", headers=h, json={**new, "copied_from": a["id"]})).json()
    taught = (await client.get(f"/api/agents/{b['id']}/lessons", headers=h)).json()
    assert [m["content"] for m in taught] == ["New rule", "Old rule"]
    assert {m["created_by_name"] for m in taught} == {"User"}

    # Going back to earlier settings doesn't unteach it, and deleting it forgets what it was taught.
    await client.patch(f"/api/agents/{a['id']}", headers=h, json={"description": "Chases invoices."})
    await client.post(f"/api/agents/{a['id']}/versions/1/restore", headers=h)
    assert len((await client.get(f"/api/agents/{a['id']}/lessons", headers=h)).json()) == 2
    assert (await client.delete(f"/api/agents/{a['id']}", headers=h)).status_code == 204
    again = (await client.post("/api/agents", headers=h, json={**new, "key": a["key"]})).json()
    assert (await client.get(f"/api/agents/{again['id']}/lessons", headers=h)).json() == []
    assert len((await client.get(f"/api/agents/{b['id']}/lessons", headers=h)).json()) == 2


async def test_a_lesson_is_in_the_instructions_from_the_next_turn(client, world, session_for) -> None:  # noqa: F811
    t, run_id = world
    h = auth_headers(await make_member(t, Role.operator), t)
    url = f"/api/agents/{await _agent_id(client, h)}/lessons"

    async def turn(message: str) -> str:
        cm, s, cs = await session_for(t.id)
        systems: list[str] = []

        class Listening(ScriptLLM):
            async def complete(self, **kw):
                systems.append(kw["system"])
                return await super().complete(**kw)

        try:
            await run_agent(_inp(t, run_id, inbound_message=message), make_deps(s, cs, llm=Listening([FINISH])))
        finally:
            await cm.__aexit__(None, None, None)
        return systems[-1]

    assert RULE not in await turn("Hi")
    await client.post(url, headers=h, json={"content": RULE})
    await client.post(url, headers=h, json={"content": "Sign off as the front desk."})
    said = await turn("Can I book a visit?")
    assert said.index("Sign off as the front desk.") < said.index(RULE)  # newest first
    async with tenant_session(t.id) as s:  # and it's never mixed in with what's recalled
        got = await MemoryStore(HashingEmbedder()).recall(s, [(MemoryScope.agent, "sales")], "Sunday visit")
    assert got == []
