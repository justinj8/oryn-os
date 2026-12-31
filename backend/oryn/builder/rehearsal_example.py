"""The example a rehearsal starts from. Pure.

Shaped like the events that start this workflow, with every detail invented: recent events lend only the names of
their fields and what kind of thing goes in them, never what a customer wrote.
"""

import re
from typing import Any, Literal

from pydantic import BaseModel

from oryn.builder.explain import comparison_words
from oryn.services.traffic import TrafficProfile
from oryn.workflows.conditions import Ast as ConditionAst
from oryn.workflows.conditions import Cmp, evaluate, parse, resolve_path
from oryn.workflows.dsl import ConditionStep, NotifyStep, WorkflowDefinition

Kind = Literal["text", "long_text", "number", "yes_no"]
_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
_TRIGGER_VAR = re.compile(r"\{\{\s*trigger\.([A-Za-z0-9_.]+)\s*\}\}")
_LONG = {"body", "message", "description", "notes"}
PERSON = {"name": "Dana Reyes", "email": "dana.reyes@example.com", "phone": "+15550101"}


class ExampleField(BaseModel):
    path: str  # "budget_usd", or "customer.vip" for something inside something else
    label: str
    kind: Kind
    hint: str | None = None


class RehearsalExample(BaseModel):
    example: dict[str, Any]
    fields: list[ExampleField]


def _kind(key: str, value: Any) -> Kind | None:
    if isinstance(value, bool):
        return "yes_no"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "long_text" if key in _LONG else "text"
    return None


def shape_of(payloads: list[dict[str, Any]]) -> dict[str, Kind]:
    """Field name → what kind of thing goes in it. Nothing anybody wrote survives this."""
    out: dict[str, Kind] = {}
    for p in payloads:
        for key, value in p.items():
            kind = _kind(key, value)
            if kind and key not in out and _KEY.fullmatch(key):
                out[key] = kind
    return out


def _usual(event: str, profile: TrafficProfile) -> dict[str, Any]:
    ticket = {"subject": "Help needed", "body": profile.issues[0]}
    person = {k: PERSON[k] for k in ("name", "email")}
    usual: dict[str, dict[str, Any]] = {
        "lead.created": {
            **PERSON,
            "company": "Reyes Co",
            "need": profile.needs[0],
            "budget_usd": 8200,
            "source": "web",
        },
        "ticket.created": {**person, **ticket},
        "email.received": {**person, **ticket},
        "message.received": {"name": PERSON["name"], "phone": PERSON["phone"], "body": profile.issues[0]},
        "call.received": {"name": PERSON["name"], "phone": PERSON["phone"], "need": profile.needs[0]},
    }
    return usual.get(event, {})


def _words(path: str) -> str:
    return path.removesuffix("_usd").replace("_", " ").replace(".", " ").strip()


def _invent(path: str) -> Any:
    last = path.rsplit(".", 1)[-1]
    for ending, value in PERSON.items():
        if last.endswith(ending):
            return value
    return 100 if last.endswith("_usd") else f"Example {_words(last)}"


def _passes(c: Cmp) -> Any:
    """A value that makes a comparison true, so the example has something to show."""
    if c.op is None:
        return True
    if isinstance(c.value, bool) or not isinstance(c.value, int | float):
        return c.value if c.op == "==" else None
    if c.op == ">":
        return round(c.value * 1.2) if c.value >= 5 else c.value + 1
    if c.op == "<":
        return round(c.value * 0.8) if c.value >= 5 else c.value - 1
    return c.value + 1 if c.op == "!=" else c.value


def _put(example: dict[str, Any], path: str, value: Any) -> None:
    *parents, last = path.split(".")
    for p in parents:
        inner = example.get(p)
        if not isinstance(inner, dict):
            inner = example[p] = {}
        example = inner
    example[last] = value


def _leaves(value: dict[str, Any], prefix: str = "") -> list[str]:
    out: list[str] = []
    for k, v in value.items():
        out += _leaves(v, f"{prefix}{k}.") if isinstance(v, dict) else [f"{prefix}{k}"]
    return out


def _label(path: str) -> str:
    words = _words(path)
    return words[:1].upper() + words[1:] + (" ($)" if path.endswith("_usd") else "")


def example_for(d: WorkflowDefinition, shape: dict[str, Kind], profile: TrafficProfile) -> RehearsalExample:
    """``shape`` comes from ``shape_of`` recent events of this kind; their field names are offered, left empty."""
    example = {} if d.trigger.scheduled else _usual(d.trigger.event, profile)
    hints: dict[str, str] = {}
    for key, value in d.trigger.filter.items():
        example[key] = value
        said = {True: "yes", False: "no"}.get(value, value) if isinstance(value, bool) else value
        hints[key] = f"It only starts when this is {said}."
    for step in d.steps:
        if isinstance(step, ConditionStep):
            for c in (c for group in parse(step.if_).any_of for c in group if c.path.startswith("trigger.")):
                path = c.path.removeprefix("trigger.")
                hints.setdefault(path, f"The workflow checks whether {comparison_words(c)}.")
                if path not in d.trigger.filter and not evaluate(ConditionAst(((c,),)), {"trigger": example}):
                    value = _passes(c)
                    if value is not None:
                        _put(example, path, value)
        elif isinstance(step, NotifyStep):
            for path in _TRIGGER_VAR.findall(f"{step.to or ''} {step.message or ''}"):
                hints.setdefault(path, "A message uses this.")
                if resolve_path(example, path) is None:
                    _put(example, path, _invent(path))
    fields = [
        ExampleField(
            path=p,
            label=_label(p),
            kind=_kind(p, resolve_path(example, p)) or shape.get(p) or "text",
            hint=hints.get(p),
        )
        for p in _leaves(example)
    ]
    known = {f.path.split(".")[0] for f in fields}
    more = [] if d.trigger.scheduled else [(k, v) for k, v in shape.items() if k not in known]
    fields += [ExampleField(path=k, label=_label(k), kind=v, hint=hints.get(k)) for k, v in more]
    return RehearsalExample(example=example, fields=fields)
