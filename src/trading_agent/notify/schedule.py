"""When each process is next due, and by when the user will next hear (iter7-notifications sad §4,
§8; PRD AC-05, AC-06).

Read from the agent's own schedule — the one its timers run on, each constant held equal to its
timer by a test — and never from a calendar kept by hand:
- the cycle: ``config.CYCLE_TIMES_ET``, New York time, Monday to Friday. US holidays are not
  skipped, because the timer does not skip them (Iter 6 PRD N1);
- the collection: ``config.COLLECTION_TIME``, Berlin time, every day;
- the selection: ``candidates.schedule.SELECTION_HOUR_KYIV``, every day — the timer starts the
  command daily, for the month's selection or its watch.

The search for a timer's next start is the dashboard's (:mod:`trading_agent.dashboard.freshness`)
and a time in Kyiv is written by its `cells.in_kyiv`, so a message and a tab never disagree on a
time.

Pure: no network, no database, no clock of its own — each function is handed the moment it reasons
from, and every moment it returns is in UTC.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Final, assert_never
from zoneinfo import ZoneInfo

from trading_agent.candidates.schedule import SELECTION_HOUR_KYIV
from trading_agent.config import (
    COLLECTION_TIME,
    COLLECTION_ZONE,
    CYCLE_TIMES_ET,
    CYCLE_ZONE,
    NotifyConfig,
    NotifyProcess,
)
from trading_agent.dashboard.cells import KYIV, aware, in_kyiv
from trading_agent.dashboard.freshness import GRACE, next_slot

# The cycle's zone: its timer's, and the trading day's (AC-09, AC-18).
NEW_YORK: Final = ZoneInfo(CYCLE_ZONE)
_BERLIN: Final = ZoneInfo(COLLECTION_ZONE)
_SELECTION_TIME: Final = time(SELECTION_HOUR_KYIV)
# The day's last cycle — the latest of the times, whatever their order — sends the day summary
# (PRD AC-09), of as many cycles as the timer starts on a weekday.
_LAST_CYCLE: Final = max(CYCLE_TIMES_ET)
CYCLES_A_DAY: Final = len(CYCLE_TIMES_ET)


def next_start(process: NotifyProcess, after: datetime) -> datetime:
    """When ``process`` is next started by its timer, strictly after ``after``."""
    match process:
        case "cycle":
            return next_slot(after, CYCLE_TIMES_ET, NEW_YORK, weekdays_only=True)
        case "collection":
            return next_slot(after, (COLLECTION_TIME,), _BERLIN, weekdays_only=False)
        case "selection":
            return next_slot(after, (_SELECTION_TIME,), KYIV, weekdays_only=False)
        case _:  # pragma: no cover — mypy proves it unreachable
            assert_never(process)


def trading_day(moment: datetime) -> date:
    """The New York day ``moment`` falls on: a cycle's day, which its summary sums up (AC-09)."""
    return aware(moment).astimezone(NEW_YORK).date()


def ends_the_day(started: datetime) -> bool:
    """Whether a cycle started at ``started`` is the day's last by the schedule, and so sends the day
    summary whatever its outcome (AC-09; sad §6 flow 4): a weekday in New York, at or after its last
    cycle's time. A cycle started by hand later the same evening is too — the summary is told once a
    New York day all the same (its once-only key, :func:`notify.changes.day_summary`)."""
    local = aware(started).astimezone(NEW_YORK)
    return local.weekday() < 5 and local.time() >= _LAST_CYCLE


def next_summary(after: datetime, notify: NotifyConfig) -> datetime:
    """When the next day summary is due after ``after``: the next weekday's last cycle, its usual
    run time from the settings, and the dashboard's grace for a cycle at work (AC-05, AC-09).

    A slower cycle in the settings moves the promise with it, so it stays the latest time. The
    summary a last cycle is sending names the next weekday's, not its own.
    """
    last = next_slot(after, (_LAST_CYCLE,), NEW_YORK, weekdays_only=True)
    return last + timedelta(minutes=notify.usual_minutes.of("cycle")) + GRACE


def promise(now: datetime, notify: NotifyConfig) -> str:
    """`next by Mon 26 Oct 22:30 Kyiv`: the line every message ends with (AC-05). A latest time,
    never one a message is merely likely by.

    Always with its day, unlike the tab's "next write by": a message is stored as it is written and
    may reach the phone a day later (AC-03), when a bare `22:30 Kyiv` would read as that day's.
    """
    return f"next by {in_kyiv(next_summary(now, notify))}"
