"""OrynRunWorkflow — the central orchestrator.

It interprets a pinned workflow definition step by step. Temporal makes every line here
durable: if the worker dies mid-run, a new worker replays the history and continues from
exactly where it stopped. That's why this file contains no I/O — only activities, timers,
signals and pure functions (condition evaluation, escalation decisions).

When an agent can't finish on its own, the run *asks* rather than dies: a held action, a
question, a spent budget or a failed step each become a typed request for a person (see
``approval_loop.py``), and the step's failure policy decides what a failure means.
"""

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from temporalio import workflow
from temporalio.exceptions import ActivityError
from temporalio.exceptions import CancelledError as TemporalCancelledError

with workflow.unsafe.imports_passed_through():
    from oryn.agents.state import ActionOutcome, AgentStepInput, AgentStepOutput, ExecutedAction
    from oryn.builder.explain import duration
    from oryn.core.tenancy import Role
    from oryn.models import MemoryScope, OutcomeType, RequestKind, RunStatus
    from oryn.orchestration.activities import OrynActivities
    from oryn.orchestration.approval_loop import ApprovalLoopCtx, ApprovalResult, run_approval_loop
    from oryn.orchestration.failures import action_error, activity_message
    from oryn.orchestration.models import (
        ApprovalDecisionSignal,
        CompensateInput,
        ExecuteActionInput,
        FinalizeInput,
        MarkRunInput,
        NotifyInput,
        OutcomeInput,
        RunInput,
        RunResult,
        RunState,
        SpanEventInput,
        WaitForAgentInput,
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
    from oryn.workflows.conditions import evaluate, parse, resolve_path
    from oryn.workflows.dsl import (
        END,
        AgentStep,
        ApprovalStep,
        ConditionStep,
        FailurePolicy,
        NotifyStep,
        ParallelStep,
        WaitStep,
    )
    from oryn.workflows.recipients import ROLE_WORDS

MAX_HANDOFF_DEPTH = 3
FAILURE_OPTIONS = ["retry", "skip", "stop"]


class _Stop(Exception):
    """Ends the run early with a given status (escalation, cancellation, a person said stop)."""

    def __init__(self, status: RunStatus, summary: str, error: str | None = None) -> None:
        super().__init__(summary)
        self.status, self.summary, self.error = status, summary, error


class _StepFailed(Exception):
    """A step couldn't finish. Its failure policy decides whether that stops the run."""

    def __init__(self, status: RunStatus, summary: str, error: str | None = None) -> None:
        super().__init__(summary)
        self.status, self.summary, self.error = status, summary, error


def _short(result: dict[str, Any], limit: int = 160) -> str:
    text = ", ".join(f"{k}={v}" for k, v in result.items())
    return text if len(text) <= limit else text[: limit - 1] + "…"


@workflow.defn(name="OrynRunWorkflow")
class OrynRunWorkflow:
    def __init__(self) -> None:
        self.status = RunStatus.running
        self.current_step: str | None = None
        self.blackboard: dict[str, Any] = {}
        self.pending_approvals: list = []  # several when parallel branches each wait on one
        self.decisions: dict[Any, ApprovalDecisionSignal] = {}
        self.steps_done: list[str] = []
        self.executed: list[ExecutedAction] = []
        self.outcomes: list[OutcomeType] = []
        self.summaries: list[str] = []
        self.cancel_requested = False
        self.agents_resumed = 0  # wakes the steps that wait for a paused agent
        self.stop_waiting = False  # cancelled: a wait step ends now instead of sleeping to its end
        self.inp: RunInput | None = None
        # Roles that already finished their work because another agent handed off to them. When the
        # workflow later reaches an explicit step for that role, the handoff has satisfied it.
        self.handled_by_handoff: set[str] = set()
        self.agent_steps = 0  # every agent invocation: steps, handoffs, retries, parallel branches
        self.cost = Decimal(0)  # model spend so far, for the run-wide cost limit
        self.run_budget_grants = 0  # times a person let the run spend past its limit
        self.run_budget_allowed: Decimal | None = None  # the current run-wide cap

    # ------------------------------------------------------------------ signals & queries
    @workflow.signal
    def decide_approval(self, sig: ApprovalDecisionSignal) -> None:
        # Record every decision by id, once. It may arrive before this workflow has even processed
        # the request_approval result (a fast click, or a decision made while the worker was down).
        if sig.approval_id in self.decisions:
            workflow.logger.info("ignoring duplicate approval decision %s", sig.approval_id)
            return
        self.decisions[sig.approval_id] = sig

    @workflow.signal
    def cancel(self) -> None:
        self.cancel_requested = True
        # Checked here rather than at the wait, so a run already asleep when this shipped wakes up too.
        self.stop_waiting = workflow.patched("cancel-ends-wait")

    @workflow.signal
    def agent_resumed(self) -> None:
        self.agents_resumed += 1

    @workflow.query
    def get_state(self) -> RunState:
        return RunState(
            status=self.status,
            current_step=self.current_step,
            blackboard=self.blackboard,
            pending_approval_id=self.pending_approvals[0] if self.pending_approvals else None,
            steps_done=self.steps_done,
        )

    @workflow.query
    def pending_approval_ids(self) -> list[str]:
        """The requests it is waiting on. The recovery loop asks, to find decisions that never arrived."""
        return [str(a) for a in self.pending_approvals]

    # ------------------------------------------------------------------ helpers
    @property
    def _base(self) -> dict[str, Any]:
        assert self.inp
        return {
            "tenant_id": self.inp.tenant_id,
            "run_id": self.inp.run_id,
            "time_offset_seconds": self.inp.time_offset_seconds,
        }

    async def _quick(self, fn, arg) -> Any:
        return await workflow.execute_activity_method(
            fn, arg, start_to_close_timeout=QUICK_START_TO_CLOSE, retry_policy=QUICK_RETRY
        )

    async def _span(self, kind: str, name: str, data: dict | None = None, status: str = "ok") -> None:
        await self._quick(
            OrynActivities.record_span_event,
            SpanEventInput(**self._base, kind=kind, name=name, data=data or {}, status=status),
        )

    def _add_pending(self, approval_id) -> None:
        self.pending_approvals.append(approval_id)
        self.status = RunStatus.waiting_approval

    def _remove_pending(self, approval_id) -> None:
        if approval_id in self.pending_approvals:
            self.pending_approvals.remove(approval_id)
        if not self.pending_approvals and self.status == RunStatus.waiting_approval:
            self.status = RunStatus.running

    def _approval_ctx(self) -> ApprovalLoopCtx:
        assert self.inp
        return ApprovalLoopCtx(
            tenant_id=self.inp.tenant_id,
            run_id=self.inp.run_id,
            time_offset_seconds=self.inp.time_offset_seconds,
            time_scale=self.inp.time_scale,
            escalation=self.inp.definition.policies.escalation,
            decision=lambda aid: self.decisions.get(aid),
            add_pending=self._add_pending,
            remove_pending=self._remove_pending,
            cancelled=lambda: self.cancel_requested,
        )

    async def _ask(
        self,
        *,
        step_id: str,
        description: str,
        reasons: list[str],
        min_role: Role,
        kind: RequestKind = RequestKind.action,
        options: list[str] | None = None,
        **request: Any,
    ) -> ApprovalResult:
        """The only way this workflow asks a person anything. In practice nobody is asked: the trace says who would
        have been and what the request would say, and the answer is the one chosen before the run started."""
        assert self.inp
        if not self.inp.practice:
            return await run_approval_loop(
                self._approval_ctx(),
                step_id=step_id,
                description=description,
                reasons=reasons,
                min_role=min_role,
                kind=kind,
                options=options,
                **request,
            )
        yes = self.inp.if_asked == "approve"
        # Saying yes to a failed step means going on without it, so the rest can be seen. Yes never raises a limit.
        choice = "skip" if yes else "stop"
        decision = {RequestKind.failure: choice, RequestKind.budget: "stop"}.get(
            kind, "approved" if yes else "declined"
        )
        await self._span(
            "decision",
            f"practice: would ask {ROLE_WORDS[min_role]}: {description}",
            {
                "practice": True,
                "step": step_id,
                "kind": kind.value,
                "min_role": min_role.value,
                "description": description,
                "reasons": reasons,
                "options": options or [],
                "decision": decision,
            },
        )
        return ApprovalResult(yes and kind != RequestKind.budget, False, None, workflow.uuid4(), {"choice": choice})

    def _subjects(self) -> list[tuple[MemoryScope, str]]:
        """Whose memories the agents see. Only the event says who the run is about: the blackboard is written by
        a model, and must not be able to pull up somebody else's."""
        assert self.inp
        email, phone = self.inp.trigger.get("email"), self.inp.trigger.get("phone")
        keys = []
        if email:
            keys.append((MemoryScope.contact, f"contact:{str(email).lower()}"))
        if phone:
            keys.append((MemoryScope.contact, f"contact:{phone}"))
        return keys

    def _done_notes(self, attempts: list[str]) -> list[str]:
        """What earlier attempts (and agents they handed off to) already changed, so a retry doesn't redo it."""
        assert self.inp
        prefixes = tuple(f"{self.inp.run_id}:{key}{end}" for key in attempts for end in ":.")
        done = [a for a in self.executed if a.idempotency_key.startswith(prefixes)]
        return [f"Already done by an earlier attempt (don't repeat it): {a.tool} → {_short(a.result)}" for a in done]

    # ------------------------------------------------------------------ budgets
    async def _check_run_budget(self, step_key: str) -> None:
        """Before each agent call: past the run-wide cost limit, a person must allow more.

        Allowing more grants one more limit's worth beyond what has been spent, however far a
        single agent call overshot."""
        assert self.inp
        limit = self.inp.definition.policies.limits.max_cost_usd
        if limit is None:
            return
        step = Decimal(str(limit))
        if self.run_budget_allowed is None:
            self.run_budget_allowed = step
        while self.cost >= self.run_budget_allowed:
            n, allowed = self.run_budget_grants, self.run_budget_allowed
            raised = self.cost + step
            # Parallel branches that hit the limit together share this one request (same key).
            r = await self._ask(
                step_id=step_key,
                tool=None,
                args={"spent_usd": round(float(self.cost), 6), "limit_usd": round(float(allowed), 6)},
                idempotency_key=f"{self.inp.run_id}:run-budget:{n}",
                description=f"This run has spent ${self.cost:.4f}, past its ${allowed:.2f} limit. "
                f"Let it spend ${step:.2f} more (up to ${raised:.2f})?",
                reasons=[f"run-wide cost limit of ${allowed:.2f} reached"],
                min_role=Role.operator,
                kind=RequestKind.budget,
            )
            if r.cancelled:
                raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for a budget decision.")
            if not r.approved:
                raise _Stop(RunStatus.escalated, f"Stopped: the run reached its ${allowed:.2f} cost limit.")
            if self.run_budget_grants == n:  # a sibling branch may already have applied this grant
                self.run_budget_grants = n + 1
                self.run_budget_allowed = raised

    async def _agent_call(self, inp: AgentStepInput) -> AgentStepOutput:
        await self._check_run_budget(inp.step_key)
        out: AgentStepOutput = await workflow.execute_activity_method(
            OrynActivities.run_agent_step,
            inp,
            start_to_close_timeout=AGENT_START_TO_CLOSE,
            heartbeat_timeout=HEARTBEAT,
            retry_policy=AGENT_RETRY,
        )
        self.cost += out.cost_usd
        return out

    def _woken_since(self, heard: int) -> bool:
        return self.agents_resumed != heard or self.cancel_requested

    async def _until_resumed(self, step_key: str, agent_id: uuid.UUID) -> None:
        """A paused agent's step waits, however long that takes. There's no timer, so waiting for weeks doesn't fill
        the history; the recovery loop makes up for a wake-up that got lost."""
        wait = WaitForAgentInput(**self._base, step_key=step_key, agent_id=agent_id)
        heard = self.agents_resumed
        try:
            while await self._quick(OrynActivities.wait_for_agent, wait):
                await workflow.wait_condition(partial(self._woken_since, heard))
                heard = self.agents_resumed
                if self.cancel_requested:
                    await self._quick(OrynActivities.wait_for_agent, wait.model_copy(update={"over": True}))
                    raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for a paused agent.")
        except asyncio.CancelledError:  # a parallel branch stopped the run
            await self._quick(OrynActivities.wait_for_agent, wait.model_copy(update={"over": True}))
            raise

    # ------------------------------------------------------------------ agent steps
    async def _agent(
        self,
        role: str,
        goal: str,
        step_key: str,
        depth: int = 0,
        notes: list[str] | None = None,
        model: str | None = None,
    ) -> None:
        assert self.inp
        limits = self.inp.definition.policies.limits
        self.agent_steps += 1
        if self.agent_steps > limits.max_agent_steps:
            raise _Stop(
                RunStatus.escalated,
                f"Stopped: more than {limits.max_agent_steps} agent steps in one run (handoffs and retries count).",
            )
        resume: ActionOutcome | None = None
        extensions = 0
        while True:
            if self.cancel_requested:
                raise _Stop(RunStatus.cancelled, "Run cancelled.")
            out = await self._agent_call(
                AgentStepInput(
                    tenant_id=self.inp.tenant_id,
                    run_id=self.inp.run_id,
                    step_key=step_key,
                    agent_role=role,
                    goal=goal,
                    blackboard=self.blackboard,
                    trigger=self.inp.trigger,
                    subject_keys=self._subjects(),
                    policies=self.inp.definition.policies.approval,
                    resume_with=resume,
                    time_offset_seconds=self.inp.time_offset_seconds,
                    budget_extensions=extensions,
                    notes=notes or [],
                    model=model,
                    practice=self.inp.practice,
                    if_asked=self.inp.if_asked,
                    agent_overrides=self.inp.agent_overrides.get(role) if self.inp.practice else None,
                )
            )
            self.blackboard.update(out.blackboard_updates)
            self.executed += out.executed_actions

            if out.status == "pending_action":
                p = out.pending_action
                assert p is not None
                if p.kind == "question":
                    q = await self._ask(
                        step_id=step_key,
                        tool=p.tool,
                        args=p.args,
                        idempotency_key=p.idempotency_key,
                        description=p.question or "The agent has a question",
                        reasons=p.requirement.reasons,
                        min_role=p.requirement.min_role,
                        agent_id=p.agent_id,
                        agent_note=p.note,
                        kind=RequestKind.question,
                        options=p.options,
                    )
                    if q.cancelled:
                        raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for an answer.")
                    resume = ActionOutcome(
                        kind="question",
                        approved=q.approved,
                        answer=(q.response or {}).get("answer"),
                        comment=q.comment,
                        tool_call_id=p.tool_call_id,
                    )
                    continue
                decision = await self._ask(
                    step_id=step_key,
                    tool=p.tool,
                    args=p.args,
                    idempotency_key=p.idempotency_key,
                    description=_describe(p.tool, p.args),
                    reasons=p.requirement.reasons,
                    min_role=p.requirement.min_role,
                    agent_id=p.agent_id,
                    agent_note=p.note,
                )
                if decision.cancelled:
                    raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for approval.")
                if decision.approved:
                    applied = (decision.response or {}).get("edited_args") or p.args
                    if applied != p.args:
                        await self._span(
                            "decision",
                            f"approved with edits: {_describe(p.tool, applied)}",
                            {"requested": p.args, "applied": applied},
                        )
                    try:
                        result = await workflow.execute_activity_method(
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
                        self.executed.append(
                            ExecutedAction(tool=p.tool, idempotency_key=p.idempotency_key, result=result)
                        )
                    except ActivityError as e:
                        # The agent hears what went wrong and explains, tries another way or gives up;
                        # giving up is a failed step, so the step's failure policy decides what's next.
                        if not workflow.patched("approved-action-error-to-agent"):
                            raise
                        result = action_error(e)
                    resume = ActionOutcome(
                        approved=True,
                        result=result,
                        tool_call_id=p.tool_call_id,
                        comment=decision.comment,
                        original_args=p.args,
                        applied_args=applied,
                    )
                else:
                    resume = ActionOutcome(approved=False, comment=decision.comment, tool_call_id=p.tool_call_id)
                continue

            if out.status == "paused" and out.agent_id:
                await self._until_resumed(step_key, out.agent_id)
                resume = None  # the agent already has it
                continue

            if out.status == "over_budget":
                b = out.budget
                detail = b.describe() if b else "its limit"
                if self.inp.practice:  # nobody is asked in practice: the run just ends here
                    raise _Stop(RunStatus.escalated, f"Practice ended: the {role} agent reached its limit ({detail}).")
                r = await self._ask(
                    step_id=step_key,
                    tool=None,
                    args=b.model_dump(mode="json") if b else {},
                    idempotency_key=f"{self.inp.run_id}:{step_key}:budget:{extensions}",
                    description=f"The {role} agent reached its limit on '{step_key}' ({detail}). Let it keep going?",
                    reasons=[out.summary],
                    min_role=Role.operator,
                    agent_id=out.agent_id,
                    kind=RequestKind.budget,
                )
                if r.cancelled:
                    raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for a budget decision.")
                if not r.approved:
                    raise _Stop(RunStatus.escalated, f"Stopped: the {role} agent reached its limit on '{step_key}'.")
                extensions += 1
                resume = None
                continue

            if out.status == "finished":
                if depth > 0:
                    self.handled_by_handoff.add(role)
                self.summaries.append(out.summary)
                if out.outcome and not self.inp.practice:
                    self.outcomes.append(out.outcome)
                    await self._quick(
                        OrynActivities.record_outcome,
                        OutcomeInput(
                            **self._base,
                            type=out.outcome,
                            value_usd=out.outcome_value_usd or 0,
                            key=f"{self.inp.run_id}:{step_key}:{out.outcome.value}",
                        ),
                    )
                return

            if out.status == "handoff":
                h = out.handoff
                assert h is not None
                self.summaries.append(out.summary)
                if depth + 1 > MAX_HANDOFF_DEPTH:
                    raise _StepFailed(
                        RunStatus.escalated,
                        f"Escalated: handoff depth exceeded {MAX_HANDOFF_DEPTH} ({role} → {h.role})",
                    )
                await self._span("handoff", f"{role} → {h.role}", {"goal": h.goal, "context": h.context})
                await self._agent(h.role, h.goal, f"{step_key}.h{depth + 1}", depth + 1)
                return

            raise _StepFailed(RunStatus.escalated if out.status == "escalated" else RunStatus.failed, out.summary)

    # ------------------------------------------------------------------ failure policies
    async def _with_failure_policy(
        self,
        step_id: str,
        label: str,
        policy: FailurePolicy,
        attempt: Callable[[str, list[str]], Awaitable[None]],
    ) -> str | None:
        """Run ``attempt(step_key, notes)`` under the step's failure policy.

        Returns None to carry on with the next step (it finished, or it was skipped), or a step id to
        jump to. Raises ``_Stop`` when the run should end."""
        assert self.inp
        n, notes = 1, list[str]()
        attempts, past = list[str](), list[str]()  # every earlier one: a retry only knows what it's told here
        while True:
            if self.cancel_requested and workflow.patched("cancel-stops-retries"):
                raise _Stop(RunStatus.cancelled, "Run cancelled.")
            key = step_id if n == 1 else f"{step_id}#{n}"
            attempts.append(key)
            try:
                await attempt(key, notes)
                return None
            except _StepFailed as f:
                failure = f
            except ActivityError as e:
                if isinstance(e.cause, TemporalCancelledError):
                    raise asyncio.CancelledError() from e
                msg = activity_message(e)
                failure = _StepFailed(RunStatus.failed, f"Failed at step '{step_id}': {msg}", error=msg)
            await self._span(
                "decision",
                f"{step_id} failed (attempt {n}): {failure.summary}",
                {
                    "step": step_id,
                    "summary": failure.summary,
                    "policy": policy.model_dump(mode="json"),
                    "attempt": n,
                },
                status="error",
            )
            past.append(f"Attempt {n} at this task ended with: {failure.summary}")
            if n <= policy.retries:
                n, notes = n + 1, [*past, *self._done_notes(attempts)]
                continue
            if policy.then == "stop":
                raise _Stop(failure.status, failure.summary, failure.error)
            if policy.then == "skip":
                self.summaries.append(f"Skipped '{step_id}' after it failed: {failure.summary}")
                return None
            if policy.then == "goto":
                self.summaries.append(f"'{step_id}' failed ({failure.summary}); continued at '{policy.goto}'.")
                return policy.goto
            r = await self._ask(
                step_id=step_id,
                tool=None,
                args={"attempt": n, "summary": failure.summary},
                idempotency_key=f"{self.inp.run_id}:{key}:failure",
                description=label,
                reasons=[_reason(failure.summary)] + ([f"This was attempt {n}."] if n > 1 else []),
                min_role=policy.ask_role,
                kind=RequestKind.failure,
                options=FAILURE_OPTIONS,
            )
            if r.cancelled:
                raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for a decision.")
            choice = (r.response or {}).get("choice") if r.approved else "stop"
            if choice == "retry":
                if r.comment:
                    past.append(f"Note from the team: {r.comment}")
                n, notes = n + 1, [*past, *self._done_notes(attempts)]
                continue
            if choice == "skip":
                by = "as chosen for this rehearsal" if self.inp.practice else "decided by a person"
                self.summaries.append(f"Skipped '{step_id}' after it failed ({by}): {failure.summary}")
                return None
            ending = " No one decided in time, so the run stopped." if r.timed_out else " A person chose to stop."
            if self.inp.practice:
                ending = " It stopped there, as chosen for this rehearsal."
            raise _Stop(failure.status, failure.summary + ending, failure.error)

    def _agent_attempt(self, step: AgentStep) -> Callable[[str, list[str]], Awaitable[None]]:
        async def attempt(key: str, notes: list[str]) -> None:
            await self._agent(step.role, step.goal, key, notes=notes, model=step.model)

        return attempt

    def _notify_attempt(self, step: NotifyStep) -> Callable[[str, list[str]], Awaitable[None]]:
        async def attempt(key: str, notes: list[str]) -> None:
            assert self.inp
            await self._quick(
                OrynActivities.send_notification,
                NotifyInput(
                    **self._base,
                    step=step,
                    trigger=self.inp.trigger,
                    blackboard=self.blackboard,
                    practice=self.inp.practice,
                ),
            )

        return attempt

    async def _parallel(self, step: ParallelStep) -> None:
        """Run the branches together. If one stops the run, cancel the others (their pending requests
        are marked cancelled), so nothing keeps acting after the run has ended."""
        assert self.inp
        d = self.inp.definition
        tasks: list[asyncio.Task] = []
        stopped: list[BaseException] = []

        async def branch(i: int, b: AgentStep) -> None:
            try:
                await self._with_failure_policy(
                    f"{step.id}.{b.id}",
                    _couldnt(b),
                    d.failure_policy(b, step),
                    self._agent_attempt(b),
                )
            except asyncio.CancelledError:
                raise
            except BaseException as e:
                if not stopped:
                    stopped.append(e)
                    for j, t in enumerate(tasks):
                        if j != i and not t.done():
                            t.cancel()
                raise

        tasks.extend(asyncio.create_task(branch(i, b)) for i, b in enumerate(step.branches))
        await asyncio.gather(*tasks, return_exceptions=True)
        if stopped:
            raise stopped[0]

    # ------------------------------------------------------------------ main
    @workflow.run
    async def run(self, inp: RunInput) -> RunResult:
        self.inp = inp
        d = inp.definition
        current = d.first
        status, error = RunStatus.completed, None
        try:
            while current != END:
                if self.cancel_requested:
                    raise _Stop(RunStatus.cancelled, "Run cancelled.")
                step = d.step(current)
                self.current_step = step.id
                await self._quick(
                    OrynActivities.mark_run, MarkRunInput(**self._base, status=RunStatus.running, current_step=step.id)
                )
                if isinstance(step, AgentStep) and step.role in self.handled_by_handoff:
                    self.handled_by_handoff.clear()
                    await self._span("decision", f"{step.id}: {step.role} already handled via handoff — skipped")
                    self.steps_done.append(step.id)
                    current = d.next_of(step.id)
                    continue
                if not isinstance(step, ConditionStep):
                    # A handoff only satisfies the *next* step for that role; any real step in between
                    # (a wait, a notification, another agent) means a later step is new work.
                    self.handled_by_handoff.clear()
                jump: str | None = None
                if isinstance(step, AgentStep):
                    jump = await self._with_failure_policy(
                        step.id,
                        _couldnt(step),
                        d.failure_policy(step),
                        self._agent_attempt(step),
                    )
                elif isinstance(step, ConditionStep):
                    known = {"trigger": inp.trigger, "blackboard": self.blackboard}
                    taken = evaluate(step.if_, known)
                    nxt = step.then if taken else step.else_
                    seen: dict[str, Any] = {"result": taken}
                    if inp.practice:  # and why it went that way
                        paths = [c.path for group in parse(step.if_).any_of for c in group]
                        seen |= {"step": step.id, "went": nxt, "facts": {p: resolve_path(known, p) for p in paths}}
                    await self._span("decision", f"{step.id}: {step.if_} → {nxt}", seen)
                    self.steps_done.append(step.id)
                    current = nxt
                    continue
                elif isinstance(step, ApprovalStep):
                    r = await self._ask(
                        step_id=step.id,
                        tool=None,
                        args={},
                        idempotency_key=f"{inp.run_id}:{step.id}:gate",
                        description=step.description,
                        reasons=["workflow requires approval"],
                        min_role=step.min_role,
                        kind=RequestKind.gate,
                    )
                    if r.cancelled:
                        raise _Stop(RunStatus.cancelled, "Run cancelled while waiting for approval.")
                    if not r.approved:
                        self.summaries.append(
                            f"Stopped: '{step.description}' was not approved"
                            f"{' (' + r.comment + ')' if r.comment else ''}."
                        )
                        break
                elif isinstance(step, WaitStep) and inp.practice:  # says how long, and goes straight on
                    skipped = {"practice": True, "step": step.id, "seconds": step.seconds}
                    await self._span("wait", f"practice: would wait {duration(step.seconds)}", skipped)
                elif isinstance(step, WaitStep):
                    sleep = timedelta(seconds=max(1.0, step.seconds / inp.time_scale))
                    await self._span("wait", f"wait {step.seconds}s", {"seconds": step.seconds})
                    await self._quick(
                        OrynActivities.mark_run,
                        MarkRunInput(
                            **self._base,
                            status=RunStatus.running,
                            current_step=step.id,
                            wake_at=workflow.now() + timedelta(seconds=inp.time_offset_seconds) + sleep,
                        ),
                    )
                    with contextlib.suppress(TimeoutError):  # timing out is the wait running its course
                        await workflow.wait_condition(lambda: self.stop_waiting, timeout=sleep)
                    if self.stop_waiting:
                        raise _Stop(RunStatus.cancelled, "Run cancelled while waiting.")
                elif isinstance(step, NotifyStep):
                    jump = await self._with_failure_policy(
                        step.id,
                        f"The {'email' if step.channel == 'email' else 'text'} '{step.template.replace('_', ' ')}' "
                        "couldn't be sent",
                        d.failure_policy(step),
                        self._notify_attempt(step),
                    )
                elif isinstance(step, ParallelStep):
                    await self._parallel(step)
                self.steps_done.append(step.id)
                current = jump or d.next_of(step.id)
        except _Stop as stop:
            status, error = stop.status, stop.error
            self.summaries.append(stop.summary)
        except _StepFailed as f:  # a failure outside any policy (defensive; steps run under one)
            status, error = f.status, f.error
            self.summaries.append(f.summary)
        except ActivityError as e:
            status = RunStatus.failed
            error = activity_message(e)
            self.summaries.append(f"Failed at step '{self.current_step}': {error}")
        if status in (RunStatus.failed, RunStatus.cancelled) and self.executed and not inp.practice:
            await self._quick(OrynActivities.compensate, CompensateInput(**self._base, actions=self.executed))
        self.status = status
        summary = " ".join(self.summaries) or "Completed."
        await self._quick(
            OrynActivities.finalize_run,
            FinalizeInput(**self._base, status=status, summary=summary, error=error, blackboard=self.blackboard),
        )
        return RunResult(status=status, summary=summary, outcomes=self.outcomes)


def _couldnt(step: AgentStep) -> str:
    """'The support agent couldn't resolve the customer's issue' — what a person is asked about."""
    goal = step.goal.strip().rstrip(".")
    return (
        f"The {step.role} agent couldn't {goal[:1].lower() + goal[1:]}"
        if goal
        else (f"The {step.role} agent couldn't finish '{step.id}'")
    )


def _reason(summary: str) -> str:
    text = summary.removeprefix("Escalated: ").strip()
    return text[:1].upper() + text[1:] if text else "No reason given."


def _pct(v: Any) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


def _describe(tool: str, args: dict[str, Any]) -> str:
    if tool == "crm.apply_discount":
        return f"Apply a {_pct(args.get('discount_pct'))}% discount"
    if tool == "billing.issue_refund":
        return f"Refund ${float(args.get('amount_usd', 0)):,.2f}"
    return f"{tool} ({', '.join(f'{k}={v}' for k, v in list(args.items())[:3])})"


__all__ = ["FAILURE_OPTIONS", "MAX_HANDOFF_DEPTH", "OrynRunWorkflow", "Role"]
