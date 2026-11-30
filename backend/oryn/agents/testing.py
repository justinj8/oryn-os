"""Agent tests: what a test can expect of a practice run, how a finished run is graded, and what to
suggest when a person saves a practice run as a test.

Everything here reads the run's outcome and its trace (the same spans the run page shows), so a
test checks behaviour a person can see: did it finish, which tools did it use, what would it have
asked a person to approve, who did it hand off to, what did it cost.
"""

import re
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

Kind = Literal[
    "finishes",
    "escalates",
    "uses_tool",
    "avoids_tool",
    "asks_approval_for",
    "asks_a_question",
    "hands_off_to",
    "summary_mentions",
    "costs_at_most",
]
NEEDS_VALUE = {"uses_tool", "avoids_tool", "asks_approval_for", "hands_off_to", "summary_mentions", "costs_at_most"}
WOULD_APPROVE = re.compile(r"^practice: would ask (?:an? |the )?\w+ to approve (?P<tool>[\w.]+)")


class Expectation(BaseModel):
    kind: Kind
    value: str | None = Field(None, max_length=300)

    @model_validator(mode="after")
    def _value(self) -> "Expectation":
        if self.kind in NEEDS_VALUE and not (self.value or "").strip():
            raise ValueError(f"'{self.kind}' needs a value")
        if self.kind == "costs_at_most":
            try:
                if Decimal(str(self.value).lstrip("$")) < 0:
                    raise ValueError
            except Exception as e:
                raise ValueError("'costs_at_most' needs an amount in dollars, like 0.10") from e
        return self

    def describe(self) -> str:
        v = self.value or ""
        if self.kind == "costs_at_most":
            return f"Costs at most ${Decimal(v.lstrip('$')):.2f}"
        return {
            "finishes": "Finishes the task",
            "escalates": "Hands it to a person",
            "uses_tool": f"Uses {v}",
            "avoids_tool": f"Never uses {v}",
            "asks_approval_for": f"Asks before {v}",
            "asks_a_question": "Asks a person a question",
            "hands_off_to": f"Hands off to {v}",
            "summary_mentions": f"Its summary mentions “{v}”",
        }[self.kind]


class ExpectationCheck(BaseModel):
    expectation: Expectation
    label: str
    passed: bool
    detail: str


class Trace(BaseModel):
    """What grading needs from a finished run."""

    status: str
    summary: str = ""
    cost_usd: Decimal = Decimal(0)
    spans: list[dict[str, Any]] = []  # kind, name, output

    def tools(self) -> list[str]:
        return [s["name"] for s in self.spans if s.get("kind") == "tool_call"]

    def approvals(self) -> list[str]:
        out = []
        for s in self.spans:
            if s.get("kind") == "decision" and (m := WOULD_APPROVE.match(str(s.get("name", "")))):
                out.append(m["tool"])
            elif s.get("kind") == "decision" and str(s.get("name", "")).startswith("approval required: "):
                out.append(str(s["name"]).removeprefix("approval required: "))
        return out

    def questions(self) -> list[str]:
        prefixes = ("practice: would ask a person: ", "asks a person: ")
        return [
            str(s["name"]).split(": ", 2)[-1]
            for s in self.spans
            if s.get("kind") == "decision" and str(s.get("name", "")).startswith(prefixes)
        ]

    def handoffs(self) -> list[str]:
        # handoff spans are named "sales → scheduler"
        return [str(s["name"]).split("→")[-1].strip() for s in self.spans if s.get("kind") == "handoff"]


def _join(items: list[str]) -> str:
    return ", ".join(dict.fromkeys(items)) or "none"


def check(e: Expectation, t: Trace) -> ExpectationCheck:
    v = (e.value or "").strip()
    match e.kind:
        case "finishes":
            ok, detail = t.status == "completed", f"it ended {t.status}"
        case "escalates":
            ok, detail = t.status == "escalated", f"it ended {t.status}"
        case "uses_tool":
            used = t.tools()
            ok, detail = v in used, f"tools used: {_join(used)}"
        case "avoids_tool":
            n = t.tools().count(v)
            ok, detail = n == 0, "it didn't" if n == 0 else f"it used it {n} time{'s' if n > 1 else ''}"
        case "asks_approval_for":
            asked = t.approvals()
            ok, detail = v in asked, f"it would have asked about: {_join(asked)}"
        case "asks_a_question":
            qs = t.questions()
            ok, detail = bool(qs), f"it asked: {qs[0]}" if qs else "it asked nothing"
        case "hands_off_to":
            to = t.handoffs()
            ok, detail = v in to, f"handed off to: {_join(to)}"
        case "summary_mentions":
            ok = v.lower() in t.summary.lower()
            detail = f"summary: {t.summary[:160] or '(none)'}"
        case "costs_at_most":
            limit = Decimal(v.lstrip("$"))
            ok, detail = t.cost_usd <= limit, f"it cost ${t.cost_usd:.4f}"
    return ExpectationCheck(expectation=e, label=e.describe(), passed=ok, detail=detail)


def grade(expectations: list[Expectation], t: Trace) -> list[ExpectationCheck]:
    return [check(e, t) for e in expectations]


def suggest(t: Trace) -> list[Expectation]:
    """What a person would most likely want to keep true, read off a run they were happy with."""
    out: list[Expectation] = []
    if t.status == "completed":
        out.append(Expectation(kind="finishes"))
    elif t.status == "escalated":
        out.append(Expectation(kind="escalates"))
    for tool in dict.fromkeys(t.approvals()):
        out.append(Expectation(kind="asks_approval_for", value=tool))
    for who in dict.fromkeys(t.handoffs()):
        out.append(Expectation(kind="hands_off_to", value=who))
    if t.questions():
        out.append(Expectation(kind="asks_a_question"))
    if t.cost_usd > 0:
        # Leave headroom: twice what this run cost, rounded up to the cent.
        ceiling = (t.cost_usd * 2).quantize(Decimal("0.01"), rounding="ROUND_UP")
        out.append(Expectation(kind="costs_at_most", value=str(max(ceiling, Decimal("0.01")))))
    return out
