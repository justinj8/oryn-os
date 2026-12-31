from decimal import Decimal

from oryn.core.config import Settings
from oryn.llm.factory import get_llm_provider
from oryn.llm.pricing import cost_usd, estimate_tokens, price_note
from oryn.llm.types import Usage


def test_cost_opus() -> None:
    assert cost_usd("claude-opus-5-5", Usage(input_tokens=1_000_000, output_tokens=1_000_000)) == Decimal("24")


def test_cost_unknown_model_uses_default_price() -> None:
    u = Usage(input_tokens=1000, output_tokens=0)
    assert cost_usd("something-new", u) == cost_usd("claude-opus-5-5", u)


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd" * 10) == 10


def test_factory_defaults_to_replay() -> None:
    from oryn.llm.replay.provider import ReplayProvider

    assert isinstance(get_llm_provider(Settings()), ReplayProvider)


def test_factory_needs_key_for_anthropic() -> None:
    p = get_llm_provider(Settings(llm_provider="anthropic", anthropic_api_key=None))
    assert type(p).__name__ != "AnthropicProvider"


def test_a_hosted_model_nobody_priced_costs_the_most_its_provider_charges_and_says_so() -> None:
    """Counting it as free would mean a dollar budget never stops it."""
    u = Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert cost_usd("claude-opus-9", u) == cost_usd("claude-fable-5-2", u) > 0
    assert cost_usd("grok-5", u) == cost_usd("grok-4.7", u)
    note = price_note("claude-opus-9")
    assert note and "highest price" in note and "Anthropic" in note
    assert price_note("claude-opus-5-5") is None
    assert price_note("something-new")  # not even its provider is known
    assert cost_usd("open/llama-4-maverick", u) == 0 and price_note("open/llama-4-maverick") is None


def test_a_dated_release_costs_what_its_listed_name_does() -> None:
    u = Usage(input_tokens=1_000_000, output_tokens=0)
    assert cost_usd("claude-opus-5-5-20261101", u) == cost_usd("claude-opus-5-5", u)
    assert cost_usd("gpt-6-luna-2026-10-01", u) == cost_usd("gpt-6-luna", u)
    assert price_note("claude-opus-5-5-20261101") is None


def test_cached_input_is_cheaper_to_read_and_dearer_to_write() -> None:
    m = 1_000_000
    u = Usage(input_tokens=3 * m, output_tokens=0, cache_read_tokens=m, cache_write_tokens=m)
    assert cost_usd("claude-opus-5-5", u) == Decimal("4") + Decimal("0.2") + Decimal("5")
    assert cost_usd("claude-haiku-5-5", Usage(input_tokens=m, cache_read_tokens=m)) == Decimal("0.01")
    assert (u + u).cache_read_tokens == 2 * m
