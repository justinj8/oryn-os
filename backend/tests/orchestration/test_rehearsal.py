"""A rehearsal runs a whole workflow and must reach nobody: no message, booking, charge, memory, request or outcome.

``untouched`` compares every table in the database before and after, so a new way out shows up here without anyone
having to think of it."""

import inspect
import re
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text
from temporalio.exceptions import ApplicationError

from oryn.agents.state import AgentStepInput, ExecutedAction
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Agent, Autonomy, Base, Run, RunStatus, SbCalendarEvent, Span
from oryn.orchestration import approval_loop, run_workflow
from oryn.orchestration.activities import OrynActivities
from oryn.orchestration.models import (
    CompensateInput,
    ExecuteActionInput,
    MarkRunInput,
    NotifyInput,
    OutcomeInput,
    RequestApprovalInput,
    RunInput,
)
from oryn.orchestration.run_workflow import OrynRunWorkflow
from oryn.workflows.dsl import NotifyStep, WorkflowDefinition
from tests.factories import make_member
from tests.orchestration.wf_helpers import GOLDEN, LEAD, tq, worker

# The run's own trace. Everything else in the database belongs to the business.
ITS_OWN = {"runs", "spans", "agent_threads"}


async def _everything() -> dict[str, str]:
    async with owner_session() as s:
        return {
            t: (
                await s.execute(
                    text(f"select coalesce(md5(string_agg(x::text, '|' order by x::text)), '') from \"{t}\" x")
                )
            ).scalar_one()
            for t in Base.metadata.tables
            if t not in ITS_OWN
        }


@asynccontextmanager
async def untouched():
    before = await _everything()
    yield
    after = await _everything()
    assert [t for t in before if before[t] != after[t]] == []


async def practice_row(tenant) -> uuid.UUID:
    rid = uuid.uuid4()
    async with owner_session() as s:
        s.add(
            Run(
                id=rid,
                tenant_id=tenant.id,
                kind="practice",
                temporal_workflow_id=f"wf-{rid}",
                started_at=datetime.now(UTC),
                title="Rehearsal",
            )
        )
    return rid


async def rehearse(env, tenant, acts, steps: list[dict], trigger: dict = LEAD, policies: dict | None = None, **kw):
    """Run a workflow in practice, checking that nothing but its own trace changed. Returns (run, spans, history)."""
    definition = WorkflowDefinition.model_validate(
        {"name": "t", "trigger": {"event": "lead.created"}, "steps": steps, "policies": policies or {}}
    )
    rid = await practice_row(tenant)
    inp = RunInput(
        tenant_id=tenant.id, run_id=rid, definition=definition, trigger=trigger, practice=True, time_scale=1, **kw
    )
    async with untouched(), worker(env.client, acts):
        h = await env.client.start_workflow(OrynRunWorkflow.run, inp, id=f"wf-{rid}", task_queue=tq())
        result = await h.result()
        history = await h.fetch_history()
    assert result.outcomes == []
    async with owner_session() as s:
        run = await s.get(Run, rid)
        spans = list((await s.execute(select(Span).where(Span.run_id == rid).order_by(Span.started_at))).scalars())
    assert run is not None
    assert run.wake_at is None
    return run, spans, history


def named(spans: list[Span], start: str) -> Span:
    found = [sp for sp in spans if sp.name.startswith(start)]
    assert found, [sp.name for sp in spans]
    return found[0]


SALES = {"id": "qualify", "type": "agent", "role": "sales", "goal": "Qualify the lead"}
MISSING = {"id": "chase", "type": "agent", "role": "ops", "goal": "Chase the invoice"}  # no such agent: it fails
THANKS = {"id": "thanks", "type": "notify", "channel": "email", "template": "thank_you"}


# ------------------------------------------------------------------ one test per kind of step
async def test_agent_step_and_its_handoff(temporal_env, tenant, acts):
    run, spans, _ = await rehearse(temporal_env, tenant, acts, GOLDEN["steps"])
    assert run.status == RunStatus.completed
    assert named(spans, "practice: would ask an operator to approve crm.apply_discount")
    assert named(spans, "Scheduler · qualify.h1")
    assert named(spans, "calendar.book").output["performed"] is False


async def test_agent_step_hears_no_when_everything_is_declined(temporal_env, tenant, acts):
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [SALES], if_asked="decline")
    asked = named(spans, "practice: would ask an operator to approve crm.apply_discount")
    assert asked.output["decision"] == "declined"
    assert not [sp for sp in spans if sp.name == "crm.apply_discount"]  # declined, so it never got that far


async def test_notify_step_to_the_customer(temporal_env, tenant, acts):
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [THANKS])
    sp = named(spans, "practice: would email dana@example.com")
    assert sp.kind == "notify" and sp.status == "ok"
    assert sp.output["body"] == "Hi Dana, thank you for choosing us." and sp.output["subject"] == "Thank you!"
    assert sp.output["to"] == ["dana@example.com"] and sp.output["performed"] is False


async def test_notify_step_by_text(temporal_env, tenant, acts):
    step = {"id": "ping", "type": "notify", "channel": "sms", "message": "Hi {{first_name}}, about {{trigger.need}}"}
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [step])
    assert named(spans, "practice: would text +15550101").output["body"] == "Hi Dana, about heat pump install"


async def test_notify_step_to_the_team(temporal_env, tenant, acts):
    user = await make_member(tenant, Role.owner)
    step = {"id": "tell", "type": "notify", "channel": "email", "template": "team_update", "to": "role:owner"}
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [SALES, step])
    sp = named(spans, f"practice: would email {user.email}")
    assert "Need: heat pump install" in sp.output["body"] and "- Sales:" in sp.output["body"]


async def test_notify_step_with_nobody_to_send_to_fails_as_it_would(temporal_env, tenant, acts):
    step = {"id": "tell", "type": "notify", "channel": "email", "template": "team_update", "to": "role:owner"}
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [step])
    assert named(spans, "email not sent: no one in the workspace is an owner").status == "error"


async def test_notify_step_knows_the_contact_an_agent_would_have_added(temporal_env, tenant, acts):
    """The agent's new contact isn't really saved in practice, but the message would have found it."""
    rid = await practice_row(tenant)
    async with owner_session() as s:
        s.add(
            Span(
                tenant_id=tenant.id,
                run_id=rid,
                kind="tool_call",
                name="crm.upsert_contact",
                status="ok",
                input={"name": "Kim Ode", "email": "kim@example.com"},
                started_at=datetime.now(UTC),
            )
        )
    step = NotifyStep.model_validate(THANKS)
    noted = {"contact_email": "kim@example.com", "contact_name": "Kim Ode"}
    async with untouched():
        for board in (noted, {"contact_email": "stranger@example.com"}):
            await acts.send_notification(
                NotifyInput(tenant_id=tenant.id, run_id=rid, step=step, blackboard=board, practice=True)
            )
    async with owner_session() as s:
        names = list((await s.execute(select(Span.name).where(Span.run_id == rid, Span.kind == "notify"))).scalars())
    assert sorted(names) == ["notify skipped: no email address", "practice: would email kim@example.com"]


async def test_approval_step_takes_the_path_chosen_up_front(temporal_env, tenant, acts):
    gate = {"id": "ok", "type": "approval", "description": "Send the quote", "min_role": "admin"}
    run, spans, _ = await rehearse(temporal_env, tenant, acts, [gate, THANKS])
    asked = named(spans, "practice: would ask an admin: Send the quote")
    assert asked.output["kind"] == "gate" and asked.output["min_role"] == "admin"
    assert asked.output["decision"] == "approved" and asked.output["step"] == "ok"
    assert named(spans, "practice: would email")

    run, spans, _ = await rehearse(temporal_env, tenant, acts, [gate, THANKS], if_asked="decline")
    assert named(spans, "practice: would ask an admin").output["decision"] == "declined"
    assert not [sp for sp in spans if sp.kind == "notify"]
    assert "'Send the quote' was not approved" in run.outcome_summary


async def test_wait_step_is_skipped_and_says_how_long(temporal_env, tenant, acts):
    _, spans, history = await rehearse(
        temporal_env, tenant, acts, [{"id": "rest", "type": "wait", "seconds": 3 * 86400}, THANKS]
    )
    sp = named(spans, "practice: would wait 3 days")
    assert sp.output["seconds"] == 3 * 86400 and sp.output["step"] == "rest"
    assert not any(e.HasField("timer_started_event_attributes") for e in history.events)
    assert named(spans, "practice: would email")


async def test_condition_step_says_which_way_and_why(temporal_env, tenant, acts):
    steps = [
        {"id": "big", "type": "condition", "if": "trigger.budget_usd > 5000", "then": "thanks", "else": "end"},
        THANKS,
    ]
    _, spans, _ = await rehearse(temporal_env, tenant, acts, steps)
    out = named(spans, "big: trigger.budget_usd > 5000 → thanks").output
    assert out == {"result": True, "step": "big", "went": "thanks", "facts": {"trigger.budget_usd": 8200}}


async def test_parallel_step(temporal_env, tenant, acts):
    step = {
        "id": "both",
        "type": "parallel",
        "branches": [SALES, {"id": "report", "type": "agent", "role": "reporting", "goal": "Send the KPI report"}],
    }
    run, spans, _ = await rehearse(temporal_env, tenant, acts, [step])
    assert run.status == RunStatus.completed
    assert named(spans, "Sales · both.qualify") and named(spans, "Reporting · both.report")
    assert named(spans, "messaging.send_email").output["performed"] is False


# ------------------------------------------------------------------ what happens when a step fails
async def test_a_failure_policy_behaves_as_it_would(temporal_env, tenant, acts):
    skip = {**MISSING, "on_failure": {"then": "skip", "retries": 1}}
    run, spans, _ = await rehearse(temporal_env, tenant, acts, [skip, THANKS])
    assert run.status == RunStatus.completed
    assert named(spans, "chase failed (attempt 1)") and named(spans, "chase failed (attempt 2)")
    assert named(spans, "practice: would email")

    jump = {**MISSING, "on_failure": {"then": "goto", "goto": "thanks"}}
    middle = {"id": "middle", "type": "wait", "seconds": 60}
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [jump, middle, THANKS])
    assert named(spans, "practice: would email") and not [sp for sp in spans if sp.kind == "wait"]

    run, spans, _ = await rehearse(temporal_env, tenant, acts, [MISSING, THANKS])  # stop is the default
    assert run.status == RunStatus.failed and not [sp for sp in spans if sp.kind == "notify"]


async def test_asking_what_to_do_about_a_failure_reaches_nobody(temporal_env, tenant, acts):
    ask = {**MISSING, "on_failure": {"then": "ask", "ask_role": "owner"}}
    run, spans, _ = await rehearse(temporal_env, tenant, acts, [ask, THANKS])
    asked = named(spans, "practice: would ask an owner: The ops agent couldn't chase the invoice")
    assert asked.output["options"] == ["retry", "skip", "stop"] and asked.output["decision"] == "skip"
    assert run.status == RunStatus.completed and named(spans, "practice: would email")

    run, spans, _ = await rehearse(temporal_env, tenant, acts, [ask, THANKS], if_asked="decline")
    assert named(spans, "practice: would ask an owner").output["decision"] == "stop"
    assert run.status == RunStatus.failed and not [sp for sp in spans if sp.kind == "notify"]


async def test_it_stops_at_the_workflows_own_cost_limit(temporal_env, tenant, acts):
    again = {**SALES, "id": "again"}
    run, spans, _ = await rehearse(
        temporal_env, tenant, acts, [SALES, THANKS, again], policies={"limits": {"max_cost_usd": 0.000001}}
    )
    assert run.status == RunStatus.escalated and "cost limit" in run.outcome_summary
    assert named(spans, "practice: would ask a manager: This run has spent").output["kind"] == "budget"
    assert not [sp for sp in spans if sp.name == "Sales · again"]  # approving everything doesn't raise the limit


async def test_failing_after_an_agent_acted_undoes_nothing(temporal_env, tenant, acts):
    """A real booking someone else made must survive: compensation isn't even called."""
    async with owner_session() as s:
        now = datetime.now(UTC)
        s.add(SbCalendarEvent(tenant_id=tenant.id, title="Real", starts_at=now, ends_at=now, status="confirmed"))
    run, _, history = await rehearse(temporal_env, tenant, acts, [SALES, MISSING])
    assert run.status == RunStatus.failed
    called = {
        e.activity_task_scheduled_event_attributes.activity_type.name
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
    }
    assert called == {"mark_run", "run_agent_step", "record_span_event", "finalize_run"}


# ------------------------------------------------------------------ the activities refuse on their own, too
async def test_activities_look_at_the_run_and_not_only_at_what_they_are_told(tenant, acts, invoice):
    """If a change to the workflow ever forgot to say 'practice', the run's own row still would."""
    rid = await practice_row(tenant)
    base = {"tenant_id": tenant.id, "run_id": rid}
    async with owner_session() as s:
        now = datetime.now(UTC)
        booked = SbCalendarEvent(tenant_id=tenant.id, title="Real", starts_at=now, ends_at=now, status="confirmed")
        s.add(booked)
        await s.flush()
        booking = {"id": str(booked.id)}
    async with untouched():
        await acts.send_notification(NotifyInput(**base, step=NotifyStep.model_validate(THANKS), trigger=LEAD))
        refund = {"invoice_id": str(invoice), "amount_usd": 50}
        done = await acts.execute_action(
            ExecuteActionInput(
                **base, agent_id=None, tool="billing.issue_refund", args=refund, idempotency_key="practice-1"
            )
        )
        assert done["performed"] is False
        await acts.record_outcome(OutcomeInput(**base, type="meeting_booked", value_usd=100, key="k"))
        await acts.compensate(
            CompensateInput(**base, actions=[ExecutedAction(tool="calendar.book", idempotency_key="k", result=booking)])
        )
        with pytest.raises(ApplicationError, match="nobody is asked"):
            await acts.request_approval(
                RequestApprovalInput(
                    **base,
                    step_id="x",
                    tool=None,
                    idempotency_key="k",
                    description="Send it",
                    min_role=Role.operator,
                    expires_in_s=60,
                )
            )
        await acts.mark_run(MarkRunInput(**base, status=RunStatus.running, wake_at=datetime.now(UTC)))
        out = await acts.run_agent_step(
            AgentStepInput(**base, step_key="qualify", agent_role="sales", goal="Qualify the lead", trigger=LEAD)
        )
        assert out.status == "handoff" and out.executed_actions == []
    async with owner_session() as s:
        assert (await s.get(Run, rid)).wake_at is None


async def test_real_providers_are_never_called(temporal_env, tenant, acts, run_row, monkeypatch):
    """With real email and texts set up, nothing leaves through them, and nothing even gets as far as trying."""
    from oryn.connectors.smtp import SmtpMessaging
    from oryn.connectors.twilio import TwilioMessaging

    async def sent(*a, **k):
        raise ConnectionError("tried to send for real")

    monkeypatch.setattr(SmtpMessaging, "send_email", sent)
    monkeypatch.setattr(TwilioMessaging, "send_sms", sent)
    real = {
        "smtp_url": "smtp://localhost:1",
        "twilio_account_sid": "AC1",
        "twilio_auth_token": SecretStr("x"),
        "twilio_from_number": "+15550100",
    }
    acts.settings = acts.settings.model_copy(update=real)
    text_ = {"id": "ping", "type": "notify", "channel": "sms", "message": "Hello"}
    run, _, _ = await rehearse(temporal_env, tenant, acts, [SALES, THANKS, text_])
    assert run.status == RunStatus.completed

    for step in (THANKS, text_):  # the same steps in a real run do go out this way
        with pytest.raises(ApplicationError, match="tried to send for real"):
            await acts.send_notification(
                NotifyInput(tenant_id=tenant.id, run_id=run_row, step=NotifyStep.model_validate(step), trigger=LEAD)
            )


async def test_an_agent_that_only_suggests_still_asks_nobody(temporal_env, tenant, acts):
    async with owner_session() as s:
        (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one().autonomy = Autonomy.suggest
    _, spans, _ = await rehearse(temporal_env, tenant, acts, [SALES], if_asked="decline")
    assert named(spans, "practice: would ask an operator to approve crm.upsert_contact")


async def test_a_paused_agent_can_still_be_rehearsed(temporal_env, tenant, acts):
    async with owner_session() as s:
        sales = (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one()
        sales.paused_at, sales.paused_reason = datetime.now(UTC), "Wrong prices"
    run, spans, _ = await rehearse(temporal_env, tenant, acts, [SALES])
    assert run.status == RunStatus.completed
    assert not [sp for sp in spans if sp.name.startswith("Waiting for")]


# Every activity the run workflow can call, and why a rehearsal can't get out through it.
WHY_SAFE = {
    "mark_run": "the run's own row; a rehearsal never gets a wake-up time, so it isn't on the calendar",
    "record_span_event": "the run's own trace",
    "run_agent_step": "reads are real; anything with a side effect, a question or a memory is simulated",
    "send_notification": "writes down the message and who it's for, and returns before any provider is used",
    "execute_action": "answers with a simulated result",
    "record_outcome": "not called, and does nothing if it is",
    "compensate": "not called, and does nothing if it is: there is nothing to undo",
    "finalize_run": "the run's own row",
    "request_approval": "not called, and refuses if it is",
    "read_approval": "only reads, and only after request_approval",
    "update_approval_status": "only after request_approval",
    "wait_for_agent": "not called, since practice ignores a pause; it only writes to the run's own trace",
}


def test_every_activity_a_run_can_call_has_been_looked_at():
    """Calling a new activity from the workflow fails here until someone says why a rehearsal is safe with it."""
    source = inspect.getsource(run_workflow) + inspect.getsource(approval_loop)
    called = set(re.findall(r"OrynActivities\.(\w+)", source))
    assert called == set(WHY_SAFE)
    assert all(hasattr(OrynActivities, name) for name in WHY_SAFE)
