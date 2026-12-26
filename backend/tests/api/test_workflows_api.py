import uuid
from datetime import UTC, datetime

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Run, RunStatus, Workflow
from tests.builder.goldens import GOLDENS
from tests.factories import auth_headers, make_member


async def make_run_of(tenant, workflow_id: str) -> uuid.UUID:
    rid = uuid.uuid4()
    async with owner_session() as s:
        wf = await s.get(Workflow, uuid.UUID(workflow_id))
        s.add(
            Run(
                id=rid,
                tenant_id=tenant.id,
                workflow_id=wf.id,
                workflow_version_id=wf.current_version_id,
                temporal_workflow_id=f"wf-{rid}",
                started_at=datetime.now(UTC),
                status=RunStatus.completed,
            )
        )
    return rid


async def test_draft_then_save_then_version(client, tenant) -> None:
    admin = await make_member(tenant, Role.admin)
    h = auth_headers(admin, tenant)
    draft = (await client.post("/api/workflows/draft", headers=h, json={"text": GOLDENS[0][0]})).json()
    assert draft["errors"] == [] and draft["definition"]["trigger"]["event"] == "lead.created"
    r = await client.post(
        "/api/workflows", headers=h, json={"definition": draft["definition"], "source_text": GOLDENS[0][0]}
    )
    assert r.status_code == 201, r.text
    wid = r.json()["id"]
    assert r.json()["current_version"] == 1
    r2 = await client.post(f"/api/workflows/{wid}/versions", headers=h, json={"definition": GOLDENS[1][1]})
    assert r2.status_code == 201 and r2.json()["current_version"] == 2
    detail = (await client.get(f"/api/workflows/{wid}", headers=h)).json()
    assert [v["version"] for v in detail["versions"]] == [2, 1]
    assert detail["trigger_event"] == "ticket.created"
    off = await client.patch(f"/api/workflows/{wid}", headers=h, json={"enabled": False})
    assert off.json()["enabled"] is False


async def test_save_invalid_draft_rejected(client, tenant) -> None:
    admin = await make_member(tenant, Role.admin)
    bad = {
        "name": "x",
        "trigger": {"event": "e"},
        "steps": [{"id": "a", "type": "wait", "seconds": 5, "next": "nowhere"}],
    }
    r = await client.post("/api/workflows", headers=auth_headers(admin, tenant), json={"definition": bad})
    assert r.status_code == 422
    assert "unknown step 'nowhere'" in str(r.json()["detail"])


async def test_viewer_cannot_draft(client, tenant) -> None:
    v = await make_member(tenant, Role.viewer)
    r = await client.post("/api/workflows/draft", headers=auth_headers(v, tenant), json={"text": "When a lead"})
    assert r.status_code == 403


async def test_examples_compile(client, tenant) -> None:
    v = await make_member(tenant, Role.viewer)
    examples = (await client.get("/api/workflows/examples", headers=auth_headers(v, tenant))).json()
    assert len(examples) >= 5


async def test_archiving_puts_a_workflow_away_and_brings_it_back(client, tenant) -> None:
    h = auth_headers(await make_member(tenant, Role.admin), tenant)
    wid = (await client.post("/api/workflows", headers=h, json={"definition": GOLDENS[0][1]})).json()["id"]
    run = await make_run_of(tenant, wid)

    away = (await client.patch(f"/api/workflows/{wid}", headers=h, json={"archived": True})).json()
    assert away["archived_at"] and away["enabled"] is False
    assert (await client.get("/api/workflows", headers=h)).json() == []
    (listed,) = (await client.get("/api/workflows?archived=true", headers=h)).json()
    assert (listed["id"], listed["archived_at"]) == (wid, away["archived_at"])
    # Its history is still there, under its name.
    assert (await client.get(f"/api/workflows/{wid}", headers=h)).json()["name"] == GOLDENS[0][1]["name"]
    async with owner_session() as s:
        assert str((await s.get(Run, run)).workflow_id) == wid

    # Nothing changes or starts it while it's away.
    for method, path, body in (
        ("PATCH", "", {"enabled": True}),
        ("POST", "/versions", {"definition": GOLDENS[1][1]}),
        ("POST", "/rollback", {"version": 1}),
    ):
        r = await client.request(method, f"/api/workflows/{wid}{path}", headers=h, json=body)
        assert r.status_code == 409 and "Bring it back first" in r.text, path

    back = (await client.patch(f"/api/workflows/{wid}", headers=h, json={"archived": False})).json()
    assert back["archived_at"] is None and back["enabled"] is False  # on only when someone says so
    assert len((await client.get("/api/workflows", headers=h)).json()) == 1
    assert (await client.patch(f"/api/workflows/{wid}", headers=h, json={"enabled": True})).json()["enabled"] is True


async def test_the_ready_made_messages(client, tenant) -> None:
    v = await make_member(tenant, Role.viewer)
    messages = (await client.get("/api/workflows/messages", headers=auth_headers(v, tenant))).json()
    by_name = {m["template"]: m for m in messages}
    assert "invoice is past due" in by_name["payment_reminder"]["body"]
    assert [n for n, m in by_name.items() if m["for_team"]] == ["team_update"]


async def test_a_name_that_cannot_be_stored_is_an_error_not_a_crash(client, tenant) -> None:
    h = auth_headers(await make_member(tenant, Role.admin), tenant)
    for name in ("x" * 201, "  "):
        r = await client.post("/api/workflows", headers=h, json={"definition": {**GOLDENS[0][1], "name": name}})
        assert r.status_code == 422 and "name" in r.text
    long_event = {**GOLDENS[0][1], "trigger": {"event": "e" * 65}}
    assert (await client.post("/api/workflows", headers=h, json={"definition": long_event})).status_code == 422
