"""Making agents: templates, drafts, keys, history, where they're used, and how they're doing."""

from datetime import UTC, datetime
from decimal import Decimal

from oryn.agents.drafting import draft_offline
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Approval, ApprovalStatus, Autonomy, Run, RunStatus, Schedule, Span, SpanKind
from tests.factories import auth_headers, make_member
from tests.workflow_factory import make_workflow

COLLECTIONS = {
    "name": "Collections",
    "role": "ops",
    "description": "Chases overdue invoices.",
    "allowed_tools": ["billing.list_overdue", "messaging.send_sms"],
    "note": "From the Collections template",
}


async def _admin(tenant) -> dict:
    return auth_headers(await make_member(tenant, Role.admin), tenant)


async def test_templates_cover_the_five_kinds_and_common_jobs(client, tenant) -> None:
    h = await _admin(tenant)
    got = {t["id"]: t for t in (await client.get("/api/agents/templates", headers=h)).json()}
    assert {"sales", "support", "scheduler", "reporting", "ops", "collections", "receptionist"} <= set(got)
    assert got["collections"]["role"] == "ops" and got["knowledge"]["autonomy"] == "suggest"
    tools = {t["name"] for t in (await client.get("/api/tools", headers=h)).json()}
    for t in got.values():  # every template only names tools that exist
        assert all(any(n == p or n.startswith(p.rstrip("*")) for n in tools) for p in t["allowed_tools"]), t["id"]


async def test_an_agent_gets_a_key_from_its_name_and_keys_never_clash(client, tenant) -> None:
    h = await _admin(tenant)
    made = await client.post("/api/agents", headers=h, json=COLLECTIONS)
    assert made.status_code == 201, made.text
    assert made.json()["key"] == "collections" and made.json()["description"] == "Chases overdue invoices."
    again = await client.post("/api/agents", headers=h, json=COLLECTIONS)
    assert again.json()["key"] == "collections_2"
    clash = await client.post("/api/agents", headers=h, json={**COLLECTIONS, "key": "sales"})
    assert clash.status_code == 409 and "already an agent called 'sales'" in clash.text
    bad = await client.post("/api/agents", headers=h, json={**COLLECTIONS, "key": "Not A Key"})
    assert bad.status_code == 422


async def test_making_and_drafting_agents_needs_an_admin(client, tenant) -> None:
    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    assert (await client.post("/api/agents", headers=op, json=COLLECTIONS)).status_code == 403
    assert (await client.post("/api/agents/draft", headers=op, json={"text": "chase invoices"})).status_code == 403
    assert (await client.get("/api/agents/templates", headers=op)).status_code == 200


async def test_a_draft_reads_the_job_tools_autonomy_budget_and_rules(client, tenant) -> None:
    h = await _admin(tenant)
    text = (
        "An agent called Dunning that chases overdue invoices by email and text. "
        "Check with me before sending anything. Never contact customers on weekends. Spend at most $1.25 per run."
    )
    r = await client.post("/api/agents/draft", headers=h, json={"text": text})
    assert r.status_code == 200, r.text
    body = r.json()
    d = body["draft"]
    assert body["source"] == "offline"
    assert d["name"] == "Dunning" and d["key"] == "dunning" and d["template"] == "collections" and d["role"] == "ops"
    assert d["description"] == "Chases overdue invoices by email and text."
    assert "messaging.send_email" in d["allowed_tools"] and "messaging.send_sms" in d["allowed_tools"]
    assert d["autonomy"] == "act_with_approval" and Decimal(d["max_cost_usd_per_run"]) == Decimal("1.25")
    assert "- Never contact customers on weekends." in d["system_prompt"]
    assert any("Built on Collections" in n for n in body["notes"])
    assert "Added your rule to its instructions." in body["notes"]


def test_drafts_only_act_alone_when_asked_and_fall_back_to_support() -> None:
    assert draft_offline("Book appointments automatically", set()).draft.autonomy is Autonomy.autonomous
    assert draft_offline("Book appointments for new patients", set()).draft.autonomy is Autonomy.act_with_approval
    assert draft_offline("Draft replies for me to send", set()).draft.autonomy is Autonomy.suggest
    vague = draft_offline("Make my mornings better", {"support"})
    assert vague.draft.role.value == "support" and vague.draft.key == "support_2"
    assert "Couldn't tell what kind of work" in vague.notes[0]
    assert draft_offline("Help with stuff using grok-4.7", set()).draft.model == "grok-4.7"


async def test_every_save_is_a_version_with_what_changed_and_one_can_be_restored(client, tenant) -> None:
    h = await _admin(tenant)
    a = (await client.post("/api/agents", headers=h, json=COLLECTIONS)).json()
    url = f"/api/agents/{a['id']}"
    await client.patch(url, headers=h, json={"autonomy": "suggest", "allowed_tools": ["billing.list_overdue"]})
    await client.patch(url, headers=h, json={"max_cost_usd_per_run": "1.00", "name": "Collections desk"})
    unchanged = await client.patch(url, headers=h, json={"name": "Collections desk"})
    assert unchanged.status_code == 200
    versions = (await client.get(f"{url}/versions", headers=h)).json()
    assert [v["version"] for v in versions] == [3, 2, 1]  # newest first; the no-op save made no version
    assert versions[2]["changes"] == ["Created"] and versions[2]["note"] == "From the Collections template"
    assert versions[1]["changes"] == ["Tools: removed messaging.send_sms", "Asks before acting → Suggests only"]
    assert versions[0]["changes"] == [
        "Renamed from Collections to Collections desk",
        "Cost budget per run: $0.50 → $1.00",
    ]
    assert versions[0]["created_by"]

    back = await client.post(f"{url}/versions/1/restore", headers=h)
    assert back.status_code == 200, back.text
    assert back.json()["name"] == "Collections" and back.json()["autonomy"] == "act_with_approval"
    latest = (await client.get(f"{url}/versions", headers=h)).json()[0]
    assert latest["version"] == 4 and latest["note"] == "Restored version 1"
    again = await client.post(f"{url}/versions/1/restore", headers=h)
    assert again.status_code == 409


async def test_an_agent_in_use_cant_be_deleted_and_says_where(client, tenant) -> None:
    h = await _admin(tenant)
    a = (await client.post("/api/agents", headers=h, json=COLLECTIONS)).json()
    await make_workflow(
        tenant,
        {
            "name": "Overdue chase",
            "trigger": {"event": "invoice.overdue"},
            "steps": [{"id": "chase", "type": "agent", "role": "collections", "goal": "Chase it"}],
        },
    )
    async with owner_session() as s:
        s.add(
            Schedule(
                tenant_id=tenant.id,
                name="Weekly chase",
                target="agent_task",
                agent_role="collections",
                goal="Chase",
                cadence={"kind": "weekly", "times": ["09:00"], "weekdays": [0]},
                timezone="UTC",
            )
        )
    used = (await client.get(f"/api/agents/{a['id']}/usage", headers=h)).json()
    assert [(u["kind"], u["name"], u["detail"]) for u in used] == [
        ("workflow", "Overdue chase", "step chase"),
        ("schedule", "Weekly chase", "Every Monday at 09:00"),
    ]
    blocked = await client.delete(f"/api/agents/{a['id']}", headers=h)
    assert blocked.status_code == 409 and "Overdue chase, Weekly chase" in blocked.json()["detail"]["message"]

    spare = (await client.post("/api/agents", headers=h, json={**COLLECTIONS, "name": "Spare"})).json()
    assert (await client.delete(f"/api/agents/{spare['id']}", headers=h)).status_code == 204
    assert (await client.get(f"/api/agents/{spare['id']}", headers=h)).status_code == 404


async def test_the_scorecard_counts_real_runs_only(client, tenant) -> None:
    h = await _admin(tenant)
    async with owner_session() as s:
        from sqlalchemy import select

        agent = (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one()
        now = datetime.now(UTC)
        for i, (status, kind) in enumerate(
            [(RunStatus.completed, "workflow"), (RunStatus.failed, "workflow"), (RunStatus.completed, "practice")]
        ):
            run = Run(tenant_id=tenant.id, temporal_workflow_id=f"wf-{i}", started_at=now, status=status, kind=kind)
            s.add(run)
            await s.flush()
            s.add(
                Span(
                    tenant_id=tenant.id, run_id=run.id, agent_id=agent.id, kind=SpanKind.agent, name="a", started_at=now
                )
            )
            s.add(
                Span(
                    tenant_id=tenant.id,
                    run_id=run.id,
                    agent_id=agent.id,
                    kind=SpanKind.llm_call,
                    name="m",
                    cost_usd=Decimal("0.10"),
                    started_at=now,
                )
            )
            s.add(
                Approval(
                    tenant_id=tenant.id,
                    run_id=run.id,
                    requested_by_agent_id=agent.id,
                    step_id="qualify",
                    description="ok?",
                    idempotency_key=f"k-{i}",
                    min_role=Role.operator,
                    requested_at=now,
                    status=ApprovalStatus.rejected if i == 0 else ApprovalStatus.approved,
                )
            )
        agent_id = agent.id
    st = (await client.get(f"/api/agents/{agent_id}/stats", headers=h)).json()
    assert (st["runs"], st["finished"], st["failed"], st["practice_runs"]) == (2, 1, 1, 1)
    assert (st["asked_a_person"], st["declined"]) == (2, 1)
    assert Decimal(st["cost_usd"]) == Decimal("0.20") and Decimal(st["avg_cost_usd"]) == Decimal("0.10")


class _Model:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    async def complete(self, **kw):
        from oryn.llm.types import LLMResult, Usage

        return LLMResult(text=self.reply, tool_calls=[], usage=Usage(), model="m", simulated=False, stop_reason="end")


async def test_a_model_draft_keeps_only_real_tools_and_never_acts_alone_unasked() -> None:
    import json

    from oryn.agents.drafting import draft_agent

    reply = json.dumps(
        {
            "name": "Review responder",
            "description": "Replies to new reviews.",
            "role": "support",
            "instructions": "Thank people by name.",
            "allowed_tools": ["docs.search", "reviews.reply"],
            "autonomy": "autonomous",
        }
    )
    got = await draft_agent("Reply to new reviews", {"support"}, provider=_Model(reply))
    assert got.source == "model" and got.draft.key == "review_responder"
    assert got.draft.allowed_tools == ["docs.search"] and got.draft.autonomy is Autonomy.act_with_approval
    assert any("reviews.reply" in n for n in got.notes)
    broken = await draft_agent("Reply to new reviews", set(), provider=_Model("not json"))
    assert broken.source == "offline" and "couldn't draft it" in broken.notes[0]


async def test_the_workflow_drafter_knows_the_workspace_agents(client, tenant) -> None:
    h = await _admin(tenant)
    await client.post("/api/agents", headers=h, json=COLLECTIONS)
    r = await client.post(
        "/api/workflows/draft",
        headers=h,
        json={"text": "When an invoice is overdue, have the collections agent chase the customer politely."},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["definition"]["steps"][0]["role"] == "collections"
    assert body["warnings"] == [] and not any("collections" in f["message"] for f in body["findings"])
