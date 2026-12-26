"""What changed between two workflow versions, in terms a person reviewing it would use."""

from typing import Any, Literal

from pydantic import BaseModel

from oryn.scheduling.cadence import describe
from oryn.workflows.dsl import WorkflowDefinition

LABELS = {"trigger.event": "Starts on", "trigger.cadence": "Runs"}


class Change(BaseModel):
    kind: Literal["added", "removed", "changed", "moved"]
    path: str
    summary: str
    before: Any = None
    after: Any = None


def _normalized(defn: dict[str, Any]) -> dict[str, Any]:
    """Parse and re-dump so defaults and aliases compare equal however a version was stored."""
    d = WorkflowDefinition.model_validate(defn)
    out = d.model_dump(mode="json", by_alias=True)
    if d.trigger.runs_on is not None:  # days and times read better than the fields that hold them
        out["trigger"]["cadence"] = describe(d.trigger.runs_on)
    return out


def _flatten(value: Any, prefix: str) -> dict[str, Any]:
    if isinstance(value, dict) and value and prefix.count(".") < 2:
        out: dict[str, Any] = {}
        for k, v in value.items():
            out |= _flatten(v, f"{prefix}.{k}")
        return out
    return {prefix: value}


def _show(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return f"{v:g}"
    if isinstance(v, dict):
        return ", ".join(f"{k}: {_show(x)}" for k, x in v.items() if x not in (None, 0, [], {}))
    return "none" if v is None else str(v)


def _compare(before: dict[str, Any], after: dict[str, Any], label: str) -> list[Change]:
    out = []
    for path in [*before, *(p for p in after if p not in before)]:
        b, a = before.get(path), after.get(path)
        if b != a:
            out.append(
                Change(
                    kind="changed",
                    path=path,
                    before=b,
                    after=a,
                    summary=f"{label}{LABELS.get(path) or path.split('.', 1)[-1]}: {_show(b)} → {_show(a)}",
                )
            )
    return out


def diff_definitions(before: dict[str, Any], after: dict[str, Any]) -> list[Change]:
    old, new = _normalized(before), _normalized(after)
    changes: list[Change] = []
    for field in ("name", "trigger"):
        changes += _compare(_flatten(old[field], field), _flatten(new[field], field), "")
    old_steps = {s["id"]: s for s in old["steps"]}
    new_steps = {s["id"]: s for s in new["steps"]}
    old_order = [sid for sid in old_steps if sid in new_steps]
    new_order = [sid for sid in new_steps if sid in old_steps]
    for sid, s in old_steps.items():
        if sid not in new_steps:
            changes.append(
                Change(kind="removed", path=f"steps.{sid}", before=s, summary=f"Removed step '{sid}' ({s['type']})")
            )
    for sid, s in new_steps.items():
        if sid not in old_steps:
            changes.append(
                Change(kind="added", path=f"steps.{sid}", after=s, summary=f"Added step '{sid}' ({s['type']})")
            )
            continue
        b, a = old_steps[sid], new_steps[sid]
        for key in [*b, *(k for k in a if k not in b)]:
            if key != "id" and b.get(key) != a.get(key):
                changes.append(
                    Change(
                        kind="changed",
                        path=f"steps.{sid}.{key}",
                        before=b.get(key),
                        after=a.get(key),
                        summary=f"Step '{sid}': {key} {_show(b.get(key))} → {_show(a.get(key))}",
                    )
                )
        was, now = old_order.index(sid) + 1, new_order.index(sid) + 1
        if was != now:
            changes.append(
                Change(
                    kind="moved",
                    path=f"steps.{sid}",
                    before=was,
                    after=now,
                    summary=f"Step '{sid}' moved from position {was} to {now}",
                )
            )
    changes += _compare(_flatten(old["policies"], "policies"), _flatten(new["policies"], "policies"), "Policy ")
    return changes
