"""In-memory fakes for tests."""

import uuid
from decimal import Decimal
from typing import Any


class FakeSpanSink:
    def __init__(self) -> None:
        self.spans: dict[uuid.UUID, dict[str, Any]] = {}

    async def start(self, kind, name, input=None, parent_id=None, agent_id=None) -> uuid.UUID:
        sid = uuid.uuid4()
        self.spans[sid] = {"kind": str(kind), "name": name, "input": input, "parent": parent_id, "open": True}
        return sid

    async def end(self, span_id, output=None, status="ok", usage=None, cost=None, simulated=False) -> None:
        self.spans[span_id].update(open=False, output=output, status=status, cost=cost or Decimal(0))

    def kinds(self) -> list[str]:
        return [s["kind"] for s in self.spans.values()]


def unpaired(messages: list[Any]) -> list[str]:
    """What a real model would refuse in this thread: a tool call without exactly one result right after
    it, or a result with no call before it. Empty when the thread is valid."""
    problems, waiting = [], set()
    for m in messages:
        if m.role == "tool":
            if m.tool_call_id not in waiting:
                problems.append(f"result for {m.tool_call_id} has no open call")
            waiting.discard(m.tool_call_id)
            continue
        problems += [f"call {c} has no result" for c in sorted(waiting)]
        waiting = {c.id for c in m.tool_calls}
    return problems + [f"call {c} has no result" for c in sorted(waiting)]


class PairedLLM:
    """Wraps a scripted model and refuses invalid threads, as a real provider does (the offline one doesn't)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.problems: list[str] = []
        self.seen: list[list[Any]] = []

    async def complete(self, **kw: Any) -> Any:
        self.seen.append(list(kw["messages"]))
        if found := unpaired(kw["messages"]):
            self.problems += found
            raise ValueError(f"400 invalid thread: {found}")
        return await self.inner.complete(**kw)
