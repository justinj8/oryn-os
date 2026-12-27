"""Human decisions on approvals. Shared by the API route and the demo manager script."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from oryn.api.deps import TenantContext
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.core.tenancy import Role, role_at_least
from oryn.models import Agent, Approval, ApprovalStatus, Autonomy, RequestKind, Run, WorkflowVersion
from oryn.observability.bus import LiveEvent, get_event_bus
from oryn.orchestration.models import ApprovalDecisionSignal
from oryn.policies.approval import ProposedAction, WorkflowPolicies, evaluate_approval
from oryn.policies.edits import EditError, apply_edits
from oryn.services.decision_rules import blocked_reason, deciders, is_own_sign_off
from oryn.services.handovers import DONE, HAND_BACK, has_just_written
from oryn.services.pausing import paused
from oryn.tools.registry import ToolArgsError, default_registry

MAX_ANSWER_CHARS = 2000
AUDITED = {HAND_BACK: "customer.handed_back", DONE: "customer.closed"}
PEOPLE_ONLY = "approvals must be decided by a person signed in to Oryn OS"


class DecisionError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def _unprocessable(detail: str) -> DecisionError:
    return DecisionError(422, detail)


def _too_late(a: Approval) -> DecisionError:
    if a.status != ApprovalStatus.cancelled:
        return DecisionError(409, f"already {a.status.value}")
    why = f" {a.comment[0].upper()}{a.comment[1:].rstrip('.')}." if a.comment else ""
    return DecisionError(409, f"This was withdrawn, so there's nothing left to decide.{why}")


def _only(kind: RequestKind, given: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(k for k, v in given.items() if v is not None and k not in allowed)
    if extra:
        raise _unprocessable(f"a {kind.value} request does not take {', '.join(extra)}")


async def _policies_for(s: AsyncSession, run: Run | None) -> WorkflowPolicies:
    if run and run.workflow_version_id:
        v = await s.get(WorkflowVersion, run.workflow_version_id)
        if v is not None:
            return WorkflowPolicies.model_validate((v.definition.get("policies") or {}).get("approval") or {})
    return WorkflowPolicies()


async def _check_edit(
    s: AsyncSession, a: Approval, run: Run | None, role: Role, edited: dict[str, Any]
) -> dict[str, Any] | None:
    """Validate approve-with-edits. Returns the edited arguments, or None when nothing changed."""
    if not a.action_tool:
        raise _unprocessable("this request has no action to edit")
    try:
        merged = apply_edits(a.action_args, edited)
        default_registry().validate_args(a.action_tool, merged)
    except (EditError, ToolArgsError) as e:
        raise _unprocessable(str(e)) from e
    if merged == a.action_args:
        return None
    agent = await s.get(Agent, a.requested_by_agent_id) if a.requested_by_agent_id else None
    spec = default_registry().get(a.action_tool).spec
    req = evaluate_approval(
        ProposedAction.from_spec(spec, merged),
        agent.autonomy if agent else Autonomy.act_with_approval,
        await _policies_for(s, run),
    )
    if req.required and req.min_role and not role_at_least(role, req.min_role):
        raise DecisionError(
            403, f"with your edit this action needs {req.min_role.value} approval ({'; '.join(req.reasons)})"
        )
    return merged


async def _resolve(
    s: AsyncSession,
    a: Approval,
    run: Run | None,
    role: Role,
    approved: bool,
    edited_args: dict[str, Any] | None,
    answer: str | None,
    choice: str | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Check the decision fits the request's kind; return (approved, response)."""
    given = {"edited_args": edited_args, "answer": answer, "choice": choice}
    kind = RequestKind(a.kind)
    if kind is RequestKind.action:
        _only(kind, given, {"edited_args"})
        if edited_args is None:
            return approved, None
        if not approved:
            raise _unprocessable("edits only apply when approving; reject without edited_args")
        merged = await _check_edit(s, a, run, role, edited_args)
        return True, ({"edited_args": merged} if merged is not None else None)
    if kind is RequestKind.question:
        _only(kind, given, {"answer"})
        if not approved:
            return False, None
        text = (answer or "").strip()
        if not text:
            raise _unprocessable("an answer is required (or dismiss the question)")
        if len(text) > MAX_ANSWER_CHARS:
            raise _unprocessable(f"answers are limited to {MAX_ANSWER_CHARS} characters")
        return True, {"answer": text}
    if kind is RequestKind.failure:
        _only(kind, given, {"choice"})
        if choice not in (a.options or []):
            raise _unprocessable(f"choose one of: {', '.join(a.options or [])}")
        return choice != "stop", {"choice": choice}
    if kind is RequestKind.customer:  # nobody is told no here: they hand the chat back, or are done with it
        _only(kind, given, {"choice"})
        if choice not in (a.options or []):
            raise _unprocessable("Hand the chat back to the agent, or close it as done. To answer the customer, reply.")
        if choice == DONE and has_just_written(a, datetime.now(UTC)):
            raise DecisionError(
                409,
                "The customer has just written again, so the chat is still open. Read it before you close the chat.",
            )
        agent = a.requested_by_agent_id if choice == HAND_BACK else None
        if agent and (why := await paused(s, agent)):
            raise DecisionError(409, f"{why.rstrip('.')}. Resume it first, or answer the customer yourself.")
        return True, {"choice": choice}
    _only(kind, given, set())  # gate, budget: a plain yes or no
    return approved, None


async def decide(
    client: Client,
    ctx: TenantContext,
    approval_id: uuid.UUID,
    approved: bool,
    comment: str | None,
    decided_at: datetime | None = None,
    *,
    edited_args: dict[str, Any] | None = None,
    answer: str | None = None,
    choice: str | None = None,
) -> Approval:
    """``decided_at`` lets the seed script record decisions at their simulated time.

    Beyond approve/reject, each request kind takes its own response: an ``answer`` for a question,
    a ``choice`` among the offered options for a failure, ``edited_args`` when approving an action."""
    if ctx.via == "api_key":
        # Approvals are a human control. An API key (an integration or MCP client) must not be able to
        # approve actions, least of all the ones it requested itself.
        raise DecisionError(403, PEOPLE_ONLY)
    async with tenant_session(ctx.tenant_id) as s:
        a = await s.get(Approval, approval_id)
        if a is None:
            raise DecisionError(404, "approval not found")
        run = await s.get(Run, a.run_id)
        if reason := blocked_reason(a, run, user_id=ctx.user_id, role=ctx.role, people=await deciders(s)):
            raise DecisionError(403, reason)
        # Only possible when nobody else could have decided (see decision_rules).
        own = is_own_sign_off(RequestKind(a.kind), run.started_by_user_id if run else None, ctx.user_id)
        if a.status != ApprovalStatus.pending:
            raise _too_late(a)
        approved, response = await _resolve(s, a, run, ctx.role, approved, edited_args, answer, choice)
        # Atomic compare-and-set: exactly one decision can win, however many people click.
        new = ApprovalStatus.approved if approved else ApprovalStatus.rejected
        won = (
            await s.execute(
                update(Approval)
                .where(Approval.id == approval_id, Approval.status == ApprovalStatus.pending)
                .values(
                    status=new,
                    decided_by=ctx.user_id,
                    decided_at=decided_at or datetime.now(UTC),
                    comment=comment,
                    response=response,
                )
                .returning(Approval.id)
            )
        ).scalar_one_or_none()
        if won is None:
            await s.refresh(a)
            raise _too_late(a)
        await record_audit(
            s,
            ctx,
            AUDITED.get((response or {}).get("choice", ""), f"approval.{new.value}"),
            "approval",
            approval_id,
            before={"status": "pending"},
            after={
                "status": new.value,
                "kind": a.kind,
                "comment": comment,
                "response": response,
                **({"approved_own": True} if own and approved else {}),
            },
        )
        await s.refresh(a)
        workflow_id = run.temporal_workflow_id if run else None
    if workflow_id:
        try:
            await client.get_workflow_handle(workflow_id).signal(
                "decide_approval",
                ApprovalDecisionSignal(
                    approval_id=approval_id,
                    approved=approved,
                    decided_by=ctx.user_id,
                    comment=comment,
                    response=response,
                ),
            )
        except RPCError as e:
            # The decision is already recorded, so this is not a failed decision. A run that has since finished
            # or been cancelled has nobody waiting for it; if it just can't be reached now, the recovery loop
            # sends the decision again.
            gone = e.status == RPCStatusCode.NOT_FOUND
            reason = "workflow not running" if gone else f"will be sent again: {e}"
            log.info("approval.signal_skipped", approval_id=str(approval_id), reason=reason)
    await get_event_bus().publish(
        LiveEvent(
            type="approval.decided",
            tenant_id=ctx.tenant_id,
            run_id=a.run_id,
            data={"approval_id": str(approval_id), "status": new.value},
        )
    )
    return a
