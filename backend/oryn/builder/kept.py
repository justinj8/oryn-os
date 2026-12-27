"""What the words ask for, held against a finished draft.

The model that drafts lists what it couldn't cover. Some things must not depend on it saying so: a rule on
refunds or discounts, a wait, and an approval that is missing, comes too late or is only advice to an agent.
"""

import re

from oryn.builder.approvals import Asked, MoneyRule, advice, advice_only, already_does, asked, money_rules
from oryn.builder.grammar import LeftOut, compile_offline
from oryn.core.tenancy import Role
from oryn.models import Autonomy
from oryn.policies.approval import ProposedAction, WorkflowPolicies, evaluate_approval
from oryn.tools.registry import RiskLevel
from oryn.workflows.dsl import (
    END,
    AgentStep,
    ApprovalStep,
    ParallelStep,
    WaitStep,
    WorkflowDefinition,
    step_targets,
)
from oryn.workflows.recipients import ROLE_WORDS

_ABOUT = re.compile(r"\b(?P<link>before|to|for|of|approve)\s+(?P<what>.+)$", re.I)


def gaps(
    d: WorkflowDefinition, text: str, agents: list[tuple[str, str]] | None = None, me: str | None = None
) -> list[LeftOut]:
    """What ``text`` asks for that ``d`` doesn't do. ``agents`` and ``me`` are what the grammar reads it with."""
    return [*_advice(d), *_too_late(d), *_missing(d, text, agents, me)]


def _advice(d: WorkflowDefinition) -> list[LeftOut]:
    goals = [g for s in d.steps for g in _goals(s)]
    return [LeftOut(text=said, reason=advice_only(g)) for g in goals if (said := advice(g))]


def _goals(step: object) -> list[str]:
    if isinstance(step, ParallelStep):
        return [b.goal for b in step.branches]
    return [step.goal] if isinstance(step, AgentStep) else []


def _too_late(d: WorkflowDefinition) -> list[LeftOut]:
    out = []
    for a in d.steps:
        if not isinstance(a, ApprovalStep) or not (m := _ABOUT.search(a.description)):
            continue
        ask = Asked("manager", "before" if m["link"].lower() in ("before", "to") else "for", m["what"])
        if any(already_does(g, ask) for s in d.steps if _leads_to(d, s.id, a.id) for g in _goals(s)):
            reason = "This yes comes too late: an agent has been asked to do it by then. Move the approval before it."
            out.append(LeftOut(text=a.description, reason=reason))
    return out


def _leads_to(d: WorkflowDefinition, start: str, target: str) -> bool:
    seen: set[str] = set()
    todo = step_targets(d, d.step(start))
    while todo:
        sid = todo.pop()
        if sid == target:
            return True
        if sid != END and sid not in seen:
            seen.add(sid)
            todo += step_targets(d, d.step(sid))
    return False


def _missing(d: WorkflowDefinition, text: str, agents: list[tuple[str, str]] | None, me: str | None) -> list[LeftOut]:
    """The rules, waits and approvals the grammar reads in the text with certainty, and the draft lacks."""
    read = compile_offline(text, agents, me)
    waits = [s.seconds for s in d.steps if isinstance(s, WaitStep)]
    yeses = [s.min_role for s in d.steps if isinstance(s, ApprovalStep)]
    out = []
    for c in read.clauses:
        step = read.definition.step(c.step_id) if read.definition and c.step_id else None
        if c.rule == "policy" and (ask := asked(c.text)):
            if not all(_in_force(r, d.policies.approval) for r in money_rules(ask) or []):
                out.append(LeftOut(text=c.text, reason="The draft doesn't have this rule."))
        elif isinstance(step, WaitStep):
            if step.seconds in waits:
                waits.remove(step.seconds)
            else:
                out.append(LeftOut(text=c.text, reason="The draft doesn't wait this long here."))
        elif isinstance(step, ApprovalStep):
            enough = sorted((r for r in yeses if r.rank >= step.min_role.rank), key=lambda r: r.rank)
            if enough:
                yeses.remove(enough[0])
            else:
                who = ROLE_WORDS[step.min_role]
                out.append(LeftOut(text=c.text, reason=f"The draft doesn't stop for a yes from {who} here."))
    return out


def _in_force(rule: MoneyRule, policies: WorkflowPolicies) -> bool:
    just_over = rule.over + 0.01
    action = ProposedAction(
        tool=rule.kind,
        args={},
        risk=RiskLevel.high,
        side_effect=True,
        amount_usd=just_over if rule.kind == "refund" else None,
        percent=just_over if rule.kind == "discount" else None,
    )
    need = evaluate_approval(action, Autonomy.autonomous, policies).min_role
    return need is not None and need.rank >= Role(rule.role).rank
