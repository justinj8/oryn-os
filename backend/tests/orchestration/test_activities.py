import asyncio
import dataclasses
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from oryn.agents.state import AgentStepInput, ExecutedAction
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.llm.replay.provider import ReplayProvider
from oryn.models import (
    AgentRole,
    AgentThread,
    Approval,
    ApprovalStatus,
    Connector,
    ConnectorKind,
    Event,
    Outcome,
    OutcomeType,
    Run,
    RunStatus,
    SbCalendarEvent,
    SbContact,
    SbMessage,
    Span,
    SpanKind,
)
from oryn.orchestration.models import (
    ChannelMessageInput,
    CompensateInput,
    ExecuteActionInput,
    FinalizeInput,
    NotifyInput,
    OutcomeInput,
    RequestApprovalInput,
    UpdateApprovalInput,
)
from oryn.workflows.dsl import NotifyStep
from tests.factories import make_member, make_tenant
from tests.fakes import PairedLLM
from tests.orchestration.test_operator_loop import with_llm

ENV = ActivityEnvironment()
SLOT = {"starts_at": "2026-11-17T15:00:00Z", "ends_at": "2026-11-17T15:30:00Z", "title": "Consult"}


def _exec(t, rid, tool="calendar.book", args=SLOT, key="k1") -> ExecuteActionInput:
    return ExecuteActionInput(tenant_id=t.id, run_id=rid, agent_id=None, tool=tool, args=args, idempotency_key=key)


async def test_execute_action_idempotent_across_retries(acts, tenant, run_row) -> None:
    r1 = await ENV.run(acts.execute_action, _exec(tenant, run_row))
    r2 = await ENV.run(acts.execute_action, _exec(tenant, run_row))
    assert r1["id"] == r2["id"]
    async with owner_session() as s:
        assert (await s.execute(select(func.count()).select_from(SbCalendarEvent))).scalar_one() == 1


async def test_execute_action_non_retryable_maps_to_application_error(acts, tenant, run_row, invoice) -> None:
    with pytest.raises(ApplicationError) as ei:
        await ENV.run(
            acts.execute_action,
            _exec(tenant, run_row, "billing.issue_refund", {"invoice_id": str(invoice), "amount_usd": 900}),
        )
    assert ei.value.non_retryable is True


async def test_execute_action_bad_args_non_retryable(acts, tenant, run_row) -> None:
    with pytest.raises(ApplicationError) as ei:
        await ENV.run(acts.execute_action, _exec(tenant, run_row, "calendar.book", {"title": "x"}))
    assert ei.value.non_retryable is True


async def test_request_approval_idempotent(acts, tenant, run_row) -> None:
    inp = RequestApprovalInput(
        tenant_id=tenant.id,
        run_id=run_row,
        step_id="qualify",
        tool="crm.apply_discount",
        args={"discount_pct": 15},
        idempotency_key="k-approve",
        description="Discount 15%",
        reasons=["a discount of 15% is over the 10% limit"],
        min_role=Role.operator,
        expires_in_s=3600,
    )
    a1 = await ENV.run(acts.request_approval, inp)
    a2 = await ENV.run(acts.request_approval, inp)
    assert a1 == a2
    async with owner_session() as s:
        rows = (await s.execute(select(Approval))).scalars().all()
        spans = (await s.execute(select(Span.kind))).scalars().all()
    assert len(rows) == 1 and rows[0].status == "pending" and rows[0].min_role == Role.operator
    assert SpanKind.approval in spans


async def test_finalize_run_sums_costs(acts, tenant, run_row) -> None:
    async with owner_session() as s:
        for c in ("0.01", "0.02", "0.005"):
            s.add(
                Span(
                    tenant_id=tenant.id,
                    run_id=run_row,
                    kind=SpanKind.llm_call,
                    name="m",
                    status="ok",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=Decimal(c),
                    simulated=True,
                    started_at=datetime.now(UTC),
                )
            )
    await ENV.run(
        acts.finalize_run,
        FinalizeInput(
            tenant_id=tenant.id,
            run_id=run_row,
            status=RunStatus.completed,
            summary="ok",
            blackboard={"qualified": True},
        ),
    )
    async with owner_session() as s:
        run = await s.get(Run, run_row)
    assert run.total_cost_usd == Decimal("0.035") and run.total_input_tokens == 30
    assert run.status == RunStatus.completed and run.ended_at is not None and run.simulated_cost is True
    assert run.blackboard == {"qualified": True}


async def test_send_notification_renders_template(acts, tenant, run_row) -> None:
    step = NotifyStep(id="n", channel="email", template="nurture")
    await ENV.run(
        acts.send_notification,
        NotifyInput(
            tenant_id=tenant.id,
            run_id=run_row,
            step=step,
            trigger={"name": "Dana Reyes", "email": "dana@example.com"},
            blackboard={},
        ),
    )
    async with owner_session() as s:
        msg = (await s.execute(select(SbMessage))).scalar_one()
    assert msg.to_addr == "dana@example.com" and "Dana" in msg.body


async def _notify_whoever_was_noted(acts, tenant, run_row, noted: dict[str, str], channel: str) -> list[SbMessage]:
    step = NotifyStep(id="n", channel=channel, template="nurture")
    await ENV.run(
        acts.send_notification,
        NotifyInput(tenant_id=tenant.id, run_id=run_row, step=step, trigger={"name": "Ann"}, blackboard=noted),
    )
    async with owner_session() as s:
        return list((await s.execute(select(SbMessage))).scalars())


@pytest.mark.parametrize(
    ("channel", "noted"),
    [("email", {"contact_email": "ann@example.com"}), ("sms", {"contact_phone": "+15550199"})],
)
async def test_a_message_can_go_to_the_contact_an_agent_looked_up(
    acts, tenant, run_row, invoice, channel, noted
) -> None:
    [msg] = await _notify_whoever_was_noted(acts, tenant, run_row, noted, channel)
    assert msg.to_addr in noted.values()


@pytest.mark.parametrize(
    ("channel", "noted"),
    [("email", {"contact_email": "stranger@example.net"}), ("sms", {"contact_phone": "+15550666"})],
)
async def test_a_message_never_goes_to_an_address_only_the_model_knows(
    acts, tenant, run_row, invoice, channel, noted
) -> None:
    """What a customer writes could talk an agent into noting down somebody else's address."""
    assert await _notify_whoever_was_noted(acts, tenant, run_row, noted, channel) == []


def _notify(tenant, run_row, trigger=None, **step) -> NotifyInput:
    return NotifyInput(
        tenant_id=tenant.id,
        run_id=run_row,
        step=NotifyStep(id="n", **step),
        trigger=trigger or {"name": "Dana Reyes", "email": "dana@example.com", "phone": "+15550101"},
        blackboard={},
    )


async def _sent() -> list[SbMessage]:
    async with owner_session() as s:
        return list((await s.execute(select(SbMessage).order_by(SbMessage.to_addr))).scalars())


@pytest.mark.parametrize(
    ("source", "key", "goes_out"),
    [
        ("backfill", "seed:1", False),
        ("simulator", "traffic:1", False),
        ("simulator", "form:1", True),  # someone typed an address into a simulator: that one is theirs
        ("webhook", "traffic:1", True),
    ],
)
async def test_an_invented_customer_is_never_written_to_for_real(acts, tenant, run_row, mail, source, key, goes_out):
    async with owner_session() as s:
        event = Event(tenant_id=tenant.id, type="lead.created", source=source, idempotency_key=key)
        s.add(event)
        await s.flush()
        run = await s.get(Run, run_row)
        run.trigger_event_id = event.id
    acts.settings = acts.settings.model_copy(update={"smtp_url": mail.url()})
    await ActivityEnvironment().run(acts.send_notification, _notify(tenant, run_row, channel="email", message="Hello"))
    assert len(mail.to("dana@example.com")) == goes_out
    assert [m.to_addr for m in await _sent()] == ["dana@example.com"]  # the app shows it either way


async def _notify_spans() -> list[Span]:
    async with owner_session() as s:
        return list((await s.execute(select(Span).where(Span.kind == SpanKind.notify))).scalars())


async def test_a_message_to_the_owner_goes_to_the_owners_and_not_the_customer(acts, tenant, run_row) -> None:
    a = await make_member(tenant, Role.owner, "ana@acme.test")
    b = await make_member(tenant, Role.owner, "bo@acme.test")
    await make_member(tenant, Role.admin, "admin@acme.test")
    other = await make_tenant("other")
    await make_member(other, Role.owner, "owner@other.test")
    async with owner_session() as s:
        s.add(
            Span(
                tenant_id=tenant.id,
                run_id=run_row,
                kind=SpanKind.agent,
                name="Sales · qualify",
                output={"summary": "Qualified; wants a heat pump."},
                started_at=datetime.now(UTC),
            )
        )
    inp = _notify(tenant, run_row, channel="email", template="team_update", to="role:owner")
    await ENV.run(acts.send_notification, inp)
    await ENV.run(acts.send_notification, inp)  # a retry sends nothing twice
    sent = await _sent()
    assert [m.to_addr for m in sent] == [a.email, b.email]
    assert "Sales: Qualified; wants a heat pump." in sent[0].body and "Name: Dana Reyes" in sent[0].body


async def test_a_message_in_the_persons_own_words(acts, tenant, run_row) -> None:
    words = "Thanks {{first_name}}. We'll call you today."
    await ENV.run(acts.send_notification, _notify(tenant, run_row, channel="email", message=words, to="customer"))
    (msg,) = await _sent()
    assert (msg.to_addr, msg.subject, msg.body) == (
        "dana@example.com",
        "Thanks Dana",
        "Thanks Dana. We'll call you today.",
    )


async def test_texting_a_member_or_an_unfilled_role_sends_nothing_and_says_why(acts, tenant, run_row) -> None:
    await make_member(tenant, Role.owner, "ana@acme.test")
    await ENV.run(
        acts.send_notification, _notify(tenant, run_row, channel="sms", template="team_update", to="role:owner")
    )
    await ENV.run(
        acts.send_notification, _notify(tenant, run_row, channel="email", template="team_update", to="role:admin")
    )
    assert await _sent() == []
    names = sorted(s.name for s in await _notify_spans() if s.status == "error")
    assert names == [
        "email not sent: no one in the workspace is an admin",
        "text not sent: people in the workspace have no phone number on file",
    ]


async def test_a_made_up_template_name_is_never_sent_as_the_message(acts, tenant, run_row) -> None:
    await ENV.run(acts.send_notification, _notify(tenant, run_row, channel="email", template="the_owner_a_summary"))
    assert await _sent() == []
    assert "isn't a ready-made message" in (await _notify_spans())[0].name


async def test_record_outcome_uses_minutes_saved(acts, tenant, run_row) -> None:
    await ENV.run(
        acts.record_outcome,
        OutcomeInput(tenant_id=tenant.id, run_id=run_row, type=OutcomeType.meeting_booked, value_usd=8200),
    )
    async with owner_session() as s:
        o = (await s.execute(select(Outcome))).scalar_one()
    assert o.value_usd == Decimal(8200) and o.minutes_saved == 20


async def test_compensate_cancels_bookings(acts, tenant, run_row) -> None:
    booked = await ENV.run(acts.execute_action, _exec(tenant, run_row))
    await ENV.run(
        acts.compensate,
        CompensateInput(
            tenant_id=tenant.id,
            run_id=run_row,
            actions=[ExecutedAction(tool="calendar.book", idempotency_key="k1", result=booked)],
        ),
    )
    async with owner_session() as s:
        assert (await s.execute(select(SbCalendarEvent.status))).scalar_one() == "cancelled"


def test_every_activity_is_registered(acts) -> None:
    import inspect

    defined = {
        name
        for name, fn in inspect.getmembers(type(acts), inspect.isfunction)
        if hasattr(fn, "__temporal_activity_definition")
    }
    assert defined and {f.__name__ for f in acts.all()} == defined


async def test_retry_closes_spans_left_open_by_a_crashed_attempt(acts, tenant, run_row) -> None:
    """A worker crash leaves the attempt's spans 'running'. The next attempt marks them interrupted."""
    import dataclasses

    from oryn.agents.state import AgentStepInput
    from oryn.models import AgentRole

    async with owner_session() as s:
        agent_span = Span(
            tenant_id=tenant.id,
            run_id=run_row,
            kind=SpanKind.agent,
            name="Scheduler · book",
            status="running",
            attempt=1,
            started_at=datetime.now(UTC),
        )
        s.add(agent_span)
        await s.flush()
        s.add(
            Span(
                tenant_id=tenant.id,
                run_id=run_row,
                parent_span_id=agent_span.id,
                kind=SpanKind.tool_call,
                name="calendar.book",
                status="running",
                attempt=1,
                started_at=datetime.now(UTC),
            )
        )
        s.add(
            Span(
                tenant_id=tenant.id,
                run_id=run_row,
                kind=SpanKind.agent,
                name="Sales · other-step",
                status="running",
                attempt=1,
                started_at=datetime.now(UTC),
            )
        )
    env = ActivityEnvironment()
    env.info = dataclasses.replace(env.info, attempt=2)
    await env.run(
        acts.run_agent_step,
        AgentStepInput(
            tenant_id=tenant.id, run_id=run_row, step_key="book", agent_role=AgentRole.scheduler, goal="Book a consult"
        ),
    )
    async with owner_session() as s:
        rows = {(sp.name, sp.attempt): sp.status for sp in (await s.execute(select(Span))).scalars()}
    assert rows[("Scheduler · book", 1)] == "interrupted"
    assert rows[("calendar.book", 1)] == "interrupted"
    assert rows[("Sales · other-step", 1)] == "running"  # another step's spans are left alone


def _attempt(n: int, activity_id: str = "1") -> ActivityEnvironment:
    env = ActivityEnvironment()
    env.info = dataclasses.replace(env.info, attempt=n, activity_id=activity_id)
    return env


async def test_a_step_that_was_saved_is_not_done_again_when_its_answer_got_lost(acts, tenant, run_row, invoice) -> None:
    """The worker stopped after saving the step and before saying so. Trying it again answered the customer twice, and
    lost the actions that were waiting to be approved."""
    llm = PairedLLM(ReplayProvider())
    acts = with_llm(acts, llm)
    asked = AgentStepInput(
        tenant_id=tenant.id,
        run_id=run_row,
        step_key="conv-support",
        agent_role=AgentRole.support,
        goal="help",
        inbound_message="I want a refund of $250 for invoice INV-1001",
    )
    first = await _attempt(1).run(acts.run_agent_step, asked)
    assert first.status == "pending_action"
    again = await _attempt(2).run(acts.run_agent_step, asked)
    assert again == first
    # The same words in the next message are another turn, not another attempt at this one.
    assert (await _attempt(1, "2").run(acts.run_agent_step, asked)).iterations > first.iterations
    async with owner_session() as s:
        thread = (await s.execute(select(AgentThread))).scalar_one()
    assert sum(m["role"] == "user" and "refund of $250" in m["content"] for m in thread.messages) == 2
    assert llm.problems == []


async def test_a_decision_being_saved_as_the_time_runs_out_stands(acts, tenant, run_row) -> None:
    ask = RequestApprovalInput(
        tenant_id=tenant.id,
        run_id=run_row,
        step_id="s",
        tool="billing.issue_refund",
        idempotency_key="k",
        description="Refund $120",
        min_role=Role.operator,
        expires_in_s=60,
    )
    aid = await ENV.run(acts.request_approval, ask)
    timed_out = UpdateApprovalInput(
        tenant_id=tenant.id, run_id=run_row, approval_id=aid, status=ApprovalStatus.rejected, comment="timed out"
    )
    async with owner_session() as s:
        a = await s.get(Approval, aid, with_for_update=True)
        late = asyncio.create_task(ENV.run(acts.update_approval_status, timed_out))
        await asyncio.sleep(0.2)
        a.status = ApprovalStatus.approved
    assert await late == "approved"
    async with owner_session() as s:
        assert (await s.get(Approval, aid)).status == ApprovalStatus.approved


async def test_update_approval_status_returns_final_status(acts, tenant, run_row) -> None:
    from oryn.models import ApprovalStatus
    from oryn.orchestration.models import UpdateApprovalInput

    inp = RequestApprovalInput(
        tenant_id=tenant.id,
        run_id=run_row,
        step_id="s",
        tool=None,
        idempotency_key="k-final",
        description="Gate",
        min_role=Role.operator,
        expires_in_s=60,
    )
    aid = await ENV.run(acts.request_approval, inp)
    upd = UpdateApprovalInput(
        tenant_id=tenant.id, run_id=run_row, approval_id=aid, status=ApprovalStatus.rejected, comment="timed out"
    )
    assert await ENV.run(acts.update_approval_status, upd) == "rejected"
    # Already decided: the earlier decision is reported and nothing changes.
    upd2 = upd.model_copy(update={"status": ApprovalStatus.approved})
    assert await ENV.run(acts.update_approval_status, upd2) == "rejected"


async def test_record_outcome_is_idempotent(acts, tenant, run_row) -> None:
    """Review finding I4: a retry after the commit inserted a second outcome and inflated pipeline $."""
    inp = OutcomeInput(
        tenant_id=tenant.id,
        run_id=run_row,
        type=OutcomeType.meeting_booked,
        value_usd=8200,
        key=f"{run_row}:book:meeting_booked",
    )
    await ENV.run(acts.record_outcome, inp)
    await ENV.run(acts.record_outcome, inp)
    async with owner_session() as s:
        assert (await s.execute(select(func.count()).select_from(Outcome))).scalar_one() == 1


@pytest.mark.parametrize("what", ["approved action", "message", "follow-up"])
async def test_an_outage_that_lasts_one_attempt_is_over_on_the_second(acts, tenant, run_row, what: str) -> None:
    async with owner_session() as s:
        there = {c.kind: c for c in (await s.execute(select(Connector))).scalars()}
        for kind in (ConnectorKind.calendar, ConnectorKind.crm, ConnectorKind.email):
            c = there.get(kind) or Connector(tenant_id=tenant.id, kind=kind, name=kind.value)
            c.settings = {"fail_attempts": 1}
            s.add(c)
        s.add(SbContact(tenant_id=tenant.id, name="Ann Lee", email="ann.lee@example.com"))

    async def attempt(n: int) -> None:
        env = ActivityEnvironment()
        env.info = dataclasses.replace(env.info, attempt=n)
        if what == "approved action":
            await env.run(acts.execute_action, _exec(tenant, run_row))
        elif what == "message":  # its address is looked up first, in a connector that is down too
            step = NotifyStep(id="hi", type="notify", channel="email", template="thank_you")
            noted = {"contact_email": "ann.lee@example.com"}
            inp = NotifyInput(tenant_id=tenant.id, run_id=run_row, step=step, trigger={}, blackboard=noted)
            await env.run(acts.send_notification, inp)
        else:
            inp = ChannelMessageInput(
                tenant_id=tenant.id,
                run_id=run_row,
                conversation_id=uuid.uuid4(),
                channel="sms",
                direction="out",
                address="+15550100",
                body="Hi",
                message_id="m1",
                deliver=True,
            )
            await env.run(acts.channel_message, inp)

    with pytest.raises(Exception, match="simulated outage"):
        await attempt(1)
    await attempt(2)
