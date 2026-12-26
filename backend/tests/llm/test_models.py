"""Models from any provider: the catalog, the OpenAI-compatible adapter, routing and fallbacks."""

import json
from decimal import Decimal

import httpx
import pytest

from oryn.connectors.errors import ConnectorError, ErrorClass, NonRetryableConnectorError, classify_error
from oryn.core.config import Settings
from oryn.llm.anthropic_provider import AnthropicProvider
from oryn.llm.catalog import CATALOG, resolve
from oryn.llm.factory import get_llm_provider
from oryn.llm.openai_compat import OpenAICompatProvider
from oryn.llm.pricing import cost_usd
from oryn.llm.replay.provider import ReplayProvider
from oryn.llm.routing import RoutingProvider
from oryn.llm.types import ChatMessage, LLMResult, ToolCall, Usage
from oryn.tools.registry import default_registry

TOOLS = default_registry().specs_for(["calendar.find_slots"])


def test_catalog_covers_every_provider_and_prices_resolve() -> None:
    assert {m.provider for m in CATALOG} == {"anthropic", "openai", "xai", "open"}
    assert resolve("grok-4.7").provider == "xai" and resolve("gpt-6.1-sol").provider == "openai"
    assert resolve("claude-opus-5-5").input_usd == Decimal("4")
    assert cost_usd("gpt-6-luna", Usage(input_tokens=1_000_000, output_tokens=1_000_000)) == Decimal("0.60")


def test_unlisted_models_resolve_by_prefix_and_open_models_pass_through() -> None:
    assert resolve("grok-5").provider == "xai" and resolve("grok-5").input_usd == resolve("grok-4.7").input_usd
    assert resolve("open/llama-4-maverick").provider == "open"
    assert resolve("gemini-3") is None and resolve("open/") is None


def _provider(name: str, handler, **kw) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        name,
        "https://api.example.test/v1",
        "sk-test",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        **kw,
    )


def _completion(message: dict, finish: str = "tool_calls") -> dict:
    return {
        "choices": [{"message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    }


async def test_compat_maps_history_tools_and_tool_calls() -> None:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content), auth=req.headers.get("authorization"), url=str(req.url))
        call = {
            "id": "c2",
            "type": "function",
            "function": {"name": "calendar__book", "arguments": '{"title": "Consult"}'},
        }
        return httpx.Response(200, json=_completion({"role": "assistant", "content": None, "tool_calls": [call]}))

    history = [
        ChatMessage(role="user", content="Book Dana"),
        ChatMessage(
            role="assistant", tool_calls=[ToolCall(id="c1", name="calendar.find_slots", arguments={"duration_min": 30})]
        ),
        ChatMessage(role="tool", tool_call_id="c1", content='{"slots": []}'),
    ]
    res = await _provider("openai", handler).complete(
        model="gpt-6.1-sol", system="be brief", messages=history, tools=TOOLS
    )
    assert seen["url"] == "https://api.example.test/v1/chat/completions" and seen["auth"] == "Bearer sk-test"
    assert seen["model"] == "gpt-6.1-sol" and seen["max_completion_tokens"] == 4096 and "max_tokens" not in seen
    assert [m["role"] for m in seen["messages"]] == ["system", "user", "assistant", "tool"]
    assert seen["messages"][2]["tool_calls"][0]["function"] == {
        "name": "calendar__find_slots",
        "arguments": '{"duration_min": 30}',
    }
    assert seen["tools"][0]["function"]["name"] == "calendar__find_slots"
    assert res.tool_calls == [ToolCall(id="c2", name="calendar.book", arguments={"title": "Consult"})]
    assert (res.usage.input_tokens, res.usage.output_tokens, res.stop_reason) == (120, 30, "tool_use")
    assert res.model == "gpt-6.1-sol" and not res.simulated


async def test_compat_uses_max_tokens_and_aliases_for_other_servers() -> None:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(200, json=_completion({"role": "assistant", "content": "Hi"}, "stop"))

    p = _provider("open", handler, aliases={"open/gpt-oss-20b": "gpt-oss:20b"})
    res = await p.complete(
        model="open/gpt-oss-20b", system="", messages=[ChatMessage(role="user", content="hi")], tools=[]
    )
    assert seen["model"] == "gpt-oss:20b" and seen["max_tokens"] == 4096 and "tools" not in seen
    assert (res.text, res.stop_reason, res.tool_calls) == ("Hi", "end_turn", [])
    p2 = _provider("open", handler)
    await p2.complete(model="open/qwen3.8-27b", system="", messages=[ChatMessage(role="user", content="hi")], tools=[])
    assert seen["model"] == "qwen3.8-27b"


async def test_compat_refusal_and_errors_are_classified() -> None:
    def refuse(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_completion({"role": "assistant", "content": None, "refusal": "no"}, "stop"))

    res = await _provider("xai", refuse).complete(model="grok-4.7", system="", messages=[], tools=[])
    assert res.stop_reason == "refusal"
    for status, cls in ((429, ErrorClass.rate_limited), (503, ErrorClass.retryable), (400, ErrorClass.non_retryable)):

        def fail(req: httpx.Request, status=status) -> httpx.Response:
            return httpx.Response(status, json={"error": {"message": "nope"}})

        with pytest.raises(ConnectorError) as e:
            await _provider("xai", fail).complete(model="grok-4.7", system="", messages=[], tools=[])
        assert classify_error(e.value) is cls and "xai: nope" in str(e.value)


class Recorder:
    def __init__(self, name: str) -> None:
        self.name, self.models = name, []

    async def complete(self, **kw) -> LLMResult:
        self.models.append(kw["model"])
        return LLMResult(
            text=self.name, tool_calls=[], usage=Usage(), model=kw["model"], simulated=False, stop_reason="end_turn"
        )


async def test_routing_sends_each_model_to_its_provider() -> None:
    openai, xai, offline = Recorder("openai"), Recorder("xai"), Recorder("replay")
    router = RoutingProvider({"openai": openai, "xai": xai}, offline)
    kw = dict(system="", messages=[], tools=[])
    assert (await router.complete(model="gpt-6-luna", **kw)).text == "openai"
    assert (await router.complete(model="grok-4.3", **kw)).text == "xai"
    assert (await router.complete(model="claude-opus-5-5", **kw)).text == "replay"  # not configured: offline
    with pytest.raises(NonRetryableConnectorError, match="unknown model"):
        await router.complete(model="mystery-1", **kw)
    strict = RoutingProvider({}, None)
    with pytest.raises(NonRetryableConnectorError, match="ANTHROPIC_API_KEY"):
        await strict.complete(model="claude-opus-5-5", **kw)


def test_factory_modes() -> None:
    assert isinstance(get_llm_provider(Settings(llm_provider="auto")), ReplayProvider)  # nothing configured
    live = get_llm_provider(Settings(llm_provider="auto", openai_api_key="sk-x", open_models_base_url="http://h/v1"))
    assert isinstance(live, RoutingProvider) and sorted(live.providers) == ["open", "openai"]
    strict = get_llm_provider(Settings(llm_provider="auto", xai_api_key="x", llm_unconfigured="fail"))
    assert isinstance(strict, RoutingProvider) and strict.fallback is None


def test_claude_native_blocks_replay_only_to_the_model_that_wrote_them() -> None:
    thinking = [{"type": "thinking", "thinking": "…", "signature": "s"}, {"type": "text", "text": "Hi"}]
    msgs = [ChatMessage(role="assistant", content="Hi", raw=thinking, model="claude-opus-5-5")]
    assert AnthropicProvider._to_wire_messages(msgs, "claude-opus-5-5")[0]["content"] == thinking
    assert AnthropicProvider._to_wire_messages(msgs, "claude-sonnet-5-5")[0]["content"] == [
        {"type": "text", "text": "Hi"}
    ]
