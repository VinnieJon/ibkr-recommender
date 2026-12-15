"""The exchange's holidays by rule (notify/holidays.py; PRD AC-13, owner 2026-10-26)."""

from __future__ import annotations

from datetime import date, time

import pytest

from trading_agent.notify import holidays as h

# NYSE's published full-day holidays, written out from its calendar — the rule-based ones only:
# 2025's national day of mourning for President Carter (Thu 9 Jan) closed the exchange too, but no
# rule foresees such a day, so the module does not know it (its docstring says so).
PUBLISHED: dict[int, list[date]] = {
    2025: [
        date(2025, 1, 1),
        date(2025, 1, 20),
        date(2025, 2, 17),
        date(2025, 4, 18),
        date(2025, 5, 26),
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
    ],
    2026: [
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),  # 4 July is a Saturday
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    ],
    2027: [
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),  # 19 June is a Saturday
        date(2027, 7, 5),  # 4 July is a Sunday
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),  # 25 December is a Saturday
    ],
}


@pytest.mark.parametrize("year", sorted(PUBLISHED))
def test_each_year_matches_the_published_calendar(year: int) -> None:
    assert h.nyse_holidays(year) == frozenset(PUBLISHED[year])


def test_new_years_day_on_a_saturday_is_not_kept_on_the_friday() -> None:
    # 1 January 2028 is a Saturday: the exchange stays open on Friday 31 December 2027.
    assert date(2027, 12, 31) not in h.nyse_holidays(2027)
    assert not any(d.month == 1 and d.day <= 3 for d in h.nyse_holidays(2028))
    assert h.is_trading_day(date(2027, 12, 31))


def test_new_years_day_on_a_sunday_is_kept_on_the_monday() -> None:
    assert date(2023, 1, 2) in h.nyse_holidays(2023)


def test_juneteenth_only_from_2022() -> None:
    assert date(2021, 6, 18) not in h.nyse_holidays(2021)
    assert date(2022, 6, 20) in h.nyse_holidays(2022)  # 19 June 2022 is a Sunday


@pytest.mark.parametrize(
    ("year", "sunday"),
    [(2024, date(2024, 3, 31)), (2025, date(2025, 4, 20)), (2026, date(2026, 4, 5)),
     (2027, date(2027, 3, 28)), (2038, date(2038, 4, 25)), (2285, date(2285, 3, 22))],
)  # fmt: skip
def test_easter(year: int, sunday: date) -> None:
    assert h.easter(year) == sunday


@pytest.mark.parametrize(
    ("day", "trading"),
    [
        (date(2026, 11, 25), True),  # Wednesday before Thanksgiving
        (date(2026, 11, 26), False),  # Thanksgiving
        (date(2026, 11, 27), True),  # the day after: an early close, still a trading day
        (date(2026, 11, 28), False),  # Saturday
        (date(2026, 11, 29), False),  # Sunday
        (date(2026, 4, 3), False),  # Good Friday
    ],
)
def test_is_trading_day(day: date, trading: bool) -> None:
    assert h.is_trading_day(day) is trading


@pytest.mark.parametrize(
    ("day", "close"),
    [
        (date(2026, 11, 27), time(13, 0)),  # the day after Thanksgiving
        (date(2026, 12, 24), time(13, 0)),  # Christmas Eve, a Thursday
        (date(2025, 7, 3), time(13, 0)),  # the day before Independence Day, a Thursday
        (date(2026, 7, 3), None),  # 4 July 2026 is a Saturday: the 3rd is the holiday itself
        (date(2027, 12, 24), None),  # 25 December 2027 is a Saturday: the 24th is the holiday
        (date(2027, 7, 2), time(16, 0)),  # 4 July 2027 is a Sunday: Friday the 2nd is ordinary
        (date(2026, 11, 25), time(16, 0)),
        (date(2026, 11, 26), None),  # Thanksgiving
        (date(2026, 11, 28), None),  # Saturday
    ],
)
def test_close_time(day: date, close: time | None) -> None:
    assert h.close_time(day) == close
