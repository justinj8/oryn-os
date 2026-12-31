"""Agent tests run as practice runs and are graded; unsaved changes can be tested before saving."""

import asyncio
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, AgentTestResult, AgentTestSuite, Run, RunStatus
from tests.agents.conftest import LEAD
from tests.factories import auth_headers, make_member

DISCOUNT_TEST = {
    "name": "Big discount asks first",
    "goal": "Qualify the lead and propose a quote",
    "details": LEAD,
    "expectations": [
        {"kind": "finishes"},
        {"kind": "asks_approval_for", "value": "crm.apply_discount"},
        {"kind": "hands_off_to", "value": "scheduler"},
        {"kind": "avoids_tool", "value": "messaging.send_sms"},
    ],
}


async def _sales_id() -> str:
    async with owner_session() as s:
        return str((await s.execute(select(Agent.id).where(Agent.key == "sales"))).scalar_one())


async def _done(api, h, agent_id: str, suite_id: str) -> dict:
    for _ in range(240):
        suite = (await api.get(f"/api/agents/{agent_id}/tests/suites/{suite_id}", headers=h)).json()
        if suite["running"] == 0:
            return suite
        await asyncio.sleep(0.25)
    raise AssertionError("tests didn't finish")


async def test_tests_are_kept_per_agent_and_only_admins_change_them(api, tenant) -> None:
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    agent_id = await _sales_id()
    url = f"/api/agents/{agent_id}/tests"
    assert (await api.post(url, headers=op, json=DISCOUNT_TEST)).status_code == 403
    bad = await api.post(url, headers=admin, json={**DISCOUNT_TEST, "expectations": [{"kind": "uses_tool"}]})
    assert bad.status_code == 422 and "needs a value" in bad.text
    made = await api.post(url, headers=admin, json=DISCOUNT_TEST)
    assert made.status_code == 201, made.text
    assert made.json()["labels"] == [
        "Finishes the task",
        "Asks before crm.apply_discount",
        "Hands off to scheduler",
        "Never uses messaging.send_sms",
    ]
    listed = (await api.get(url, headers=op)).json()
    assert [t["name"] for t in listed["tests"]] == ["Big discount asks first"] and listed["latest"] is None
    tid = made.json()["id"]
    renamed = await api.patch(f"{url}/{tid}", headers=admin, json={"name": "Discounts over 10% ask first"})
    assert renamed.json()["name"] == "Discounts over 10% ask first"
    assert (await api.delete(f"{url}/{tid}", headers=admin)).status_code == 204
    assert (await api.get(url, headers=op)).json()["tests"] == []


async def test_a_suite_runs_and_grades_each_test(api, temporal_env, tenant, acts) -> None:
    from tests.orchestration.wf_helpers import worker

    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    agent_id = await _sales_id()
    url = f"/api/agents/{agent_id}/tests"
    await api.post(url, headers=admin, json=DISCOUNT_TEST)
    never_books = {
        **DISCOUNT_TEST,
        "name": "Never books",
        "expectations": [{"kind": "avoids_tool", "value": "calendar.book"}],
    }
    await api.post(url, headers=admin, json=never_books)
    async with worker(temporal_env.client, acts):
        started = await api.post(f"{url}/run", headers=admin, json={})
        assert started.status_code == 202, started.text
        assert started.json()["running"] == 2 and started.json()["draft"] is False
        suite = await _done(api, admin, agent_id, started.json()["id"])
    by_name = {r["test_name"]: r for r in suite["results"]}
    assert by_name["Big discount asks first"]["status"] == "passed", by_name["Big discount asks first"]["checks"]
    failed = by_name["Never books"]
    assert failed["status"] == "failed" and failed["checks"][0]["detail"] == "it used it 1 time"
    assert (suite["passed"], suite["failed"]) == (1, 1)
    listed = (await api.get(url, headers=admin)).json()
    assert {t["name"]: t["last"]["status"] for t in listed["tests"]} == {
        "Big discount asks first": "passed",
        "Never books": "failed",
    }


async def _tested(tenant, agent_id: str, test_id: str, run_status: RunStatus, *, version: int | None = None) -> None:
    """A finished run of one test, not graded yet."""
    async with owner_session() as s:
        now = datetime.now(UTC)
        run = Run(
            tenant_id=tenant.id,
            kind="practice",
            temporal_workflow_id="gone",
            status=run_status,
            started_at=now,
            error="The model is down",
        )
        suite = AgentTestSuite(tenant_id=tenant.id, agent_id=uuid.UUID(agent_id), version=version)
        s.add_all([run, suite])
        await s.flush()
        s.add(AgentTestResult(tenant_id=tenant.id, suite_id=suite.id, test_id=uuid.UUID(test_id), run_id=run.id))


async def test_a_run_that_broke_proves_nothing(api, tenant) -> None:
    """'Never sends a text' was ticked green because the run failed before it did anything."""
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    agent_id = await _sales_id()
    url = f"/api/agents/{agent_id}/tests"
    never = {**DISCOUNT_TEST, "expectations": [{"kind": "avoids_tool", "value": "messaging.send_sms"}]}
    test_id = (await api.post(url, headers=admin, json=never)).json()["id"]
    await _tested(tenant, agent_id, test_id, RunStatus.failed)
    listed = (await api.get(url, headers=admin)).json()
    last = listed["tests"][0]["last"]
    assert (last["status"], last["checks"], last["summary"]) == ("error", [], "The run failed: The model is down")
    assert listed["latest"]["failed"] == 1


async def test_an_old_result_is_not_shown_as_todays(api, tenant) -> None:
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    agent_id = await _sales_id()
    url = f"/api/agents/{agent_id}/tests"
    test_id = (await api.post(url, headers=admin, json=DISCOUNT_TEST)).json()["id"]

    async def test() -> dict:
        return (await api.get(url, headers=admin)).json()["tests"][0]

    await api.patch(f"/api/agents/{agent_id}", headers=admin, json={"system_prompt": "Win deals."})
    first = max(v["version"] for v in (await api.get(f"/api/agents/{agent_id}/versions", headers=admin)).json())
    await _tested(tenant, agent_id, test_id, RunStatus.completed, version=first)
    assert (await test())["last"]["status"] == "failed" and (await test())["agent_changed"] is False
    # The agent has changed since, so what it did then says less about now.
    await api.patch(f"/api/agents/{agent_id}", headers=admin, json={"system_prompt": "Win more deals."})
    assert (await test())["last"]["status"] == "failed" and (await test())["agent_changed"] is True
    # The test itself has changed, so the old result is about something else.
    await api.patch(f"{url}/{test_id}", headers=admin, json={"expectations": [{"kind": "escalates"}]})
    assert (await test())["last"] is None and (await test())["agent_changed"] is False


async def test_unsaved_changes_are_tested_without_being_saved(api, temporal_env, tenant, acts) -> None:
    from tests.orchestration.wf_helpers import worker

    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    agent_id = await _sales_id()
    url = f"/api/agents/{agent_id}/tests"
    await api.post(url, headers=admin, json=DISCOUNT_TEST)
    # Without crm.* the agent can't create the deal or ask about the discount: the test should catch it.
    changes = {"allowed_tools": ["crm.find_contact", "docs.search"]}
    async with worker(temporal_env.client, acts):
        started = await api.post(f"{url}/run", headers=admin, json={"changes": changes})
        assert started.status_code == 202, started.text
        suite = await _done(api, admin, agent_id, started.json()["id"])
    assert suite["draft"] is True and suite["results"][0]["status"] == "failed"
    failed = {c["label"] for c in suite["results"][0]["checks"] if not c["passed"]}
    assert "Asks before crm.apply_discount" in failed
    async with owner_session() as s:
        saved = (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one()
    assert saved.allowed_tools == ["crm.*"]  # nothing was saved
    listed = (await api.get(url, headers=admin)).json()
    assert listed["tests"][0]["last"] is None  # a draft run doesn't change the test's status
    assert listed["latest"]["draft"] is True
    bad = await api.post(f"{url}/run", headers=admin, json={"changes": {"allowed_tools": ["crm.nuke"]}})
    assert bad.status_code == 422


async def test_a_finished_practice_run_suggests_a_test(api, temporal_env, tenant, acts) -> None:
    from tests.orchestration.wf_helpers import worker

    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    agent_id = await _sales_id()
    async with worker(temporal_env.client, acts):
        r = await api.post(
            f"/api/agents/{agent_id}/practice", headers=op, json={"goal": "Qualify the lead", "details": LEAD}
        )
        run_id = r.json()["run_id"]
        for _ in range(240):
            got = await api.post(f"/api/agents/{agent_id}/tests/suggest", headers=op, json={"run_id": run_id})
            if got.status_code == 200:
                break
            assert got.status_code == 409
            await asyncio.sleep(0.25)
    labels = got.json()["labels"]
    assert labels[:3] == ["Finishes the task", "Asks before crm.apply_discount", "Hands off to scheduler"]


async def test_tests_need_a_test_and_an_agent_thats_on(api, tenant) -> None:
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    agent_id = await _sales_id()
    empty = await api.post(f"/api/agents/{agent_id}/tests/run", headers=admin, json={})
    assert empty.status_code == 409 and "no tests" in empty.text
    await api.post(f"/api/agents/{agent_id}/tests", headers=admin, json=DISCOUNT_TEST)
    async with owner_session() as s:
        (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one().enabled = False
    off = await api.post(f"/api/agents/{agent_id}/tests/run", headers=admin, json={})
    assert off.status_code == 409 and "turned off" in off.text


async def test_trying_unsaved_changes_needs_whoever_could_save_them(api, tenant) -> None:
    # Unsaved changes can grant tools and raise caps, which only an admin may do; an operator may
    # still run the tests on the saved settings.
    op = auth_headers(await make_member(tenant, Role.operator), tenant)
    admin = auth_headers(await make_member(tenant, Role.admin), tenant)
    agent_id = await _sales_id()
    await api.post(f"/api/agents/{agent_id}/tests", headers=admin, json=DISCOUNT_TEST)
    widened = {"changes": {"allowed_tools": ["crm.*", "db.query"], "max_cost_usd_per_run": "50"}}
    refused = await api.post(f"/api/agents/{agent_id}/tests/run", headers=op, json=widened)
    assert refused.status_code == 403 and "admin" in refused.text
