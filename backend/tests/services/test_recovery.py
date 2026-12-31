"""What a crash or an outage leaves hanging is picked up: nothing says "running" for good."""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from temporalio.service import RPCError, RPCStatusCode

from oryn.api.deps import TenantContext
from oryn.core.db import owner_session, tenant_session
from oryn.core.tenancy import Role
from oryn.mcp_server import OrynMcpTools
from oryn.models import Approval, Event, Run, RunStatus, SbInvoice, SbMessage, Span
from oryn.orchestration.run_workflow import OrynRunWorkflow
from oryn.services import ingest
from oryn.services.approvals import decide
from oryn.services.ingest import ingest_event
from oryn.services.recovery import recover, recovery_loop
from oryn.services.schedules import prepare_run
from tests.factories import make_member
from tests.orchestration.test_conversation_decisions import REFUND, conversation, hears, say
from tests.orchestration.test_schedules import make_schedule
from tests.orchestration.wf_helpers import GOLDEN, LEAD, wait_state
from tests.workflow_factory import make_workflow


class Unreachable:
    """Temporal is down, or answers from the wrong place."""

    def __init__(self, status=RPCStatusCode.UNAVAILABLE, message="connection refused") -> None:
        self.error = RPCError(message, status, b"")

    def get_workflow_handle(self, _id):
        return self

    async def describe(self, **kw):
        raise self.error

    async def signal(self, *a):
        raise self.error


async def aged(minutes: int = 5) -> None:
    """As if everything so far had happened a few minutes ago."""
    async with owner_session() as s:
        for table in ("runs", "approvals", "agent_threads"):
            for column in ("created_at", "updated_at"):
                await s.execute(text(f"update {table} set {column} = {column} - interval '{minutes} minutes'"))


async def only_run() -> Run:
    async with owner_session() as s:
        return (await s.execute(select(Run))).scalar_one()


async def saved_but_never_started(tenant, monkeypatch, source: str = "web") -> Run:
    """The process died between saving the run and starting its workflow."""
    await make_workflow(tenant, GOLDEN)
    monkeypatch.setattr(ingest, "get_event_bus", lambda: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        await ingest_event(None, tenant.id, "lead.created", source, LEAD, "lead-1")
    return await only_run()


async def test_a_run_that_never_started_is_started_once(tenant, temporal_env, monkeypatch) -> None:
    run = await saved_but_never_started(tenant, monkeypatch)
    await recover(temporal_env.client, tenant.id)
    async with owner_session() as s:  # too soon to tell: it may be starting right now
        assert (await s.execute(select(Span))).first() is None
    await aged()
    await asyncio.gather(*(recover(temporal_env.client, tenant.id) for _ in range(3)))
    h = temporal_env.client.get_workflow_handle_for(OrynRunWorkflow.run, run.temporal_workflow_id)
    st = await wait_state(h, "waiting_approval")
    assert st.blackboard["qualified"] is True
    await aged()
    await recover(temporal_env.client, tenant.id)  # it is waiting for a person, which is fine
    assert (await only_run()).status == "waiting_approval"
    await h.signal(OrynRunWorkflow.cancel)
    await h.result()


async def test_a_run_too_old_to_start_ends_with_a_reason(tenant, temporal_env, monkeypatch) -> None:
    await saved_but_never_started(tenant, monkeypatch)
    await aged(minutes=2 * 24 * 60)
    await recover(temporal_env.client, tenant.id)
    run = await only_run()
    assert run.status == "failed" and run.ended_at and run.outcome_summary == "Never started."
    assert "Run it again" in run.error


async def test_a_scheduled_run_that_never_started_still_asks_first(tenant, temporal_env) -> None:
    sched = await make_schedule(tenant, require_approval=True)
    async with tenant_session(tenant.id) as s:
        await prepare_run(s, await s.get(type(sched), sched.id), datetime.now(UTC))
    await aged()
    await recover(temporal_env.client, tenant.id)
    h = temporal_env.client.get_workflow_handle_for(OrynRunWorkflow.run, (await only_run()).temporal_workflow_id)
    assert (await wait_state(h, "waiting_approval")).steps_done == []
    await h.signal(OrynRunWorkflow.cancel)
    await h.result()


async def waiting_run(tenant, client):
    await make_workflow(tenant, GOLDEN)
    await ingest_event(client, tenant.id, "lead.created", "web", LEAD, "lead-1")
    h = client.get_workflow_handle_for(OrynRunWorkflow.run, (await only_run()).temporal_workflow_id)
    await wait_state(h, "waiting_approval")
    async with owner_session() as s:
        return h, (await s.execute(select(Approval))).scalar_one()


async def test_a_run_whose_workflow_is_gone_fails_and_withdraws_its_request(tenant, temporal_env) -> None:
    h, approval = await waiting_run(tenant, temporal_env.client)
    await h.terminate("lost")
    await aged()
    await recover(temporal_env.client, tenant.id)
    run = await only_run()
    assert run.status == "failed" and run.ended_at
    assert run.outcome_summary == "Stopped before it finished. One deal was already created."
    assert "can't be picked up again" in run.error
    async with owner_session() as s:
        assert (await s.get(Approval, approval.id)).status == "cancelled"


async def test_a_decision_that_never_arrived_is_sent_again(tenant, temporal_env) -> None:
    h, approval = await waiting_run(tenant, temporal_env.client)
    person = await make_member(tenant, Role.admin)
    ctx = TenantContext(user_id=person.id, tenant_id=tenant.id, role=Role.admin, via="user")
    await decide(Unreachable(), ctx, approval.id, True, "fine")  # recorded, so the person sees no error
    await recover(temporal_env.client, tenant.id)
    assert (await h.query(OrynRunWorkflow.get_state)).status == "waiting_approval"  # it may still be on its way
    await aged()
    await asyncio.gather(*(recover(temporal_env.client, tenant.id) for _ in range(3)))
    assert (await h.result()).status == RunStatus.completed
    events = [e async for e in h.fetch_history_events()]
    signals = [e for e in events if e.HasField("workflow_execution_signaled_event_attributes")]
    await recover(temporal_env.client, tenant.id)
    assert 1 <= len(signals) <= 3 and (await only_run()).status == "completed"


async def test_a_chat_hears_a_decision_that_never_arrived(tenant, temporal_env, invoice) -> None:
    held = await say(temporal_env, tenant, REFUND)
    async with owner_session() as s:
        (await s.get(Approval, held.approval_id)).status = "approved"
    await aged()
    await recover(temporal_env.client, tenant.id)
    assert await hears("refund")
    async with owner_session() as s:
        assert (await s.execute(select(SbInvoice.refunded_usd))).scalar_one() == 250


async def test_a_chat_hears_that_it_was_handed_back(tenant, temporal_env, priya) -> None:
    await say(temporal_env, tenant, "blah blah")
    assert (await say(temporal_env, tenant, "blah blah blah")).status == "escalated"
    async with owner_session() as s:
        request_id = (await s.execute(select(Approval.id))).scalar_one()
    await decide(Unreachable(), priya, request_id, True, "They want our address.", choice="hand_back")
    await aged()
    await recover(temporal_env.client, tenant.id)
    assert await hears("Thanks for waiting")


async def test_an_mcp_action_hears_a_decision_that_never_arrived(tenant, temporal_env, invoice) -> None:
    out = await OrynMcpTools(tenant.id, temporal_env.client).call_tool(
        "billing__issue_refund", {"invoice_id": str(invoice), "amount_usd": 100}
    )
    async with owner_session() as s:
        (await s.get(Approval, uuid.UUID(out["approval_id"]))).status = "approved"
    await aged()
    await recover(temporal_env.client, tenant.id)
    h = temporal_env.client.get_workflow_handle(f"{tenant.id}:mcp:{out['run_id']}")
    assert (await h.result())["status"] == "executed"


async def test_a_chat_that_is_gone_ends_and_opens_again_when_the_customer_writes(tenant, temporal_env) -> None:
    await say(temporal_env, tenant, "hello")
    await temporal_env.client.get_workflow_handle((await conversation()).temporal_workflow_id).terminate("lost")
    await aged()
    await recover(temporal_env.client, tenant.id)
    assert (await only_run()).status == "failed"
    assert (await say(temporal_env, tenant, "still there?")).status == "ok"
    run = await only_run()
    assert run.status == "running" and run.ended_at is None and run.error is None


@pytest.mark.parametrize("kind", ["mcp_action", "conversation", "practice"])
async def test_what_someone_was_told_failed_is_not_started_behind_their_back(tenant, temporal_env, kind) -> None:
    async with owner_session() as s:
        rid = uuid.uuid4()
        s.add(
            Run(id=rid, tenant_id=tenant.id, kind=kind, temporal_workflow_id=f"x-{rid}", started_at=datetime.now(UTC))
        )
    await aged()
    await recover(temporal_env.client, tenant.id)
    run = await only_run()
    assert run.status == "failed" and run.outcome_summary == "Never started." and run.error


async def test_seeded_history_is_left_alone(tenant, temporal_env, monkeypatch) -> None:
    await saved_but_never_started(tenant, monkeypatch, source="backfill")
    await aged()
    await recover(temporal_env.client, tenant.id)
    assert (await only_run()).ended_at is None


@pytest.mark.parametrize(
    "client",
    [Unreachable(), Unreachable(RPCStatusCode.NOT_FOUND, "Namespace oryn is not found.")],
    ids=["down", "wrong namespace"],
)
async def test_nothing_is_concluded_when_temporal_cannot_be_asked(tenant, temporal_env, client) -> None:
    h, approval = await waiting_run(tenant, temporal_env.client)
    await aged()
    with pytest.raises(RPCError):
        await recover(client, tenant.id)
    assert (await only_run()).status == "waiting_approval"
    async with owner_session() as s:
        assert (await s.get(Approval, approval.id)).status == "pending"
        assert (await s.execute(select(Event))).scalar_one()
        assert (await s.execute(select(SbMessage))).first() is None
    await h.signal(OrynRunWorkflow.cancel)
    await h.result()


async def test_the_loop_looks_after_every_workspace_and_survives_an_outage(tenant, temporal_env) -> None:
    async with owner_session() as s:
        rid = uuid.uuid4()
        s.add(Run(id=rid, tenant_id=tenant.id, temporal_workflow_id=f"x-{rid}", started_at=datetime.now(UTC)))
    await aged()

    class DownAtFirst(Unreachable):
        calls = 0

        def get_workflow_handle(self, id_):
            self.calls += 1
            return self if self.calls == 1 else temporal_env.client.get_workflow_handle(id_)

    loop = asyncio.create_task(recovery_loop(DownAtFirst(), every_s=0.05))
    try:
        for _ in range(100):
            if (await only_run()).status == "failed":
                break
            await asyncio.sleep(0.05)
    finally:
        loop.cancel()
    assert (await only_run()).status == "failed"
