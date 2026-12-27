"""Puts an audit entry into words, so the log reads as a list of what people did."""

from collections.abc import Callable
from typing import Any

Facts = dict[str, Any]

# What to call something whose name is gone.
_THINGS = {
    "agent": "an agent",
    "agent_test": "a test",
    "api_key": "an API key",
    "approval": "a request",
    "connector": "a connection",
    "member": "someone",
    "schedule": "a schedule",
    "workflow": "a workflow",
}
_FIELDS = {
    "system_prompt": "instructions",
    "tool_globs": "tools",
    "min_role": "minimum role",
    "monthly_budget": "budget",
}


def _role(facts: Facts) -> str:
    role = str(facts.get("role", "member"))
    return f"{'an' if role[0] in 'aeiou' else 'a'} {role}"


def _changed(name: str, after: Facts) -> str:
    fields = [_FIELDS.get(f, f.replace("_", " ")) for f in after]
    if not fields:
        return f"changed {name}"
    listed = fields[0] if len(fields) == 1 else f"{', '.join(fields[:-1])} and {fields[-1]}"
    return f"changed {name}'s {listed}"


def _said(facts: Facts) -> str:
    return f", saying “{facts['comment']}”" if facts.get("comment") else ""


def _decided(n: str, a: Facts, yes: bool) -> str:
    """What a person did with a request: only a yes or no to an action or a step is "approving" it."""
    answer, choice = (_dict(a.get("response")).get(k) for k in ("answer", "choice"))
    if answer:
        did = f"answered “{n}”: “{answer}”"
    elif choice in _CHOSE:
        did = f"{_CHOSE[choice]} after “{n}”"
    elif a.get("kind") == "budget":
        did = f"{'allowed more' if yes else _CHOSE['stop']} after “{n}”"
    elif a.get("kind") == "question":
        did = f"left it to the agent: “{n}”"
    elif yes:
        did = f"approved “{n}”" + (" with changes" if _dict(a.get("response")).get("edited_args") else "")
    else:
        did = f"turned down “{n}”"
    return did + _said(a)


def _dict(v: object) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


_CHOSE = {"retry": "chose to try again", "skip": "chose to skip the step", "stop": "chose to stop the run"}

_WORDS: dict[str, Callable[[str, Facts, Facts], str]] = {
    "agent.created": lambda n, b, a: f"created the agent {n}",
    "agent.updated": lambda n, b, a: _changed(n, a),
    "agent.paused": lambda n, b, a: f"paused {n}" + (f": “{a['reason']}”" if a.get("reason") else ""),
    "agent.resumed": lambda n, b, a: f"resumed {n}",
    "agent.deleted": lambda n, b, a: f"deleted the agent {n}",
    "agent.restored": lambda n, b, a: f"put {n} back to version {a.get('version')}",
    "agent.practiced": lambda n, b, a: f"asked {n} to practice: “{a.get('goal')}”",
    "agent.taught": lambda n, b, a: f"taught {n}: “{a.get('lesson')}”",
    "agent.lesson_changed": lambda n, b, a: f"reworded something {n} was taught: “{a.get('lesson')}”",
    "agent.lesson_removed": lambda n, b, a: f"removed something {n} was taught: “{b.get('lesson')}”",
    "agent_test.created": lambda n, b, a: f"added the test {n}",
    "agent_test.updated": lambda n, b, a: f"changed the test {n}",
    "agent_test.deleted": lambda n, b, a: f"deleted the test {n}",
    "agent_test.ran": lambda n, b, a: f"ran {n}'s tests ({a.get('tests')})",
    "api_key.created": lambda n, b, a: f"created the API key {n}",
    "api_key.revoked": lambda n, b, a: f"revoked the API key {n}",
    "approval.approved": lambda n, b, a: _decided(n, a, True),
    "approval.rejected": lambda n, b, a: _decided(n, a, False),
    "calendar.blocked": lambda n, b, a: f"blocked out time: {a.get('title')}",
    "calendar.unblocked": lambda n, b, a: f"freed up time: {b.get('title')}",
    "connector.updated": lambda n, b, a: f"changed the settings of {n}",
    "customer.replied": lambda n, b, a: f"replied to a customer: “{a.get('text')}”",
    "customer.handed_back": lambda n, b, a: f"handed a customer back to the agent{_said(a)}",
    "customer.closed": lambda n, b, a: f"finished with a customer who was waiting{_said(a)}",
    "invite.created": lambda n, b, a: f"invited {a.get('email')} as {_role(a)}",
    "invite.revoked": lambda n, b, a: f"withdrew the invite for {b.get('email')}",
    "mcp.tool_used": lambda n, b, a: f"used the tool {a.get('tool')}",
    "mcp.action_requested": lambda n, b, a: f"asked to use the tool {a.get('tool')}",
    "member.created": lambda n, b, a: f"added {n} as {_role(a)}",
    "member.joined": lambda n, b, a: f"joined as {_role(a)}",
    "member.removed": lambda n, b, a: f"removed {n}",
    "member.role_changed": lambda n, b, a: f"changed {n} from {b.get('role')} to {a.get('role')}",
    "memory.deleted": lambda n, b, a: f"deleted a memory: “{b['content']}”" if b.get("content") else "deleted a memory",
    "password.changed": lambda n, b, a: "changed their password",
    "run.cancel_requested": lambda n, b, a: f"cancelled the run {n}",
    "run.rerun": lambda n, b, a: f"ran {n} again",
    "schedule.created": lambda n, b, a: f"created the schedule {n}",
    "schedule.updated": lambda n, b, a: _changed(n, a),
    "schedule.paused": lambda n, b, a: f"paused the schedule {n}",
    "schedule.resumed": lambda n, b, a: f"resumed the schedule {n}",
    "schedule.deleted": lambda n, b, a: f"deleted the schedule {n}",
    "schedule.run_now": lambda n, b, a: f"ran {n} straight away",
    "schedule.skipped": lambda n, b, a: f"skipped one run of {n}",
    "schedule.unskipped": lambda n, b, a: f"put back a skipped run of {n}",
    "workflow.created": lambda n, b, a: f"created the workflow {n}",
    "workflow.versioned": lambda n, b, a: f"saved version {a.get('version')} of {n}",
    "workflow.rolled_back": lambda n, b, a: f"put {n} back to version {a.get('restored')}",
    "workflow.rehearsed": lambda n, b, a: f"rehearsed the workflow {n}",
    "workflow.archived": lambda n, b, a: f"archived the workflow {n}",
    "workflow.restored": lambda n, b, a: f"brought back the workflow {n}",
    "workflow.toggled": lambda n, b, a: f"turned {'on' if a.get('enabled') else 'off'} {n}",
}


def describe(action: str, name: str | None, before: Facts | None, after: Facts | None) -> str:
    """Completes "<somebody> …". ``name`` is what the thing is called now, if it still exists."""
    before, after = before or {}, after or {}
    name = name or before.get("name") or after.get("name")
    thing = action.partition(".")[0]
    if words := _WORDS.get(action):
        return words(name or _THINGS.get(thing, "it"), before, after)
    plain = action.replace(".", " ").replace("_", " ")
    return f"{plain}: {name}" if name else plain
