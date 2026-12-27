"""Input the database can't take, turned away with a reason instead of failing halfway through a request.

Text it can't store is refused for every route at once, in ``oryn/api/limits.py``."""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, Field, TypeAdapter


def _utc(value: datetime) -> datetime:
    if not 1970 <= value.year <= 2200:  # date arithmetic at the far ends of the calendar overflows
        raise ValueError("that date is out of range")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


Moment = Annotated[datetime, AfterValidator(_utc)]
"""A point in time. Without an offset it is UTC."""

VersionNumber = Annotated[int, Field(ge=1, le=2_147_483_647)]
"""Which saved version of something. The upper bound is the column's."""

MOMENT: TypeAdapter[datetime] = TypeAdapter(Moment)
