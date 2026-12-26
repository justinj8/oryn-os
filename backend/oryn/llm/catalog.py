"""The models agents can run on, from every provider Oryn speaks to.

Prices are USD per million tokens (input, output) at the standard rate, as published in November
2026: Anthropic and OpenAI pricing pages, docs.x.ai/developers/pricing. Open-weight models are priced
at zero because you serve them yourself (Ollama, vLLM) or pay your host directly; add your host's
prices here if you want them in cost reports.

Model ids are what the provider's API expects, except open-weight models, which are ``open/<name>``:
the part after ``open/`` is sent to the endpoint as the model name (``OPEN_MODEL_ALIASES`` can map it
to whatever your host calls it, e.g. ``open/gpt-oss-20b`` → ``gpt-oss:20b`` on Ollama).
"""

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

Provider = Literal["anthropic", "openai", "xai", "open"]

PROVIDER_LABEL: dict[str, str] = {
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI",
    "xai": "xAI (Grok)",
    "open": "Open-weight models",
}
# Where each provider's key comes from, for messages that tell an operator what to set.
PROVIDER_SETTING: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "xai": "XAI_API_KEY",
    "open": "OPEN_MODELS_BASE_URL",
}


class ModelInfo(BaseModel):
    id: str
    provider: Provider
    label: str
    context_tokens: int
    input_usd: Decimal  # per million tokens
    output_usd: Decimal
    cache_read: Decimal = Decimal("0.1")  # what re-reading cached input costs, as a share of the input price
    listed: bool = True  # False: we don't know its price (see resolve)
    vision: bool = False
    open_weights: bool = False
    note: str = ""


def _m(id_, provider, label, ctx, inp, out, **kw) -> ModelInfo:
    return ModelInfo(
        id=id_,
        provider=provider,
        label=label,
        context_tokens=ctx,
        input_usd=Decimal(inp),
        output_usd=Decimal(out),
        **kw,
    )


CATALOG: list[ModelInfo] = [
    # Anthropic
    _m(
        "claude-fable-5-2",
        "anthropic",
        "Claude Fable 5.2",
        1_000_000,
        "8",
        "40",
        cache_read=Decimal("0.025"),
        vision=True,
        note="Most capable",
    ),
    _m(
        "claude-opus-5-5",
        "anthropic",
        "Claude Opus 5.5",
        1_000_000,
        "4",
        "20",
        cache_read=Decimal("0.05"),
        vision=True,
        note="Default",
    ),
    _m(
        "claude-sonnet-5-5",
        "anthropic",
        "Claude Sonnet 5.5",
        1_000_000,
        "2",
        "10",
        cache_read=Decimal("0.05"),
        vision=True,
    ),
    _m("claude-haiku-5-5", "anthropic", "Claude Haiku 5.5", 400_000, "0.10", "0.50", vision=True, note="Fastest"),
    # OpenAI
    _m("gpt-6-astra", "openai", "GPT-6 Astra", 1_050_000, "10", "50", vision=True, note="Most capable"),
    _m("gpt-6.1-sol", "openai", "GPT-6.1 Sol", 1_050_000, "2", "10", vision=True),
    _m("gpt-6-luna", "openai", "GPT-6 Luna", 1_050_000, "0.10", "0.50", vision=True, note="Fastest"),
    _m("gpt-5.4-mini", "openai", "GPT-5.4 mini", 400_000, "0.75", "4.50", vision=True),
    # xAI
    _m("grok-4.7", "xai", "Grok 4.7", 500_000, "2", "6", vision=True, note="Flagship"),
    _m("grok-4.3", "xai", "Grok 4.3", 1_000_000, "1.25", "2.50", vision=True),
    _m("grok-build-0.1", "xai", "Grok Build 0.1", 256_000, "1", "2", note="Fast agentic"),
    # Open weights (served by your OpenAI-compatible endpoint)
    _m("open/gpt-oss-120b", "open", "gpt-oss 120B", 131_072, "0", "0", open_weights=True),
    _m("open/gpt-oss-20b", "open", "gpt-oss 20B", 131_072, "0", "0", open_weights=True, note="Runs on a laptop"),
    _m("open/qwen3.8-27b", "open", "Qwen3.8 27B", 262_144, "0", "0", vision=True, open_weights=True),
    _m("open/deepseek-v4.1-flash", "open", "DeepSeek V4.1 Flash", 1_000_000, "0", "0", open_weights=True),
    _m("open/gemma-4-31b", "open", "Gemma 4 31B", 256_000, "0", "0", vision=True, open_weights=True),
]
_BY_ID = {m.id: m for m in CATALOG}
_DATED = re.compile(r"-(\d{8}|\d{4}-\d{2}-\d{2})$")  # providers answer with the exact release they used


def resolve(model: str) -> ModelInfo | None:
    """The catalog entry for a model id. Unlisted ids still resolve when their provider is clear
    (a newer ``gpt-…``/``grok-…``/``claude-…`` release, or any ``open/<name>``). A hosted one is priced at
    the most we list for its provider: too high beats free, which would switch off every dollar budget."""
    if model in _BY_ID:
        return _BY_ID[model]
    if dated := _BY_ID.get(_DATED.sub("", model)):
        return dated.model_copy(update={"id": model})
    provider: Provider | None = (
        "open"
        if model.startswith("open/") and len(model) > 5
        else "anthropic"
        if model.startswith("claude-")
        else "openai"
        if model.startswith(("gpt-", "o3", "o4", "chatgpt-"))
        else "xai"
        if model.startswith("grok-")
        else None
    )
    if provider is None:
        return None
    peers = [m for m in CATALOG if m.provider == provider]
    return ModelInfo(
        id=model,
        provider=provider,
        label=model.removeprefix("open/"),
        context_tokens=128_000,
        input_usd=max(m.input_usd for m in peers),
        output_usd=max(m.output_usd for m in peers),
        listed=provider == "open",
        open_weights=provider == "open",
        note="" if provider == "open" else "Not in the price list: counted at its provider's highest price",
    )


class UnknownModel(ValueError):
    pass


def require(model: str) -> ModelInfo:
    info = resolve(model)
    if info is None:
        raise UnknownModel(
            f"unknown model '{model}': use a catalog id, a claude-/gpt-/grok- model, or open/<name> for an open model"
        )
    return info
