from oryn.core.config import Settings
from oryn.core.logging import log
from oryn.llm.types import LLMProvider


def configured_providers(settings: Settings) -> dict[str, LLMProvider]:
    """A client for every provider that has what it needs (a key, or for open models an endpoint)."""
    out: dict[str, LLMProvider] = {}
    if settings.anthropic_api_key:
        import anthropic

        from oryn.llm.anthropic_provider import AnthropicProvider

        out["anthropic"] = AnthropicProvider(
            anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value())
        )
    from oryn.llm.openai_compat import OpenAICompatProvider

    if settings.openai_api_key:
        out["openai"] = OpenAICompatProvider(
            "openai", settings.openai_base_url, settings.openai_api_key.get_secret_value()
        )
    if settings.xai_api_key:
        out["xai"] = OpenAICompatProvider("xai", settings.xai_base_url, settings.xai_api_key.get_secret_value())
    if settings.open_models_base_url:
        key = settings.open_models_api_key.get_secret_value() if settings.open_models_api_key else None
        out["open"] = OpenAICompatProvider(
            "open", settings.open_models_base_url, key, aliases=settings.open_model_aliases
        )
    return out


def get_llm_provider(settings: Settings) -> LLMProvider:
    from oryn.llm.replay.provider import ReplayProvider

    if settings.effective_llm_provider == "replay":
        return ReplayProvider()
    from oryn.llm.routing import RoutingProvider

    providers = configured_providers(settings)
    log.info("llm.provider", mode="live", providers=sorted(providers), unconfigured=settings.llm_unconfigured)
    return RoutingProvider(providers, ReplayProvider() if settings.llm_unconfigured == "replay" else None)
