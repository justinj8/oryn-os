"""What a failed activity means, in words a person or an agent can use. Pure, so workflows can call it."""

import asyncio
from typing import Any

from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.exceptions import CancelledError as TemporalCancelledError
from temporalio.exceptions import TimeoutError as TemporalTimeoutError


def activity_message(e: ActivityError) -> str:
    cause = e.cause
    return cause.message if isinstance(cause, ApplicationError) else str(cause or e)


def action_error(e: ActivityError) -> dict[str, Any]:
    """The tool result for an approved action that failed: the agent explains it or tries another way.

    A timeout is the one failure that doesn't say whether the action happened, so it says that."""
    if isinstance(e.cause, TemporalCancelledError):  # being stopped is not a failure of the action
        raise asyncio.CancelledError() from e
    if isinstance(e.cause, TemporalTimeoutError):
        return {"error": "it took too long to answer, so it may or may not have happened; check before trying again"}
    return {"error": activity_message(e)}
