"""What a model call cost, from the model catalog's prices (USD per million tokens)."""

import math
from decimal import Decimal

from oryn.llm.catalog import PROVIDER_LABEL, ModelInfo, resolve
from oryn.llm.types import Usage

DEFAULT_MODEL_PRICE = "claude-opus-5-5"
_MTOK = Decimal(1_000_000)


CACHE_WRITE = Decimal("1.25")  # storing input for five minutes costs a quarter more than reading it once


def _info(model: str) -> ModelInfo:
    info = resolve(model) or resolve(DEFAULT_MODEL_PRICE)
    assert info is not None
    return info


def cost_usd(model: str, usage: Usage) -> Decimal:
    m = _info(model)
    fresh = usage.input_tokens - usage.cache_read_tokens - usage.cache_write_tokens
    paid_input = fresh + usage.cache_read_tokens * m.cache_read + usage.cache_write_tokens * CACHE_WRITE
    return (paid_input * m.input_usd + usage.output_tokens * m.output_usd) / _MTOK


def price_note(model: str) -> str | None:
    """For the trace, when a cost is our best guess rather than the provider's price."""
    info = resolve(model)
    if info is None:
        return f"{model} isn't in the price list, so its cost is counted at {DEFAULT_MODEL_PRICE}'s price."
    if info.listed:
        return None
    who = PROVIDER_LABEL[info.provider]
    return f"{model} isn't in the price list, so its cost is counted at the highest price listed for {who}."


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)
