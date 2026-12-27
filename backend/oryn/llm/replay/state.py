import json
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from oryn.llm.types import ChatMessage, ReplayContext, ToolCall

# How often a tool may fail in a turn before the agent gives up (2 unless listed). Losing a slot to
# someone else isn't a fault: there are other times to offer.
TRIES = {"calendar.book": 3}


def from_the_team(m: ChatMessage) -> bool:
    return m.role == "user" and m.content.startswith("<team_update>")


@dataclass
class Call:
    call: ToolCall
    result: dict[str, Any] | None

    @property
    def name(self) -> str:
        return self.call.name

    @property
    def ok(self) -> bool:
        return self.result is not None and "error" not in self.result


@dataclass
class ReplayMove:
    tool: str
    args: dict[str, Any]


@dataclass
class ReplayState:
    ctx: ReplayContext
    messages: list[ChatMessage]
    tools: set[str]
    rng: random.Random
    calls: list[Call] = field(default_factory=list)  # all calls in the thread
    turn_calls: list[Call] = field(default_factory=list)  # calls since the latest user message

    @classmethod
    def build(cls, ctx: ReplayContext, messages: list[ChatMessage], tools: set[str], rng: random.Random):
        results: dict[str, dict[str, Any]] = {}
        for m in messages:
            if m.role == "tool" and m.tool_call_id:
                try:
                    results[m.tool_call_id] = json.loads(m.content or "{}")
                except json.JSONDecodeError:
                    results[m.tool_call_id] = {"text": m.content}
        st = cls(ctx=ctx, messages=messages, tools=tools, rng=rng)
        for m in messages:
            if m.role == "user":
                st.turn_calls = []
            for c in m.tool_calls if m.role == "assistant" else []:
                call = Call(c, results.get(c.id))
                st.calls.append(call)
                st.turn_calls.append(call)
        return st

    # --- helpers for scripts
    @property
    def trigger(self) -> dict[str, Any]:
        return self.ctx.trigger

    @property
    def bb(self) -> dict[str, Any]:
        return self.ctx.blackboard

    @property
    def today(self) -> date | None:
        """The day it is where the business is, as the agent was told it."""
        told = next((m.now for m in reversed(self.messages) if m.now), "")
        found = re.search(r"\d+ [A-Z][a-z]+ \d{4}", told)
        return datetime.strptime(found[0], "%d %B %Y").date() if found else None

    def last(self, tool: str, turn_only: bool = True) -> Call | None:
        for c in reversed(self.turn_calls if turn_only else self.calls):
            if c.name == tool:
                return c
        return None

    def result(self, tool: str, turn_only: bool = True) -> dict[str, Any]:
        """The latest result of ``tool`` (empty if it hasn't run or returned nothing)."""
        c = self.last(tool, turn_only)
        return (c.result or {}) if c else {}

    def done(self, tool: str, turn_only: bool = True) -> bool:
        return self.last(tool, turn_only) is not None

    def user_texts(self) -> list[str]:
        """What the customer said (or, in a workflow, the task). What the team said to the agent isn't theirs."""
        return [m.content for m in self.messages if m.role == "user" and not from_the_team(m)]

    def last_user(self) -> str:
        texts = self.user_texts()
        return texts[-1] if texts else ""

    def prompt_text(self) -> str:
        return "\n".join(self.user_texts())

    def repeated_failure(self) -> str | None:
        """A tool that keeps failing in this turn → the agent should stop and escalate."""
        failures: dict[str, int] = {}
        for c in self.turn_calls:
            if c.result is not None and "error" in c.result:
                failures[c.name] = failures.get(c.name, 0) + 1
                if failures[c.name] >= TRIES.get(c.name, 2):
                    return c.name
        return None

    def failed_last(self) -> Call | None:
        if self.turn_calls and self.turn_calls[-1].result and "error" in self.turn_calls[-1].result:
            return self.turn_calls[-1]
        return None

    def pick(self, options: list[str]) -> str:
        return options[self.rng.randrange(len(options))]


def move(tool: str, **args: Any) -> ReplayMove:
    return ReplayMove(tool, args)
