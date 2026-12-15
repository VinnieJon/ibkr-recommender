"""The exchange's sessions, counted (portfolio progress PRD AC-12, AC-14): the days the New York
Stock Exchange opens, by its holiday rules (``notify.holidays``) — a verdict's 20 sessions, the
session before a point, and the rows of the Progress tab's chart, a gap where a session has no point.

Pure: no clock.
"""

from __future__ import annotations

from datetime import date, timedelta

from trading_agent.notify.holidays import is_trading_day


def previous_session(day: date) -> date:
    """The session before ``day``."""
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def nth_session_after(day: date, n: int) -> date:
    """The ``n``th session after ``day``: the one a verdict is fixed at."""
    if n < 1:
        raise ValueError(f"a count of sessions from 1, not {n}")
    for _ in range(n):
        day += timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
    return day


def sessions_between(after: date, through: date) -> int:
    """The sessions after ``after`` up to ``through``: none when ``through`` is not later."""
    return len(sessions_from(after + timedelta(days=1), through))


def sessions_from(first: date, last: date) -> list[date]:
    """Every session from ``first`` to ``last``, both included, oldest first."""
    days: list[date] = []
    day = first
    while day <= last:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days
