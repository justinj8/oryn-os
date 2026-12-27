"""A workflow read back in plain sentences, so a person can check it says what they meant.

Pure: made from the definition alone, never from the words it was drafted from. Anything the builder
got wrong shows up here as a sentence nobody asked for.
"""

import re
from dataclasses import dataclass, field

from oryn.core.tenancy import Role
from oryn.orchestration.templates import TEAM_TEMPLATES, TEMPLATES
from oryn.scheduling.cadence import describe
from oryn.workflows.conditions import Cmp, ConditionSyntaxError, parse
from oryn.workflows.dsl import (
    CUSTOMER,
    END,
    AgentStep,
    ApprovalStep,
    ConditionStep,
    FailurePolicy,
    NotifyStep,
    ParallelStep,
    Step,
    WaitStep,
    WorkflowDefinition,
    recipient_role,
)
from oryn.workflows.recipients import ROLE_WORDS

STARTS = {
    "lead.created": "a new lead comes in",
    "ticket.created": "a new ticket comes in",
    "call.received": "a call comes in",
    "email.received": "an email comes in",
    "message.received": "a message comes in",
    "invoice.overdue": "an invoice is overdue",
}
FACTS = {  # yes/no facts the agents record: (true, false)
    "blackboard.qualified": ("the lead is qualified", "the lead isn't qualified"),
    "blackboard.vip": ("the customer is a VIP", "the customer isn't a VIP"),
}
AMOUNTS = {"trigger.budget_usd": "the budget", "trigger.amount_usd": "the amount"}
EVERYONE = {
    Role.viewer: "every viewer",
    Role.operator: "every manager",
    Role.admin: "every admin",
    Role.owner: "every owner",
}
JOINED = re.compile(  # how a sentence starts when it already says what it follows from
    r"then |otherwise, |unless |either way, |whether or not |if [^,]+ fails, |if the run is still going, |and so on"
)
MAX_SENTENCES = 60  # a hand-made graph can cross itself; a page of prose is already too much


def dollars(x: float) -> str:
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"


def _join(items: list[str], word: str = "and") -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {word} {items[-1]}"


def _sentence(text: str) -> str:
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?", ".”", "!”", "?”")) else text + "."


def _lower_first(text: str) -> str:
    """'Qualify the lead' → 'qualify the lead', but 'KPI report' stays."""
    return text[:1].lower() + text[1:] if len(text) < 2 or not text[1].isupper() else text


def _then(sentences: list[str]) -> list[str]:
    """What follows inside a branch: 'then' says it belongs to the sentence before it."""
    return [x if JOINED.match(x) else f"then {x}" for x in sentences]


def _field(path: str) -> str:
    where, _, name = path.partition(".")
    words = name.removesuffix("_usd").replace("_", " ").replace(".", " ") or where
    return f"the event's {words}" if where == "trigger" else f"what the agents recorded for '{words}'"


def comparison_words(c: Cmp) -> str:
    if c.path in FACTS and (c.op is None or isinstance(c.value, bool)):
        yes = c.op is None or (c.value is True) == (c.op == "==")
        return FACTS[c.path][0 if yes else 1]
    money = c.path.endswith("_usd")
    what = AMOUNTS.get(c.path) or _field(c.path)
    if c.op is None:
        return f"{what} is set"
    value = dollars(c.value) if money and isinstance(c.value, int | float) else {None: "empty"}.get(c.value, c.value)
    if isinstance(value, bool):
        value = "yes" if value else "no"
    return {
        "==": f"{what} is {value}",
        "!=": f"{what} isn't {value}",
        ">": f"{what} is over {value}",
        ">=": f"{what} is {value} or more",
        "<": f"{what} is under {value}",
        "<=": f"{what} is {value} or less",
    }[c.op]


def condition_words(expr: str) -> str:
    try:
        ast = parse(expr)
    except ConditionSyntaxError:
        return f"'{expr}' is true"
    return _join([" and ".join(comparison_words(c) for c in group) for group in ast.any_of], "or")


def duration(seconds: int) -> str:
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds % size == 0:
            n = seconds // size
            return f"{n} {unit}{'' if n == 1 else 's'}"
    return f"{seconds} seconds"


def _failure(p: FailurePolicy) -> str:
    then = {
        "stop": "the run stops",
        "ask": f"{ROLE_WORDS[p.ask_role]} is asked what to do",
        "skip": "it's skipped and the run carries on",
        "goto": f"the run jumps to '{p.goto}'",
    }[p.then]
    tries = {0: "", 1: "it's tried once more, then "}.get(p.retries, f"it's tried {p.retries} more times, then ")
    return tries + then


@dataclass
class _Told:
    """Part of a workflow in sentences."""

    sentences: list[str] = field(default_factory=list)
    checks: bool = False  # whether there's an 'if' in it
    ends: bool = False  # whether some runs end in it, before what comes next


class _Reader:
    def __init__(self, d: WorkflowDefinition, names: dict[str, str]) -> None:
        self.d, self.names, self.left = d, names, MAX_SENTENCES

    def agent(self, key: str) -> str:
        return self.names.get(key) or key.replace("_", " ").capitalize()

    def message(self, s: NotifyStep) -> str:
        role = recipient_role(s.to)
        who = "the customer" if not s.to or s.to == CUSTOMER else EVERYONE[role] if role else s.to
        sent = f"{who} is {'emailed' if s.channel == 'email' else 'texted'}"
        if s.message is None and s.template in TEAM_TEMPLATES:
            return f"{sent} a summary of what came in and what the agents did"
        body = s.message if s.message is not None else TEMPLATES.get(s.template, ("", s.template))[1]
        body = re.sub(
            r"\{\{\s*(?:trigger\.|blackboard\.)?([\w.]+)\s*\}\}", lambda m: f"[{m[1].replace('_', ' ')}]", body
        )
        return f"{sent}: “{' '.join(body.split())}”"

    def ask(self, s: AgentStep) -> str:
        using = f" (using {s.model})" if s.model else ""
        return f"{self.agent(s.role)} is asked to {_lower_first(s.goal.strip().rstrip('.'))}{using}"

    def step(self, s: Step) -> list[str]:
        """One step as sentences without their capital letter or full stop."""
        if isinstance(s, AgentStep):
            out = [self.ask(s)]
        elif isinstance(s, ParallelStep):
            out = [f"at the same time, {_join([self.ask(b) for b in s.branches])}"]
        elif isinstance(s, WaitStep):
            out = [f"the run waits {duration(s.seconds)}"]
        elif isinstance(s, NotifyStep):
            out = [self.message(s)]
        elif isinstance(s, ApprovalStep):
            above = "" if s.min_role is Role.owner else " or above"
            out = [
                f"{ROLE_WORDS[s.min_role]}{above} has to say yes to “{s.description}” (if they say no, the run ends)"
            ]
        else:
            out = []
        own = [b for b in s.branches if b.on_failure] if isinstance(s, ParallelStep) else []
        out += [f"if {self.agent(b.role)} fails, {_failure(b.on_failure)}" for b in own if b.on_failure]
        policy = getattr(s, "on_failure", None)
        if policy:
            it = "another of them" if own else "one of them" if isinstance(s, ParallelStep) else "that"
            out.append(f"if {it} fails, {_failure(policy)}")
        return out

    def reachable(self, start: str, avoiding: str = END) -> list[str]:
        """Every step a run can get to from ``start``, itself included, nearest first."""
        seen: list[str] = []
        todo = [start]
        while todo:
            sid = todo.pop(0)
            if sid in (END, avoiding) or sid in seen:
                continue
            seen.append(sid)
            s = self.d.step(sid)
            todo += [s.then, s.else_] if isinstance(s, ConditionStep) else [self.d.next_of(sid)]
        return seen

    def meets(self, a: str, b: str, stop: str) -> str:
        """Where two branches come back together, before ``stop``. ``stop`` when there's no such place."""
        for x in self.reachable(a, stop):
            if x not in self.reachable(b, stop):
                continue
            around = {*self.reachable(a, x), *self.reachable(b, x)}  # what a run can do without coming past x
            if stop not in around and not around & set(self.reachable(x)):
                return x
        return stop

    def path(self, start: str, stop: str) -> _Told:
        """What happens from ``start`` until ``stop``. A run that ends before it is said to end."""
        out = _Told()
        current = start
        while current != stop:
            if self.left <= 0:
                out.sentences.append("and so on; the diagram has the rest")
                return out
            if current == END:
                out.sentences.append("the run ends")
                out.ends = True
                return out
            self.left -= 1
            s = self.d.step(current)
            if not isinstance(s, ConditionStep):
                out.sentences += self.step(s)
                current = self.d.next_of(s.id)
                continue
            join = self.meets(s.then, s.else_, stop)
            yes, no = self.path(s.then, join), self.path(s.else_, join)
            when = condition_words(s.if_)
            nothing = "the run ends" if join == END else "it goes straight on"
            # "Otherwise" and "either way" go with the nearest 'if'. Past another one, name the check again.
            other = f"unless {when}" if yes.checks else "otherwise"
            both = f"whether or not {when}" if yes.checks or no.checks else "either way"
            if not yes.sentences and not no.sentences:  # it goes on the same either way
                current = join
                continue
            if join == stop == END and yes.sentences and not yes.checks and not yes.ends and len(no.sentences) > 1:
                yes.sentences.append("the run ends")  # or the 'then …' after 'otherwise' sounds like it's for everyone
            did, didnt = yes.sentences or [nothing], no.sentences or ([nothing] if join == stop else [])
            first = f"then {did[0]}" if did[0].startswith("if ") else did[0]
            out.checks = True
            out.sentences += [f"if {when}, {first}", *_then(did[1:])]
            if didnt:  # or "either way, …" says it
                out.sentences += [f"{other}, {didnt[0]}", *_then(didnt[1:])]
            out.ends |= yes.ends or no.ends
            if join == stop:
                return out
            rest = self.path(join, stop)
            if yes.ends or no.ends:
                both = "if the run is still going" if both == "either way" else f"{both}, if the run is still going"
            if rest.sentences:
                out.sentences += [f"{both}, {rest.sentences[0]}", *_then(rest.sentences[1:])]
            out.ends |= rest.ends
            return out
        return out


def _start(d: WorkflowDefinition, tz: str) -> str:
    t = d.trigger
    if t.scheduled:
        when = describe(t.runs_on) + f" ({tz.replace('_', ' ')} time)" if t.runs_on else "On its schedule"
    else:
        when = "When " + STARTS.get(t.event, f"'{t.event}' happens")
    if t.filter:
        when += " (only if " + " and ".join(f"its {k.replace('_', ' ')} is {v}" for k, v in t.filter.items()) + ")"
    return when


def _rules(d: WorkflowDefinition) -> list[str]:
    out: list[str] = []
    p = d.policies
    if p.on_failure != FailurePolicy():
        out.append(
            f"If {'any other' if any(getattr(s, 'on_failure', None) for s in d.steps) else 'a'} step fails, "
            f"{_failure(p.on_failure)}."
        )
    if any(isinstance(s, AgentStep | ParallelStep) for s in d.steps):
        a = p.approval
        role = {r: ROLE_WORDS[r] for r in Role}
        discount = role[max(Role.operator, a.discount_role or Role.operator, key=lambda r: r.rank)]
        refund = role[max(Role.operator, a.refund_role or Role.operator, key=lambda r: r.rank)]
        big = role[max(Role.admin, a.refund_role or Role.admin, key=lambda r: r.rank)]
        over = "Any discount" if a.discount_pct_over <= 0 else f"A discount over {a.discount_pct_over:g}%"
        refunds = "any refund" if a.refund_usd_over <= 0 else f"a refund over {dollars(a.refund_usd_over)}"
        more = f" ({big} over {dollars(a.admin_refund_usd_over)})" if big != refund else ""
        out.append(
            f"{over} needs {discount}'s approval, {refunds} needs {refund}'s{more}, "
            f"and any amount over {dollars(a.owner_amount_usd_over)} needs an owner's."
        )
    if p.limits.max_cost_usd is not None:
        out.append(f"Each run can spend {dollars(p.limits.max_cost_usd)} on AI, then it stops to ask for more.")
    return out


def explain(d: WorkflowDefinition, names: dict[str, str] | None = None, tz: str = "UTC") -> list[str]:
    """The workflow in sentences, in the order things happen. ``names`` is agent key → name. Assumes it validates."""
    reader = _Reader(d, names or {})
    did = reader.path(d.first, END).sentences
    first = f"{_start(d, tz)}, {did[0]}" if did else _start(d, tz)
    told = [first, *did[1:]]
    usual = set(reader.reachable(d.first))
    for s in d.steps:
        policy = getattr(s, "on_failure", None)
        if policy and policy.goto and policy.goto not in usual:
            usual.update(reader.reachable(policy.goto))
            after = reader.path(policy.goto, END).sentences
            told += [f"after a jump to '{policy.goto}', {after[0]}", *_then(after[1:])]
    return [_sentence(x) for x in told] + _rules(d)
