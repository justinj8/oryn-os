"""Send each model call to the provider that serves that model.

Which provider a model belongs to comes from the catalog. A provider with no key configured is
either replaced by the offline Replay model (labelled simulated, the default, so mixed setups still
run end to end) or refused with a non-retryable error that names the setting to add
(``LLM_UNCONFIGURED=fail``). Either way a durable run never crashes on a missing key.
"""

from pydantic import BaseModel

from oryn.connectors.errors import NonRetryableConnectorError
from oryn.core.logging import log
from oryn.llm.catalog import PROVIDER_SETTING, UnknownModel, require
from oryn.llm.types import ChatMessage, LLMProvider, LLMResult, ReplayContext
from oryn.tools.registry import ToolSpec


class RoutingProvider:
    def __init__(self, providers: dict[str, LLMProvider], fallback: LLMProvider | None) -> None:
        self.providers = providers
        self.fallback = fallback  # None: refuse models whose provider isn't configured

    def configured(self, provider: str) -> bool:
        return provider in self.providers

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
        try:
            info = require(model)
        except UnknownModel as e:
            raise NonRetryableConnectorError(str(e), provider="router") from e
        target = self.providers.get(info.provider)
        if target is None:
            if self.fallback is None:
                raise NonRetryableConnectorError(
                    f"{model} needs {PROVIDER_SETTING[info.provider]}, which isn't set", provider=info.provider
                )
            log.info("llm.unconfigured_fallback", model=model, provider=info.provider)
            target = self.fallback
        return await target.complete(
            model=model,
            system=system,
            messages=messages,
            tools=tools,
            response_schema=response_schema,
            max_tokens=max_tokens,
            context=context,
        )
