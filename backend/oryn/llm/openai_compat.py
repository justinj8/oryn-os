"""OpenAI, xAI (Grok) and open-weight models through the OpenAI-compatible Chat Completions API.

One adapter covers all three: OpenAI's own API, xAI's (``https://api.x.ai/v1``) and any server that
speaks the same shape for open-weight models (Ollama, vLLM, LM Studio, OpenRouter, Together, …).
It talks plain HTTP with ``httpx``, so there is no extra SDK to install or keep in step.
"""

import json
import uuid
from typing import Any

import httpx
from pydantic import BaseModel

from oryn.connectors.errors import ConnectorError, NonRetryableConnectorError
from oryn.llm.anthropic_provider import _strict_schema
from oryn.llm.types import ChatMessage, LLMResult, ReplayContext, ToolCall, Usage
from oryn.tools.registry import ToolSpec, default_registry, from_wire, to_wire

STOP_REASONS = {"tool_calls": "tool_use", "stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}


class OpenAICompatProvider:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str | None,
        *,
        aliases: dict[str, str] | None = None,
        http: httpx.AsyncClient | None = None,
        timeout: float = 120,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.aliases = aliases or {}
        self.http = http or httpx.AsyncClient(timeout=timeout)

    def upstream(self, model: str) -> str:
        """The name the endpoint knows the model by."""
        if model in self.aliases:
            return self.aliases[model]
        return model.removeprefix("open/")

    @staticmethod
    def to_wire_messages(system: str, messages: list[ChatMessage]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
        for m in messages:
            if m.role == "user":
                out.append({"role": "user", "content": m.with_time()})
            elif m.role == "assistant":
                # ChatMessage.raw holds another provider's native blocks (Claude thinking); a thread can
                # move between providers through fallbacks, so rebuild from the portable fields.
                msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
                if m.tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": to_wire(c.name), "arguments": json.dumps(c.arguments)},
                        }
                        for c in m.tool_calls
                    ]
                out.append(msg)
            else:
                out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.with_time()})
        return out

    async def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
        response_schema: type[BaseModel] | None = None,
        max_tokens: int = 4096,
        context: ReplayContext | None = None,
    ) -> LLMResult:
        reg = default_registry()
        body: dict[str, Any] = {"model": self.upstream(model), "messages": self.to_wire_messages(system, messages)}
        # OpenAI's reasoning models only accept max_completion_tokens; other servers expect max_tokens.
        body["max_completion_tokens" if self.name == "openai" else "max_tokens"] = max_tokens
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": s["name"], "description": s["description"], "parameters": s["input_schema"]},
                }
                for s in (reg.json_schema(t) for t in tools)
            ]
        if response_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": response_schema.__name__,
                    "schema": _strict_schema(response_schema.model_json_schema()),
                    "strict": True,
                },
            }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            resp = await self.http.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except httpx.TransportError as e:
            raise ConnectionError(f"{self.name}: {e}") from e
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("error", {})
                message = detail.get("message") if isinstance(detail, dict) else str(detail)
            except (ValueError, AttributeError):
                message = resp.text[:300]
            raise ConnectorError(
                f"{self.name}: {message or resp.reason_phrase}", provider=self.name, status_code=resp.status_code
            )
        data = resp.json()
        try:
            choice = data["choices"][0]
            msg = choice["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise NonRetryableConnectorError(f"{self.name}: unexpected response shape", provider=self.name) from e
        calls: list[ToolCall] = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed": fn.get("arguments")}
            calls.append(
                # Every call in a thread needs its own id: results, approvals and idempotency keys go by it.
                ToolCall(
                    id=c.get("id") or f"call_{uuid.uuid4().hex}", name=from_wire(fn.get("name", "")), arguments=args
                )
            )
        stop = STOP_REASONS.get(choice.get("finish_reason") or "stop", "end_turn")
        if msg.get("refusal"):
            stop = "refusal"
        usage = data.get("usage") or {}
        return LLMResult(
            text=msg.get("content") or "",
            tool_calls=calls,
            usage=Usage(input_tokens=usage.get("prompt_tokens", 0), output_tokens=usage.get("completion_tokens", 0)),
            model=model,
            simulated=False,
            stop_reason=stop,
        )
