"""The New York Stock Exchange's trading days and closing times, by rule (iter7-notifications PRD
AC-13: the earnings notice counts trading days; owner, 2026-10-26).

A *trading day* here is a day the NYSE opens, by its calendar's rules — not the *session* of
`CONTEXT.md`, which belongs to scoring. Computed from each holiday's rule, never from a list kept
by hand (idea-brief: no holiday calendar kept by hand), so it needs no update from year to year:

- New Year's Day, 1 January — on a Sunday the Monday after; on a Saturday not observed at all, as
  the exchange keeps the last day of the year open (NYSE Rule 7.2);
- Martin Luther King Jr. Day, the third Monday of January;
- Washington's Birthday, the third Monday of February;
- Good Friday, the Friday before Easter Sunday;
- Memorial Day, the last Monday of May;
- Juneteenth, 19 June, from 2022;
- Independence Day, 4 July;
- Labor Day, the first Monday of September;
- Thanksgiving Day, the fourth Thursday of November;
- Christmas Day, 25 December.

A fixed-date holiday on a Saturday is kept the Friday before, on a Sunday the Monday after — New
Year's Day on a Saturday excepted, as above. The exchange closes at 13:00 New York time, not 16:00,
on 3 July when it is a trading day, on the day after Thanksgiving, and on 24 December when it is a
trading day.

What no rule foresees is not known here until the code learns it: a one-off closure — a national
day of mourning, as on 9 January 2025 — or a holiday added by law. A week with one gives the
earnings notice one trading day ahead of the report instead of two. The cycle's own timer runs on
every weekday, holidays included (t07); only the earnings notice counts trading days.

Pure: no clock, no network.
"""

from __future__ import annotations

import calendar
from datetime import date, time, timedelta
from functools import cache
from typing import Final

# Light to import — the selection's schedule holds only dates, no store: the month's first weekday.
from trading_agent.candidates.schedule import first_weekday

JUNETEENTH_FROM: Final = 2022
OPEN_UNTIL: Final = time(16, 0)  # an ordinary trading day's close, New York time
EARLY_CLOSE: Final = time(13, 0)


def _observed(day: date) -> date:
    """A fixed-date holiday as the exchange keeps it: Saturday's on the Friday, Sunday's on Monday."""
    if day.weekday() == calendar.SATURDAY:
        return day - timedelta(days=1)
    if day.weekday() == calendar.SUNDAY:
        return day + timedelta(days=1)
    return day


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    """The ``n``-th ``weekday`` (``calendar.MONDAY`` …) of a month."""
    return first_weekday(year, month, weekday) + timedelta(weeks=n - 1)


def _last(year: int, month: int, weekday: int) -> date:
    """The last ``weekday`` (``calendar.MONDAY`` …) of a month."""
    end = date(year, month, calendar.monthrange(year, month)[1])
    return end - timedelta(days=(end.weekday() - weekday) % 7)


def easter(year: int) -> date:
    """Easter Sunday of the Gregorian calendar (the anonymous algorithm: Meeus, Jones, Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month, day = divmod(h + el - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _thanksgiving(year: int) -> date:
    return _nth(year, 11, calendar.THURSDAY, 4)


@cache
def _holidays(year: int) -> frozenset[date]:
    days = {
        _nth(year, 1, calendar.MONDAY, 3),  # Martin Luther King Jr. Day
        _nth(year, 2, calendar.MONDAY, 3),  # Washington's Birthday
        easter(year) - timedelta(days=2),  # Good Friday
        _last(year, 5, calendar.MONDAY),  # Memorial Day
        _observed(date(year, 7, 4)),  # Independence Day
        _nth(year, 9, calendar.MONDAY, 1),  # Labor Day
        _thanksgiving(year),  # Thanksgiving Day
        _observed(date(year, 12, 25)),  # Christmas Day
    }
    new_year = date(year, 1, 1)
    if new_year.weekday() != calendar.SATURDAY:  # on a Saturday not observed (NYSE Rule 7.2)
        days.add(_observed(new_year))
    if year >= JUNETEENTH_FROM:
        days.add(_observed(date(year, 6, 19)))
    return frozenset(days)


def nyse_holidays(year: int) -> frozenset[date]:
    """The exchange's full-day holidays falling in ``year``, each as observed."""
    return _holidays(year)


def is_trading_day(day: date) -> bool:
    """Whether the NYSE opens on ``day`` (a trading day, by rule): Monday to Friday, not a holiday."""
    return day.weekday() < calendar.SATURDAY and day not in _holidays(day.year)


def close_time(day: date) -> time | None:
    """When the NYSE closes on ``day``, New York time: 13:00 on its early-close days, 16:00 on any
    other trading day, ``None`` on a day it does not open."""
    if not is_trading_day(day):
        return None
    early = {
        date(day.year, 7, 3),  # the day before Independence Day, when it is a trading day
        _thanksgiving(day.year) + timedelta(days=1),  # the day after Thanksgiving
        date(day.year, 12, 24),  # Christmas Eve, when it is a trading day
    }
    return EARLY_CLOSE if day in early else OPEN_UNTIL
