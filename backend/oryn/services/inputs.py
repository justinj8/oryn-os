"""Input the database can't take, turned away with a reason instead of failing halfway through a request."""

from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, TypeAdapter


def _plain(value: Any) -> Any:
    """Postgres can't store a null character, and nobody types one."""
    if isinstance(value, str) and "\x00" in value:
        raise ValueError("text can't contain a null character")
    if isinstance(value, dict):
        for k, v in value.items():
            _plain(k), _plain(v)
    if isinstance(value, list):
        for v in value:
            _plain(v)
    return value


def _utc(value: datetime) -> datetime:
    if not 1970 <= value.year <= 2200:  # date arithmetic at the far ends of the calendar overflows
        raise ValueError("that date is out of range")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


Plain = BeforeValidator(_plain)
"""Marks a body or text parameter: no null characters anywhere in it."""

Moment = Annotated[datetime, AfterValidator(_utc)]
"""A point in time. Without an offset it is UTC."""

MOMENT: TypeAdapter[datetime] = TypeAdapter(Moment)
