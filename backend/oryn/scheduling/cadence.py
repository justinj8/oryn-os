"""When a scheduled task runs: a cadence, evaluated in the task's own time zone.

Pure and deterministic (no clock, no I/O), because the durable scheduler workflow calls it inside
Temporal workflow code, and the calendar calls it to draw upcoming runs: both must agree.

Cadences:
  once      at an instant
  interval  every N minutes / hours (fixed spacing) or days / weeks (same wall-clock time)
  daily     at given times, optionally only on given weekdays
  weekly    on given weekdays at given times
  monthly   on given days of the month (-1 = the last day) at given times
  cron      a standard 5-field expression: minute hour day-of-month month day-of-week

Daylight saving: a local time that doesn't exist (spring forward) runs at the first instant after
the gap; a local time that happens twice (fall back) runs once, the first time.
"""

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
HORIZON_DAYS = 366 * 5  # a cadence with no occurrence within this is invalid ("never runs")
MAX_RESULTS = 2000


class CadenceError(ValueError):
    pass


class Cadence(BaseModel):
    kind: Literal["once", "interval", "daily", "weekly", "monthly", "cron"]
    at: datetime | None = None
    every: int | None = Field(None, ge=1, le=10_000)
    unit: Literal["minutes", "hours", "days", "weeks"] = "hours"
    times: list[str] = []
    weekdays: list[int] = []  # 0 = Monday … 6 = Sunday
    days_of_month: list[int] = []  # 1 … 31, or -1 for the last day of the month
    cron: str | None = None

    @field_validator("times")
    @classmethod
    def _times(cls, v: list[str]) -> list[str]:
        bad = [t for t in v if not _TIME.match(t)]
        if bad:
            raise ValueError(f"times must look like 09:30: {', '.join(bad)}")
        return sorted({f"{int(t.split(':')[0]):02d}:{t.split(':')[1]}" for t in v})

    @field_validator("weekdays")
    @classmethod
    def _weekdays(cls, v: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("weekdays are 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))

    @field_validator("days_of_month")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(d == 0 or d < -1 or d > 31 for d in v):
            raise ValueError("days of the month are 1 to 31, or -1 for the last day")
        return sorted(set(v))

    @model_validator(mode="after")
    def _required(self) -> "Cadence":
        need = {
            "once": self.at is not None,
            "interval": self.every is not None,
            "daily": bool(self.times),
            "weekly": bool(self.times and self.weekdays),
            "monthly": bool(self.times and self.days_of_month),
            "cron": bool(self.cron),
        }
        if not need[self.kind]:
            raise ValueError(
                {
                    "once": "a one-off task needs a time",
                    "interval": "an interval needs 'every'",
                    "daily": "a daily cadence needs at least one time",
                    "weekly": "a weekly cadence needs weekdays and times",
                    "monthly": "a monthly cadence needs days of the month and times",
                    "cron": "a cron cadence needs an expression",
                }[self.kind]
            )
        if self.kind == "once" and self.at is not None and self.at.tzinfo is None:
            raise ValueError("'at' needs a time zone offset")
        if self.kind == "cron":
            parse_cron(self.cron or "")
        return self


# ------------------------------------------------------------------ cron
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_NAMES = {3: {m: i + 1 for i, m in enumerate(MONTHS)}, 4: {d: i for i, d in enumerate(DAYS)}}
_BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
_FIELD = ["minute", "hour", "day of month", "month", "day of week"]


def _field(text: str, idx: int) -> tuple[set[int], bool]:
    lo, hi = _BOUNDS[idx]
    out: set[int] = set()
    star = text == "*"
    for part in text.lower().split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise CadenceError(f"cron {_FIELD[idx]}: bad step '{s}'")
            step = int(s)

        def num(x: str) -> int:
            if x in _NAMES.get(idx, {}):
                return _NAMES[idx][x]
            if not x.isdigit():
                raise CadenceError(f"cron {_FIELD[idx]}: '{x}' isn't a number")
            return int(x)

        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (num(x) for x in part.split("-", 1))
        else:
            a = num(part)
            b = hi if step > 1 else a
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise CadenceError(f"cron {_FIELD[idx]}: {part} is outside {lo}-{hi}")
        out.update(range(a, b + 1, step))
    if idx == 4 and 7 in out:  # 7 is also Sunday
        out = (out - {7}) | {0}
    return out, star


def parse_cron(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int], bool, bool]:
    parts = expr.split()
    if len(parts) != 5:
        raise CadenceError("a cron expression has 5 fields: minute hour day-of-month month day-of-week")
    (mins, _), (hours, _), (dom, dom_star), (months, _), (dow, dow_star) = (_field(p, i) for i, p in enumerate(parts))
    return mins, hours, dom, months, dow, dom_star, dow_star


# ------------------------------------------------------------------ evaluation
def zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise CadenceError(f"unknown time zone '{tz}'") from e


def localize(day: date, at: time, tz: ZoneInfo) -> datetime:
    """The UTC instant of a local wall-clock time, with the DST rules described above."""
    naive = datetime.combine(day, at)
    for shift in range(0, 181):  # a gap is at most a few hours; step to the first time that exists
        candidate = naive + timedelta(minutes=shift)
        aware = candidate.replace(tzinfo=tz, fold=0)
        if aware.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == candidate:
            return aware.astimezone(UTC)
    return naive.replace(tzinfo=tz).astimezone(UTC)  # unreachable for real zones


def _hm(times: list[str]) -> list[time]:
    return [time(int(t[:2]), int(t[3:])) for t in times]


def _day_plan(c: Cadence) -> tuple[object, list[time]]:
    """(does a local date match?, the local times on a matching day)"""
    if c.kind == "cron":
        mins, hours, dom, months, dow, dom_star, dow_star = parse_cron(c.cron or "")

        def match(d: date) -> bool:
            if d.month not in months:
                return False
            dom_ok, dow_ok = d.day in dom, (d.weekday() + 1) % 7 in dow
            if not dom_star and not dow_star:
                return dom_ok or dow_ok  # cron's rule: either restriction suffices
            return dom_ok and dow_ok

        return match, [time(h, m) for h in sorted(hours) for m in sorted(mins)]
    if c.kind == "daily":
        return (lambda d: not c.weekdays or d.weekday() in c.weekdays), _hm(c.times)
    if c.kind == "weekly":
        return (lambda d: d.weekday() in c.weekdays), _hm(c.times)

    def monthly(d: date) -> bool:
        last = ((d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).day
        return d.day in c.days_of_month or (-1 in c.days_of_month and d.day == last)

    return monthly, _hm(c.times)


def _iter(c: Cadence, tz: ZoneInfo, after: datetime, anchor: datetime) -> Iterator[datetime]:
    if c.kind == "once":
        assert c.at is not None
        if c.at.astimezone(UTC) > after:
            yield c.at.astimezone(UTC)
        return
    if c.kind == "interval":
        assert c.every is not None
        if c.unit in ("minutes", "hours"):
            step = timedelta(minutes=c.every) if c.unit == "minutes" else timedelta(hours=c.every)
            k = max(0, int((after - anchor) / step))
            t = anchor + k * step
            while True:
                if t > after:
                    yield t
                t += step
        days = c.every * (7 if c.unit == "weeks" else 1)
        local = anchor.astimezone(tz)
        n = max(0, (after - anchor).days // days - 1)
        while n * days <= HORIZON_DAYS + (after - anchor).days:
            t = localize(local.date() + timedelta(days=n * days), local.time().replace(tzinfo=None), tz)
            if t > after:
                yield t
            n += 1
        return
    match, times = _day_plan(c)
    day = after.astimezone(tz).date()
    for _ in range(HORIZON_DAYS + 2):
        if match(day):  # type: ignore[operator]
            seen: set[datetime] = set()
            for at in times:
                t = localize(day, at, tz)
                if t > after and t not in seen:
                    seen.add(t)
                    yield t
        day += timedelta(days=1)


def occurrences(
    c: Cadence,
    tz: str,
    after: datetime,
    *,
    limit: int | None = None,
    until: datetime | None = None,
    anchor: datetime | None = None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
) -> list[datetime]:
    """UTC instants strictly after ``after``, ascending, inside the task's start/end window.
    ``anchor`` is where fixed intervals count from (default: the window start, else ``after``)."""
    zi = zone(tz)
    if starts_at is not None and starts_at > after:
        after = starts_at - timedelta(microseconds=1)
    base = anchor or starts_at or after
    cap = min(limit or MAX_RESULTS, MAX_RESULTS)
    out: list[datetime] = []
    for t in _iter(c, zi, after, base):
        if (until is not None and t > until) or (ends_at is not None and t > ends_at) or len(out) >= cap:
            break
        out.append(t)
        if t - after > timedelta(days=HORIZON_DAYS):
            break
    return out


def next_occurrence(c: Cadence, tz: str, after: datetime, **kw) -> datetime | None:
    found = occurrences(c, tz, after, limit=1, **kw)
    return found[0] if found else None


def validate(c: Cadence, tz: str, now: datetime, **kw) -> list[str]:
    try:
        zone(tz)
        if next_occurrence(c, tz, now, until=now + timedelta(days=HORIZON_DAYS), **kw) is None:
            return ["this cadence never runs (no time in the next 5 years, or the end date has passed)"]
    except CadenceError as e:
        return [str(e)]
    return []


# ------------------------------------------------------------------ words
def _ordinal(n: int) -> str:
    if n == -1:
        return "last day"
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def describe(c: Cadence) -> str:
    times = _join(c.times) if c.times else ""
    if c.kind == "once":
        assert c.at is not None
        return f"Once, {c.at.strftime('%a %b %-d %Y at %H:%M')}"
    if c.kind == "interval":
        unit = c.unit[:-1] if c.every == 1 else c.unit
        return f"Every {unit}" if c.every == 1 else f"Every {c.every} {unit}"
    if c.kind == "cron":
        return f"Cron: {c.cron}"
    if c.kind == "monthly":
        days_in_order = sorted(c.days_of_month, key=lambda d: (d == -1, d))
        return f"Monthly on the {_join([_ordinal(d) for d in days_in_order])} at {times}"
    days = c.weekdays
    if c.kind == "daily" and (not days or days == list(range(7))):
        return f"Every day at {times}"
    if days == [0, 1, 2, 3, 4]:
        return f"Weekdays at {times}"
    if days == [5, 6]:
        return f"Weekends at {times}"
    names = [WEEKDAY_NAMES[d] + ("s" if len(days) > 1 else "") for d in days]
    return f"{'Every ' if len(days) == 1 else ''}{_join(names)} at {times}"
