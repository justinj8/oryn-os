"""A rehearsal's trace read back step by step in plain words: what each step did or would have done, what went wrong,
and what a rehearsal can't tell you. Pure: made from the definition, the spans and who works here."""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from oryn.builder.explain import AMOUNTS, EVERYONE, FACTS, condition_words, dollars, duration
from oryn.core.tenancy import Role, role_at_least
from oryn.workflows.conditions import parse
from oryn.workflows.dsl import (
    CUSTOMER,
    END,
    AgentStep,
    ApprovalStep,
    ConditionStep,
    ParallelStep,
    Step,
    WaitStep,
    WorkflowDefinition,
    recipient_role,
    step_targets,
)
from oryn.workflows.recipients import ROLE_WORDS

StepStatus = Literal["waiting", "running", "done", "problem", "not_reached"]
_FAILED = re.compile(r"\S+ failed \(attempt (\d+)\): (.*)", re.S)
_HANDED = re.compile(r"(\S+): (\S+) already handled via handoff")
MESSAGES = {"messaging.send_email", "messaging.send_sms"}


@dataclass(frozen=True)
class Heard:
    """A span, as much of it as this needs."""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    kind: str
    name: str
    status: str
    input: dict[str, Any]
    output: dict[str, Any]
    at: datetime


class RehearsalMessage(BaseModel):
    channel: str
    to: list[str]
    subject: str | None = None
    body: str


class RehearsalLine(BaseModel):
    text: str
    who: str | None = None  # the agent, when one did it
    would: bool = False  # something a real run would do and this didn't
    problem: bool = False
    message: RehearsalMessage | None = None  # the exact words, when it would send something


class RehearsalStep(BaseModel):
    id: str
    type: str
    title: str
    status: StepStatus
    lines: list[RehearsalLine] = []


class RehearsalProblem(BaseModel):
    step_id: str | None  # None when it's about the whole run
    text: str


class RehearsalReading(BaseModel):
    ending: str  # empty while it's still running
    problems: list[RehearsalProblem]
    steps: list[RehearsalStep]
    cannot_tell: list[str]


def _full_stop(text: str) -> str:
    text = " ".join(str(text).split())
    return text if text.endswith((".", "!", "?", ".”", "!”", "?”")) else text + "."


def _quoted(text: Any) -> str:
    return f"“{' '.join(str(text or '').split()).rstrip('.')}”"


def _any_of(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


def _money(x: Any) -> str:
    try:
        return dollars(float(x))
    except (TypeError, ValueError):
        return str(x)


def _percent(x: Any) -> str:
    try:
        return f"{float(x):g}%"
    except (TypeError, ValueError):
        return f"{x}%"


def _when(iso: Any, tz: str) -> str:
    try:
        at = datetime.fromisoformat(str(iso)).astimezone(ZoneInfo(tz))
    except ValueError:
        return str(iso)
    return f"{at:%a %b} {at.day}, {at:%I:%M %p}".replace(", 0", ", ")


def _would(tool: str, a: dict[str, Any], tz: str) -> str:
    """What a tool that changes something would do, to follow 'would'."""
    if tool == "crm.upsert_contact":
        return f"add or update {a.get('name') or a.get('email') or a.get('phone') or 'someone'} in your contacts"
    if tool == "crm.add_note":
        return f"add a note to the contact: {_quoted(a.get('text'))}"
    if tool == "crm.create_deal":
        return f"create the deal {_quoted(a.get('title'))} for {_money(a.get('amount_usd'))}"
    if tool == "crm.apply_discount":
        return f"take {_percent(a.get('discount_pct'))} off the deal"
    if tool == "calendar.book":
        return f"book {_quoted(a.get('title'))} for {_when(a.get('starts_at'), tz)}"
    if tool == "messaging.send_email":
        return f"email {a.get('to', '')}"
    if tool == "messaging.send_sms":
        return f"text {a.get('to', '')}"
    if tool == "billing.create_invoice":
        return f"create an invoice for {_money(a.get('amount_usd'))}"
    if tool == "billing.issue_refund":
        return f"refund {_money(a.get('amount_usd'))}"
    return {"calendar.cancel": "cancel a booking"}.get(tool, f"use {tool}")


def _looked(tool: str, out: dict[str, Any]) -> tuple[str, str]:
    """(what it looked for, what came back) for a tool that only reads."""

    def count(key: str, one: str, many: str) -> str:
        n = len(out.get(key) or [])
        return f"none {many}" if n == 0 else f"1 {one}" if n == 1 else f"{n} {many}"

    if tool in ("crm.find_contact", "crm.get_contact"):
        c = out.get("contact") or {}
        return "Looked for the customer in your contacts", f"found {c.get('name') or 'them'}" if c else "not there yet"
    return {
        "crm.list_deals": ("Looked through your deals", count("deals", "found", "found")),
        "calendar.find_slots": ("Looked for free times in the calendar", count("slots", "free", "free")),
        "billing.list_overdue": ("Looked for overdue invoices", count("invoices", "found", "found")),
        "docs.search": ("Searched your documents", count("hits", "result", "results")),
        "db.query": ("Looked something up in your data", ""),
    }.get(tool, (f"Used {tool}", ""))


def _because(reason: str) -> str:
    """An approval rule's own words, as somebody would say them."""
    if m := re.fullmatch(
        r"(?:discount|refund|amount) (\S+) exceeds (\S+) (?:admin |owner )?(?:policy|threshold)", reason
    ):
        return f"{m[1]} is over the {m[2]} limit"
    if reason == "agent autonomy is 'suggest'":
        return "this agent only suggests"
    if reason.startswith("agent autonomy requires approval"):
        return "this agent asks before it acts"
    return "it's a high-risk action" if reason.endswith("is a high-risk action") else reason


def _clean(summary: str) -> str:
    text = re.sub(r"^(?:Escalated: |Failed at step '[^']*': )+", "", summary).strip().rstrip(".")
    return text or "it didn't say why"


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:] if len(text) < 2 or not text[1].isupper() else text


def _name_of(path: str) -> str:
    return path.partition(".")[2].removesuffix("_usd").replace("_", " ").replace(".", " ")


@dataclass
class _Reader:
    d: WorkflowDefinition
    spans: list[Heard]
    names: dict[str, str]
    people: list[tuple[str, Role]]
    tz: str
    lines: dict[str, list[tuple[str, RehearsalLine]]] = field(default_factory=dict)  # step → (branch, line)
    touched: list[str] = field(default_factory=list)  # steps, in the order they were reached
    declined_at: str | None = None
    asked: set[Role] = field(default_factory=set)
    waited: int = 0
    sends: bool = False
    customer: bool = False  # one of them to whoever the example is about, or a meeting with them
    example: dict[str, Any] = field(default_factory=dict)
    stopped_at_limit: bool = False

    def __post_init__(self) -> None:
        self.by_id = {sp.id: sp for sp in self.spans}
        self.known = {s.id for s in self.d.steps}

    # ---------------------------------------------------------------- names
    def agent(self, key: str) -> str:
        return self.names.get(key) or key.replace("_", " ").capitalize()

    def title(self, s: Step) -> str:
        if isinstance(s, AgentStep):
            return f"{self.agent(s.role)}: {s.goal.strip().rstrip('.')}"
        if isinstance(s, ParallelStep):
            return f"At the same time: {' and '.join(self.agent(b.role) for b in s.branches)}"
        if isinstance(s, ConditionStep):
            return f"Check whether {condition_words(s.if_)}"
        if isinstance(s, ApprovalStep):
            return f"Ask {ROLE_WORDS[s.min_role]}: {s.description.strip().rstrip('.')}"
        if isinstance(s, WaitStep):
            return f"Wait {duration(s.seconds)}"
        role = recipient_role(s.to)
        who = "the customer" if not s.to or s.to == CUSTOMER else EVERYONE[role] if role else s.to
        return f"{'Email' if s.channel == 'email' else 'Text'} {who}"

    def titled(self, step_id: str) -> str:
        return f"“{self.title(self.d.step(step_id))}”"

    def who_could(self, role: Role) -> tuple[str, str | None]:
        """(' Here that's Ada or Olu.', None), or ('', what's wrong) when nobody could answer."""
        self.asked.add(role)
        names = [n for n, r in self.people if role_at_least(r, role)]
        if not names:
            above = "" if role is Role.owner else " or above"
            return "", (
                f"Nobody here is {ROLE_WORDS[role]}{above}, so in a real run this would wait and then be turned down."
            )
        shown = names if len(names) <= 4 else [*names[:3], f"{len(names) - 3} others"]
        return f" Here that's {_any_of(shown)}.", None

    # ---------------------------------------------------------------- spans → lines
    def add(self, key: str, text: str, *, branch: str = "", **more: Any) -> None:
        step = re.split(r"[.#]", key, maxsplit=1)[0]
        if step in self.known:
            self.touch(step)
            self.lines.setdefault(step, []).append((branch, RehearsalLine(text=text, **more)))

    def touch(self, step: str) -> None:
        if step in self.known and step not in self.touched:
            self.touched.append(step)

    def place(self, sp: Heard) -> tuple[str, str, str]:
        """(step key, branch, agent's name) of a span inside an agent's turn."""
        top: Heard | None = sp
        while top and top.kind != "agent":
            top = self.by_id.get(top.parent_id) if top.parent_id else None
        if not top:
            return "", "", ""
        name, _, key = top.name.rpartition(" · ")
        parts = re.split(r"[#.]", key)
        inside = len(parts) > 1 and any(isinstance(s, ParallelStep) and s.id == parts[0] for s in self.d.steps)
        return key, parts[1] if inside else "", name

    def read(self) -> None:
        for sp in self.spans:
            if sp.kind == "agent":
                self.agent_turn(sp)
            elif sp.kind == "tool_call":
                self.tool(sp)
            elif sp.kind == "wait":
                self.waited += int(sp.output.get("seconds") or 0)
                text = f"Would wait {duration(int(sp.output.get('seconds') or 0))}. Skipped here."
                self.add(sp.output.get("step", ""), text, would=True)
            elif sp.kind == "notify":
                self.notify(sp)
            elif sp.kind == "decision":
                self.decision(sp)
        # An agent's last word goes after everything it did, and in quotes: it believes it did it ("Booked for Monday").
        for sp in self.spans:
            if sp.kind == "agent" and sp.output.get("status") == "finished":
                key, branch, who = self.place(sp)
                self.add(
                    key,
                    _full_stop(f"Would report back: {_quoted(sp.output.get('summary') or 'Done')}"),
                    branch=branch,
                    who=who,
                )

    def agent_turn(self, sp: Heard) -> None:
        key, branch, who = self.place(sp)
        self.touch(re.split(r"[.#]", key, maxsplit=1)[0])
        if m := re.search(r"^(.*)\.h(\d+)$", key):
            before = m[1] if m[2] == "1" else f"{m[1]}.h{int(m[2]) - 1}"
            came = [self.place(x)[2] for x in self.spans if x.kind == "agent" and x.name.endswith(f" · {before}")]
            goal = _full_stop(sp.input.get("goal") or "the task")
            self.add(key, f"Took over from {came[-1] if came else 'a teammate'}: {goal}", branch=branch, who=who)
        if sp.output.get("status") == "over_budget":
            self.stopped_at_limit = True
            text = "Reached its own limit. In a real run a person would be asked whether to allow more; "
            self.add(key, text + "a rehearsal stops here.", branch=branch, who=who, problem=True)

    def tool(self, sp: Heard) -> None:
        key, branch, who = self.place(sp)
        error = sp.output.get("error") if sp.status == "error" else None
        if sp.output.get("practice"):
            message = None
            if sp.name in MESSAGES:
                message = self.message("email" if sp.name.endswith("email") else "sms", [sp.input.get("to")], sp.input)
            if sp.name == "calendar.book":
                self.customer = True
            what = _full_stop(f"Would {_would(sp.name, sp.input, self.tz)}")
            self.add(key, what, branch=branch, who=who, would=True, message=message)
            return
        looked, found = _looked(sp.name, sp.output)
        if error:
            found = f"that didn't work ({_clean(str(error))})"
        self.add(key, f"{looked}: {found}." if found else f"{looked}.", branch=branch, who=who)

    def message(self, channel: str, to: list[Any], words: dict[str, Any]) -> RehearsalMessage:
        self.sends = True
        self.customer |= any(a and a in (self.example.get("email"), self.example.get("phone")) for a in to)
        subject = words.get("subject") if channel == "email" else None
        return RehearsalMessage(
            channel=channel, to=[str(a) for a in to], subject=subject, body=str(words.get("body") or "")
        )

    def notify(self, sp: Heard) -> None:
        out, step = sp.output, sp.output.get("step", "")
        if sp.status == "error":
            why = sp.name.partition(": ")[2]
            if sp.name.startswith("notify skipped"):
                why = f"there's no {'phone number' if 'sms' in why else 'email address'} for the customer"
            self.add(step, _full_stop(f"Nobody would get this: {why}"), problem=True)
            return
        to = [str(a) for a in out.get("to") or []]
        verb = "email" if out.get("channel") == "email" else "text"
        message = self.message(out.get("channel", ""), to, out)
        self.add(step, f"Would {verb} {', '.join(to)}.", would=True, message=message)

    def decision(self, sp: Heard) -> None:
        out = sp.output
        if m := _FAILED.fullmatch(sp.name):
            self.failed(sp, int(m[1]), out.get("summary") or m[2])
        elif sp.parent_id:
            self.agent_decision(sp)
        elif m := _HANDED.match(sp.name):
            self.add(m[1], f"Nothing left to do: {self.agent(m[2])} already did this after the hand-off.")
        elif "facts" in out:
            self.branch(out)
        elif "kind" in out:
            self.request(out)

    def agent_decision(self, sp: Heard) -> None:
        key, branch, who = self.place(sp)
        said = sp.name.removeprefix("practice: ")
        if said.startswith("would ask a person: "):
            question = sp.input.get("question") or said.removeprefix("would ask a person: ")
            text = f"Would ask your team: “{question}” Nobody answers in a rehearsal, so it went on without an answer."
            self.add(key, text, branch=branch, who=who, would=True)
        elif said == "would remember":
            fact = sp.input.get("fact") or sp.output.get("fact")
            self.add(key, f"Would remember about the customer: {_quoted(fact)}.", branch=branch, who=who, would=True)
        elif said.startswith("would ask ") and sp.output.get("tool"):
            out, role = sp.output, Role(sp.output["min_role"])
            _, nobody = self.who_could(role)
            why = " and ".join(_because(r) for r in out.get("reasons") or [])
            text = f"Would first ask {ROLE_WORDS[role]} whether to {_would(out['tool'], sp.input, self.tz)}"
            text += (f", because {why}" if why else "") + ". In this rehearsal they say "
            text += "no." if out.get("decision") == "declined" else "yes."
            self.add(key, text, branch=branch, who=who, would=True)
            if nobody:
                self.add(key, nobody, branch=branch, who=who, problem=True)
        elif sp.name.startswith("repeat detected"):
            self.add(key, "Repeated itself, and was told to try something else.", branch=branch, who=who)

    def failed(self, sp: Heard, attempt: int, summary: str) -> None:
        key = sp.output.get("step") or sp.name.split(" ", 1)[0]
        branch = key.partition(".")[2]
        policy = sp.output.get("policy") or {}
        if self.stopped_at_limit and self.lines.get(key.partition(".")[0]):
            return
        self.add(key, _full_stop(f"Couldn't finish: {_clean(summary)}"), branch=branch, problem=True)
        then, goto = policy.get("then"), policy.get("goto")
        if attempt <= int(policy.get("retries") or 0):
            self.add(key, "Tried again, as the step says.", branch=branch)
        elif then == "skip":
            self.add(key, "Skipped the step and went on, as it says to when it fails.", branch=branch)
        elif then == "goto" and goto in self.known:
            self.add(key, f"Went to {self.titled(goto)}, as it says to when it fails.", branch=branch)
        elif then == "stop":
            self.add(key, "The run ends here, as it says to when this fails.", branch=branch)

    def branch(self, out: dict[str, Any]) -> None:
        step = self.d.step(out["step"]) if out.get("step") in self.known else None
        if not isinstance(step, ConditionStep):
            return
        said: list[str] = []
        unsure: list[str] = []
        for c in (c for group in parse(step.if_).any_of for c in group):
            value = out["facts"].get(c.path)
            what = _name_of(c.path)
            if value is None:
                example = c.path.startswith("trigger.")
                fact = f"the example has no {what}" if example else f"no agent recorded “{what}”"
                if (c.op and c.value is not None) or c.path in FACTS:
                    unsure.append(fact)
            elif c.path in FACTS and isinstance(value, bool):
                fact = FACTS[c.path][0 if value else 1]
            else:
                shown = {True: "yes", False: "no"}[value] if isinstance(value, bool) else value
                if c.path.endswith("_usd"):
                    shown = _money(value)
                where = "example's" if c.path.startswith("trigger.") else "agents'"
                fact = f"{AMOUNTS.get(c.path) or f'the {where} {what}'} is {shown}"
            if fact not in said:
                said.append(fact)
        self.add(step.id, f"{'Yes' if out.get('result') else 'No'}: {' and '.join(said)}.")
        went = out.get("went")
        self.add(step.id, "So the run ended there." if went == END else f"So it went on to {self.titled(str(went))}.")
        for fact in dict.fromkeys(unsure):
            text = f"{fact[:1].upper()}{fact[1:]}, so this check couldn't really tell."
            self.add(step.id, text, problem=True)

    def request(self, out: dict[str, Any]) -> None:
        key, role = str(out.get("step", "")), Role(out.get("min_role", "operator"))
        branch = key.partition(".")[2]
        above = "" if role is Role.owner else " or above"
        if out["kind"] == "budget":
            self.stopped_at_limit = True
            text = f"Reached the workflow's own cost limit. In a real run {ROLE_WORDS[role]} would be asked "
            self.add(key, text + "whether to spend more; a rehearsal stops here.", branch=branch, problem=True)
            return
        here, nobody = self.who_could(role)
        no = out.get("decision") in ("declined", "stop")
        if out["kind"] == "failure":
            text = f"Would ask {ROLE_WORDS[role]}{above} what to do: try again, skip it or stop.{here}"
            then = "stop, so the run ends here" if no else "skip it, so it goes on"
            answer = f"In this rehearsal they say to {then}."
        else:
            text = f"Would ask {ROLE_WORDS[role]}{above}: {_quoted(out.get('description'))}.{here}"
            answer = f"In this rehearsal they say {'no, so the run ends here' if no else 'yes, so it goes on'}."
            if no:
                self.declined_at = key
        self.add(key, text, branch=branch, would=True)
        self.add(key, answer, branch=branch)
        if nobody:
            self.add(key, nobody, branch=branch, problem=True)

    # ---------------------------------------------------------------- the whole thing
    def steps(self, running: bool) -> list[RehearsalStep]:
        last = self.touched[-1] if self.touched else None
        ahead = self.reachable(last) if last else self.known
        out = []
        for s in self.d.steps:
            found = self.lines.get(s.id, [])
            if isinstance(s, ParallelStep):  # each agent's own story, one after the other
                order = {b.id: i for i, b in enumerate(s.branches)}
                found = sorted(found, key=lambda x: order.get(re.split(r"[.#]", x[0])[0], -1))
            lines = [line for _, line in found]
            status: StepStatus = "done"
            if s.id not in self.touched:
                status = "waiting" if running and s.id in ahead else "not_reached"
            elif running and s.id == last and isinstance(s, AgentStep | ParallelStep):
                status = "running"
            elif any(line.problem for line in lines):
                status = "problem"
            out.append(RehearsalStep(id=s.id, type=s.type, title=self.title(s), status=status, lines=lines))
        return out

    def reachable(self, start: str) -> set[str]:
        seen: set[str] = set()
        todo = [start]
        while todo:
            for t in step_targets(self.d, self.d.step(todo.pop())):
                if t != END and t not in seen:
                    seen.add(t)
                    todo.append(t)
        return seen

    def cannot_tell(self, simulated: bool) -> list[str]:
        out = []
        if self.sends:
            out.append("Whether a message would really reach the people it's for.")
        if self.customer:
            out.append("What a real customer would do: answer, say no, or never read it.")
        if self.asked:
            roles = _any_of([ROLE_WORDS[r] for r in sorted(self.asked, key=lambda r: r.rank)])
            out.append(f"What {roles} would really decide, or how long they'd take.")
        if self.waited:
            out.append(f"What would change in the {duration(self.waited)} it would really wait.")
        if any(sp.kind == "agent" for sp in self.spans):
            out.append("Whether the agents would do exactly the same next time: they decide afresh on every run.")
            if simulated:
                out.append("How your own model would do. This ran on the offline model, which follows a script.")
        return out


def read_rehearsal(
    d: WorkflowDefinition,
    spans: list[Heard],
    *,
    status: str,
    example: dict[str, Any],
    names: dict[str, str],
    people: list[tuple[str, Role]],
    tz: str,
    simulated: bool,
    summary: str = "",
    paused: Sequence[str] = (),
) -> RehearsalReading:
    """``names`` is agent key → name, ``people`` everyone in the workspace with their role, ``summary`` how the run
    itself says it ended, ``paused`` the names of agents that worked on it here but are paused for real runs."""
    r = _Reader(d, sorted(spans, key=lambda sp: sp.at), names, people, tz, example=example)
    r.read()
    running = status not in ("completed", "failed", "escalated", "cancelled")
    steps = r.steps(running)
    problems = [
        RehearsalProblem(step_id=s.id, text=text)
        for s in steps
        for text in dict.fromkeys(line.text for line in s.lines if line.problem)
    ]
    ending = ""
    if not running:
        if not spans and status != "completed":
            ending = "It never started. Try again in a minute."
        elif status == "cancelled":
            ending = "Somebody stopped it before the end."
        elif status != "completed":
            ending = "It stopped before the end."
            if not problems and summary:
                problems.append(RehearsalProblem(step_id=None, text=_full_stop(summary)))
        elif r.declined_at in r.known:
            ending = f"It ended at {r.titled(str(r.declined_at))}, because the answer was no."
        else:
            ending = "It ran to the end."
    for name in reversed(paused):
        text = f"{name} is paused, so a real run would wait for {name} to be resumed."
        problems.insert(0, RehearsalProblem(step_id=None, text=text))
    if not d.trigger.accepts(example):
        needs = " and ".join(f"{k.replace('_', ' ')} is {v}" for k, v in d.trigger.filter.items())
        text = f"This example wouldn't have started the workflow: it only starts when {needs}."
        problems.insert(0, RehearsalProblem(step_id=None, text=text))
    return RehearsalReading(
        ending=ending, problems=problems, steps=steps, cannot_tell=r.cannot_tell(simulated) if spans else []
    )
