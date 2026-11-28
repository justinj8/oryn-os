from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from oryn.scheduling.cadence import Cadence, CadenceError, describe, next_occurrence, occurrences, parse_cron, validate

NY = "America/New_York"
MON = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)  # Monday 07:00 in New York


def c(**kw) -> Cadence:
    return Cadence.model_validate(kw)


def local(ts: list[datetime], tz: str = NY) -> list[str]:
    from zoneinfo import ZoneInfo

    return [t.astimezone(ZoneInfo(tz)).strftime("%a %m-%d %H:%M") for t in ts]


def test_interval_minutes_counts_from_the_anchor() -> None:
    anchor = datetime(2026, 11, 30, 9, 7, tzinfo=UTC)
    got = occurrences(c(kind="interval", every=15, unit="minutes"), "UTC", MON, limit=3, anchor=anchor)
    assert [t.strftime("%H:%M") for t in got] == ["12:07", "12:22", "12:37"]


def test_interval_days_keeps_the_wall_clock_across_dst() -> None:
    anchor = datetime(2026, 10, 30, 13, 0, tzinfo=UTC)  # 09:00 EDT
    got = occurrences(
        c(kind="interval", every=1, unit="days"), NY, datetime(2026, 10, 31, 14, tzinfo=UTC), limit=3, anchor=anchor
    )
    assert local(got) == ["Sun 11-01 09:00", "Mon 11-02 09:00", "Tue 11-03 09:00"]  # 09:00 before and after the change


def test_daily_on_weekdays_only() -> None:
    got = occurrences(c(kind="daily", times=["09:00", "17:30"], weekdays=[0, 1, 2, 3, 4]), NY, MON, limit=5)
    assert local(got) == ["Mon 11-30 09:00", "Mon 11-30 17:30", "Tue 12-01 09:00", "Tue 12-01 17:30", "Wed 12-02 09:00"]


def test_weekly_on_several_days() -> None:
    got = occurrences(c(kind="weekly", times=["08:15"], weekdays=[3, 0]), NY, MON, limit=3)
    assert local(got) == ["Mon 11-30 08:15", "Thu 12-03 08:15", "Mon 12-07 08:15"]


def test_monthly_last_day_handles_short_months() -> None:
    got = occurrences(
        c(kind="monthly", times=["10:00"], days_of_month=[31, -1]), "UTC", datetime(2027, 1, 30, tzinfo=UTC), limit=4
    )
    assert [t.strftime("%m-%d") for t in got] == [
        "01-31",
        "02-28",
        "03-31",
        "04-30",
    ]  # the 31st and 'last day' coincide once


def test_cron_ranges_steps_names_and_lists() -> None:
    got = occurrences(c(kind="cron", cron="*/30 9-10 * * MON-FRI"), NY, MON, limit=5)
    assert local(got) == ["Mon 11-30 09:00", "Mon 11-30 09:30", "Mon 11-30 10:00", "Mon 11-30 10:30", "Tue 12-01 09:00"]
    got = occurrences(c(kind="cron", cron="0 6 1,15 jan,jul *"), "UTC", MON, limit=2)
    assert [t.strftime("%Y-%m-%d") for t in got] == ["2027-01-01", "2027-01-15"]


def test_cron_day_of_month_or_day_of_week() -> None:
    # Both restricted: runs on the 1st OR on Fridays (standard cron behaviour)
    got = occurrences(c(kind="cron", cron="0 12 1 * 5"), "UTC", MON, limit=3)
    assert [t.strftime("%a %d") for t in got] == ["Tue 01", "Fri 04", "Fri 11"]


def test_spring_forward_runs_at_the_first_instant_after_the_gap() -> None:
    got = occurrences(c(kind="daily", times=["02:30"]), NY, datetime(2026, 3, 7, 12, tzinfo=UTC), limit=3)
    assert local(got) == ["Sun 03-08 03:00", "Mon 03-09 02:30", "Tue 03-10 02:30"]


def test_fall_back_runs_the_repeated_time_once() -> None:
    got = occurrences(c(kind="cron", cron="30 1 * * *"), NY, datetime(2026, 10, 31, 12, tzinfo=UTC), limit=2)
    assert got[0] == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)  # the first 01:30 (EDT), not both
    assert got[1] - got[0] == timedelta(days=1, hours=1)


def test_once_and_the_start_end_window() -> None:
    at = datetime(2026, 12, 24, 15, tzinfo=UTC)
    assert occurrences(c(kind="once", at=at), "UTC", MON) == [at]
    assert occurrences(c(kind="once", at=at), "UTC", at) == []
    daily = c(kind="daily", times=["12:00"])
    got = occurrences(
        daily, "UTC", MON, starts_at=datetime(2026, 12, 3, tzinfo=UTC), ends_at=datetime(2026, 12, 5, 13, tzinfo=UTC)
    )
    assert [t.strftime("%m-%d") for t in got] == ["12-03", "12-04", "12-05"]


def test_validation() -> None:
    assert validate(c(kind="cron", cron="0 0 30 2 *"), "UTC", MON) == [
        "this cadence never runs (no time in the next 5 years, or the end date has passed)"
    ]
    assert validate(c(kind="daily", times=["09:00"]), "Mars/Olympus", MON) == ["unknown time zone 'Mars/Olympus'"]
    assert validate(c(kind="daily", times=["09:00"]), NY, MON) == []
    for bad in (
        {"kind": "weekly", "times": ["09:00"]},
        {"kind": "daily", "times": ["25:00"]},
        {"kind": "cron", "cron": "* * *"},
        {"kind": "cron", "cron": "61 * * * *"},
        {"kind": "once", "at": "2026-12-01T09:00:00"},
    ):
        with pytest.raises(ValidationError):
            Cadence.model_validate(bad)
    with pytest.raises(CadenceError):
        parse_cron("0 9 * * funday")


def test_next_occurrence_and_descriptions() -> None:
    assert next_occurrence(c(kind="interval", every=2, unit="hours"), "UTC", MON, anchor=MON) == MON + timedelta(
        hours=2
    )
    assert describe(c(kind="interval", every=1, unit="hours")) == "Every hour"
    assert describe(c(kind="interval", every=15, unit="minutes")) == "Every 15 minutes"
    assert describe(c(kind="daily", times=["9:00"], weekdays=[0, 1, 2, 3, 4])) == "Weekdays at 09:00"
    assert describe(c(kind="daily", times=["08:00", "17:00"])) == "Every day at 08:00 and 17:00"
    assert describe(c(kind="weekly", times=["09:00"], weekdays=[0])) == "Every Monday at 09:00"
    assert describe(c(kind="weekly", times=["09:00"], weekdays=[0, 3])) == "Mondays and Thursdays at 09:00"
    assert (
        describe(c(kind="monthly", times=["10:00"], days_of_month=[1, -1]))
        == "Monthly on the 1st and last day at 10:00"
    )
    assert describe(c(kind="cron", cron="0 9 * * 1-5")) == "Cron: 0 9 * * 1-5"
