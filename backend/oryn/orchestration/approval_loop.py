"""The durable approval wait, shared by run workflows, conversations and MCP actions.

Runs *inside workflow code*: it only calls activities, timers and the pure functions in
``policies/escalation.py``, so it is replay-safe.

    request_approval ─▶ wait(decision | timeout) ─┬─ decision ───────────▶ approved / rejected
                              ▲                    └─ timeout ─▶ next_escalation
                              └──────── escalate (higher role, longer wait) ◀┘   └▶ auto-reject

The last people asked get at least a day, and a request that has no safe answer (a question) waits for them
without an end: see ``policies/escalation.py`` for the rule.
"""

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from oryn.core.tenancy import Role
    from oryn.models import ApprovalStatus, RequestKind, RunStatus
    from oryn.orchestration.activities import OrynActivities
    from oryn.orchestration.models import (
        ApprovalDecisionSignal,
        ApprovalSnapshot,
        MarkRunInput,
        ReadApprovalInput,
        RequestApprovalInput,
        SpanEventInput,
        UpdateApprovalInput,
    )
    from oryn.orchestration.retry import QUICK_RETRY, QUICK_START_TO_CLOSE
    from oryn.policies.escalation import EscalationPolicy, may_lapse, next_escalation, wait_seconds


@dataclass
class ApprovalLoopCtx:
    tenant_id: uuid.UUID
    run_id: uuid.UUID
    time_offset_seconds: float
    time_scale: float
    escalation: EscalationPolicy
    decision: Callable[[uuid.UUID], ApprovalDecisionSignal | None]
    add_pending: Callable[[uuid.UUID], None]
    remove_pending: Callable[[uuid.UUID], None]
    cancelled: Callable[[], bool]


@dataclass
class ApprovalResult:
    approved: bool
    cancelled: bool
    comment: str | None
    approval_id: uuid.UUID
    response: dict[str, Any] | None = None  # the answer, choice or edited arguments, if any
    timed_out: bool = False


async def _quick(fn, arg) -> object:
    return await workflow.execute_activity_method(
        fn, arg, start_to_close_timeout=QUICK_START_TO_CLOSE, retry_policy=QUICK_RETRY
    )


async def run_approval_loop(
    ctx: ApprovalLoopCtx,
    *,
    step_id: str,
    tool: str | None,
    args: dict,
    idempotency_key: str,
    description: str,
    reasons: list[str],
    min_role: Role,
    agent_id: uuid.UUID | None = None,
    kind: RequestKind = RequestKind.action,
    options: list[str] | None = None,
    agent_note: str | None = None,
) -> ApprovalResult:
    base = dict(tenant_id=ctx.tenant_id, run_id=ctx.run_id, time_offset_seconds=ctx.time_offset_seconds)

    async def decided_meanwhile(status: str) -> ApprovalResult:
        """A person decided just before a timer fired: their decision (and response) stands."""
        snap: ApprovalSnapshot = await _quick(  # type: ignore[assignment]
            OrynActivities.read_approval, ReadApprovalInput(**base, approval_id=approval_id)
        )
        return ApprovalResult(status == ApprovalStatus.approved.value, False, snap.comment, approval_id, snap.response)

    # History is replayed on a fast clock with nobody there to answer, so it keeps the ladder's own times.
    fair = ctx.time_offset_seconds == 0 and workflow.patched("fair-expiry")

    def wait(role: Role, seconds: int) -> int | None:
        """How long the people at ``role`` get; None if the request stays with them until someone answers."""
        if not fair:
            return seconds
        last = next_escalation(role, 0, ctx.escalation).action == "auto_reject"
        return None if last and not may_lapse(kind) else wait_seconds(role, seconds, ctx.escalation)

    timeout = wait(min_role, ctx.escalation.timeout_seconds)
    approval_id = await workflow.execute_activity_method(
        OrynActivities.request_approval,
        RequestApprovalInput(
            **base,
            step_id=step_id,
            tool=tool,
            args=args,
            idempotency_key=idempotency_key,
            description=description,
            reasons=reasons,
            min_role=min_role,
            expires_in_s=timeout,
            agent_id=agent_id,
            kind=kind,
            options=options or [],
            agent_note=agent_note,
        ),
        start_to_close_timeout=QUICK_START_TO_CLOSE,
        retry_policy=QUICK_RETRY,
    )
    ctx.add_pending(approval_id)
    await _quick(OrynActivities.mark_run, MarkRunInput(**base, status=RunStatus.waiting_approval, current_step=step_id))
    role, level = min_role, 0
    try:
        while True:
            try:
                await workflow.wait_condition(
                    lambda: ctx.decision(approval_id) is not None or ctx.cancelled(),
                    timeout=None if timeout is None else timedelta(seconds=max(1.0, timeout / ctx.time_scale)),
                )
            except asyncio.CancelledError:
                # The task waiting here was cancelled (a parallel sibling stopped the run, or the
                # conversation closed). Nobody is waiting for this request any more: say so.
                await _quick(
                    OrynActivities.update_approval_status,
                    UpdateApprovalInput(
                        **base, approval_id=approval_id, status=ApprovalStatus.cancelled, comment="no longer needed"
                    ),
                )
                raise
            except TimeoutError:
                d = next_escalation(role, level, ctx.escalation)
                if d.action == "escalate":
                    assert d.next_role is not None and d.timeout_seconds is not None
                    level, role, timeout = level + 1, d.next_role, wait(d.next_role, d.timeout_seconds)
                    current = await _quick(
                        OrynActivities.update_approval_status,
                        UpdateApprovalInput(
                            **base,
                            approval_id=approval_id,
                            status=ApprovalStatus.pending,
                            min_role=role,
                            escalation_level=level,
                            expires_in_s=timeout,
                        ),
                    )
                    if current in (ApprovalStatus.approved.value, ApprovalStatus.rejected.value):
                        return await decided_meanwhile(current)
                    await _quick(
                        OrynActivities.record_span_event,
                        SpanEventInput(
                            **base,
                            kind="decision",
                            name=f"approval escalated to {role.value}",
                            data={"reason": d.reason},
                        ),
                    )
                    continue
                final = await _quick(
                    OrynActivities.update_approval_status,
                    UpdateApprovalInput(
                        **base, approval_id=approval_id, status=ApprovalStatus.rejected, comment=d.reason
                    ),
                )
                if final == ApprovalStatus.approved.value:  # a human approved in the same instant; honour it
                    return await decided_meanwhile(final)
                return ApprovalResult(False, False, d.reason, approval_id, timed_out=True)
            if ctx.cancelled():
                await _quick(
                    OrynActivities.update_approval_status,
                    UpdateApprovalInput(
                        **base, approval_id=approval_id, status=ApprovalStatus.cancelled, comment="run cancelled"
                    ),
                )
                return ApprovalResult(False, True, "run cancelled", approval_id)
            sig = ctx.decision(approval_id)
            assert sig is not None
            return ApprovalResult(sig.approved, False, sig.comment, approval_id, sig.response)
    finally:
        ctx.remove_pending(approval_id)
        if not ctx.cancelled():
            await _quick(OrynActivities.mark_run, MarkRunInput(**base, status=RunStatus.running, current_step=step_id))


__all__ = ["ApprovalLoopCtx", "ApprovalResult", "asyncio", "run_approval_loop"]
