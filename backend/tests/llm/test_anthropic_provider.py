import json

import anthropic
import httpx2 as httpx
import pytest

from oryn.connectors.errors import ErrorClass, classify_error
from oryn.llm.anthropic_provider import AnthropicProvider
from oryn.llm.types import ChatMessage, ToolCall
from oryn.tools.registry import default_registry


def _client(handler) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(
        api_key="test", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def _message(content: list[dict], stop: str = "tool_use") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30},
    }


async def test_anthropic_maps_tool_use_and_history() -> None:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(
            200,
            json=_message(
                [{"type": "tool_use", "id": "tu_2", "name": "calendar__find_slots", "input": {"duration_min": 30}}]
            ),
        )

    p = AnthropicProvider(_client(handler))
    specs = default_registry().specs_for(["calendar.*"])
    history = [
        ChatMessage(role="user", content="Book me in"),
        ChatMessage(role="assistant", tool_calls=[ToolCall(id="tu_1", name="crm.find_contact", arguments={})]),
        ChatMessage(role="tool", tool_call_id="tu_1", content='{"found": false}'),
    ]
    r = await p.complete(model="claude-opus-5-5", system="You schedule.", messages=history, tools=specs)
    assert r.tool_calls[0].name == "calendar.find_slots"
    assert r.tool_calls[0].arguments == {"duration_min": 30}
    assert (r.usage.input_tokens, r.usage.output_tokens) == (120, 30)
    assert r.simulated is False and r.stop_reason == "tool_use"
    # wire format: dotted names encoded, tool results grouped into a user turn
    assert {t["name"] for t in seen["tools"]} >= {"calendar__find_slots", "control__finish"}
    assert seen["messages"][1]["content"][0]["name"] == "crm__find_contact"
    assert seen["messages"][2]["content"][0]["type"] == "tool_result"
    assert seen["fallbacks"] == "default"


async def test_anthropic_replays_raw_assistant_blocks() -> None:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(200, json=_message([{"type": "text", "text": "done"}], stop="end_turn"))

    raw = [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": "hi"}]
    p = AnthropicProvider(_client(handler))
    r = await p.complete(
        model="claude-opus-5-5",
        system="s",
        messages=[
            ChatMessage(role="user", content="a"),
            ChatMessage(role="assistant", content="hi", raw=raw),
            ChatMessage(role="user", content="b"),
        ],
        tools=[],
    )
    assert seen["messages"][1]["content"] == raw
    assert r.text == "done" and r.raw is not None


async def test_anthropic_429_raises_rate_limited() -> None:
    p = AnthropicProvider(
        _client(
            lambda req: httpx.Response(
                429, json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
            )
        )
    )
    with pytest.raises(Exception) as ei:
        await p.complete(
            model="claude-opus-5-5", system="s", messages=[ChatMessage(role="user", content="x")], tools=[]
        )
    assert classify_error(ei.value) is ErrorClass.rate_limited


async def test_what_repeats_between_calls_is_cached_and_counted() -> None:
    seen: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        body = _message([{"type": "text", "text": "ok"}], stop="end_turn")
        body["usage"] = {
            "input_tokens": 50,
            "output_tokens": 30,
            "cache_read_input_tokens": 4000,
            "cache_creation_input_tokens": 200,
        }
        return httpx.Response(200, json=body)

    p = AnthropicProvider(_client(handler))
    ask = [ChatMessage(role="user", content="hi")]
    r = await p.complete(
        model="claude-opus-5-5", system="You schedule.", messages=ask, tools=default_registry().specs_for([])
    )
    assert seen[0]["cache_control"] == {"type": "ephemeral"}  # the conversation so far
    assert seen[0]["system"] == [
        {"type": "text", "text": "You schedule.", "cache_control": {"type": "ephemeral"}}  # and tools + instructions
    ]
    # Budgets count everything the model read; the cost knows which part was cheaper.
    assert r.usage.input_tokens == 4250
    assert (r.usage.cache_read_tokens, r.usage.cache_write_tokens) == (4000, 200)

    await p.complete(model="claude-opus-5-5", system="Draft it.", messages=ask, tools=[])
    assert "cache_control" not in seen[1] and seen[1]["system"] == "Draft it."  # a one-off isn't worth storing


def test_a_failed_tool_result_is_marked_as_an_error() -> None:
    def tool(content: str) -> dict:
        m = ChatMessage(role="tool", tool_call_id="t", content=content, now="Monday")
        return AnthropicProvider._to_wire_messages([m])[0]["content"][0]

    assert tool('{"error": "slot no longer available", "class": "non_retryable"}')["is_error"] is True
    for fine in ('{"id": "b1"}', '{"error": null}', "[1]", "plain text"):
        assert "is_error" not in tool(fine)


async def test_running_out_of_context_counts_as_cut_off() -> None:
    p = AnthropicProvider(
        _client(
            lambda req: httpx.Response(
                200, json=_message([{"type": "text", "text": "Half"}], stop="model_context_window_exceeded")
            )
        )
    )
    r = await p.complete(
        model="claude-opus-5-5", system="s", messages=[ChatMessage(role="user", content="x")], tools=[]
    )
    assert r.stop_reason == "max_tokens"
