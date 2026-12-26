"""Check a workflow before it is saved: what would go wrong when it runs?

Errors (from ``validate_definition``) block saving. Findings don't: they point at things that are
valid but probably not what was meant — a step nothing leads to, an approval nobody in the workspace
can give, a role with no enabled agent, a second workflow on the same trigger.
"""

import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.core.config import get_settings
from oryn.core.tenancy import Role
from oryn.llm.catalog import PROVIDER_SETTING, resolve
from oryn.models import Agent, Event, Membership, Run, RunStatus, Workflow
from oryn.scheduling.cadence import validate
from oryn.workflows.dsl import (
    END,
    AgentStep,
    ApprovalStep,
    NotifyStep,
    ParallelStep,
    WorkflowDefinition,
    step_targets,
    validate_definition,
)
from oryn.workflows.recipients import ROLE_WORDS


class Finding(BaseModel):
    level: Literal["warning", "info"]
    message: str
    step_id: str | None = None


class CheckResult(BaseModel):
    errors: list[str] = []
    findings: list[Finding] = []


def definition_errors(d: WorkflowDefinition) -> list[str]:
    """Everything that blocks saving."""
    errors = validate_definition(d)
    if d.trigger.cadence is not None:
        errors += validate(d.trigger.cadence, "UTC", datetime.now(UTC))
    return errors


def _money(x: float) -> str:
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"


def _agent_steps(d: WorkflowDefinition) -> list[AgentStep]:
    out: list[AgentStep] = []
    for s in d.steps:
        if isinstance(s, AgentStep):
            out.append(s)
        elif isinstance(s, ParallelStep):
            out += s.branches
    return out


def static_findings(d: WorkflowDefinition) -> list[Finding]:
    """Findings that need nothing but the definition. Assumes it already validates."""
    out: list[Finding] = []
    seen: set[str] = set()
    todo = [d.first]
    while todo:
        sid = todo.pop()
        if sid == END or sid in seen:
            continue
        seen.add(sid)
        todo += step_targets(d, d.step(sid))
    out += [
        Finding(level="warning", step_id=s.id, message=f"Nothing leads to step '{s.id}', so it never runs.")
        for s in d.steps
        if s.id not in seen
    ]
    a = d.policies.approval
    if a.admin_refund_usd_over < a.refund_usd_over:
        admin, manager = _money(a.admin_refund_usd_over), _money(a.refund_usd_over)
        out.append(
            Finding(
                level="warning",
                message=f"The admin refund threshold ({admin}) is below the manager one ({manager}), "
                f"so every refund over {admin} needs an admin.",
            )
        )
    scheduled = d.trigger.event.startswith("schedule.")
    for s in d.steps:
        if isinstance(s, ParallelStep):
            roles: dict[str, str] = {}
            for b in s.branches:
                if b.role in roles:
                    out.append(
                        Finding(
                            level="warning",
                            step_id=s.id,
                            message=f"Branches '{roles[b.role]}' and '{b.id}' both use the {b.role} "
                            "agent. They share the run's facts, so one may overwrite the other's.",
                        )
                    )
                roles.setdefault(b.role, b.id)
        if isinstance(s, NotifyStep) and scheduled and not s.to:
            kind = "email" if s.channel == "email" else "text"
            out.append(
                Finding(
                    level="warning",
                    step_id=s.id,
                    message=f"A scheduled run has no customer, so this {kind} has no one to go to. Say who it goes to.",
                )
            )
        if isinstance(s, ApprovalStep) and s.min_role is Role.viewer:
            out.append(
                Finding(
                    level="warning",
                    step_id=s.id,
                    message="Viewers can't decide approvals, so this one needs a manager (operator) or above.",
                )
            )
    return out


async def _people_at_least(s: AsyncSession, role: Role) -> int:
    ranks = [r.value for r in Role if r.rank >= role.rank]
    return (
        await s.execute(select(func.count()).select_from(Membership).where(Membership.role.in_(ranks)))
    ).scalar_one()


async def check_definition(s: AsyncSession, d: WorkflowDefinition, workflow_id: uuid.UUID | None = None) -> CheckResult:
    """Every check, including the ones that read the workspace. ``s`` is tenant-scoped."""
    errors = definition_errors(d)
    if errors:
        return CheckResult(errors=errors)
    out = static_findings(d)

    agents = {key: on for key, on in await s.execute(select(Agent.key, Agent.enabled))}
    for step in _agent_steps(d):
        if step.role not in agents:
            message = f"There's no agent called '{step.role}', so step '{step.id}' will fail."
        elif not agents[step.role]:
            message = f"There's no enabled {step.role} agent (it's turned off), so step '{step.id}' will fail."
        else:
            continue
        out.append(Finding(level="warning", step_id=step.id, message=message))

    needed: list[tuple[Role, str, str | None]] = [
        (s_.min_role, f"'{s_.description}'", s_.id) for s_ in d.steps if isinstance(s_, ApprovalStep)
    ]
    for step in _agent_steps(d):
        policy = d.failure_policy(step)
        if policy.then == "ask":
            needed.append((policy.ask_role, f"what to do when '{step.id}' fails", step.id))
    for role, what, sid in needed:
        role = max(role, Role.operator, key=lambda r: r.rank)
        if await _people_at_least(s, role) == 0:
            out.append(
                Finding(
                    level="warning",
                    step_id=sid,
                    message=f"No one in this workspace is {ROLE_WORDS[role]} or above, so {what} can only time out.",
                )
            )

    others = (
        await s.execute(
            select(Workflow.name).where(
                Workflow.trigger_event == d.trigger.event,
                Workflow.enabled.is_(True),
                *([Workflow.id != workflow_id] if workflow_id else []),
            )
        )
    ).scalars()
    out += [
        Finding(level="info", message=f"'{name}' also starts on {d.trigger.event}; both will run for every event.")
        for name in others
    ]

    settings = get_settings()
    if settings.llm_provider != "replay":
        for step in _agent_steps(d):
            info = resolve(step.model) if step.model else None
            if info and not settings.provider_configured(info.provider):
                fate = "fail" if settings.llm_unconfigured == "fail" else "run on the offline model"
                out.append(
                    Finding(
                        level="warning",
                        step_id=step.id,
                        message=f"{info.label} needs {PROVIDER_SETTING[info.provider]}, which isn't set, so "
                        f"step '{step.id}' will {fate} (unless the agent has a fallback model).",
                    )
                )

    limit = d.policies.limits.max_cost_usd
    if limit is not None:
        recent = (
            select(Run.total_cost_usd)
            .join(Event, Event.id == Run.trigger_event_id)
            .where(Event.type == d.trigger.event, Run.status == RunStatus.completed)
            .order_by(Run.started_at.desc())
            .limit(50)
            .subquery()
        )
        avg = (await s.execute(select(func.avg(recent.c.total_cost_usd)))).scalar_one()
        if avg is not None and float(avg) > limit:
            out.append(
                Finding(
                    level="warning",
                    message=f"Recent {d.trigger.event} runs cost ${float(avg):.4f} on average, so a "
                    f"{_money(limit)} limit will pause most runs to ask for more.",
                )
            )
    return CheckResult(findings=out)
