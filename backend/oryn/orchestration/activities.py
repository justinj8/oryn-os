"""Temporal activities. Every side effect in Oryn OS happens here, and every one is idempotent.

Activities are methods on ``OrynActivities`` so tests and the worker can inject dependencies
(LLM provider, memory store, event bus). Each opens its own tenant-scoped transaction.
"""

import inspect
import random
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio import activity
from temporalio.exceptions import ApplicationError

from oryn.agents.practice import simulated_result, would_send
from oryn.agents.runner import AgentDeps, run_agent
from oryn.agents.state import AgentStepInput, AgentStepOutput
from oryn.connectors.errors import ErrorClass, classify_error
from oryn.connectors.registry import ConnectorSet, build_connector_set
from oryn.core.config import Settings, get_settings
from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.llm.factory import get_llm_provider
from oryn.llm.types import LLMProvider
from oryn.memory.embeddings import HashingEmbedder
from oryn.memory.store import MemoryStore
from oryn.models import (
    Agent,
    Approval,
    ApprovalStatus,
    Conversation,
    Outcome,
    Run,
    RunStatus,
    SbActionLog,
    SbMessage,
    Schedule,
    Span,
    SpanKind,
    Tenant,
)
from oryn.observability.bus import EventBus, LiveEvent, get_event_bus
from oryn.observability.clock import OffsetClock
from oryn.observability.spans import DbSpanSink, close_interrupted
from oryn.orchestration.models import (
    ApprovalSnapshot,
    ChannelMessageInput,
    CompensateInput,
    EndHandOverInput,
    ExecuteActionInput,
    FinalizeInput,
    FlagForHumanInput,
    HandOver,
    MarkRunInput,
    NotifyInput,
    OutcomeInput,
    PlanScheduleInput,
    PreparedRun,
    PrepareScheduledRunInput,
    ReadApprovalInput,
    RequestApprovalInput,
    SchedulePlan,
    SpanEventInput,
    UpdateApprovalInput,
    WaitForAgentInput,
)
from oryn.orchestration.templates import TEAM_TEMPLATES, is_known, notification_scope, render
from oryn.services import handovers, pausing
from oryn.services.alerts import tell_soon
from oryn.services.run_records import add_up, already_done, tell_withdrawn, withdraw_requests
from oryn.tools.registry import ToolArgsError, ToolContext, ToolRegistry, default_registry
from oryn.workflows.dsl import CUSTOMER, recipient_role
from oryn.workflows.recipients import ROLE_WORDS, members_with, team_scope

DEFAULT_MINUTES_SAVED = {
    "meeting_booked": 20,
    "deal_created": 15,
    "ticket_resolved": 12,
    "invoice_collected": 10,
    "report_delivered": 45,
    "lead_nurtured": 8,
}


def _attempt() -> int:
    return activity.info().attempt if activity.in_activity() else 1


def _attempt_key(what: str) -> str:
    """The same for every attempt at one activity, so a retry finds what an earlier attempt left."""
    if not activity.in_activity():
        return f"{what}:{uuid.uuid4()}"
    info = activity.info()
    return f"{what}:{info.workflow_run_id}:{info.activity_id}"


async def _is_practice(s: AsyncSession, run_id: uuid.UUID) -> bool:
    """Asked of the run itself, so nothing gets out even if a caller forgets to say it's practice."""
    return (await s.execute(select(Run.kind).where(Run.id == run_id))).scalar_one_or_none() == "practice"


def _to_application_error(e: BaseException) -> ApplicationError:
    cls = classify_error(e)
    if cls is ErrorClass.non_retryable:
        return ApplicationError(str(e), type="NonRetryable", non_retryable=True)
    if cls is ErrorClass.rate_limited:
        return ApplicationError(str(e), type="RateLimited", next_retry_delay=timedelta(seconds=10))
    return ApplicationError(str(e), type="Retryable")


@dataclass
class OrynActivities:
    llm: LLMProvider
    memory: MemoryStore
    bus: EventBus
    registry: ToolRegistry
    settings: Settings

    @classmethod
    def default(cls, settings: Settings | None = None) -> "OrynActivities":
        settings = settings or get_settings()
        return cls(
            get_llm_provider(settings), MemoryStore(HashingEmbedder()), get_event_bus(), default_registry(), settings
        )

    def all(self) -> list:
        """Every ``@activity.defn`` method, bound to this instance (registration can't drift)."""
        return [
            getattr(self, name)
            for name, fn in inspect.getmembers(type(self), inspect.isfunction)
            if hasattr(fn, "__temporal_activity_definition")
        ]

    def _sink(self, tenant_id: uuid.UUID, run_id: uuid.UUID, offset: float) -> DbSpanSink:
        return DbSpanSink(tenant_id, run_id, self.bus, OffsetClock(offset), attempt=_attempt())

    async def _connectors(
        self,
        s: AsyncSession,
        inp: AgentStepInput | ExecuteActionInput | NotifyInput | ChannelMessageInput | CompensateInput,
        clock: OffsetClock,
        rng: random.Random | None = None,
    ) -> ConnectorSet:
        """The providers for a run, told which attempt this is: a simulated outage lasts a number of attempts."""
        return await build_connector_set(
            s, inp.tenant_id, self.settings, now=clock.now, rng=rng, attempt=_attempt(), run_id=inp.run_id
        )

    async def _publish(self, type_: str, tenant_id: uuid.UUID, run_id: uuid.UUID | None, data: dict) -> None:
        await self.bus.publish(LiveEvent(type=type_, tenant_id=tenant_id, run_id=run_id, data=data))

    # ------------------------------------------------------------------ run bookkeeping
    @activity.defn(name="mark_run")
    async def mark_run(self, inp: MarkRunInput) -> None:
        async with tenant_session(inp.tenant_id) as s:
            run = await s.get(Run, inp.run_id)
            terminal = (RunStatus.completed, RunStatus.failed, RunStatus.cancelled, RunStatus.escalated)
            if run and (inp.reopen or run.status not in terminal):
                run.status = inp.status
                # Every step start clears it; a wait step sets it. Practice doesn't wait, so it's never on the calendar.
                run.wake_at = None if run.kind == "practice" else inp.wake_at
                if inp.reopen:
                    run.ended_at = run.error = None
                    if inp.status == RunStatus.running:  # how the last episode ended says nothing about this one
                        run.outcome_summary = None
        await self._publish(
            "run.updated", inp.tenant_id, inp.run_id, {"status": inp.status.value, "current_step": inp.current_step}
        )

    @activity.defn(name="record_span_event")
    async def record_span_event(self, inp: SpanEventInput) -> None:
        await self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds).event(
            SpanKind(inp.kind), inp.name, inp.data, status=inp.status
        )

    # ------------------------------------------------------------------ agents
    @activity.defn(name="run_agent_step")
    async def run_agent_step(self, inp: AgentStepInput) -> AgentStepOutput:
        if activity.in_activity():
            activity.heartbeat()
        sink = self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds)
        key = _attempt_key("agent_step")
        if sink.attempt > 1:
            async with tenant_session(inp.tenant_id) as s:
                saved = select(SbActionLog.result).where(SbActionLog.idempotency_key == key)
                done = (await s.execute(saved)).scalar_one_or_none()
            if done is not None:  # an earlier attempt finished, and only its answer got lost on the way back
                await self._add_up_so_far(inp.tenant_id, inp.run_id)
                return AgentStepOutput.model_validate(done)
            # A crashed earlier attempt left its spans 'running'; close them before redoing the step.
            await close_interrupted(inp.tenant_id, inp.run_id, inp.step_key, sink.attempt, sink.clock.now())
            await sink.event(
                SpanKind.retry,
                f"retry {inp.step_key} (attempt {sink.attempt})",
                {"attempt": sink.attempt},
                status="error",
            )
        clock = OffsetClock(inp.time_offset_seconds)
        # Fault injection is seeded per (run, step, attempt): demos and tests replay identically.
        rng = random.Random(f"{inp.run_id}:{inp.step_key}:{sink.attempt}")
        try:
            async with tenant_session(inp.tenant_id) as s:
                if not inp.practice and await _is_practice(s, inp.run_id):
                    inp = inp.model_copy(update={"practice": True})
                connectors = await self._connectors(s, inp, clock, rng)
                deps = AgentDeps(
                    llm=self.llm,
                    registry=self.registry,
                    memory=self.memory,
                    spans=sink,
                    session=s,
                    connectors=connectors,
                    settings=self.settings,
                    heartbeat=activity.heartbeat if activity.in_activity() else (lambda: None),
                )
                out = await run_agent(inp, deps)
                # Saved together with what the step did, so it can't be done twice: not by the next attempt, nor by
                # a slow one that turns out to be still going. Practice does nothing, and leaves only its own trace.
                if not inp.practice:
                    answer = out.model_dump(mode="json")
                    s.add(SbActionLog(tenant_id=inp.tenant_id, tool="agent_step", idempotency_key=key, result=answer))
        except ApplicationError:
            raise
        except Exception as e:
            log.warning("activity.run_agent_step.failed", error=str(e), step=inp.step_key)
            await self._add_up_so_far(inp.tenant_id, inp.run_id)  # a failed attempt spent something too
            raise _to_application_error(e) from e
        await self._add_up_so_far(inp.tenant_id, inp.run_id)
        return out

    async def _add_up_so_far(self, tenant_id: uuid.UUID, run_id: uuid.UUID) -> None:
        """Show what a run has cost while it is still going. Its own transaction, after the step's: the step
        is done by now, and must not be redone because of this."""
        try:
            async with tenant_session(tenant_id) as s:
                # Parallel steps add up one at a time, so the last one counts everything. The weaker lock, because
                # a step still going holds a share of the row, and nobody should wait for that.
                run = await s.get(Run, run_id, with_for_update={"key_share": True})
                if run is not None:
                    await add_up(s, run)
        except Exception as e:
            log.warning("run.add_up_failed", run_id=str(run_id), error=str(e))

    @activity.defn(name="wait_for_agent")
    async def wait_for_agent(self, inp: WaitForAgentInput) -> bool:
        """Shows that a run is waiting for a paused agent. False once it doesn't have to any more."""
        sink = self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds)
        async with tenant_session(inp.tenant_id) as s:
            span = await pausing.waiting_step(s, inp.run_id, inp.agent_id, inp.step_key)
            agent = await s.get(Agent, inp.agent_id)
        if span is None and agent and not inp.over:
            what = {"step": inp.step_key, "reason": agent.paused_reason}
            span = await sink.start(SpanKind.wait, f"Waiting for {agent.name} to be resumed", what, None, agent.id)
        # Asked after the wait can be seen: whoever resumes the agent from now on finds this run and wakes it.
        async with tenant_session(inp.tenant_id) as s:
            waiting = not inp.over and await pausing.paused(s, inp.agent_id) is not None
        if span and not waiting:
            await sink.end(span, {"resumed": not inp.over})
        async with tenant_session(inp.tenant_id) as s:
            run = await s.get(Run, inp.run_id, with_for_update={"key_share": True})
            if run and run.ended_at is None:
                run.outcome_summary = await pausing.waiting_for(s, inp.run_id)
        await self._publish("run.updated", inp.tenant_id, inp.run_id, {"status": run.status.value if run else None})
        return waiting

    # ------------------------------------------------------------------ approvals
    async def _email_deciders(self, inp: RequestApprovalInput | UpdateApprovalInput | FlagForHumanInput) -> None:
        if inp.time_offset_seconds == 0:
            await tell_soon(inp.tenant_id, self.settings)

    @activity.defn(name="request_approval")
    async def request_approval(self, inp: RequestApprovalInput) -> uuid.UUID:
        clock = OffsetClock(inp.time_offset_seconds)
        async with tenant_session(inp.tenant_id) as s:
            if await _is_practice(s, inp.run_id):
                raise ApplicationError(
                    "This is a practice run, so nobody is asked.", type="NonRetryable", non_retryable=True
                )
            existing = (
                await s.execute(select(Approval).where(Approval.idempotency_key == inp.idempotency_key))
            ).scalar_one_or_none()
            if existing:
                return existing.id
            # Its step can still be asking while a run ends. Tried again, as a chat may be about to open again.
            run = await s.get(Run, inp.run_id, with_for_update={"read": True})
            if run and run.ended_at is not None:
                raise ApplicationError("This run has ended, so nobody is asked.", type="Retryable")
            now = clock.now()
            a = Approval(
                tenant_id=inp.tenant_id,
                run_id=inp.run_id,
                step_id=inp.step_id,
                kind=inp.kind,
                options=inp.options,
                action_tool=inp.tool,
                action_args=inp.args,
                description=inp.description,
                idempotency_key=inp.idempotency_key,
                risk_reasons=inp.reasons,
                min_role=inp.min_role,
                status=ApprovalStatus.pending,
                requested_by_agent_id=inp.agent_id,
                context={"agent_note": inp.agent_note} if inp.agent_note else {},
                requested_at=now,
                expires_at=now + timedelta(seconds=inp.expires_in_s) if inp.expires_in_s is not None else None,
                escalation_level=0,
            )
            s.add(a)
            await s.flush()
            approval_id = a.id
        await self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds).event(
            SpanKind.approval,
            f"approval requested: {inp.description}",
            {
                "approval_id": str(approval_id),
                "kind": inp.kind.value,
                "min_role": inp.min_role.value,
                "reasons": inp.reasons,
            },
        )
        await self._publish(
            "approval.requested",
            inp.tenant_id,
            inp.run_id,
            {
                "approval_id": str(approval_id),
                "kind": inp.kind.value,
                "description": inp.description,
                "min_role": inp.min_role.value,
            },
        )
        await self._email_deciders(inp)
        return approval_id

    @activity.defn(name="read_approval")
    async def read_approval(self, inp: ReadApprovalInput) -> ApprovalSnapshot:
        async with tenant_session(inp.tenant_id) as s:
            a = await s.get(Approval, inp.approval_id)
            if a is None:
                return ApprovalSnapshot(status="missing")
            return ApprovalSnapshot(status=a.status.value, response=a.response, comment=a.comment)

    @activity.defn(name="update_approval_status")
    async def update_approval_status(self, inp: UpdateApprovalInput) -> str:
        """Changes a *pending* approval and returns the status it ends up in. If a human already
        decided it, nothing changes and their decision is returned (decisions win races)."""
        clock = OffsetClock(inp.time_offset_seconds)
        async with tenant_session(inp.tenant_id) as s:
            # Locked, so a person deciding at this very moment is waited for rather than overwritten.
            a = await s.get(Approval, inp.approval_id, with_for_update=True)
            if a is None:
                return "missing"
            if a.status != ApprovalStatus.pending:
                return a.status.value
            a.status = inp.status
            if inp.min_role is not None:
                a.min_role = inp.min_role
            if inp.escalation_level is not None:
                a.escalation_level = inp.escalation_level
                wait = inp.expires_in_s
                a.expires_at = clock.now() + timedelta(seconds=wait) if wait is not None else None
            if inp.status != ApprovalStatus.pending:
                a.decided_at, a.comment = clock.now(), inp.comment
        await self._publish(
            "approval.decided" if inp.status != ApprovalStatus.pending else "approval.requested",
            inp.tenant_id,
            inp.run_id,
            {"approval_id": str(inp.approval_id), "status": inp.status.value},
        )
        if inp.status == ApprovalStatus.pending:
            await self._email_deciders(inp)
        return inp.status.value

    # ------------------------------------------------------------------ side effects
    @activity.defn(name="execute_action")
    async def execute_action(self, inp: ExecuteActionInput) -> dict:
        sink = self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds)
        span = await sink.start(SpanKind.tool_call, f"{inp.tool} (approved)", inp.args, None, inp.agent_id)
        clock = OffsetClock(inp.time_offset_seconds)
        try:
            async with tenant_session(inp.tenant_id) as s:
                if await _is_practice(s, inp.run_id):
                    result = simulated_result(inp.tool, inp.args, inp.idempotency_key)
                else:
                    connectors = await self._connectors(s, inp, clock)
                    ctx = ToolContext(
                        tenant_id=inp.tenant_id,
                        run_id=inp.run_id,
                        agent_id=inp.agent_id,
                        session=s,
                        connectors=connectors,
                        idempotency_key=inp.idempotency_key,
                    )
                    result = await self.registry.invoke(inp.tool, ctx, inp.args)
        except ToolArgsError as e:
            await sink.end(span, {"error": str(e)}, status="error")
            raise ApplicationError(str(e), type="NonRetryable", non_retryable=True) from e
        except Exception as e:
            await sink.end(span, {"error": str(e), "class": classify_error(e).value}, status="error")
            raise _to_application_error(e) from e
        await sink.end(span, result)
        return result

    @activity.defn(name="send_notification")
    async def send_notification(self, inp: NotifyInput) -> None:
        step, scope = inp.step, notification_scope(inp.trigger, inp.blackboard)
        sink = self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds)
        kind, role = "email" if step.channel == "email" else "text", recipient_role(step.to)

        async def not_sent(why: str) -> None:
            await sink.event(
                SpanKind.notify, f"{kind} not sent: {why}", {"to": step.to, "step": step.id}, status="error"
            )

        if step.message is None and not is_known(step.template):
            return await not_sent(f"'{step.template}' isn't a ready-made message")
        key = f"{inp.run_id}:{step.id}:notify"
        async with tenant_session(inp.tenant_id) as s:
            practice = inp.practice or await _is_practice(s, inp.run_id)
            if step.message is None and step.template in TEAM_TEMPLATES:
                scope |= await team_scope(s, inp.run_id, inp.trigger)
            to: list[tuple[str, str]]  # (address, idempotency key)
            if role is not None:
                people = await members_with(s, role)
                if step.channel == "sms":
                    return await not_sent("people in the workspace have no phone number on file")
                if not people:
                    return await not_sent(f"no one in the workspace is {ROLE_WORDS[role]}")
                to = [(u.email, f"{key}:{u.id}") for u in people]
            else:
                field = "email" if step.channel == "email" else "phone"
                address = (
                    render(step.to, scope)[1]
                    if step.to and step.to != CUSTOMER
                    else (inp.trigger.get(field) or await self._contact_address(s, inp, field, practice))
                )
                if not address:
                    skipped = f"notify skipped: no {step.channel} address"
                    await sink.event(SpanKind.notify, skipped, {"step": step.id}, status="error")
                    return
                to = [(address, key)]
            subject, body = render(step.template, scope, step.message)
            if practice:  # before any provider is even looked up
                sent_to = [a for a, _ in to]
                await sink.event(
                    SpanKind.notify,
                    f"practice: would {kind} {', '.join(sent_to)}"[:200],
                    would_send(step.id, step.channel, sent_to, subject, body),
                )
                return
            connectors = await self._connectors(s, inp, OffsetClock(inp.time_offset_seconds))
            try:
                for address, k in to:
                    if step.channel == "email":
                        await connectors.messaging.send_email(address, subject, body, k)
                    else:
                        await connectors.messaging.send_sms(address, body, k)
            except Exception as e:
                raise _to_application_error(e) from e
        await sink.event(
            SpanKind.notify,
            f"{step.channel} → {', '.join(a for a, _ in to)}"[:200],
            {"subject": subject, "template": None if step.message else step.template, "body": body},
        )

    async def _contact_address(self, s: AsyncSession, inp: NotifyInput, field: str, practice: bool) -> str | None:
        """The address an agent looked up, if the event had none. A model writes it down, and it reads what
        strangers write, so it only counts when it belongs to a contact the business already has."""
        noted = inp.blackboard.get(f"contact_{field}")
        if not isinstance(noted, str) or not noted:
            return None
        crm = (await self._connectors(s, inp, OffsetClock(inp.time_offset_seconds))).crm
        known = await (crm.find_contact(email=noted) if field == "email" else crm.find_contact(phone=noted))
        if known is None and practice:  # a contact the agent would have added by now, if this weren't practice
            added = select(Span.id).where(
                Span.run_id == inp.run_id, Span.name == "crm.upsert_contact", Span.input[field].astext == noted
            )
            return noted if (await s.execute(added.limit(1))).first() else None
        return noted if known else None

    @activity.defn(name="channel_message")
    async def channel_message(self, inp: ChannelMessageInput) -> None:
        """Logs a conversation turn to the transcript; with ``deliver`` it also sends it (follow-ups)."""
        key = f"conv:{inp.conversation_id}:{inp.direction}:{inp.message_id}"
        clock = OffsetClock(inp.time_offset_seconds)
        async with tenant_session(inp.tenant_id) as s:
            if (await s.execute(select(SbActionLog.id).where(SbActionLog.idempotency_key == key))).first():
                return
            if inp.deliver and inp.channel in ("sms", "email") and inp.address:
                connectors = await self._connectors(s, inp, clock)
                try:
                    if inp.channel == "sms":
                        sent = await connectors.messaging.send_sms(inp.address, inp.body, key, inp.conversation_id)
                    else:
                        sent = await connectors.messaging.send_email(
                            inp.address, "Following up", inp.body, key, inp.conversation_id
                        )
                except Exception as e:  # an address refused for good isn't tried ten times
                    raise _to_application_error(e) from e
                message_id = sent.id
            else:
                message_id = uuid.uuid4()
                s.add(
                    SbMessage(
                        id=message_id,
                        tenant_id=inp.tenant_id,
                        channel=inp.channel,
                        direction=inp.direction,
                        to_addr=inp.address if inp.direction == "out" else None,
                        from_addr=inp.address if inp.direction == "in" else None,
                        body=inp.body,
                        conversation_id=inp.conversation_id,
                        sent_at=clock.now(),
                    )
                )
                s.add(SbActionLog(tenant_id=inp.tenant_id, tool="channel_message", idempotency_key=key, result={}))
            if inp.said_by:
                handovers.sign(s, inp.tenant_id, message_id, inp.said_by)
            if inp.held_by:
                await handovers.unread(s, inp.held_by, since=None if inp.said_by else clock.now())
            conv = await s.get(Conversation, inp.conversation_id)
            if conv:
                conv.last_message_at = clock.now()
        await self._publish(
            "message.sent",
            inp.tenant_id,
            inp.run_id,
            {"conversation_id": str(inp.conversation_id), "direction": inp.direction},
        )

    @activity.defn(name="flag_for_human")
    async def flag_for_human(self, inp: FlagForHumanInput) -> HandOver:
        """A conversation the agent couldn't handle: a person has it now, and the team gets a request to answer it."""
        clock = OffsetClock(inp.time_offset_seconds)
        async with tenant_session(inp.tenant_id) as s:
            run = await s.get(Run, inp.run_id)
            if run:
                run.status, run.outcome_summary = RunStatus.escalated, inp.reason
            if inp.not_resolved:
                await s.execute(delete(Outcome).where(Outcome.idempotency_key == inp.not_resolved))
            request = await handovers.open_request(s, inp, _attempt_key("handover"), clock.now())
        await self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds).event(
            SpanKind.decision,
            f"conversation needs a person: {inp.reason}"[:200],
            {"reason": inp.reason},
            status="error",
        )
        await self._publish("run.updated", inp.tenant_id, inp.run_id, {"status": "escalated", "reason": inp.reason})
        if request is None:
            return HandOver()
        about = {"kind": request.kind.value, "description": request.description, "min_role": request.min_role.value}
        await self._publish("approval.requested", inp.tenant_id, inp.run_id, {"approval_id": str(request.id), **about})
        await self._email_deciders(inp)
        return HandOver(held=True, approval_id=request.id)

    @activity.defn(name="end_hand_over")
    async def end_hand_over(self, inp: EndHandOverInput) -> str:
        """The person is done with a chat, or it ended without them. Returns how that went, in a sentence."""
        async with tenant_session(inp.tenant_id) as s:
            run = await s.get(Run, inp.run_id)
            if run:
                run.status = inp.status
                if inp.status == RunStatus.running:
                    run.outcome_summary = None
            closed, how = await handovers.close_request(s, inp, OffsetClock(inp.time_offset_seconds).now())
        if closed:
            await self._publish(
                "approval.decided",
                inp.tenant_id,
                inp.run_id,
                {"approval_id": str(inp.approval_id), "status": ApprovalStatus.cancelled.value},
            )
        await self._publish("run.updated", inp.tenant_id, inp.run_id, {"status": inp.status.value})
        return how

    @activity.defn(name="record_outcome")
    async def record_outcome(self, inp: OutcomeInput) -> None:
        async with tenant_session(inp.tenant_id) as s:
            if await _is_practice(s, inp.run_id):
                return
            tenant = await s.get(Tenant, inp.tenant_id)
            minutes_map = {
                **DEFAULT_MINUTES_SAVED,
                **((tenant.settings or {}).get("minutes_saved_by_outcome", {}) if tenant else {}),
            }
            await s.execute(
                pg_insert(Outcome)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=inp.tenant_id,
                    run_id=inp.run_id,
                    type=inp.type,
                    value_usd=Decimal(str(inp.value_usd or 0)),
                    minutes_saved=int(minutes_map.get(inp.type, 0)),
                    occurred_at=OffsetClock(inp.time_offset_seconds).now(),
                    idempotency_key=inp.key,
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
            )

    @activity.defn(name="compensate")
    async def compensate(self, inp: CompensateInput) -> None:
        sink = self._sink(inp.tenant_id, inp.run_id, inp.time_offset_seconds)
        async with tenant_session(inp.tenant_id) as s:
            if await _is_practice(s, inp.run_id):
                return
            connectors = await self._connectors(s, inp, OffsetClock(inp.time_offset_seconds))
            for a in reversed(inp.actions):
                if a.tool == "calendar.book" and a.result.get("id"):
                    try:
                        async with s.begin_nested():
                            await connectors.calendar.cancel(
                                uuid.UUID(a.result["id"]), f"{a.idempotency_key}:compensate"
                            )
                        await sink.event(SpanKind.decision, f"compensated: cancelled booking {a.result['id']}")
                    except Exception as e:  # best effort: log and keep compensating the rest
                        await sink.event(
                            SpanKind.error, f"compensation failed for {a.tool}", {"error": str(e)}, status="error"
                        )

    # ------------------------------------------------------------------ scheduled tasks
    @activity.defn(name="plan_schedule")
    async def plan_schedule(self, inp: PlanScheduleInput) -> SchedulePlan:
        """When the task should fire next. Runs in an activity so time-zone math stays out of
        workflow code; its result is recorded, so the scheduler workflow replays deterministically."""
        from oryn.services.schedules import plan

        async with tenant_session(inp.tenant_id) as s:
            status, occurrence, fire_at = plan(await s.get(Schedule, inp.schedule_id), inp.generation, inp.now)
        return SchedulePlan(status=status, occurrence=occurrence, fire_at=fire_at)

    @activity.defn(name="prepare_scheduled_run")
    async def prepare_scheduled_run(self, inp: PrepareScheduledRunInput) -> PreparedRun:
        from oryn.services.schedules import prepare_run

        async with tenant_session(inp.tenant_id) as s:
            sched = await s.get(Schedule, inp.schedule_id)
            if sched is None or sched.generation != inp.generation or not sched.enabled:
                return PreparedRun(outcome="stale")
            prepared = await prepare_run(s, sched, inp.occurrence, late=inp.late)
        await self._publish(
            "schedule.fired",
            inp.tenant_id,
            prepared.run_input.run_id if prepared.run_input else None,
            {
                "schedule_id": str(inp.schedule_id),
                "outcome": prepared.outcome,
                "occurrence": inp.occurrence.isoformat(),
            },
        )
        return prepared

    @activity.defn(name="finalize_run")
    async def finalize_run(self, inp: FinalizeInput) -> None:
        now = OffsetClock(inp.time_offset_seconds).now()
        async with tenant_session(inp.tenant_id) as s:
            # Locked, so a request being made at this moment is either seen here or sees that the run has ended.
            run = await s.get(Run, inp.run_id, with_for_update={"key_share": True})
            if run is None:
                return
            await add_up(s, run)
            summary = inp.summary
            if inp.status == RunStatus.cancelled:  # stopping doesn't take back what was already done
                summary = f"{summary} {await already_done(s, inp.run_id)}".strip()
            run.status, run.outcome_summary, run.error, run.wake_at = inp.status, summary, inp.error, None
            run.blackboard = inp.blackboard
            run.ended_at = now
            withdrawn = await withdraw_requests(s, inp.run_id, now)
        await tell_withdrawn(self.bus, inp.tenant_id, inp.run_id, withdrawn)
        await self._publish("run.updated", inp.tenant_id, inp.run_id, {"status": inp.status.value, "summary": summary})
