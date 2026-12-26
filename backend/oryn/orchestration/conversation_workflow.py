"""ConversationWorkflow — one long-lived workflow per customer conversation (chat, SMS, voice, email, API).

Each customer message arrives as a Temporal **Update**: the caller (a webhook or the chat API)
gets the agent's reply synchronously, while the conversation's state — which specialist is
talking, pending approvals, transcript — stays durable in Temporal. Duplicate deliveries
(same ``message_id``) return the original reply instead of running the agent twice.
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from oryn.agents.state import ActionOutcome, AgentStepInput, AgentStepOutput
    from oryn.models import AgentKey, MemoryScope, OutcomeType, RequestKind, RunStatus
    from oryn.orchestration.activities import OrynActivities
    from oryn.orchestration.approval_loop import ApprovalLoopCtx, run_approval_loop
    from oryn.orchestration.failures import action_error, activity_message
    from oryn.orchestration.models import (
        ApprovalDecisionSignal,
        ChannelMessageInput,
        ExecuteActionInput,
        FinalizeInput,
        FlagForHumanInput,
        MarkRunInput,
        OutcomeInput,
    )
    from oryn.orchestration.retry import (
        ACTION_RETRY,
        ACTION_START_TO_CLOSE,
        AGENT_RETRY,
        AGENT_START_TO_CLOSE,
        HEARTBEAT,
        QUICK_RETRY,
        QUICK_START_TO_CLOSE,
    )
    from oryn.policies.approval import WorkflowPolicies
    from oryn.policies.escalation import EscalationPolicy

IDLE_TIMEOUT = timedelta(minutes=30)
MAX_TURNS_PER_RUN = 50
# Every SEGMENT_TURNS turns the agent starts a fresh thread seeded with a short recap, so prompts stay
# bounded without editing past messages (which would invalidate preserved thinking blocks).
SEGMENT_TURNS = 15
RECAP_EXCHANGES = 6
HOLD_MESSAGE = "Thanks — I've asked a manager to approve that, and I'll follow up here as soon as they do."
HOLD_QUESTION = "Good question — let me check that with the team. I'll follow up here as soon as I know."
SOMETHING_WRONG = "Sorry, something went wrong on our side. A team member will follow up."
CLOSED = "This conversation has been closed. Send another message if you still need help."


class ConversationInput(BaseModel):
    tenant_id: uuid.UUID
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    channel: Literal["chat", "sms", "voice", "email", "api"]
    agent_role: AgentKey
    contact: dict[str, Any] = {}
    address: str | None = None  # where follow-ups go (phone / email)
    blackboard: dict[str, Any] = {}
    replies: dict[str, "AgentReply"] = {}
    turns: int = 0
    segment: int = 0
    recent: list[list[str]] = []  # last few [customer, agent] exchanges, for the recap
    escalated: str | None = None  # why the chat was handed to a person, if it was


class UserMessage(BaseModel):
    text: str
    message_id: str


class AgentReply(BaseModel):
    text: str
    status: Literal["ok", "pending_approval", "escalated", "ended"]
    approval_id: uuid.UUID | None = None


ConversationInput.model_rebuild()


@dataclass(frozen=True)
class _Speaker:
    """An agent in this conversation and the thread it is on. Whoever asked a person for something gets
    the answer on that same thread, even if the customer is talking to someone else by then."""

    role: AgentKey
    thread: str


@workflow.defn(name="ConversationWorkflow")
class ConversationWorkflow:
    # workflow.init gives the constructor the input, so state exists before *any* handler runs.
    # Without it, a first message delivered in the same task as the start reaches send() before run().
    @workflow.init
    def __init__(self, inp: ConversationInput) -> None:
        self.inp: ConversationInput | None = inp
        self.role = inp.agent_role
        self.blackboard: dict[str, Any] = dict(inp.blackboard)
        self.replies: dict[str, AgentReply] = dict(inp.replies)
        self.turns = inp.turns
        self.segment = inp.segment
        self.segment_turns = 0
        self.recent: list[list[str]] = [list(x) for x in inp.recent]
        self.lock = asyncio.Lock()
        self.last_activity: datetime = datetime.min.replace(tzinfo=UTC)
        self.pending_approvals: list = []
        self.decisions: dict[Any, ApprovalDecisionSignal] = {}
        self.background: list[asyncio.Task] = []
        self.escalated = inp.escalated
        self.closed = False
        self.cancels = 0
        self.cancelled = False

    # ------------------------------------------------------------------ handlers
    @workflow.signal
    def decide_approval(self, sig: ApprovalDecisionSignal) -> None:
        if sig.approval_id not in self.decisions:  # record every decision by id, once
            self.decisions[sig.approval_id] = sig

    @workflow.signal
    def close(self) -> None:
        self.closed = True

    @workflow.signal
    def cancel(self) -> None:
        if self.cancelled:
            return
        # Chats used to ignore this signal, and one already running must replay that way. patched()
        # remembers its answer, so each cancel gets its own name: ignoring the first can't mute the next.
        self.cancels += 1
        if workflow.patched(f"conversation-cancel-{self.cancels}"):
            self.cancelled = self.closed = True

    @workflow.query
    def state(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "turns": self.turns,
            "pending_approval_ids": [str(a) for a in self.pending_approvals],
            "blackboard": self.blackboard,
        }

    @workflow.query
    def pending_approval_ids(self) -> list[str]:
        """The requests it is waiting on. The recovery loop asks, to find decisions that never arrived."""
        return [str(a) for a in self.pending_approvals]

    @workflow.update
    async def send(self, msg: UserMessage) -> AgentReply:
        async with self.lock:  # one turn at a time, in arrival order
            if msg.message_id in self.replies:
                return self.replies[msg.message_id]
            if self.cancelled:  # it was waiting its turn when the chat was cancelled
                return AgentReply(text=CLOSED, status="ended")
            self.last_activity = workflow.now()
            reply = await self._turn(msg)
            self.replies[msg.message_id] = reply
            self.turns += 1
            self._remember(msg.text, reply.text)
            self.segment_turns += 1
            if self.segment_turns >= SEGMENT_TURNS:
                self.segment, self.segment_turns = self.segment + 1, 0
            self.last_activity = workflow.now()
            return reply

    @send.validator
    def _validate(self, msg: UserMessage) -> None:
        if not msg.text.strip():
            raise ValueError("message text is empty")
        if self.closed:
            raise ValueError("conversation is closed")

    # ------------------------------------------------------------------ helpers
    @property
    def _base(self) -> dict[str, Any]:
        assert self.inp
        return {"tenant_id": self.inp.tenant_id, "run_id": self.inp.run_id}

    async def _quick(self, fn, arg) -> Any:
        return await workflow.execute_activity_method(
            fn, arg, start_to_close_timeout=QUICK_START_TO_CLOSE, retry_policy=QUICK_RETRY
        )

    async def _log(self, direction: str, body: str, mid: str, deliver: bool = False) -> None:
        assert self.inp
        await self._quick(
            OrynActivities.channel_message,
            ChannelMessageInput(
                **self._base,
                conversation_id=self.inp.conversation_id,
                channel=self.inp.channel,
                direction=direction,
                body=body,
                address=self.inp.address,
                message_id=mid,
                deliver=deliver,
            ),
        )

    def _speaker(self, role: AgentKey | None = None) -> _Speaker:
        role = role or self.role
        return _Speaker(role, f"conv-{role}" if self.segment == 0 else f"conv-{role}-{self.segment}")

    def _busy(self) -> bool:
        """Someone is deciding, or what they decided hasn't been carried out and told to the customer yet."""
        return bool(self.pending_approvals) or any(not t.done() for t in self.background)

    def _goal(self) -> str:
        assert self.inp
        goal = f"Help the customer over {self.inp.channel}. Keep replies short."
        if self.segment and self.recent:
            recap = "\n".join((f"Customer: {c}\n" if c else "") + f"You: {a}" for c, a in self.recent)
            goal += f"\n\nThe conversation so far (most recent exchanges):\n{recap}"
        return goal

    def _subjects(self) -> list[tuple[MemoryScope, str]]:
        assert self.inp
        keys = []
        for k in ("email", "phone"):
            if v := self.inp.contact.get(k):
                keys.append((MemoryScope.contact, f"contact:{str(v).lower()}"))
        return keys

    def _remember(self, said: str, reply: str) -> None:
        self.recent = [*self.recent, [said, reply]][-RECAP_EXCHANGES:]

    async def _agent(self, who: _Speaker, text: str | None, resume: ActionOutcome | None = None) -> AgentStepOutput:
        assert self.inp
        return await workflow.execute_activity_method(
            OrynActivities.run_agent_step,
            AgentStepInput(
                tenant_id=self.inp.tenant_id,
                run_id=self.inp.run_id,
                step_key=who.thread,
                agent_role=who.role,
                goal=self._goal(),
                blackboard=self.blackboard,
                trigger={**self.inp.contact, "channel": self.inp.channel},
                subject_keys=self._subjects(),
                policies=WorkflowPolicies(),
                inbound_message=text,
                resume_with=resume,
                conversation_id=self.inp.conversation_id,
                channel=self.inp.channel,
            ),
            start_to_close_timeout=AGENT_START_TO_CLOSE,
            heartbeat_timeout=HEARTBEAT,
            retry_policy=AGENT_RETRY,
        )

    async def _settle(self, who: _Speaker, out: AgentStepOutput, text: str | None, depth: int = 0) -> AgentReply:
        """Turn an agent step result into a customer reply (following handoffs)."""
        self.blackboard.update(out.blackboard_updates)
        if out.status == "handoff" and out.handoff and depth < 2:
            if who.role == self.role:  # an agent that isn't talking to the customer can't change who is
                self.role = out.handoff.role
            self.blackboard.update(out.handoff.context)
            to = self._speaker(out.handoff.role)
            return await self._settle(to, await self._agent(to, text or out.handoff.goal), text, depth + 1)
        if out.status == "finished":
            if out.outcome and not (
                out.outcome is OutcomeType.ticket_resolved
                and self.escalated
                and workflow.patched("resolved-only-without-a-person")
            ):
                await self._quick(
                    OrynActivities.record_outcome,
                    OutcomeInput(
                        **self._base,
                        type=out.outcome,
                        value_usd=out.outcome_value_usd or 0,
                        key=self._outcome_key(out.outcome, who),
                    ),
                )
            return AgentReply(text=out.reply_text or out.summary, status="ok")
        if out.status == "pending_action" and out.pending_action and self.cancelled:
            return AgentReply(text=CLOSED, status="ended")
        if out.status == "pending_action" and out.pending_action:
            requested: dict[str, Any] = {}
            task = asyncio.create_task(self._await_approval(who, out, requested))
            self.background.append(task)
            await workflow.wait_condition(lambda: "id" in requested or task.done())
            hold = HOLD_QUESTION if out.pending_action.kind == "question" else HOLD_MESSAGE
            return AgentReply(text=hold, status="pending_approval", approval_id=requested.get("id"))
        # Escalated or failed: hand the conversation to a person, visibly (run status, conversation
        # status, a decision span and a live event), not just a promise to the customer.
        await self._hand_to_person(out.summary)
        if out.status in ("escalated", "over_budget"):
            return AgentReply(
                text="Let me connect you with someone from our team — they'll reply here shortly.", status="escalated"
            )
        return AgentReply(text=SOMETHING_WRONG, status="escalated")

    def _outcome_key(self, outcome: OutcomeType, who: _Speaker) -> str:
        """A chat resolves one ticket however many turns it takes; anything else counts each time it happens.
        The first execution's id stands for the chat: it survives continue-as-new, and the same customer
        coming back next week gets a new one."""
        chat = workflow.info().first_execution_run_id
        if outcome is OutcomeType.ticket_resolved:
            return f"chat:{chat}:{outcome.value}"
        return f"chat:{chat}:{who.thread}:{self.turns}:{outcome.value}"

    async def _hand_to_person(self, reason: str) -> None:
        assert self.inp
        self.escalated = reason
        await self._quick(
            OrynActivities.flag_for_human,
            FlagForHumanInput(
                **self._base,
                conversation_id=self.inp.conversation_id,
                reason=reason,
                not_resolved=self._outcome_key(OutcomeType.ticket_resolved, self._speaker()),
            ),
        )

    def _add_pending(self, approval_id: Any, requested: dict[str, Any]) -> None:
        self.pending_approvals.append(approval_id)
        requested.setdefault("id", approval_id)  # lets the holding reply name the approval

    def _remove_pending(self, approval_id: Any) -> None:
        if approval_id in self.pending_approvals:
            self.pending_approvals.remove(approval_id)

    async def _await_approval(self, who: _Speaker, out: AgentStepOutput, requested: dict[str, Any]) -> None:
        """Runs in the background after we've told the customer we're checking with a manager. ``who`` asked,
        so ``who`` gets the decision."""
        assert self.inp and out.pending_action
        p = out.pending_action
        ctx = ApprovalLoopCtx(
            tenant_id=self.inp.tenant_id,
            run_id=self.inp.run_id,
            time_offset_seconds=0,
            time_scale=1.0,
            escalation=EscalationPolicy(),
            decision=lambda aid: self.decisions.get(aid),
            add_pending=lambda aid: self._add_pending(aid, requested),
            remove_pending=self._remove_pending,
            cancelled=lambda: self.closed,
        )
        question = p.kind == "question"
        result = await run_approval_loop(
            ctx,
            step_id=who.thread,
            tool=p.tool,
            args=p.args,
            idempotency_key=p.idempotency_key,
            description=(p.question or "The agent has a question") if question else _describe(p.tool, p.args),
            reasons=p.requirement.reasons,
            min_role=p.requirement.min_role,
            agent_id=p.agent_id,
            agent_note=p.note,
            kind=RequestKind.question if question else RequestKind.action,
            options=p.options,
        )
        async with self.lock:
            if self.cancelled:  # nothing is carried out after a cancel, and nobody declined anything
                return
            if question:
                outcome = ActionOutcome(
                    kind="question",
                    approved=result.approved,
                    answer=(result.response or {}).get("answer"),
                    comment=result.comment,
                    tool_call_id=p.tool_call_id,
                )
            elif result.approved:
                applied = (result.response or {}).get("edited_args") or p.args
                try:
                    res = await workflow.execute_activity_method(
                        OrynActivities.execute_action,
                        ExecuteActionInput(
                            **self._base,
                            agent_id=p.agent_id,
                            tool=p.tool,
                            args=applied,
                            idempotency_key=p.idempotency_key,
                        ),
                        start_to_close_timeout=ACTION_START_TO_CLOSE,
                        retry_policy=ACTION_RETRY,
                    )
                    outcome = ActionOutcome(
                        approved=True,
                        result=res,
                        tool_call_id=p.tool_call_id,
                        original_args=p.args,
                        applied_args=applied,
                    )
                except ActivityError as e:
                    outcome = ActionOutcome(approved=True, result=action_error(e), tool_call_id=p.tool_call_id)
            else:
                outcome = ActionOutcome(approved=False, comment=result.comment, tool_call_id=p.tool_call_id)
            try:
                follow = await self._settle(who, await self._agent(who, None, resume=outcome), None)
            except ActivityError as e:
                # The agent can't pass the decision on, so say it plainly and get a person to pick this up.
                if not workflow.patched("decision-told-without-the-agent"):
                    raise
                await self._hand_to_person(f"The agent couldn't pass on a decision: {activity_message(e)}")
                follow = AgentReply(text=_told_plainly(outcome), status="escalated")
            await self._log("out", follow.text, f"followup-{result.approval_id}", deliver=True)
            self._remember("", follow.text)

    # ------------------------------------------------------------------ main
    @workflow.run
    async def run(self, inp: ConversationInput) -> str:
        self.last_activity = workflow.now()
        await self._quick(
            OrynActivities.mark_run,
            MarkRunInput(
                **self._base,
                status=RunStatus.escalated if self.escalated else RunStatus.running,
                current_step=self.role,
                reopen=True,
            ),
        )
        while not self.closed:
            try:
                await workflow.wait_condition(
                    lambda: self.closed or (self.turns >= MAX_TURNS_PER_RUN and not self._busy()),
                    timeout=IDLE_TIMEOUT,
                )
            except TimeoutError:
                if workflow.now() - self.last_activity >= IDLE_TIMEOUT and not self._busy() and not self.lock.locked():
                    self.closed = True  # a message arriving from here on is refused, and starts a new chat
                    break
                continue
            if self.turns >= MAX_TURNS_PER_RUN:
                await workflow.wait_condition(workflow.all_handlers_finished)
                recent = dict(list(self.replies.items())[-20:])
                workflow.continue_as_new(
                    inp.model_copy(
                        update={
                            "agent_role": self.role,
                            "blackboard": self.blackboard,
                            "replies": recent,
                            "turns": 0,
                            "segment": self.segment + 1,
                            "recent": self.recent,
                            "escalated": self.escalated,
                        }
                    )
                )
        await workflow.wait_condition(workflow.all_handlers_finished)
        if self.cancelled:  # what was waiting on a person withdraws its request before the run ends
            await workflow.wait_condition(lambda: not self._busy())
        for t in self.background:
            if not t.done():
                t.cancel()
        turns = "1 turn" if self.turns == 1 else f"{self.turns} turns"
        status, summary = RunStatus.completed, f"Conversation ended after {turns}."
        if self.cancelled:
            status, summary = RunStatus.cancelled, f"Conversation cancelled after {turns}."
        elif self.escalated:
            status, summary = RunStatus.escalated, self.escalated
        await self._quick(
            OrynActivities.finalize_run,
            FinalizeInput(**self._base, status=status, summary=summary, blackboard=self.blackboard),
        )
        return "ended"

    async def _record_turn(self, msg: UserMessage, reply: AgentReply) -> None:
        await self._log("in", msg.text, msg.message_id)
        # Email replies are actually sent; SMS/voice/chat replies go back in the HTTP response.
        assert self.inp
        await self._log("out", reply.text, msg.message_id, deliver=self.inp.channel == "email")

    async def _turn(self, msg: UserMessage) -> AgentReply:
        who = self._speaker()
        reply = await self._settle(who, await self._agent(who, msg.text), msg.text)
        await self._record_turn(msg, reply)
        return reply


def _told_plainly(o: ActionOutcome) -> str:
    if o.kind == "action" and o.approved and "error" not in (o.result or {}):
        return "Your request was approved and it's done. Someone from our team will follow up if there's more to do."
    if o.kind == "action" and not o.approved:
        return "Our team looked at your request and couldn't approve it. Someone will follow up with you here."
    return SOMETHING_WRONG


def _describe(tool: str, args: dict[str, Any]) -> str:
    if tool == "billing.issue_refund":
        return f"Refund ${float(args.get('amount_usd', 0)):,.2f}"
    if tool == "crm.apply_discount":
        pct = args.get("discount_pct")
        return f"Apply a {float(pct):g}% discount" if isinstance(pct, int | float) else f"Apply a {pct}% discount"
    return tool
