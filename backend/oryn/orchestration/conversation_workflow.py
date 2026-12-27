"""ConversationWorkflow — one long-lived workflow per customer conversation (chat, SMS, voice, email, API).

Each customer message arrives as a Temporal **Update**: the caller (a webhook or the chat API)
gets the agent's reply synchronously, while the conversation's state — which specialist is
talking, pending approvals, transcript — stays durable in Temporal. Duplicate deliveries
(same ``message_id``) return the original reply instead of running the agent twice.
"""

import asyncio
import contextlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal

from pydantic import BaseModel
from temporalio import workflow
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.exceptions import CancelledError as TemporalCancelledError

with workflow.unsafe.imports_passed_through():
    from oryn.agents.pairing import quoted
    from oryn.agents.state import ActionOutcome, AgentStepInput, AgentStepOutput
    from oryn.models import AgentKey, ApprovalStatus, MemoryScope, OutcomeType, RequestKind, RunStatus
    from oryn.orchestration.activities import OrynActivities
    from oryn.orchestration.approval_loop import ApprovalLoopCtx, run_approval_loop
    from oryn.orchestration.failures import action_error, activity_message
    from oryn.orchestration.models import (
        ApprovalDecisionSignal,
        ChannelMessageInput,
        EndHandOverInput,
        ExecuteActionInput,
        FinalizeInput,
        FlagForHumanInput,
        MarkRunInput,
        OutcomeInput,
        PersonReply,
        SaidBy,
        UpdateApprovalInput,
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
    from oryn.services.handovers import HAND_BACK

IDLE_TIMEOUT = timedelta(minutes=30)
# With a person, a chat goes at a person's pace. It never ends while they owe the customer a reply; once they have
# replied, the customer gets a day to write back.
IDLE_WITH_A_PERSON = timedelta(days=1)
# A customer left waiting is brought to more people's attention: after an hour, then after two more.
TELL_MORE_PEOPLE_AFTER = (timedelta(hours=1), timedelta(hours=2))
MAX_TURNS_PER_RUN = 50
MAX_TURNS_WITH_A_PERSON = 500  # a restart waits until the person who has the chat is done with it, up to here
# Every SEGMENT_TURNS turns the agent starts a fresh thread seeded with a short recap, so prompts stay
# bounded without editing past messages (which would invalidate preserved thinking blocks).
SEGMENT_TURNS = 15
RECAP_EXCHANGES = 6
HOLD_MESSAGE = "Thanks — I've asked a manager to approve that, and I'll follow up here as soon as they do."
HOLD_QUESTION = "Good question — let me check that with the team. I'll follow up here as soon as I know."
# A caller hangs up long before anyone decides, so nothing can follow "here".
CALL_ONCE_APPROVED = (
    "Thanks. I've asked a manager to approve that, and someone from our team will call you back on this number."
)
CALL_ONCE_KNOWN = "Good question. I'll check that with the team, and someone will call you back on this number."
CONNECTING = "Let me connect you with someone from our team — they'll reply here shortly."
PERSON_WILL_REPLY = "Thanks, I've passed that on. A person from our team will reply here."
WILL_CALL_BACK = "I've asked someone from our team to call you back on this number."
PASSED_ON = "Thanks, I've passed that on. Someone from our team will call you back."
SOMETHING_WRONG = "Sorry, something went wrong on our side. A team member will follow up."
CLOSED = "This conversation has been closed. Send another message if you still need help."


class WithPerson(BaseModel):
    """A person has this chat, and the agent is quiet until they hand it back."""

    request_id: uuid.UUID
    unanswered: list[str] = []  # what the customer has written since anyone last answered
    owes_reply: bool = True
    told: bool = False  # the customer knows a person will reply; said once, not after every message
    level: int = 0  # how many times more people were told
    tell_more_at: datetime | None = None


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
    person: WithPerson | None = None  # set while a person has it
    handed_back: bool = False  # a person had it, and the agent has it again


class UserMessage(BaseModel):
    text: str
    message_id: str


class AgentReply(BaseModel):
    text: str
    # with_person: a person has this conversation. The text is empty when there is nothing to say but that.
    status: Literal["ok", "pending_approval", "escalated", "with_person", "ended"]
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
        self.person = inp.person
        self.handed_back = inp.handed_back
        self.ending: str | None = None  # why the chat ended with a person still on it
        self.changes = 0  # wakes the main loop when something it times has moved
        self.closed = False
        self.restarts_when_quiet = False  # chats that restarted at 50 turns whatever was going on replay that way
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
            "pending_approval_ids": self.pending_approval_ids(),
            "blackboard": self.blackboard,
        }

    @workflow.query
    def pending_approval_ids(self) -> list[str]:
        """The requests it is waiting on. The recovery loop asks, to find decisions that never arrived."""
        return [str(a) for a in [*self.pending_approvals, *([self.person.request_id] if self.person else [])]]

    @workflow.update
    async def send(self, msg: UserMessage) -> AgentReply:
        async with self.lock:  # one turn at a time, in arrival order
            if msg.message_id in self.replies:
                return self.replies[msg.message_id]
            if self.cancelled:  # it was waiting its turn when the chat was cancelled
                return AgentReply(text=CLOSED, status="ended")
            await self._meets_the_end()
            self.last_activity = workflow.now()
            reply = await (self._pass_on(msg) if self.person else self._turn(msg))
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

    @workflow.update
    async def person_reply(self, msg: PersonReply) -> bool:
        """What the person who has this chat writes to the customer. False if they no longer have it."""
        async with self.lock:
            if self.person is None or self.person.request_id != msg.approval_id or self.closed:
                return False
            mid, request = f"person:{msg.message_id}", msg.approval_id
            await self._log("out", msg.text, mid, deliver=True, said_by=msg.said_by, held_by=request)
            self.person = self.person.model_copy(
                update={"unanswered": [], "owes_reply": False, "told": True, "tell_more_at": None}
            )
            self.recent = [*self.recent, ["", msg.text, msg.said_by.name]][-RECAP_EXCHANGES:]
            self.last_activity = workflow.now()
            self.changes += 1
            return True

    # ------------------------------------------------------------------ helpers
    @property
    def _base(self) -> dict[str, Any]:
        assert self.inp
        return {"tenant_id": self.inp.tenant_id, "run_id": self.inp.run_id}

    async def _quick(self, fn, arg) -> Any:
        return await workflow.execute_activity_method(
            fn, arg, start_to_close_timeout=QUICK_START_TO_CLOSE, retry_policy=QUICK_RETRY
        )

    async def _log(
        self,
        direction: str,
        body: str,
        mid: str,
        deliver: bool = False,
        said_by: SaidBy | None = None,
        held_by: uuid.UUID | None = None,
    ) -> None:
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
                said_by=said_by,
                held_by=held_by,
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
            recap = "\n".join(line for exchange in self.recent for line in _recap(*exchange))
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

    async def _agent(
        self,
        who: _Speaker,
        text: str | None,
        resume: ActionOutcome | None = None,
        handed_back: uuid.UUID | None = None,
    ) -> AgentStepOutput:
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
                handed_back=handed_back,
            ),
            start_to_close_timeout=AGENT_START_TO_CLOSE,
            heartbeat_timeout=HEARTBEAT,
            retry_policy=AGENT_RETRY,
        )

    async def _settle(
        self,
        who: _Speaker,
        out: AgentStepOutput,
        text: str | None,
        depth: int = 0,
        handed_back: uuid.UUID | None = None,
    ) -> AgentReply:
        """Turn an agent step result into a customer reply (following handoffs)."""
        self.blackboard.update(out.blackboard_updates)
        if out.status == "handoff" and out.handoff and depth < 2:
            if who.role == self.role:  # an agent that isn't talking to the customer can't change who is
                self.role = out.handoff.role
            self.blackboard.update(out.handoff.context)
            to = self._speaker(out.handoff.role)
            if out.executed_actions:  # it acted on the person's note; otherwise that's for the one it passes this to
                handed_back = None
            then = await self._agent(to, text or out.handoff.goal, handed_back=handed_back)
            return await self._settle(to, then, text, depth + 1, handed_back)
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
            question, call = out.pending_action.kind == "question", self.inp is not None and self.inp.channel == "voice"
            if call:
                hold = CALL_ONCE_KNOWN if question else CALL_ONCE_APPROVED
            else:
                hold = HOLD_QUESTION if question else HOLD_MESSAGE
            return AgentReply(text=hold, status="pending_approval", approval_id=requested.get("id"))
        # Escalated or failed: hand the conversation to a person, visibly (run status, conversation
        # status, a decision span and a live event), not just a promise to the customer.
        await self._hand_to_person(out.summary, text, out.agent_id)
        if self.person and self.inp and self.inp.channel == "voice":
            return AgentReply(text=WILL_CALL_BACK, status="escalated")
        if out.status in ("escalated", "over_budget", "paused"):
            return AgentReply(text=CONNECTING, status="escalated")
        return AgentReply(text=SOMETHING_WRONG, status="escalated")

    def _outcome_key(self, outcome: OutcomeType, who: _Speaker) -> str:
        """A chat resolves one ticket however many turns it takes; anything else counts each time it happens.
        The first execution's id stands for the chat: it survives continue-as-new, and the same customer
        coming back next week gets a new one."""
        chat = workflow.info().first_execution_run_id
        if outcome is OutcomeType.ticket_resolved:
            return f"chat:{chat}:{outcome.value}"
        return f"chat:{chat}:{who.thread}:{self.turns}:{outcome.value}"

    async def _hand_to_person(self, reason: str, said: str | None = None, agent_id: uuid.UUID | None = None) -> None:
        assert self.inp
        self.escalated, self.handed_back = reason, False
        made = await self._quick(
            OrynActivities.flag_for_human,
            FlagForHumanInput(
                **self._base,
                conversation_id=self.inp.conversation_id,
                reason=reason,
                not_resolved=self._outcome_key(OutcomeType.ticket_resolved, self._speaker()),
                agent_id=agent_id,
                address=self.inp.address,
            ),
        )
        # Only a request someone can answer holds the chat. Chats from before those existed have none here.
        if made and made.held and made.approval_id:
            person = self.person if self.person and self.person.request_id == made.approval_id else None
            person = person or WithPerson(request_id=made.approval_id, unanswered=[said] if said else [])
            self.person = person.model_copy(
                update={"owes_reply": True, "tell_more_at": person.tell_more_at or self._tell_more_at(person.level)}
            )
            self.changes += 1

    async def _deliver(self, reply: AgentReply, mid: str) -> bool:
        """Send a reply on the customer's own channel. If it can't be delivered, a person is asked to tell them
        another way; nothing here tries that channel again until they hand the chat back."""
        try:
            await self._log("out", reply.text, mid, deliver=True)
            return True
        except ActivityError as e:
            if isinstance(e.cause, TemporalCancelledError) or not workflow.patched("undelivered-goes-to-a-person"):
                raise
            unsent = f"The customer was about to be told: “{reply.text}” It couldn't be delivered, so contact them"
            await self._ask_to_tell(reply, f"{unsent} another way. {activity_message(e)}")
            return False

    async def _ask_to_tell(self, reply: AgentReply, why: str) -> None:
        """Ask a person to give the customer a reply that can't reach them from here."""
        if reply.status == "escalated" and self.escalated:  # the chat is theirs for another reason too
            why = f"{self.escalated.rstrip('.')}. {why}"
        await self._hand_to_person(why)

    async def _call_back(self, reply: AgentReply) -> None:
        """The team decided, and the caller was promised a call about it. A reply that says no more than that someone
        will be in touch, or that the team is being asked something else, is nothing to call about yet."""
        if reply.status in ("ok", "escalated") and reply.text not in (WILL_CALL_BACK, CONNECTING, SOMETHING_WRONG):
            why = f"They were promised a call about what the team decided. Tell them: “{reply.text}”"
            await self._ask_to_tell(reply, why)

    async def _meets_the_end(self) -> None:
        """A message whose turn comes after a person closed the chat isn't for them any more: it's refused like any
        message to a closed chat, which opens a new one, and the agent answers it there."""
        done = self._settled()
        if done is not None and not _hands_back(done) and workflow.patched("closed-while-waiting"):
            await self._carry_out(done)
        if self.closed and workflow.patched("closed-while-waiting"):
            raise ApplicationError("conversation is closed")

    async def _pass_on(self, msg: UserMessage) -> AgentReply:
        """A message for the person who has the chat: kept for them, and answered by them."""
        assert self.inp and self.person
        await self._log("in", msg.text, msg.message_id, held_by=self.person.request_id)
        call = self.inp.channel == "voice"  # silence on the phone sounds like a dropped call
        text = PASSED_ON if call else "" if self.person.told else PERSON_WILL_REPLY
        if text:
            try:
                await self._log("out", text, msg.message_id, deliver=self.inp.channel == "email")
            except ActivityError:  # the person has the message all the same
                if not workflow.patched("undelivered-goes-to-a-person"):
                    raise
        person = self.person
        self.person = person.model_copy(
            update={
                "unanswered": [*person.unanswered, msg.text],
                "owes_reply": True,
                "told": True,
                "tell_more_at": person.tell_more_at if person.owes_reply else self._tell_more_at(person.level),
            }
        )
        self.changes += 1
        return AgentReply(text=text, status="with_person")

    def _tell_more_at(self, level: int) -> datetime | None:
        return workflow.now() + TELL_MORE_PEOPLE_AFTER[level] if level < len(TELL_MORE_PEOPLE_AFTER) else None

    async def _tell_more_people(self, person: WithPerson) -> None:
        """Nobody has answered. More people hear about it; the request stays anyone's to answer, and stays open."""
        level = person.level + 1
        with contextlib.suppress(ActivityError):  # the chat matters more than who hears about it
            await self._quick(
                OrynActivities.update_approval_status,
                UpdateApprovalInput(
                    **self._base, approval_id=person.request_id, status=ApprovalStatus.pending, escalation_level=level
                ),
            )
        if self.person and self.person.request_id == person.request_id:
            at = self._tell_more_at(level) if self.person.owes_reply else None
            self.person = self.person.model_copy(update={"level": level, "tell_more_at": at})

    async def _end_hand_over(self, person: WithPerson, status: RunStatus, because: str | None = None) -> str:
        assert self.inp
        return await self._quick(
            OrynActivities.end_hand_over,
            EndHandOverInput(
                **self._base,
                conversation_id=self.inp.conversation_id,
                approval_id=person.request_id,
                status=status,
                because=because,
            ),
        )

    async def _person_settled(self, sig: ApprovalDecisionSignal) -> None:
        """They handed the chat back to the agent, or closed it as done."""
        async with self.lock:  # what they and the customer were just writing comes first
            await self._carry_out(sig)

    async def _carry_out(self, sig: ApprovalDecisionSignal) -> None:
        """The caller holds the lock."""
        person = self.person
        if person is None or person.request_id != sig.approval_id or self.cancelled:
            return
        self.person = None
        self.last_activity = workflow.now()
        if not _hands_back(sig):
            # Something else a person is deciding for this customer still gets carried out and told to them.
            self.closed = not self._busy()
            self.escalated = await self._end_hand_over(person, RunStatus.escalated)
            return
        self.handed_back = True
        await self._end_hand_over(person, RunStatus.running)
        if not person.unanswered and not sig.comment:
            return  # nothing to say until the customer writes
        who, text = self._speaker(), "\n\n".join(person.unanswered) or None
        try:
            out = await self._agent(who, text, handed_back=person.request_id)
            reply = await self._settle(who, out, text, handed_back=person.request_id)
        except ActivityError as e:
            await self._hand_to_person(f"The agent couldn't pick this up again: {activity_message(e)}", text)
            reply = AgentReply(text=SOMETHING_WRONG, status="escalated")
        sent = await self._deliver(reply, f"back:{person.request_id}")
        self._remember(text or "", reply.text if sent else "")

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
                told = await self._agent(who, None, resume=outcome)
                if told.status == "paused":  # the customer hears what was decided even so
                    await self._hand_to_person(told.summary, agent_id=told.agent_id)
                    text = CONNECTING if question else _told_plainly(outcome)
                    follow = AgentReply(text=text, status="escalated")
                else:
                    follow = await self._settle(who, told, None)
            except ActivityError as e:
                # The agent can't pass the decision on, so say it plainly and get a person to pick this up.
                if not workflow.patched("decision-told-without-the-agent"):
                    raise
                await self._hand_to_person(
                    f"The agent couldn't pass on a decision: {activity_message(e)}", agent_id=p.agent_id
                )
                follow = AgentReply(text=_told_plainly(outcome), status="escalated")
            if self.inp.channel == "voice" and workflow.patched("callers-get-called-back"):
                await self._call_back(follow)
            elif await self._deliver(follow, f"followup-{result.approval_id}"):
                self._remember("", follow.text)

    # ------------------------------------------------------------------ main
    @workflow.run
    async def run(self, inp: ConversationInput) -> str:
        self.last_activity = workflow.now()
        await self._quick(
            OrynActivities.mark_run,
            MarkRunInput(
                **self._base,
                status=RunStatus.escalated if self.escalated and not self.handed_back else RunStatus.running,
                current_step=self.role,
                reopen=True,
            ),
        )
        while not self.closed:
            seen = self.changes
            try:
                await workflow.wait_condition(partial(self._something_to_do, seen), timeout=self._patience())
            except TimeoutError:
                if self.person is not None:
                    await self._still_with_person(self.person)
                    continue
                if workflow.now() - self.last_activity >= IDLE_TIMEOUT and not self._busy() and not self.lock.locked():
                    self.closed = True  # a message arriving from here on is refused, and starts a new chat
                    break
                continue
            if (settled := self._settled()) is not None:
                await self._person_settled(settled)
                continue
            if self.changes != seen and self._busy() and not self.closed:
                continue
            if self.turns >= MAX_TURNS_PER_RUN and not (self.closed and workflow.patched("ended-means-ended")):
                self.restarts_when_quiet = workflow.patched("restart-only-when-quiet")
                await workflow.wait_condition(workflow.all_handlers_finished)
                if self._settled() is not None:
                    continue
                if self.restarts_when_quiet and not self._restart_due():  # a message just now changed that
                    continue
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
                            "person": self.person,
                            "handed_back": self.handed_back,
                        }
                    )
                )
        await workflow.wait_condition(workflow.all_handlers_finished)
        if self.cancelled:  # what was waiting on a person withdraws its request before the run ends
            await workflow.wait_condition(lambda: not self._busy())
        for t in self.background:
            if not t.done():
                t.cancel()
        if self.person:
            why = "The chat was cancelled." if self.cancelled else self.ending or "The chat ended."
            self.escalated = await self._end_hand_over(self.person, RunStatus.escalated, why)
        turns = "1 turn" if self.turns == 1 else f"{self.turns} turns"
        status, summary = RunStatus.completed, f"Conversation ended after {turns}."
        if self.cancelled:
            status, summary = RunStatus.cancelled, f"Conversation cancelled after {turns}."
        elif self.escalated and self.handed_back:
            summary = f"Conversation ended after {turns}, with help from a person."
        elif self.escalated:
            status, summary = RunStatus.escalated, self.escalated
        await self._quick(
            OrynActivities.finalize_run,
            FinalizeInput(**self._base, status=status, summary=summary, blackboard=self.blackboard),
        )
        return "ended"

    def _something_to_do(self, seen: int) -> bool:
        new = self.changes != seen or self._settled() is not None
        return self.closed or new or self._restart_due()

    def _restart_due(self) -> bool:
        """A long history starts over, but not while someone is deciding something or a person has the chat: what
        they do next would land on a chat that no longer knows about it."""
        held = self.person is not None and self.restarts_when_quiet
        limit = MAX_TURNS_WITH_A_PERSON if held else MAX_TURNS_PER_RUN
        return self.turns >= limit and not self.closed and not self._busy()

    def _settled(self) -> ApprovalDecisionSignal | None:
        """What the person who has this chat decided to do with it, once they have."""
        return self.decisions.get(self.person.request_id) if self.person else None

    def _patience(self) -> timedelta | None:
        """How long to wait for something to happen before looking at the time."""
        if self.person is None:
            return IDLE_TIMEOUT
        if not self.person.owes_reply:
            left = self.last_activity + IDLE_WITH_A_PERSON - workflow.now()
            return left if left > timedelta(0) else IDLE_TIMEOUT
        at = self.person.tell_more_at
        return max(at - workflow.now(), timedelta(seconds=1)) if at else None

    async def _still_with_person(self, person: WithPerson) -> None:
        now = workflow.now()
        if person.owes_reply:
            if person.tell_more_at and now >= person.tell_more_at:
                await self._tell_more_people(person)
        elif now - self.last_activity >= IDLE_WITH_A_PERSON and not self._busy() and not self.lock.locked():
            self.closed, self.ending = True, "The customer didn't write back."

    async def _record_turn(self, msg: UserMessage, reply: AgentReply) -> None:
        await self._log("in", msg.text, msg.message_id)
        # Email replies are actually sent; SMS/voice/chat replies go back in the HTTP response.
        assert self.inp
        if self.inp.channel == "email":
            await self._deliver(reply, msg.message_id)
        else:
            await self._log("out", reply.text, msg.message_id)

    async def _turn(self, msg: UserMessage) -> AgentReply:
        who = self._speaker()
        reply = await self._settle(who, await self._agent(who, msg.text), msg.text)
        await self._record_turn(msg, reply)
        return reply


def _hands_back(sig: ApprovalDecisionSignal) -> bool:
    return (sig.response or {}).get("choice") == HAND_BACK


def _recap(said: str, reply: str, person: str = "") -> list[str]:
    lines = [f"Customer: {quoted(said)}"] if said else []
    return [*lines, f"{person or 'You'}: {quoted(reply)}"] if reply else lines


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
