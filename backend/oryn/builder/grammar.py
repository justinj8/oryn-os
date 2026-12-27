"""Offline natural-language → workflow compiler.

A small, documented phrase grammar (not an LLM). Every part of a description either compiles into a
step, a rule or a timetable, or comes back in ``left_out`` with the reason: nothing is dropped
silently, and nothing is added that the words don't say. With a live model configured the builder
drafts with that instead (``drafts.py``) and validates the result with the same schema.

Supported phrases (``phrases.py`` reads the times, amounts, conditions and messages):
  trigger    When a new lead|ticket|call|email|message arrives|comes in|is received · When a customer texts us
             When an invoice is overdue
             Every Monday [and Thursday]|day|weekday|week|month|2 hours [at 4pm] · On the first of the month
  agent      have|ask|let the sales|support|scheduling|reporting|ops agent <goal> · have sales <goal>
             have the sales agent and the support agent <goal>            (both at the same time)
  condition  If the lead is (not) qualified, <steps>[, otherwise <steps>] · Otherwise, <steps>
             If the customer is a VIP, … · If the budget|amount is over|under|at least $N, … · … and|or …
             <step> if|unless <condition>
  policy     Ask a manager|admin|owner before offering discounts [over N%]
             Ask a manager|admin|owner before issuing refunds [over $N]
  approval   Get a manager's|admin's|owner's approval [before …] · get approval from the owner
  wait       Wait N minutes|hours|days|weeks · After N days, <steps>
  notify     Send|email|text them|the owner|name@example.com a follow up|thank you|nurture email|
             appointment reminder|payment reminder|summary · text them saying <your words>
  failure    If the <role> agent|it fails|gets stuck|can't finish, ask a manager|try again [once|twice|N times]
             [, then ask a manager]|skip it|stop · If anything fails, … (the workflow-wide default)
  limit      Spend at most $N per run · Keep each run under $N
  model      … have the sales agent qualify the lead using grok-4.7 (any catalog model id)
"""

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from oryn.builder.phrases import (
    COUNT,
    DURATION,
    MAX_WAIT,
    MONEY,
    NAMED,
    condition,
    message,
    money,
    seconds,
    timetable,
)
from oryn.llm.catalog import resolve
from oryn.models import agent_key_from
from oryn.scheduling.cadence import Cadence
from oryn.workflows.dsl import WorkflowDefinition, validate_definition

EVENT_NAMES = {
    "lead.created": "New lead",
    "ticket.created": "New ticket",
    "invoice.overdue": "Overdue invoice",
    "call.received": "New call",
    "email.received": "New email",
    "message.received": "New message",
    "schedule.weekly": "Weekly schedule",
    "schedule.daily": "Daily schedule",
    "schedule.monthly": "Monthly schedule",
    "schedule.interval": "Repeating schedule",
}
NOUN_EVENTS = {
    "lead": "lead.created",
    "ticket": "ticket.created",
    "call": "call.received",
    "email": "email.received",
    "message": "message.received",
    "text": "message.received",
}
ROLES = {
    "sales": "sales",
    "support": "support",
    "scheduling": "scheduler",
    "scheduler": "scheduler",
    "reporting": "reporting",
    "ops": "ops",
    "operations": "ops",
    "billing": "ops",
}
APPROVER = {"manager": "operator", "operator": "operator", "admin": "admin", "owner": "owner"}

_NOUN = r"(?P<noun>lead|ticket|call|email|message|text)(?:\s+message)?"
_WHEN = r"^(?:when|whenever|every time|each time|any\s?time)\s+"
R_TRIGGER = re.compile(
    _WHEN
    + r"(?:(?:a|an|any|another|the)\s+)?(?:new\s+)?(?:support\s+|phone\s+|inbound\s+|incoming\s+)?"
    + _NOUN
    + r"s?\s+"
    r"(?:arrives?|comes? in|is created|is received|is submitted|is opened|is added|shows up)\b(?P<rest>.*)$",
    re.I | re.S,
)
R_TRIGGER_WE = re.compile(
    _WHEN + r"we\s+(?:get|receive)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:support\s+|phone\s+)?" + _NOUN + r"s?\b(?P<rest>.*)$",
    re.I | re.S,
)
R_TRIGGER_THEY = re.compile(
    _WHEN + r"(?:a|an|the|any)?\s*(?:customer|client|someone|anyone|lead)\s+(?P<noun>text|message|email|call)s\b"
    r"(?:\s+us|\s+in)?\b(?P<rest>.*)$",
    re.I | re.S,
)
R_TRIGGER_INVOICE = re.compile(
    _WHEN
    + r"(?:a\s+|an\s+|the\s+)?(?:invoice|bill|payment)s?\s+(?:is|are|becomes?|goes)\s+(?P<how>[\w\s]*?\bdays?\s+)?"
    r"(?:overdue|past due|late)\b(?P<rest>.*)$",
    re.I | re.S,
)
# An agent's name is a word or a few ("the collections agent", "the front desk agent").
AGENT_NAME = r"[a-z][\w'&-]*(?:\s+[a-z][\w'&-]*){0,3}?"
R_AGENT = re.compile(
    r"^(?:have|ask|let|get)\s+(?:the|our|my)\s+(?P<role>" + AGENT_NAME + r")\s+agent\s+(?:to\s+)?(?P<goal>.+)$",
    re.I | re.S,
)
R_AGENT_SHOULD = re.compile(
    r"^(?:the|our|my)\s+(?P<role>" + AGENT_NAME + r")\s+agent\s+(?:should|will|must|has to|needs to)\s+(?P<goal>.+)$",
    re.I | re.S,
)
R_AGENT_BARE = re.compile(r"^(?:have|ask|let|get)\s+(?:the\s+|our\s+)?(?P<words>.+)$", re.I | re.S)
R_TOGETHER = re.compile(
    r"^(?:have|ask|let|get)\s+(?P<who>the\s+" + AGENT_NAME + r"\s+agent(?:,?\s+and\s+the\s+" + AGENT_NAME + r"\s+agent"
    r"|,\s*the\s+" + AGENT_NAME + r"\s+agent)+)\s+(?:to\s+)?(?:both\s+)?(?P<goal>.+)$",
    re.I | re.S,
)
R_IF_NOT = re.compile(r",?\s*\b(?:otherwise|or else|else|if not)\b\s*,?\s*", re.I)
R_ONLY_IF = re.compile(r"^(?P<head>.+?),?\s+(?P<kw>unless|but only if|only if|if|as long as)\s+(?P<cond>.+)$", re.I)

_WHO = r"(?P<who>manager|admin|owner|operator)"
_A = r"(?:a|an|the|our|any)\s+"
_APPROVAL = r"(?:approval|sign[- ]?off|permission|go[- ]ahead|ok|okay)"
_BEFORE = r"(?:\s+(?:first|(?P<link>before|to|for)\s+(?P<what>.+)))?$"
R_APPROVAL = (
    re.compile(
        rf"^(?:get|require|request|obtain|need|wait for)\s+(?:{_A})?{_WHO}(?:'s?|s'?)?\s+{_APPROVAL}{_BEFORE}", re.I
    ),
    re.compile(
        rf"^(?:get|require|request|obtain|need|wait for)\s+(?:an?\s+|the\s+)?{_APPROVAL}\s+from\s+{_A}{_WHO}{_BEFORE}",
        re.I,
    ),
    re.compile(rf"^ask\s+{_A}{_WHO}\s+for\s+(?:an?\s+|their\s+)?{_APPROVAL}{_BEFORE}", re.I),
    re.compile(
        rf"^(?:have|let|ask|get)\s+{_A}{_WHO}\s+(?:to\s+)?(?:approve|sign off on|ok)(?:\s+(?P<what>.+))?$", re.I
    ),
    re.compile(
        rf"^{_A}{_WHO}\s+(?:must|has to|needs to|should)\s+(?:approve|sign off on|ok)(?:\s+(?P<what>.+))?$", re.I
    ),
    re.compile(rf"^(?:get|require|request)\s+(?:an?\s+)?{_APPROVAL}{_BEFORE}", re.I),
)
R_APPROVAL_OTHER = re.compile(rf"^(?:get|require|request|wait for)\s+.*\b{_APPROVAL}\b", re.I)

_OVER = r"(?:over|above|of more than|more than|greater than|bigger than)"
_LINE = (  # "over 10%", "of at least $200", "$200 or more"
    rf"(?:\s+{_OVER}\s+(?P<over>{{n}})"
    r"|\s+(?:of\s+)?(?:at least\s+(?P<least>{n})|(?P<ormore>{n})\s+or\s+(?:more|over|above)))?"
)
_DISCOUNTS = r"(?:any\s+|a\s+|the\s+)?(?P<kind>discount)s?" + _LINE.format(n=r"\d+(?:\.\d+)?\s*%")
_REFUNDS = r"(?:any\s+|a\s+|the\s+)?(?P<kind>refund)s?" + _LINE.format(
    n=MONEY.replace("(", "(?:").replace("(?:?:", "(?:")
)
_GIVING = (
    r"(?:offering|giving|applying|approving|making|issuing|processing|sending)\s+(?:them\s+|customers?\s+|anyone\s+)?"
)
_ASK_FIRST = (
    rf"^(?:(?:ask|check with)\s+{_A}{_WHO}\s+(?:first\s+)?"
    rf"|(?:get|require)\s+(?:{_A})?{_WHO.replace('who', 'who2')}(?:'s?|s'?)?\s+{_APPROVAL}\s+"
    rf"|(?:get|require)\s+{_APPROVAL}\s+from\s+{_A}{_WHO.replace('who', 'who3')}\s+)before\s+{_GIVING}"
)
_NEVER = (
    r"^(?:never|don'?t|do not)\s+(?:offer|give|apply|issue|approve|process|make)\s+(?:them\s+|customers?\s+|anyone\s+)?"
)
_WITHOUT = (
    rf"\s+without\s+(?:(?:asking|checking with|(?:approval|permission) from)\s+{_A}{_WHO}"
    rf"|{_A}{_WHO.replace('who', 'who2')}'?s'?\s+{_APPROVAL})$"
)
R_POLICY = tuple(
    re.compile(p, re.I) for what in (_DISCOUNTS, _REFUNDS) for p in (_ASK_FIRST + what + "$", _NEVER + what + _WITHOUT)
)
R_WAIT = re.compile(rf"^(?:wait|pause|hold(?: off)?)\s+(?:for\s+)?(?P<time>{DURATION})$", re.I)
R_AFTER = re.compile(
    rf"^(?:(?:after|in)\s+(?P<time>{DURATION})|(?P<later>{DURATION})\s+(?:later|after that))\b,?\s*(?P<rest>.*)$",
    re.I | re.S,
)
R_IN_A_WHILE = re.compile(
    rf"^(?P<head>.+?),?\s+(?:(?:after|in)\s+(?P<time>{DURATION})|(?P<later>{DURATION})\s+later)$", re.I | re.S
)
R_FAILURE = re.compile(
    r"^if\s+(?:(?:the\s+)?(?P<role>" + AGENT_NAME + r")\s+agent|(?P<it>it|that|this step)|(?P<any>anything))\s+"
    r"(?:fails|gets stuck|is stuck|can'?t finish|cannot finish|escalates|goes wrong)\s*,?\s*(?P<action>.+)$",
    re.I | re.S,
)
R_USING = re.compile(r",?\s+(?:using|with|on)\s+(?P<model>(?:open/)?[a-z][\w.:-]*\d[\w.:-]*)$", re.I)
R_RETRY = re.compile(r"^(?:try again|retry(?: it)?)(?:\s+(?P<count>once|twice|(?P<n>\d)\s+times))?$", re.I)
R_ASK = re.compile(r"^ask\s+(?:a|an|the)\s+(?P<who>manager|admin|owner)(?:\s+what to do)?$", re.I)
R_SKIP = re.compile(r"^(?:skip it|skip the step|skip that step|move on|carry on|continue)$", re.I)
R_STOP = re.compile(r"^(?:stop|stop the run|end the run|give up)$", re.I)
R_LIMIT = re.compile(
    r"^(?:spend at most|spend no more than|don'?t spend more than|do not spend more than|"
    r"keep (?:each|every|the) run under|cap (?:each|every) run at)\s+"
    + MONEY
    + r"(?:\s+(?:per|a|each|on (?:each|a))\s+run)?$",
    re.I,
)

R_LINK = re.compile(r"^(?:and then|and|also|next|after that|afterwards?|finally|lastly|first|then|please)\b,?\s+", re.I)
R_JOIN = re.compile(
    r"(?P<then>,?\s+(?:and\s+)?then\s+|;\s*(?:and\s+)?(?:then\s+)?)|,\s*(?:and\s+)?|\s+(?:and|&)\s+"
    r"|(?P<bare>(?<=»)\s+)",  # 'text them "Thanks" wait 2 days'
    re.I,
)
R_STARTS_STEP = re.compile(
    r"^(?:have|ask|let|get|require|request|wait|pause|send|e-?mail|text|notify|tell|alert|spend|if|(?:after|in)\s+"
    + COUNT
    + r")\b",
    re.I,
)
R_GUARD = re.compile(
    r"^(?:wait|pause|hold|after|once|until|get|require|request|ask|check|make sure|"
    r"(?:a|an|the)\s+(?:manager|admin|owner)\b)",
    re.I,
)
R_MARKER = re.compile(r"^\s*(?:[-*•\u2013]|\(?\d{1,2}[.)]|step\s+\d+\s*[:.)-])\s+", re.I)
R_SAYING = re.compile(
    r"(?:\b(?:saying|that says|with the (?:message|text|words)|which says)\s*:?\s*"
    r"|(?<=\w)\s*:\s*(?=[\"“])|(?<=\w)\s+(?=[\"“]))"
    r"(?:[\"“](?P<quoted>[^\"”]+)[\"”]|['\u2018](?P<single>[^\n]+?)'(?!\w)"
    r"|(?P<plain>[^\n]+?)(?=(?<=[.!?])(?:\s|$)|,?\s+(?:and\s+)?then\s|\n|$))",
    re.I,
)
R_WORDS_IF = re.compile(r",?\s+(?:unless|but only if|only if|if|as long as)\s+(?P<cond>.+)", re.I | re.S)
R_TO_THEM = re.compile(r"\b(?:you|yours?|us|we|our)\b", re.I)  # talking to the customer, not to the builder
R_PROMISE = re.compile(r"\b(?:\w+'ll|will|can|could|would|please|to)\b[^,.;]*$", re.I)  # "we'll check and …"
R_IS_WHEN = re.compile(r"\b(?:is|are|'s|'re|be|due|you)$", re.I)  # "your visit is in 2 days"
R_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")

SUGGESTIONS = (
    "have the sales agent qualify the lead",
    "have the scheduling agent book a visit",
    "get a manager's approval",
    "get approval from the owner",
    "ask a manager before offering discounts over 10%",
    "ask a manager before issuing refunds over $250",
    "wait 2 days",
    "text them a follow up",
    "email them a follow up",
    "send them a nurture email",
    "send them a thank you",
    "text them an appointment reminder",
    "text them a payment reminder",
    "email the owner a summary",
    "text them saying we got your request",
    "if the lead is qualified, have the scheduling agent book a visit",
    "if the budget is over $5000, get an owner's approval",
    "if the customer is a VIP, email the owner a summary",
    "if it fails, ask a manager",
    "spend at most $1 per run",
)
STARTS = (
    "When a new lead arrives",
    "When a new ticket comes in",
    "When a new call is received",
    "When a new email comes in",
    "When a new message comes in",
    "When an invoice is overdue",
    "Every Monday at 9am",
    "Every weekday at 9am",
)
MAX_PARTS = 40  # "and"s and commas in one sentence, before it's asked to be split up
NO_TRIGGER = "Missing trigger — start with 'When …' (e.g. 'When a new lead arrives') or 'Every …'."
CONDITIONS = "'if the lead is qualified', 'if the customer is a VIP' or 'if the budget is over $5,000'"


class ClauseMatch(BaseModel):
    text: str
    rule: str | None
    step_id: str | None = None


class LeftOut(BaseModel):
    """Something the person asked for that the draft doesn't do."""

    text: str  # their words
    reason: str


class DraftResult(BaseModel):
    definition: WorkflowDefinition | None
    warnings: list[str] = []  # everything worth reading, including the reasons in `left_out`
    errors: list[str] = []
    clauses: list[ClauseMatch] = []
    left_out: list[LeftOut] = []


@dataclass
class _Read:
    """What one clause means, before anything is added to the draft."""

    rule: str
    text: str
    step: dict[str, Any] | None = None
    base: str = "step"  # the step's id, made unique when it's added
    policy: tuple[str, str, float] | None = None  # (discount|refund, role, over)
    limit: float | None = None
    problem: str | None = None  # understood, but can't be done as asked
    notes: list[tuple[str, str]] = field(default_factory=list)  # (words, reason) left out of a step that was added
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Branch:
    """An 'if'. A gate has no 'otherwise': when it isn't true, the run ends there."""

    step: dict[str, Any]
    then: list[dict[str, Any]]
    otherwise: list[dict[str, Any]] | None = None
    gate: bool = False


@dataclass
class _State:
    agents: dict[str, str] = field(default_factory=dict)  # what people call each agent -> its key
    me: str | None = None
    trigger: str | None = None
    cadence: Cadence | None = None
    approval: dict[str, Any] = field(default_factory=dict)
    on_failure: dict[str, Any] | None = None
    limits: dict[str, float] = field(default_factory=dict)
    entries: list[dict[str, Any] | _Branch] = field(default_factory=list)
    ids: set[str] = field(default_factory=set)
    clauses: list[ClauseMatch] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    left_out: list[LeftOut] = field(default_factory=list)
    quotes: list[str] = field(default_factory=list)  # message text, held as «0» while clauses are split
    typed: list[str] = field(default_factory=list)  # the same, as it was typed: 'saying "Thanks!"'
    unguarded: list[int] = field(default_factory=list)  # left-out waits and approvals the next step ignores
    refunds: list[tuple[str, float]] = field(default_factory=list)
    reads: dict[tuple[str, bool], "_Read | None"] = field(default_factory=dict)
    cuts: dict[tuple[str, bool], re.Match[str] | None] = field(default_factory=dict)

    def words(self, text: str) -> str:
        return re.sub(r"saying «(\d+)»", lambda m: self.typed[int(m[1])], text)

    def skip(self, text: str, reason: str) -> None:
        said = self.words(_clean(text))
        self.left_out.append(LeftOut(text=said, reason=reason))
        if R_GUARD.match(said):
            self.unguarded.append(len(self.left_out) - 1)

    def agent(self, words: str) -> tuple[str, str | None]:
        """(the key of the agent these words name, a warning when the workspace has no such agent)."""
        w = " ".join(words.lower().split())
        if w in self.agents:
            return self.agents[w], None
        if w in ROLES:
            return ROLES[w], None
        if not self.agents:
            return agent_key_from(w), None
        close = difflib.get_close_matches(w, self.agents, n=1, cutoff=0.75)
        known = ", ".join(sorted(set(self.agents.values())))
        return agent_key_from(w), (
            f"There's no {w} agent yet. "
            + (f"Did you mean the {close[0]} agent? If not, make" if close else "Make")
            + f" one on the Agents page, or use one of: {known}."
        )

    def knows(self, words: str) -> bool:
        return " ".join(words.lower().split()) in self.agents.keys() | ROLES.keys()

    def uid(self, base: str) -> str:
        i, cand = 1, base
        while cand in self.ids:
            i += 1
            cand = f"{base}_{i}"
        self.ids.add(cand)
        return cand

    @property
    def booked(self) -> bool:
        return any(a["role"] == "scheduler" for a in _agent_steps(self))


def _clean(s: str) -> str:
    return s.strip().strip(".!?;,:").strip()


def _capital(s: str) -> str:
    return s[:1].upper() + s[1:]


def _suggest(text: str) -> str:
    if re.match(r"(?:never|don'?t|do not|no)\b", text, re.I):  # never suggest the thing they ruled out
        return " A workflow can't hold a 'never': put it in the agent's instructions, or take the tool away from it."
    close = difflib.get_close_matches(text.lower(), SUGGESTIONS, n=1, cutoff=0.6)
    return f" The closest I know is '{close[0]}'." if close else ""


# ------------------------------------------------------------------ reading one clause
def _read_agent(st: _State, t: str) -> _Read | None:
    m = R_AGENT.match(t) or R_AGENT_SHOULD.match(t)
    if m:
        name, goal = m["role"], m["goal"]
    else:  # "have sales qualify the lead": only for names we know, or every "ask …" would be an agent
        b = R_AGENT_BARE.match(t)
        words = b["words"].split() if b else []
        n = next((n for n in range(min(4, len(words) - 1), 0, -1) if st.knows(" ".join(words[:n]))), 0)
        if not n:
            return None
        name, goal = " ".join(words[:n]), " ".join(words[n:]).removeprefix("agent ").removeprefix("to ")
        if re.match(r"(?:rep|reps|team|person|people|staff|manager|department|lead|guy)\b", goal, re.I) or not goal:
            return None  # "our sales rep" is a person, not the sales agent
    if re.match(r"and\b", goal, re.I):
        return None
    role, warning = st.agent(name)
    goal, model, warnings = _clean(goal), None, [warning] if warning else []
    if u := R_USING.search(goal):
        model, goal = u["model"], _clean(goal[: u.start()])
        if resolve(model) is None:
            warnings.append(f"Unknown model '{model}' — the agent's own model will be used.")
            model = None
    if st.me and re.search(r"\bme\b", goal, re.I):
        goal += f" (me: {st.me})"  # the agent has no other way to know who wrote this
    step = {"type": "agent", "role": role, "goal": _capital(st.words(goal))} | ({"model": model} if model else {})
    return _Read("agent", t, step, base=role, warnings=warnings)


def _read_together(st: _State, t: str) -> _Read | None:
    m = R_TOGETHER.match(t)
    if not m:
        return None
    goal = _clean(
        re.sub(r",?\s*\b(?:at the same time|at once|together|in parallel|simultaneously)\b", "", m["goal"], flags=re.I)
    )
    named = [st.agent(n) for n in re.findall(rf"the\s+({AGENT_NAME})\s+agent", m["who"], re.I)]
    roles = [r for r, _ in named]
    if not goal or len(set(roles)) != len(roles) or not 2 <= len(roles) <= 5:
        return None
    branches = [{"type": "agent", "role": r, "goal": _capital(st.words(goal))} for r in roles]
    return _Read(
        "parallel", t, {"type": "parallel", "branches": branches}, base="together", warnings=[w for _, w in named if w]
    )


def _read_approval(t: str) -> _Read | None:
    for pattern in R_APPROVAL:
        if m := pattern.match(t):
            got = m.groupdict()
            who, what, link = (got.get("who") or "manager").lower(), _clean(got.get("what") or ""), got.get("link")
            desc = f"{ {'operator': 'Manager'}.get(who, who.title()) } approval"
            if what and what.lower() not in ("it", "this", "that"):
                desc += f" {(link or 'for').lower()} {what}"
            return _Read(
                "approval", t, {"type": "approval", "description": desc, "min_role": APPROVER[who]}, base="approval"
            )
    if R_APPROVAL_OTHER.match(t):
        return _Read(
            "approval", t, problem="Requests go to a role, not one person. Say 'get an owner's approval', for example."
        )
    return None


def _read_policy(t: str) -> _Read | None:
    for pattern in R_POLICY:
        if m := pattern.match(t):
            got = m.groupdict()
            who = next(w for k in ("who", "who2", "who3") if (w := got.get(k)))
            over, least = got["over"], got["least"] or got["ormore"]
            n = re.search(MONEY, over or least or "0")
            assert n is not None
            value = money(n[1], n[2])
            if least:  # rules fire above their line, so "$200 or more" is "over $199.99"
                value = round(value - 0.01, 2)
            return _Read("policy", t, policy=(got["kind"].lower(), APPROVER[who.lower()], value))
    return None


def _read_wait(t: str, time: str) -> _Read:
    n = seconds(time) or 0
    if n > MAX_WAIT:
        return _Read("wait", t, problem="The longest wait is 30 days.")
    if n < 1:
        return _Read("wait", t, problem="A wait has to be at least a minute.")
    return _Read("wait", t, {"type": "wait", "seconds": n}, base="wait")


def _read(st: _State, text: str) -> _Read | None:
    """What one clause means, or None when it isn't a phrase we know. Changes nothing."""
    t = _clean(text)
    key = (t, st.booked)  # the one thing earlier steps change about a clause
    if key not in st.reads:
        st.reads[key] = _read_clause(st, t)
    return st.reads[key]


def _read_clause(st: _State, t: str) -> _Read | None:
    if got := _read_together(st, t) or _read_policy(t) or _read_approval(t) or _read_agent(st, t):
        return got
    if m := R_WAIT.match(t):
        return _read_wait(t, m["time"])
    if m := R_LIMIT.match(t):
        value = money(m[1], m[2])
        problem = None if value > 0 else "A spending limit has to be more than $0."
        return _Read("limit", t, limit=value, problem=problem)
    if msg := message(t, st.quotes, st.me, st.trigger, st.booked):
        read = _Read("notify", t, msg.step, base=f"notify_{msg.step.get('channel')}", problem=msg.why)
        if msg.extra:
            reason = "The ready-made message doesn't say that. Write it yourself with 'saying …'."
            if "message" in msg.step:
                reason = "The message goes out once, just as you wrote it, so this changes nothing."
            read.notes.append((st.words(msg.extra), reason))
        return read
    return None


# ------------------------------------------------------------------ splitting a sentence
def _next_cut(st: _State, text: str) -> re.Match[str] | None:
    key = (text, st.booked)
    if key not in st.cuts:
        st.cuts[key] = _find_cut(st, text)
    return st.cuts[key]


def _find_cut(st: _State, text: str) -> re.Match[str] | None:
    """Where the next clause starts. 'qualify the lead and propose a quote' is one agent's goal;
    'qualify the lead and wait 2 days' is two steps."""
    together = R_TOGETHER.match(text)
    start = together.start("goal") if together else 0
    for m in R_JOIN.finditer(text):
        if m.start() < max(start, 1):
            continue
        head, tail = _clean(text[: m.start()]), text[m.end() :]
        if not _clean(tail) or not head:
            continue
        if m["bare"]:
            if (got := _read(st, _first(st, tail))) and not got.problem:
                return m
            continue
        if re.match(r"if\b", tail, re.I):
            return m
        first = _first(st, tail)
        got = _read(st, first)
        if got is None or got.problem:
            got = _read_when(st, first) or got
        head_read = _read(st, head)
        if head_read is not None and head_read.rule in ("agent", "parallel"):
            # The rest stays in the agent's goal, word for word, unless it's clearly a step of its own.
            if got is not None and (got.problem is None or got.rule != "notify"):
                return m
        elif m["then"] or got is not None or R_STARTS_STEP.match(tail):
            return m
    return None


def _first(st: _State, text: str) -> str:
    cut = _next_cut(st, text)
    return text[: cut.start()] if cut else text


def _read_when(st: _State, text: str) -> _Read | None:
    """The step inside 'text them a follow up in 3 days' or 'after 2 days text them …'."""
    if m := R_AFTER.match(_clean(text)):
        return _Read("wait", text, {"type": "wait"}) if not m["rest"] or _read(st, m["rest"]) else None
    if (m := R_IN_A_WHILE.match(_clean(text))) and (got := _read(st, m["head"])):
        return got if got.rule != "agent" else None
    if (m := R_ONLY_IF.match(_clean(text))) and (got := _read(st, m["head"])):
        if got.rule == "agent" or (got.rule == "notify" and not condition(_clean(m["cond"]), st.trigger)):
            return None  # an agent before it can weigh the words itself
        return got
    return None


# ------------------------------------------------------------------ adding to the draft
def _add(st: _State, read: _Read, into: list, *, inside: bool) -> None:
    """Add one understood clause to ``into`` (the workflow, or a branch when ``inside`` an 'if')."""
    st.warnings += read.warnings
    said = st.words(read.text)
    if read.problem:
        st.clauses.append(ClauseMatch(text=said, rule=None))
        st.skip(read.text, read.problem)
        return
    if read.policy or read.limit is not None:
        if inside:
            st.clauses.append(ClauseMatch(text=said, rule=None))
            st.skip(
                read.text,
                "A rule like this covers every run, so it can't sit inside an 'if'. Give it its own sentence.",
            )
            return
        if read.limit is not None:
            st.limits["max_cost_usd"] = read.limit
        elif not _policy(st, *read.policy):  # type: ignore[misc]
            st.clauses.append(ClauseMatch(text=said, rule=None))
            st.skip(read.text, "The workflow already has a rule for that, and it can hold one line per role.")
            return
        st.clauses.append(ClauseMatch(text=said, rule=read.rule))
        return
    assert read.step is not None
    step = {"id": st.uid(read.base), **read.step}
    if step["type"] == "parallel":
        step["branches"] = [{"id": st.uid(b["role"]), **b} for b in step["branches"]]
    st.clauses.append(ClauseMatch(text=said, rule=read.rule, step_id=step["id"]))
    for i in st.unguarded:
        st.left_out[i].reason += f" Without it, '{said}' happens straight away."
    st.unguarded.clear()
    into.append(step)
    for words, reason in read.notes:
        st.left_out.append(LeftOut(text=words, reason=reason))


def _policy(st: _State, kind: str, role: str, over: float) -> bool:
    if kind == "discount":
        if "discount_pct_over" in st.approval:
            return False
        st.approval["discount_pct_over"] = over
        if role != "operator":
            st.approval["discount_role"] = role
        return True
    st.refunds.append((role, over))
    lines = dict(st.refunds)
    if len(st.refunds) == 1:
        st.approval["refund_usd_over"] = over
        if role != "operator":
            st.approval["refund_role"] = role
        return True
    # "a manager over $50, an admin over $500" is the one pair the rules can hold.
    if len(st.refunds) == 2 and set(lines) == {"operator", "admin"} and lines["operator"] < lines["admin"]:
        st.approval |= {"refund_usd_over": lines["operator"], "admin_refund_usd_over": lines["admin"]}
        st.approval.pop("refund_role", None)
        return True
    st.refunds.pop()
    return False


def _wait_then(st: _State, said: str, time: str, into: list) -> None:
    _add(st, _read_wait(_clean(said), time), into, inside=into is not st.entries)


def _clause(st: _State, text: str, into: list) -> None:
    """Add one clause: a step, a rule, a step with a condition or a delay, or a note that it was left out."""
    t = _clean(text)
    inside = into is not st.entries
    if not t:
        return
    if m := R_AFTER.match(t):
        rest = _clean(m["rest"])
        _wait_then(st, t[: len(t) - len(m["rest"])], m["time"] or m["later"], into)
        if rest:
            _steps(st, rest, into)
        return
    if (
        (m := R_ONLY_IF.match(t))
        and (head := _read(st, m["head"]))
        and not re.search(
            r"\b(?:check|see|ask(?: them)?|find out|know|decide|verify|confirm|determine|tell)$", m["head"], re.I
        )
    ):
        cond = condition(_clean(m["cond"]), st.trigger)
        if cond and not inside and head.step:
            steps: list[dict[str, Any]] = []
            unless = m["kw"].lower() == "unless"
            branch = _branch(st, cond, m["cond"])
            _add(st, head, steps, inside=True)
            st.entries.append(_Branch(branch, [], steps) if unless else _Branch(branch, steps))
            return
        if head.rule not in ("agent", "parallel"):  # an agent can weigh the words itself; a message can't
            st.clauses.append(ClauseMatch(text=st.words(t), rule=None))
            said = st.words(_clean(m["cond"]))
            st.skip(t, f"Didn't understand the condition '{said}', so the whole thing was left out. Try {CONDITIONS}.")
            return
    if (m := R_IN_A_WHILE.match(t)) and (head := _read(st, m["head"])) and head.rule == "notify":
        _wait_then(st, t[len(m["head"]) :], m["time"] or m["later"], into)
        _add(st, head, into, inside=inside)
        return
    if read := _read(st, t):
        _add(st, read, into, inside=inside)
        return
    said = st.words(t)
    st.clauses.append(ClauseMatch(text=said, rule=None))
    st.skip(t, f"Didn't understand: '{said}' — it was not added.{_suggest(said)}")


def _steps(st: _State, text: str, into: list) -> None:
    """Every clause of a sentence, in order."""
    rest = text
    while rest := R_LINK.sub("", _clean(rest)):
        if re.match(r"if\b", rest, re.I):
            _if(st, rest, into)
            return
        cut = _next_cut(st, rest)
        _clause(st, rest[: cut.start()] if cut else rest, into)
        rest = rest[cut.end() :] if cut else ""


# ------------------------------------------------------------------ failures and conditions
def _failure_action(action: str) -> dict[str, Any] | None:
    """'try again twice, then ask a manager' → {"retries": 2, "then": "ask", ...}."""
    policy: dict[str, Any] = {"then": "stop"}
    for part in (p for p in re.split(r",?\s+(?:and\s+)?then\s+|,\s*", _clean(action)) if p):
        part = _clean(part)
        if m := R_RETRY.match(part):
            count = m["count"].lower() if m["count"] else "once"
            policy["retries"] = min(3, {"once": 1, "twice": 2}.get(count) or int(m["n"]))
        elif m := R_ASK.match(part):
            policy |= {"then": "ask", "ask_role": APPROVER[m["who"].lower()]}
        elif R_SKIP.match(part):
            policy["then"] = "skip"
        elif R_STOP.match(part):
            policy["then"] = "stop"
        else:
            return None
    return policy


def _agent_steps(st: _State) -> list[dict]:
    out: list[dict] = []
    for e in st.entries:
        out += [e] if isinstance(e, dict) else [*e.then, *(e.otherwise or [])]
    return [b for s in out for b in (s["branches"] if s["type"] == "parallel" else [s]) if b["type"] == "agent"]


def _failure(st: _State, text: str) -> bool:
    """'If the support agent gets stuck, ask a manager.' Returns True if the sentence was handled."""
    t = _clean(text)
    m = R_FAILURE.match(t)
    if not m:
        return False
    policy = _failure_action(m["action"])
    said = st.words(t)
    if policy is None:
        st.clauses.append(ClauseMatch(text=said, rule=None))
        st.skip(
            t,
            f"Didn't understand what to do when it fails: '{st.words(_clean(m['action']))}' — try 'ask a manager', "
            "'try again once', 'skip it' or 'stop'.",
        )
        return True
    if m["any"]:
        st.on_failure = policy
        st.clauses.append(ClauseMatch(text=said, rule="on_failure"))
        return True
    agents = _agent_steps(st)
    if m["role"]:
        role, warning = st.agent(m["role"])
        st.warnings += [warning] if warning else []
        agents = [a for a in agents if a["role"] == role]
    if not agents:
        st.clauses.append(ClauseMatch(text=said, rule=None))
        who = f"the {m['role'].lower()} agent" if m["role"] else "an agent"
        st.skip(t, f"'{said}' has no earlier step for {who} to apply to, so it was not added.")
        return True
    target = agents[-1]
    target["on_failure"] = policy
    st.clauses.append(ClauseMatch(text=said, rule="on_failure", step_id=target["id"]))
    return True


def _branch(st: _State, cond: tuple[str, str], said: str) -> dict[str, Any]:
    expr, key = cond
    cid = st.uid(f"check_{key}")
    st.clauses.append(ClauseMatch(text=_clean(said), rule="condition", step_id=cid))
    return {"id": cid, "type": "condition", "if": expr}


def _if(st: _State, text: str, into: list) -> None:
    """'If the lead is qualified, <steps>, otherwise <steps>.' The whole sentence hangs on the condition."""
    t = _clean(text)
    if _failure(st, t):
        return
    if into is not st.entries:
        st.clauses.append(ClauseMatch(text=st.words(t), rule=None))
        st.skip(t, "An 'if' inside an 'if' can't be drafted from words. Add it in the step editor.")
        return
    body = re.sub(r"^(?:if|when|whenever)\s+", "", t, flags=re.I)
    cond = rest = None
    for m in re.finditer(
        r",\s*(?:then\s+)?|\s+then\s+|:\s*|\s+(?=(?:have|ask|get|send|text|email|wait)\s)", body, re.I
    ):
        if cond := condition(_clean(body[: m.start()]), st.trigger):
            said, rest = body[: m.start()], body[m.end() :]
            break
    if cond is None or rest is None:
        asked = st.words(_clean(re.split(r",|\s+then\s+", body)[0]))
        st.clauses.append(ClauseMatch(text=st.words(t), rule=None))
        st.skip(t, f"Didn't understand the condition '{asked}' — try {CONDITIONS}.")
        return
    branch = _Branch(_branch(st, cond, said), [])
    parts = R_IF_NOT.split(rest, maxsplit=1)
    before = len(st.left_out)
    _steps(st, parts[0], branch.then)
    if len(parts) > 1:
        branch.otherwise = []
        _steps(st, parts[1], branch.otherwise)
    if branch.then or branch.otherwise or len(st.left_out) == before:
        st.entries.append(branch)


def _otherwise(st: _State, body: str) -> bool:
    """A sentence of its own: 'Otherwise, send them a nurture email.'"""
    m = re.match(r"(?:otherwise|if not|or else|else)\b\s*,?\s*", body, re.I)
    if not m:
        return False
    last = st.entries[-1] if st.entries else None
    if isinstance(last, _Branch) and last.otherwise is None and not last.gate and _clean(body[m.end() :]):
        last.otherwise = []
        _steps(st, body[m.end() :], last.otherwise)
    else:
        st.clauses.append(ClauseMatch(text=st.words(body), rule=None))
        st.skip(body, "'Otherwise' needs an 'if …' just before it.")
    return True


# ------------------------------------------------------------------ the first sentence
def _trigger_event(body: str) -> tuple[str, str, str | None] | None:
    """(event, the words after it, words about how overdue an invoice is)."""
    for pattern in (R_TRIGGER, R_TRIGGER_WE, R_TRIGGER_THEY):
        if m := pattern.match(body):
            return NOUN_EVENTS[m["noun"].lower()], m["rest"], None
    if m := R_TRIGGER_INVOICE.match(body):
        return "invoice.overdue", m["rest"], m["how"]
    return None


def _start(st: _State, body: str) -> str | None:
    """Read the trigger off the first sentence. Returns the rest of it, or None when there's no trigger."""
    if got := _trigger_event(body):
        st.trigger, rest, how = got
        st.clauses.append(ClauseMatch(text=body[: len(body) - len(rest)].strip(" ,:"), rule="trigger"))
        if how:
            st.skip(how, "It starts as soon as an invoice is marked overdue, however late it is.")
    elif found := timetable(body):
        st.trigger, st.cadence, rest = found.event, found.cadence, found.rest
        st.clauses.append(ClauseMatch(text=found.said, rule="trigger"))
        for words, reason in found.problems:
            st.skip(words, reason)
    else:
        return None
    if not _clean(rest) or re.match(r"\s*[,:.\-\u2013\u2014]", rest) or R_STARTS_STEP.match(rest.strip()):
        return _clean(rest)
    # "… and the budget is over $10,000, …" or "… from our website, …": more about when it starts.
    more, comma, after = rest.partition(",")
    if m := re.match(r"\s+(?:and|if|where)\s+(.+)$", more, re.I):
        said = m[1]
    else:
        said = re.sub(r"^\s+with\s+(?:an?\s+)?(budget|amount)\s+(?:of\s+)?", r"the \1 is ", more, flags=re.I)
    if comma and (cond := condition(_clean(said), st.trigger)):
        if R_IF_NOT.search(after):  # with an 'otherwise' it's an ordinary 'if'
            return f"if {_clean(said)}, {_clean(after)}"
        st.entries.append(_Branch(_branch(st, cond, _clean(said)), [], gate=True))
        return _clean(after)
    if not comma:
        return R_LINK.sub("", _clean(rest))
    if st.cadence:
        st.skip(more, "I couldn't read this part of the timetable. Times are in the workspace's own time zone.")
        return _clean(after)
    st.skip(more, "It will start every time. The only things I can narrow it by are the budget and the amount.")
    return _clean(after)


def _no_trigger(st: _State, body: str) -> str:
    first = re.split(r"[,:]", body)[0].strip()
    first = first if len(first) <= 100 else first[:100].rstrip() + "…"
    if close := difflib.get_close_matches(first.lower(), [s.lower() for s in STARTS], n=1, cutoff=0.8):
        return f"Missing trigger — did you mean '{next(s for s in STARTS if s.lower() == close[0])}'?"
    if re.match(r"(?:when|whenever|once|as soon as|if)\b", body, re.I):
        return (
            f"I can't start a workflow on '{st.words(first)}'. It can start when a new lead, ticket, call, email or "
            "message comes in, when an invoice is overdue, or at set times ('Every Monday at 9am')."
        )
    return NO_TRIGGER


def _own_step(st: _State, text: str) -> bool:
    """Whether the words after a message are a step of their own, not more of the message."""
    if m := re.match(r"if\s+(?P<cond>.+)$", text, re.I | re.S):
        return condition(_clean(_first(st, m["cond"])), st.trigger) is not None
    first = _clean(_first(st, text))
    if m := R_AFTER.match(first):
        return not m["rest"] or _own_step(st, m["rest"])
    got = _read(st, first)
    if (got is None or got.problem) and (when := _read_when(st, first)):
        got = when
    if got is None:
        return False
    if got.problem is None:
        return True
    return not R_TO_THEM.search(first) and (got.rule != "notify" or re.search(NAMED, first, re.I) is not None)


def _message_end(st: _State, words: str, n: int) -> int:
    """Where a message without quotes stops: 'thanks for writing | and email the owner a summary'."""
    doubts = []
    end = len(words)
    joints = [
        *R_JOIN.finditer(words),
        *(m for m in re.finditer(r"(?=,?\s+(?:but only |only )?(?:if|unless)\s)", words)),
    ]
    for m in sorted(joints, key=lambda m: m.start()):
        if not _clean(words[: m.start()]) or m.start() >= end:
            continue
        tail = R_THOUSANDS.sub("", R_SAYING.sub(f" saying «{n}»", words[m.end() :]))
        if cond := R_WORDS_IF.match(tail) if not m[0] else None:
            if condition(_clean(_first(st, cond["cond"])), st.trigger):
                end = m.start()
        elif m[0] and _own_step(st, tail):
            if R_PROMISE.search(words[: m.start()]) and re.search(r"\band\b|&", m[0], re.I):
                doubts.append(_first(st, words[m.end() :]))  # "we'll look into it and email the owner"
            else:
                end = m.start()
    own = _clean(words[:end])
    if (late := R_IN_A_WHILE.match(own)) and not (R_PROMISE.search(late["head"]) or R_IS_WHEN.search(late["head"])):
        doubts.append(own[len(late["head"]) :])
    st.left_out += [
        LeftOut(
            text=_clean(x),
            reason="This is sent as part of the message. If you meant a step or a time, put the message in quotes.",
        )
        for x in doubts
    ]
    return end


def _hold(st: _State, line: str) -> str:
    """The line with the words of each message swapped for «0», so nothing inside them is read as a step."""
    out, at = "", 0
    while m := R_SAYING.search(line, at):
        n, end = len(st.quotes), m.end()
        st.quotes.append("")
        st.typed.append("")
        words = m["quoted"] or m["single"]
        stop = False
        if words is None:
            end = m.start("plain") + _message_end(st, m["plain"], n)
            words = line[m.start("plain") : end]
            stop = words[-1:] in ".!?"
        elif words.strip()[-1:] in ".!?":  # '"Thanks!" Wait 2 days.': the full stop is inside the quotes
            stop = re.match(r"\s*$|\s+[\"“]?[A-Z]", line[end:]) is not None
        st.quotes[n], st.typed[n] = _capital(words.strip()), line[m.start() : end].strip()
        out += f"{line[at : m.start()].rstrip()} saying «{n}»{'.' if stop else ''}"
        at = end
    return out + line[at:]


def _sentences(st: _State, text: str) -> list[str]:
    text = re.sub(r"[«»]", '"', text)
    text = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", text.replace("\u2019", "'"), flags=re.I)  # "9 a.m." isn't a full stop
    out: list[str] = []
    for i, line in enumerate(text.splitlines()):
        line = R_MARKER.sub("", line)
        line = re.sub(r"(?<=[:.;,])\s+\(?\d{1,2}[.)]\s+(?=[a-z])", " ", line, flags=re.I)  # "… arrives: 1) have …"
        if i == 0 and (got := _trigger_event(line)):
            st.trigger = got[0]  # what "it" means in 'if it's over $500'
        line = R_THOUSANDS.sub("", _hold(st, line))  # 5,000 → 5000 so commas only separate clauses
        out += [s for s in (p.strip() for p in re.split(r"(?<=[.!?;])\s+", line)) if _clean(s)]
    st.reads.clear()  # read before every message was known
    st.cuts.clear()
    return out


def agent_words(agents: list[tuple[str, str]]) -> dict[str, str]:
    """What people might call each (key, name) agent: its name, its key, with or without 'agent'."""
    out: dict[str, str] = {}
    for key, name in agents:
        n = " ".join(name.lower().split())
        for w in (key, key.replace("_", " "), n, n.removesuffix(" agent"), n.removeprefix("the ")):
            out.setdefault(w, key)
    return out


def _assemble(st: _State) -> list[dict[str, Any]]:
    """The steps in order, with each 'if' pointing at its branches and at whatever comes after it."""
    steps: list[dict[str, Any]] = []
    for idx, entry in enumerate(st.entries):
        if isinstance(entry, dict):
            steps.append(entry)
            continue
        later = st.entries[idx + 1] if idx + 1 < len(st.entries) else None
        after = "end" if later is None else later["id"] if isinstance(later, dict) else later.step["id"]
        entry.step["then"] = entry.then[0]["id"] if entry.then else after
        entry.step["else"] = entry.otherwise[0]["id"] if entry.otherwise else "end" if entry.gate else after
        steps.append(entry.step)
        for branch in (entry.then, entry.otherwise or []):
            steps += [{**s, "next": after} if s is branch[-1] else s for s in branch]
    return steps


def compile_offline(text: str, agents: list[tuple[str, str]] | None = None, me: str | None = None) -> DraftResult:
    """``agents`` is the workspace's (key, name) list; without it only the built-in role words are known.
    ``me`` is the email address of the person writing, for 'email me …'."""
    if not text or not text.strip():
        return DraftResult(
            definition=None, errors=["Describe the workflow in a sentence or two — start with 'When …'."]
        )
    st = _State(agents=agent_words(agents or []), me=me)
    error = None
    sentences = _sentences(st, text)
    for i, sentence in enumerate(sentences):
        body = _clean(sentence)
        if len(R_JOIN.findall(body)) > MAX_PARTS:
            st.clauses.append(ClauseMatch(text=st.words(body), rule=None))
            reason = "That sentence has too many parts to follow. Split it into shorter ones."
            st.skip(body, reason)
            error = error or (reason if i == 0 else None)
            continue
        if i == 0:
            started = _start(st, body)
            if started is None:
                error = _no_trigger(st, body)
            else:
                body = started
        elif _trigger_event(body) or (st.trigger and re.match(r"every\b", body, re.I) and timetable(body)):
            rest = " ".join(s.strip() for s in sentences[i:])
            st.clauses.append(ClauseMatch(text=st.words(rest), rule=None))
            st.skip(rest, "A workflow starts one way. Make a second workflow for this.")
            break
        if not body or _otherwise(st, body):
            continue
        if (m := re.match(r"when(?:ever)?\s+(.+?),\s", body, re.I)) and condition(_clean(m[1]), st.trigger):
            _if(st, body, st.entries)  # "When the lead is qualified, …"
        else:
            _steps(st, body, st.entries)

    warnings = [*st.warnings, *(x.reason for x in st.left_out)]
    if st.trigger is None:
        return DraftResult(definition=None, clauses=st.clauses, warnings=warnings, errors=[error or NO_TRIGGER])
    steps = _assemble(st)
    if all(s["type"] == "condition" for s in steps):
        return DraftResult(
            definition=None,
            clauses=st.clauses,
            warnings=warnings,
            left_out=st.left_out,
            errors=["Trigger found but no steps — add something like 'have the sales agent …'."],
        )
    trigger: dict[str, Any] = {"event": st.trigger} | ({"cadence": st.cadence} if st.cadence else {})
    definition = WorkflowDefinition.model_validate(
        {
            "name": f"{EVENT_NAMES.get(st.trigger, st.trigger)} workflow",
            "trigger": trigger,
            "steps": steps,
            "policies": {
                "approval": st.approval,
                **({"on_failure": st.on_failure} if st.on_failure else {}),
                **({"limits": st.limits} if st.limits else {}),
            },
        }
    )
    return DraftResult(
        definition=definition,
        warnings=warnings,
        errors=validate_definition(definition),
        clauses=st.clauses,
        left_out=st.left_out,
    )
