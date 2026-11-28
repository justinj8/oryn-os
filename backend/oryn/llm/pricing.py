"""What a model call cost, from the model catalog's prices (USD per million tokens)."""

import math
from decimal import Decimal

from oryn.llm.catalog import resolve
from oryn.llm.types import Usage

DEFAULT_MODEL_PRICE = "claude-opus-5-5"
_MTOK = Decimal(1_000_000)


def prices(model: str) -> tuple[Decimal, Decimal]:
    info = resolve(model) or resolve(DEFAULT_MODEL_PRICE)
    assert info is not None
    return info.input_usd, info.output_usd


def cost_usd(model: str, usage: Usage) -> Decimal:
    p_in, p_out = prices(model)
    return (Decimal(usage.input_tokens) * p_in + Decimal(usage.output_tokens) * p_out) / _MTOK


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)
