"""Offline natural-language → workflow compiler.

A small, documented phrase grammar (not an LLM). Every part of a description either compiles into a
step, a rule or a timetable, or comes back in ``left_out`` with the reason: nothing is dropped
silently, and nothing is added that the words don't say. With a live model configured the builder
drafts with that instead (``drafts.py``) and validates the result with the same schema.

Supported phrases (``phrases.py`` reads the times, amounts, conditions and messages):
  trigger    When a new lead|ticket|call|email|message arrives|comes in|is received · When a customer texts us
             When an invoice is overdue
             Every Monday [and Thursday]|day|weekday|week|month|2 hours [at 4pm] · On the first of the month
             Every evening at 7                                           (19:00)
  agent      have|ask|let the sales|support|scheduling|reporting|ops agent <goal> · have sales <goal>
             have the sales agent and the support agent <goal>            (both at the same time)
  condition  If the lead is (not) qualified, <steps>[, otherwise <steps>] · Otherwise, <steps>
             If the customer is a VIP, … · If the budget|amount is over|under|at least $N, … · … and|or …
             <step> if|unless <condition> · Unless <condition>, <steps>
             … stop|end the run|do nothing                                (in an 'if': the run ends there)
  policy     Ask a manager|admin|owner before discounts [over N%] · before refunds [over $N]
             (any phrase in ``approvals.py`` that asks for a yes on refunds or discounts)
  approval   Get a manager's|admin's|owner's approval [before …] · get approval from the owner
  wait       Wait N minutes|hours|days|weeks · After N days, <steps>
  notify     Send|email|text them|the owner|name@example.com a follow up|thank you|nurture email|
             appointment reminder|payment reminder|summary · text them saying <your words>
             email them to ask how it went · check in with them            (both send a follow up)
  failure    If the <role> agent|it fails|gets stuck|can't finish, ask a manager|try again [once|twice|N times]
             [, then ask a manager]|skip it|stop · If anything fails, … (the workflow-wide default)
             If one of them fails, …                                      (agents at the same time)
  limit      Spend at most $N per run · Keep each run under $N
  model      … have the sales agent qualify the lead using grok-4.7 (any catalog model id)
"""

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from oryn.builder.approvals import (
    APPROVER,
    Asked,
    MoneyRule,
    about_money,
    advice,
    advice_only,
    already_does,
    asked,
    cannot_read,
    is_work,
    money_rules,
    once_approved,
    one_action,
    one_person,
)
from oryn.builder.phrases import (
    CHECK_IN,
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
USUAL_AGENT = {  # who such work usually goes to; a schedule's goes to reporting
    "lead.created": "sales",
    "ticket.created": "support",
    "invoice.overdue": "ops",
    "call.received": "support",
    "email.received": "support",
    "message.received": "support",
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

R_WAIT = re.compile(rf"^(?:wait|pause|hold(?: off)?)\s+(?:for\s+)?(?P<time>{DURATION})$", re.I)
R_AFTER = re.compile(
    rf"^(?:(?:after|in)\s+(?P<time>{DURATION})|(?P<later>{DURATION})\s+(?:later|after that))\b,?\s*(?P<rest>.*)$",
    re.I | re.S,
)
R_IN_A_WHILE = re.compile(
    rf"^(?P<head>.+?),?\s+(?:(?:after|in)\s+(?P<time>{DURATION})|(?P<later>{DURATION})\s+later)$", re.I | re.S
)
R_FAILURE = re.compile(
    r"^if\s+(?:(?P<some>they|both(?:\s+of\s+them)?|(?:either|one|any)(?:\s+(?:agent|step)|\s+of\s+(?:them|those|the\s+\w+))?)"
    r"|(?:the\s+)?(?P<role>" + AGENT_NAME + r")\s+agent|(?P<it>it|that|this step)|(?P<any>anything))\s+"
    r"(?:fails?|gets? stuck|(?:is|are) stuck|can'?t finish|cannot finish|escalates?|goes wrong)\s*,?\s*(?P<action>.+)$",
    re.I | re.S,
)
R_USING = re.compile(r",?\s+(?:using|with|on)\s+(?P<model>(?:open/)?[a-z][\w.:-]*\d[\w.:-]*)$", re.I)
R_RETRY = re.compile(r"^(?:try again|retry(?: it)?)(?:\s+(?P<count>once|twice|(?P<n>\d)\s+times))?$", re.I)
R_ASK = re.compile(r"^ask\s+(?:a|an|the)\s+(?P<who>manager|admin|owner)(?:\s+what to do)?$", re.I)
R_SKIP = re.compile(r"^(?:skip it|skip the step|skip that step|move on|carry on|continue)$", re.I)
_HERE = r"(?:\s+it)?\s+(?:there|here|the (?:run|workflow))"
R_STOP = re.compile(rf"^(?:stop(?:{_HERE})?|(?:end|finish){_HERE}|give up)$", re.I)
R_NOTHING = re.compile(r"^(?:do nothing|don'?t do anything|do not do anything)(?:\s+(?:else|more))?$", re.I)
R_AMOUNT = re.compile(
    r"\b(?:over|above|under|below|more than|less than|at least|of|up to)\s+\$?\d[\d.]*\s*[k%]?.*$", re.I
)
R_LIMIT = re.compile(
    r"^(?:spend at most|spend no more than|don'?t spend more than|do not spend more than|"
    r"keep (?:each|every|the) run under|cap (?:each|every) run at)\s+"
    + MONEY
    + r"(?:\s+(?:per|a|each|on (?:each|a))\s+run)?$",
    re.I,
)

R_LINK = re.compile(
    r"^(?:and then|and|but|also|next|after that|afterwards?|finally|lastly|first|then|please)\b,?\s+", re.I
)
R_JOIN = re.compile(
    r"(?P<then>,?\s+(?:and\s+)?then\s+|;\s*(?:and\s+)?(?:then\s+)?)|,\s*(?:(?:and|but)\s+)?|\s+(?:and|but|&)\s+"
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
STOP = {"id": "end", "type": "stop"}  # not a step: it ends the branch it's in, and `_assemble` takes it out
MAX_PARTS = 40  # "and"s and commas in one sentence, before it's asked to be split up
AFTER_STOP = (
    "This comes after 'stop', and the run has ended by then. Put it before 'stop', or in a sentence of its own if it's "
    "for the runs that go on."
)
IN_AN_IF = "An 'if' inside an 'if' can't be drafted from words. Add it in the step editor."
COVERS_EVERY_RUN = "A rule like this covers every run, so it can't sit inside an 'if'. Give it its own sentence."
ONLY_IN_AN_IF = (
    "The run goes on to the next step. To end some runs early, put it in an 'if', "
    "like 'if the lead isn't qualified, stop'."
)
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
    ask: Asked | None = None  # an approval step, and what it is about
    policies: list[MoneyRule] = field(default_factory=list)  # who approves which refunds and discounts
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
    unless: bool = False  # said as 'unless': the steps it leads with are the ones in ``otherwise``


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
    stopped: str | None = None  # a 'stop' outside an 'if', until something follows it
    refunds: list[tuple[str, float]] = field(default_factory=list)
    leads: bool = True  # whether the clause being read starts its sentence
    more: bool = False  # whether the sentence goes on after it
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


def _give_to_an_agent(st: _State, text: str) -> str:
    """How to ask for work that didn't say who does it. The agent named is one the workspace has."""
    if not is_work(text):
        return ""
    who = USUAL_AGENT.get(st.trigger or "", "reporting")
    if st.agents and who not in st.agents.values():
        who = next(iter(st.agents.values()))
    name = "billing" if who == "ops" else who.replace("_", " ")
    return f" If an agent should do it, say which: 'have the {name} agent {text[:1].lower()}{text[1:]}'."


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
    ask = asked(t)
    if ask is None:
        why = "Requests go to a role, not one person. Say 'get an owner's approval', for example."
        return _Read("approval", t, problem=why) if one_person(t) else None
    if about_money(ask.what):  # a rule every agent is held to, never a step
        rules = money_rules(ask)
        return _Read("policy", t, policies=rules or [], problem=None if rules else cannot_read(ask))
    return _approval(t, ask)


def _approval(t: str, ask: Asked) -> _Read:
    desc = f"{ask.title} approval"
    if ask.what and ask.what.lower() not in ("it", "this", "that"):
        desc += f" {ask.link} {ask.what}"
    step = {"type": "approval", "description": desc, "min_role": ask.role}
    read = _Read("approval", t, step, base="approval", ask=ask)
    if m := R_AMOUNT.search(ask.what):
        reason = (
            "An approval step asks every time: it can't look at an amount. To ask only for some, put it in an 'if', "
            "like 'if the budget is over $5,000, get the owner's approval'."
        )
        read.notes.append((m[0].strip(), reason))
    return read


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
    if got := _read_together(st, t) or _read_approval(t) or _read_agent(st, t):
        return got
    if R_STOP.match(t) or R_NOTHING.match(t):
        return _Read("stop", t, dict(STOP))
    if m := R_WAIT.match(t):
        return _read_wait(t, m["time"])
    if m := R_LIMIT.match(t):
        value = money(m[1], m[2])
        problem = None if value > 0 else "A spending limit has to be more than $0."
        return _Read("limit", t, limit=value, problem=problem)
    if msg := message(t, st.quotes, st.me, st.trigger, st.booked):
        why = msg.why + _give_to_an_agent(st, st.words(t)) if msg.unknown and msg.why else msg.why
        read = _Read("notify", t, msg.step, base=f"notify_{msg.step.get('channel')}", problem=why)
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
        if re.match(r"if\b", tail, re.I) or _asked_first(st, tail):
            return m
        first = _first(st, tail)
        got = _read(st, first)
        if got is None or got.problem:
            got = _read_when(st, first) or got
        head_read = _read(st, head)
        if head_read is not None and head_read.rule in ("agent", "parallel"):
            # The rest stays in the agent's goal, word for word, unless it's clearly a step of its own.
            if CHECK_IN.match(_clean(first)):
                continue  # "call them and follow up with them" is all the agent's work
            if got is not None and (got.problem is None or got.rule != "notify"):
                return m
        elif m["then"] or got is not None or R_STARTS_STEP.match(tail):
            return m
    return None


def _asked_first(st: _State, text: str) -> str | None:
    """'before booking, get a manager's approval' → "get a manager's approval before booking"."""
    m = re.match(r"before\s+(?P<what>[^,]+),\s*(?P<ask>.+)$", text, re.I | re.S)
    if m is None:
        return None
    ask = _clean(_first(st, m["ask"]))
    said = f"{ask} before {m['what']}"
    if ((alone := asked(ask)) and alone.what) or not asked(said):
        return None
    return said + m["ask"][len(ask) :]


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
    if read.policies or read.limit is not None:
        if inside:
            st.clauses.append(ClauseMatch(text=said, rule=None))
            st.skip(read.text, COVERS_EVERY_RUN)
            return
        if read.limit is not None:
            st.limits["max_cost_usd"] = read.limit
        elif not all([_policy(st, r.kind, r.role, r.over) for r in read.policies]):
            st.clauses.append(ClauseMatch(text=said, rule=None))
            kinds = " and ".join(dict.fromkeys(f"{r.kind}s" for r in read.policies))
            reason = f"A workflow holds one rule for {kinds}. The first one stays, and this one isn't used."
            st.skip(read.text, reason)
            return
        st.clauses.append(ClauseMatch(text=said, rule=read.rule))
        return
    assert read.step is not None
    if read.rule == "stop":
        st.clauses.append(ClauseMatch(text=said, rule="stop"))
        if inside:
            into.append(read.step)
        else:
            st.stopped = read.text
        return
    if st.stopped and not inside:
        st.skip(st.stopped, ONLY_IN_AN_IF)
        st.stopped = None
    before: dict[str, Any] | None = None
    if read.ask:
        before, sure = _work_asked_about(st, read.ask, into)
        if before is not None and not (sure and into and into[-1] is before and _can_wait_for_a_yes(before)):
            st.clauses.append(ClauseMatch(text=said, rule=None))
            st.skip(read.text, _too_late(st, before))
            return
    step = {"id": st.uid(read.base), **read.step}
    if step["type"] == "parallel":
        step["branches"] = [{"id": st.uid(b["role"]), **b} for b in step["branches"]]
    st.clauses.append(ClauseMatch(text=said, rule=read.rule, step_id=step["id"]))
    for i in st.unguarded:
        st.left_out[i].reason += f" Without it, '{said}' happens straight away."
    st.unguarded.clear()
    into.insert(len(into) - 1 if before else len(into), step)
    for words, reason in read.notes:
        st.left_out.append(LeftOut(text=words, reason=reason))


def _goal(step: dict[str, Any]) -> str:
    if step["type"] == "notify":
        return "email them" if step["channel"] == "email" else "text them"
    return step.get("goal", "")


def _is_one_action(step: dict[str, Any]) -> bool:
    return step["type"] == "notify" or (step["type"] == "agent" and one_action(step["goal"]))


def _can_wait_for_a_yes(step: dict[str, Any]) -> bool:
    """Whether a yes said after a step can still go in front of it. Work an agent does in one go can't be split."""
    return step["type"] not in ("agent", "parallel") or _is_one_action(step)


def _work_asked_about(st: _State, ask: Asked, into: list) -> tuple[dict[str, Any] | None, bool]:
    """The earlier step that already does what this yes is about, if there is one, and whether that's certain."""
    if ask.link == "first":  # "Get a manager's approval first, then …" is about what comes next
        return into[-1] if into and not isinstance(into[-1], _Branch) and not (st.leads and st.more) else None, True
    if not ask.what:
        return None, True
    for step in reversed(_all_steps(st, into)):
        goals = [b["goal"] for b in step["branches"]] if step["type"] == "parallel" else [_goal(step)]
        found = [already_does(g, ask) for g in goals]
        if found != [False] * len(found):
            return step, True in found
    return None, True


def _too_late(st: _State, step: dict[str, Any]) -> str:
    if step["type"] == "notify":
        return "This yes would come too late: the message has gone out by then. Ask for it before the message."
    names = [b["role"] for b in step["branches"]] if step["type"] == "parallel" else [step["role"]]
    return (
        f"This yes would come too late: by then the {' and '.join(names)} agent has been asked to do it. Split that "
        "step: have the agent prepare the work, then ask for the yes, then have it do the rest."
    )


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
    if (ask := once_approved(t)) and (head := _read(st, ask.what)) and head.step and not head.problem:
        rules = money_rules(Asked(ask.who, "to", _goal(head.step)))
        if rules or _is_one_action(head.step):  # "send a quote once the owner approves"
            work = _goal(head.step)
            yes = _approval(t, Asked(ask.who, "to", work[:1].lower() + work[1:]))
            _add(st, _Read("policy", t, policies=rules) if rules else yes, into, inside=inside)
            _add(st, head, into, inside=inside)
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
            reason = f"Didn't understand the condition '{said}', so the whole thing was left out. Try {CONDITIONS}."
            if cond:  # the 'if' is fine, so it's what comes before it
                reason = IN_AN_IF if inside else head.problem or COVERS_EVERY_RUN
            st.skip(t, reason)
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
    st.skip(t, f"Didn't understand: '{said}' — it was not added.{_suggest(said) or _give_to_an_agent(st, said)}")


def _steps(st: _State, text: str, into: list) -> None:
    """Every clause of a sentence, in order."""
    rest, rest_is_all = text, into is st.entries
    while rest := R_LINK.sub("", _clean(rest)):
        if into and into is not st.entries and into[-1]["type"] == "stop":
            st.clauses.append(ClauseMatch(text=st.words(rest), rule=None))
            st.skip(rest, AFTER_STOP)
            return
        if re.match(r"(?:if|unless)\b", rest, re.I):
            _if(st, rest, into)
            return
        rest = _asked_first(st, rest) or rest
        cut = _next_cut(st, rest)
        st.leads, st.more = rest_is_all, cut is not None
        rest_is_all = False
        _clause(st, rest[: cut.start()] if cut else rest, into)
        rest = rest[cut.end() :] if cut else ""


# ------------------------------------------------------------------ failures and conditions
def _failure_action(action: str) -> tuple[dict[str, Any], list[tuple[str, str]]] | None:
    """'try again twice, then ask a manager' → {"retries": 2, "then": "ask", …}, and the words that don't fit in it."""
    retries: dict[str, Any] = {}
    unused: list[tuple[str, str]] = []
    last: list[tuple[str, dict[str, Any]]] = []  # what to do in the end: only one of these can happen
    for part in (_clean(p) for p in re.split(r",?\s+(?:and\s+)?then\s+|,\s*(?:and\s+)?|\s+and\s+", _clean(action))):
        if not part:
            continue
        if m := R_RETRY.match(part):
            count = m["count"].lower() if m["count"] else "once"
            n = {"once": 1, "twice": 2}.get(count) or int(m["n"])
            retries["retries"] = min(3, n)
            if n > 3:
                unused.append((part, "3 is the most, so it's tried 3 more times."))
        elif m := R_ASK.match(part):
            last.append((part, {"then": "ask", "ask_role": APPROVER[m["who"].lower()]}))
        elif R_SKIP.match(part):
            last.append((part, {"then": "skip"}))
        elif R_STOP.match(part):
            last.append((part, {"then": "stop"}))
        else:
            return None
    # Someone who is asked chooses what happens, so asking wins over the rest.
    said, end = next((x for x in last if x[1]["then"] == "ask"), last[0] if last else ("", {"then": "stop"}))
    why = f"Only one thing can happen in the end, and here that's '{said}'."
    if end["then"] == "ask":
        why += " The person asked chooses: try again, skip it or stop."
    unused += [(other, why) for other, _ in last if other != said]
    return {**end, **retries}, unused


def _all_steps(st: _State, into: list | None = None) -> list[dict]:
    """Every step so far; with ``into``, only the ones that can have run before a step added there."""
    out: list[dict] = []
    for e in st.entries:
        if isinstance(e, _Branch) and into is not None and (into is e.then or into is e.otherwise):
            continue
        out += [e] if isinstance(e, dict) else [*e.then, *(e.otherwise or [])]
    if into is not None and into is not st.entries:  # a branch still being read
        out += [s for s in into if not any(s is o for o in out)]
    return out


def _agent_steps(st: _State, into: list | None = None) -> list[dict]:
    each = [b for s in _all_steps(st, into) for b in (s["branches"] if s["type"] == "parallel" else [s])]
    return [b for b in each if b["type"] == "agent"]


def _failure(st: _State, text: str, into: list) -> bool:
    """'If the support agent gets stuck, ask a manager.' Returns True if the sentence was handled."""
    t = _clean(text)
    m = R_FAILURE.match(t)
    if not m:
        return False
    got = _failure_action(m["action"])
    said = st.words(t)
    if got is None:
        st.clauses.append(ClauseMatch(text=said, rule=None))
        st.skip(
            t,
            f"Didn't understand what to do when it fails: '{st.words(_clean(m['action']))}' — try 'ask a manager', "
            "'try again once', 'skip it' or 'stop'.",
        )
        return True
    policy, unused = got
    if m["any"]:
        st.on_failure = policy
        st.left_out += [LeftOut(text=words, reason=why) for words, why in unused]
        st.clauses.append(ClauseMatch(text=said, rule="on_failure"))
        return True
    agents = _agent_steps(st, into)
    asked_of = [s for s in _all_steps(st, into) if s["type"] in ("agent", "parallel")]
    if (m["some"] or "").lower().startswith("both"):
        st.clauses.append(ClauseMatch(text=said, rule=None))
        st.skip(t, "What to do is decided as soon as one of them fails. Say 'if one of them fails, …'.")
        return True
    if (m["some"] or m["it"]) and asked_of and asked_of[-1]["type"] == "parallel":
        agents = [asked_of[-1]]
    elif m["some"] and len(agents) > 1:
        st.clauses.append(ClauseMatch(text=said, rule=None))
        st.skip(
            t, "I can't tell which steps this is about. Say 'if the sales agent fails, …' or 'if anything fails, …'."
        )
        return True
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
    st.left_out += [LeftOut(text=words, reason=why) for words, why in unused]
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
    if _failure(st, t, into):
        return
    unless = re.match(r"unless\b", t, re.I) is not None
    if into is not st.entries:
        st.clauses.append(ClauseMatch(text=st.words(t), rule=None))
        st.skip(t, IN_AN_IF)
        return
    body = re.sub(r"^(?:if|unless|when|whenever)\s+", "", t, flags=re.I)
    cond = rest = None
    for m in re.finditer(
        r",\s*(?:then\s+)?|\s+then\s+|:\s*|\s+(?=(?:have|ask|get|send|text|email|wait|stop)\b)", body, re.I
    ):
        if cond := condition(_clean(body[: m.start()]), st.trigger):
            said, rest = body[: m.start()], body[m.end() :]
            break
    if cond is None or rest is None:
        asked = st.words(_clean(re.split(r",|\s+then\s+", body)[0]))
        st.clauses.append(ClauseMatch(text=st.words(t), rule=None))
        st.skip(t, f"Didn't understand the condition '{asked}' — try {CONDITIONS}.")
        return
    branch = _Branch(_branch(st, cond, said), [], unless=unless)
    parts = R_IF_NOT.split(rest, maxsplit=1)
    before = len(st.left_out)
    if unless:
        branch.otherwise = []
        _steps(st, parts[0], branch.otherwise)
        _steps(st, parts[1] if len(parts) > 1 else "", branch.then)
    else:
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
    if isinstance(last, _Branch) and last.unless and not last.then and _clean(body[m.end() :]):
        _steps(st, body[m.end() :], last.then)
    elif isinstance(last, _Branch) and last.otherwise is None and not last.gate and _clean(body[m.end() :]):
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
            if ends := bool(branch) and branch[-1]["type"] == "stop":
                branch = branch[:-1]
            steps += [{**s, "next": "end" if ends else after} if s is branch[-1] else s for s in branch]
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

    for step in _agent_steps(st):
        if said := advice(step["goal"]):
            st.left_out.append(LeftOut(text=said, reason=advice_only(step["goal"])))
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
