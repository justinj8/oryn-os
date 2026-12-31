"""Late decisions, for the offline scripts. They read a thread from its latest user message, so an update
from the team (see ``oryn/agents/pairing.py``) would look like a new request and be asked for again."""

from oryn.llm.types import ChatMessage


def as_if_on_time(messages: list[ChatMessage]) -> list[ChatMessage]:
    """The thread as it would read had each decision come straight back to the call that needed it."""
    out = messages
    for update in [m for m in messages if m.role == "user" and m.tool_call_id]:
        i = next(n for n, m in enumerate(out) if m is update)
        call = next((n for n, m in enumerate(out) if m.role == "tool" and m.tool_call_id == update.tool_call_id), None)
        if call is None:
            out = [*out[:i], *out[i + 1 :]]
            continue
        result = update.content.splitlines()[-2]  # the line inside the closing tag is the result, as JSON
        newest = not any(m.role == "user" for m in out[i + 1 :])
        between = [] if newest else out[call + 1 : i]  # newest: pick up where the call left off
        out = [
            *out[:call],
            ChatMessage(role="tool", tool_call_id=update.tool_call_id, content=result),
            *between,
            *out[i + 1 :],
        ]
    return out
