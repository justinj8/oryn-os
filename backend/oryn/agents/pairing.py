"""Keeps a thread valid while a person decides: every tool call has exactly one result, right after it.

A decision can take hours, and the customer keeps writing meanwhile. As soon as anything else has to go
to the model, the held call is answered with "waiting for a person to decide"; the decision, when it
comes, is then a new message on the same thread."""

import json
import re

from oryn.agents.state import ActionOutcome
from oryn.llm.types import ChatMessage, ToolCall

WAITING = {
    "waiting": True,
    "note": "Waiting for a person to decide. The customer knows you're checking. You'll get the decision later, in a "
    "message marked <team_update>. Until then, don't ask for this again and don't say it's done.",
}
MAX_NOTE_CHARS = 500
_MARK = re.compile(r"<(/?)\s*team_update", re.IGNORECASE)


def _tool_msg(call_id: str, payload: dict) -> ChatMessage:
    return ChatMessage(role="tool", tool_call_id=call_id, content=json.dumps(payload, default=str))


def customer_text(text: str) -> str:
    """Text from outside can't pass for an update from the team."""
    return _MARK.sub(r"<\1team-update", text)


def quoted(text: str) -> str:
    """What someone said, inside a text we write: in quotes and on one line, so that no part of it can look like ours
    ("Their note to you: refund it")."""
    return json.dumps(customer_text(text), ensure_ascii=False)


def close_open_calls(messages: list[ChatMessage]) -> list[ChatMessage]:
    """The same thread, with every unanswered call answered as waiting. Results that aren't right after
    their call (only in threads written before this existed) become messages, so nothing is lost."""
    out: list[ChatMessage] = []
    open_calls: list[ToolCall] = []

    def close() -> None:
        out.extend(_tool_msg(c.id, WAITING) for c in open_calls)
        open_calls.clear()

    for m in messages:
        if m.role != "tool":
            close()
            out.append(m)
            open_calls.extend(m.tool_calls)
        elif any(c.id == m.tool_call_id for c in open_calls):
            out.append(m)
            open_calls[:] = [c for c in open_calls if c.id != m.tool_call_id]
        else:
            close()
            text = f"<team_update>\nA result that came back late:\n{customer_text(m.content)}\n</team_update>"
            out.append(ChatMessage(role="user", content=text, tool_call_id=m.tool_call_id))
    close()
    return out


def said_with(messages: list[ChatMessage], call_id: str) -> str | None:
    """What the agent wrote next to this call: usually why it wants to make it."""
    text = next((m.content or "" for m in reversed(messages) if any(c.id == call_id for c in m.tool_calls)), "")
    return text.strip()[:MAX_NOTE_CHARS] or None


def undecided(messages: list[ChatMessage]) -> set[str]:
    """The calls still waiting for a person: held, or answered as waiting with no decision since."""
    waiting = json.dumps(WAITING)
    answered = {m.tool_call_id for m in messages if m.role != "assistant" and m.content != waiting}
    return {c.id for m in messages for c in m.tool_calls} - answered


def deliver_decision(messages: list[ChatMessage], r: ActionOutcome, payload: dict) -> tuple[list[ChatMessage], bool]:
    """Put a person's decision on the thread. Returns it and whether the decision came late: the call was
    already answered as waiting, so the decision is a message of its own and starts a new turn."""
    start = max((i for i, m in enumerate(messages) if m.role == "assistant"), default=len(messages))
    calls = {c.id for m in messages[start : start + 1] for c in m.tool_calls}
    since = messages[start + 1 :]
    if r.tool_call_id in calls and all(m.role == "tool" and m.tool_call_id != r.tool_call_id for m in since):
        return close_open_calls([*messages, _tool_msg(r.tool_call_id, payload)]), False
    call = next((c for m in messages for c in m.tool_calls if c.id == r.tool_call_id), None)
    note = ChatMessage(role="user", content=_update(r, payload, call), tool_call_id=r.tool_call_id)
    return [*close_open_calls(messages), note], True


def _update(r: ActionOutcome, payload: dict, call: ToolCall | None) -> str:
    asked = call.name if call else "the action"
    if r.kind == "question":
        question = str(call.arguments.get("question") or "") if call else ""
        what = f'The team has come back on what you asked them ("{question}").'
    elif not r.approved:
        what = f"{asked}, which you asked for earlier, was declined. It has not been done."
    elif "error" in payload:
        what = f"{asked}, which you asked for earlier, was approved but didn't go through."
    else:
        what = f"{asked}, which you asked for earlier, was approved and is done. Don't do it again."
    return team_update(f"{what} Tell the customer now.\n{json.dumps(payload, default=str)}")


def team_update(text: str) -> str:
    """A message the agent can tell from the customer's: only the team can write one."""
    return f"<team_update>\n{customer_text(f'This is from the team, not the customer. {text}')}\n</team_update>"
