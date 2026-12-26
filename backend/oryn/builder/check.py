"""Check a workflow before it is saved: what would go wrong when it runs?

Errors (from ``validate_definition``) block saving. Findings don't: they point at things that are
valid but probably not what was meant — a step nothing leads to, an approval nobody in the workspace
can give, a role with no enabled agent, a second workflow on the same trigger.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.builder.explain import dollars, explain
from oryn.core.config import get_settings
from oryn.core.tenancy import Role
from oryn.llm.catalog import PROVIDER_SETTING, resolve
from oryn.models import Agent, Event, Membership, Run, RunStatus, Workflow
from oryn.orchestration.templates import TEAM_TEMPLATES
from oryn.scheduling.cadence import validate
from oryn.workflows.conditions import evaluate, parse, resolve_path
from oryn.workflows.dsl import (
    CUSTOMER,
    END,
    AgentStep,
    ApprovalStep,
    ConditionStep,
    NotifyStep,
    ParallelStep,
    WorkflowDefinition,
    recipient_role,
    step_targets,
    validate_definition,
)
from oryn.workflows.recipients import ROLE_WORDS

LOOK_BACK = 50  # recent events and finished runs read
ENOUGH = 3  # fewer than this says nothing about what usually arrives


class Finding(BaseModel):
    level: Literal["warning", "info"]
    message: str
    step_id: str | None = None


class CheckResult(BaseModel):
    errors: list[str] = []
    findings: list[Finding] = []
    explanation: list[str] = []  # the workflow read back in plain sentences; empty while there are errors


def definition_errors(d: WorkflowDefinition) -> list[str]:
    """Everything that blocks saving."""
    errors = validate_definition(d)
    if not d.name.strip() or len(d.name) > 200:
        errors.append(
            "The workflow's name is empty." if not d.name.strip() else "The name can be 200 characters at most."
        )
    if len(d.trigger.event) > 64:
        errors.append("The event it starts on can be 64 characters at most.")
    if d.trigger.cadence is not None:
        errors += validate(d.trigger.cadence, "UTC", datetime.now(UTC))
    return errors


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
        admin, manager = dollars(a.admin_refund_usd_over), dollars(a.refund_usd_over)
        out.append(
            Finding(
                level="warning",
                message=f"The admin refund threshold ({admin}) is below the manager one ({manager}), "
                f"so every refund over {admin} needs an admin.",
            )
        )
    if d.trigger.scheduled and d.trigger.runs_on is None:
        out.append(
            Finding(
                level="warning", message="It doesn't say which days and times it runs, so it won't start by itself."
            )
        )
    out += _nothing_recorded_yet(d)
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
        if isinstance(s, NotifyStep) and (problem := _recipient_problem(d, s)):
            out.append(Finding(level="warning", step_id=s.id, message=problem))
        if isinstance(s, ApprovalStep) and d.next_of(s.id) == END:
            out.append(
                Finding(
                    level="warning",
                    step_id=s.id,
                    message="Nothing happens after the yes: this approval is the last step on its path. "
                    "Add what should happen next.",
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


def _recipient_problem(d: WorkflowDefinition, s: NotifyStep) -> str | None:
    """Why this message won't reach anyone, or would read wrong to whoever gets it."""
    kind = "email" if s.channel == "email" else "text"
    role = recipient_role(s.to)
    if role is not None:
        if s.channel == "sms":
            return (
                "People in the workspace have no phone number on file, so this text can't be sent. Email them instead."
            )
        if s.message is None and s.template not in TEAM_TEMPLATES:
            return "This ready-made message is written to a customer, but it goes to your team. Write your own instead."
        return None
    if d.trigger.scheduled and (not s.to or s.to == CUSTOMER):
        return f"A scheduled run has no customer, so this {kind} has no one to go to. Say who it goes to."
    if s.message is None and s.template in TEAM_TEMPLATES and (not s.to or s.to == CUSTOMER):
        return "This sends the customer your team's summary, with what the agents did. Pick another message."
    return None


def _nothing_recorded_yet(d: WorkflowDefinition) -> list[Finding]:
    """Checks on what the agents recorded that no agent can have reached yet."""
    out: list[Finding] = []
    seen: set[str] = set()
    todo = [d.first]
    while todo:  # only through steps with no agent before them
        sid = todo.pop()
        if sid == END or sid in seen:
            continue
        seen.add(sid)
        step = d.step(sid)
        if isinstance(step, AgentStep | ParallelStep):
            continue
        todo += step_targets(d, step)
    after_agent: set[str] = set()
    todo = [t for s in d.steps if isinstance(s, AgentStep | ParallelStep) for t in step_targets(d, s)]
    while todo:
        sid = todo.pop()
        if sid == END or sid in after_agent:
            continue
        after_agent.add(sid)
        todo += step_targets(d, d.step(sid))
    for s in d.steps:
        if isinstance(s, ConditionStep) and "blackboard." in s.if_ and s.id in seen - after_agent:
            message = "No agent has done anything by this point, so this check has nothing to go on. Move it after one."
            out.append(Finding(level="warning", step_id=s.id, message=message))
    return out


def check_against(d: WorkflowDefinition, payloads: list[dict[str, Any]], facts: list[dict[str, Any]]) -> list[Finding]:
    """What recent events and finished runs say about the conditions. ``payloads`` are recent events of this
    trigger's type, ``facts`` what the agents recorded in recent finished runs."""
    out: list[Finding] = []
    event, n = d.trigger.event, len(payloads)
    if n >= ENOUGH and d.trigger.filter and not any(d.trigger.accepts(p) for p in payloads):
        out.append(
            Finding(
                level="warning", message=f"None of the last {n} {event} events pass its filter, so it may never start."
            )
        )
    for s in d.steps:
        if not isinstance(s, ConditionStep):
            continue
        cmps = [c for group in parse(s.if_).any_of for c in group]
        missing = {
            c.path.split(".", 1)[1]
            for c in cmps
            if c.path.startswith("trigger.") and all(resolve_path({"trigger": p}, c.path) is None for p in payloads)
        }
        unrecorded = {
            c.path.split(".", 1)[1]
            for c in cmps
            if c.path.startswith("blackboard.") and all(resolve_path({"blackboard": f}, c.path) is None for f in facts)
        }
        if n >= ENOUGH and missing:
            names = " or ".join(f"'{m}'" for m in sorted(missing))
            message = f"None of the last {n} {event} events had {names}, so this check can't tell them apart."
            out.append(Finding(level="warning", step_id=s.id, message=message))
        elif (
            n >= ENOUGH
            and all(c.path.startswith("trigger.") for c in cmps)
            and not any(evaluate(s.if_, {"trigger": p}) for p in payloads)
        ):
            message = f"This wasn't true for any of the last {n} {event} events."
            out.append(Finding(level="info", step_id=s.id, message=message))
        if len(facts) >= ENOUGH and unrecorded:
            names = " or ".join(f"'{m}'" for m in sorted(unrecorded))
            message = (
                f"No agent recorded {names} in the last {len(facts)} finished runs. Ask for it in the agent's goal."
            )
            out.append(Finding(level="info", step_id=s.id, message=message))
    return out


async def _people_with(s: AsyncSession, role: Role) -> int:
    return (await s.execute(select(func.count()).select_from(Membership).where(Membership.role == role))).scalar_one()


async def _people_at_least(s: AsyncSession, role: Role) -> int:
    ranks = [r.value for r in Role if r.rank >= role.rank]
    return (
        await s.execute(select(func.count()).select_from(Membership).where(Membership.role.in_(ranks)))
    ).scalar_one()


async def check_definition(
    s: AsyncSession, d: WorkflowDefinition, workflow_id: uuid.UUID | None = None, tz: str = "UTC"
) -> CheckResult:
    """Every check, including the ones that read the workspace. ``s`` is tenant-scoped; ``tz`` is the workspace's."""
    errors = definition_errors(d)
    if errors:
        return CheckResult(errors=errors)
    out = static_findings(d)

    rows = (await s.execute(select(Agent.key, Agent.name, Agent.enabled))).all()
    agents, names = {key: on for key, _, on in rows}, {key: name for key, name, _ in rows}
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
    if _agent_steps(d):
        for named, what in (
            (d.policies.approval.discount_role, "a discount that needs approval"),
            (d.policies.approval.refund_role, "a refund that needs approval"),
        ):
            needed += [(named, what, None)] if named else []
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

    for n in d.steps:
        role_ = recipient_role(n.to) if isinstance(n, NotifyStep) and n.channel == "email" else None
        if role_ and await _people_with(s, role_) == 0:
            message = f"No one in this workspace is {ROLE_WORDS[role_]}, so this email has no one to go to."
            out.append(Finding(level="warning", step_id=n.id, message=message))

    if d.trigger.filter or any(isinstance(x, ConditionStep) for x in d.steps):
        recent_events = select(Event.payload).where(Event.type == d.trigger.event).order_by(Event.received_at.desc())
        finished = select(Run.blackboard).where(Run.status == RunStatus.completed, Run.kind == "workflow")
        payloads = [p or {} for p in (await s.execute(recent_events.limit(LOOK_BACK))).scalars()]
        facts = [
            b or {} for b in (await s.execute(finished.order_by(Run.started_at.desc()).limit(LOOK_BACK))).scalars()
        ]
        out += check_against(d, payloads, facts)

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
        if not d.trigger.scheduled  # each runs on its own days and times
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
                    f"{dollars(limit)} limit will pause most runs to ask for more.",
                )
            )
    return CheckResult(findings=out, explanation=explain(d, names, tz))
