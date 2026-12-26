"""One model call inside a step: how long it may take, how much it may write, and staying alive meanwhile."""

import asyncio
from collections.abc import Awaitable, Callable

from oryn.llm.catalog import resolve
from oryn.llm.types import ChatMessage, LLMResult

HEARTBEAT_EVERY = 15.0
# Seconds before the next model gets its turn. Claude thinks before it answers, and open models often run
# on modest hardware.
SECONDS = {"anthropic": 90.0, "open": 120.0}
DEFAULT_SECONDS = 45.0
LAST_MODEL_SECONDS = 120.0  # nothing left to fall back to, so give it longer
# Room for thinking and the answer. Above about 21,000 the Anthropic SDK insists on streaming.
MAX_OUTPUT = 16_000
MAX_OUTPUT_OPEN = 8_192

CONTINUE = "You ran out of room. Continue exactly where you stopped, without repeating anything."
TRY_AGAIN = (
    "Your last answer ran out of room before it was complete, so none of it was used and nothing in it was done. "
    "Answer again, more briefly."
)


def _provider(model: str) -> str:
    info = resolve(model)
    return info.provider if info else ""


def seconds_to_answer(model: str, last: bool) -> float:
    seconds = SECONDS.get(_provider(model), DEFAULT_SECONDS)
    return max(seconds, LAST_MODEL_SECONDS) if last else seconds


def max_output(model: str) -> int:
    return MAX_OUTPUT_OPEN if _provider(model) == "open" else MAX_OUTPUT


async def within_time[T](call: Awaitable[T], model: str, last: bool, heartbeat: Callable[[], None]) -> T:
    """Wait for the call, but not for ever, telling Temporal the step is alive while it waits."""

    async def beat() -> None:
        while True:
            heartbeat()
            await asyncio.sleep(HEARTBEAT_EVERY)

    seconds = seconds_to_answer(model, last)
    beating = asyncio.create_task(beat())
    try:
        async with asyncio.timeout(seconds) as limit:
            return await call
    except TimeoutError as e:
        if not limit.expired():
            raise
        raise TimeoutError(f"{model} didn't answer within {seconds:.0f} seconds") from e
    finally:
        beating.cancel()


def cut_off(res: LLMResult) -> bool:
    return res.stop_reason == "max_tokens"


def after_cut_off(res: LLMResult) -> list[ChatMessage]:
    """What to add to the conversation so the model can finish. Half a tool call can't be continued, so an
    answer with one in it (or one that was all thinking) is asked for again."""
    if res.text and not res.tool_calls:
        return [ChatMessage(role="assistant", content=res.text), ChatMessage(role="user", content=CONTINUE)]
    return [ChatMessage(role="user", content=TRY_AGAIN)]


def joined(first: LLMResult, rest: LLMResult) -> LLMResult:
    """The two halves as one answer."""
    if not first.text or first.tool_calls:
        return rest
    # The provider's own blocks only cover the second half, so the turn is rebuilt from its text.
    return rest.model_copy(update={"text": first.text + rest.text, "raw": None})
