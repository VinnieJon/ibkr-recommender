"""When a month's selection is due (candidates sad §4; PRD §8 T9, AC-10): its first Saturday at
10:00 Kyiv, and again on each of the next six days while it has not succeeded. The weekday is the
settings' (`candidates.selection_weekday`); the hour is the timer's, which starts the selection
command every day (`deploy/systemd/trading-select.timer`), so it is a constant here, held to the
timer by a test as `config.CYCLE_TIMES_ET` is to the cycle's (t11).

Pure. The Candidates tab says when the next selection is due (:func:`next_due`); the selection
command decides by the same rule whether one is due today (:func:`due`).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

KYIV: Final = ZoneInfo("Europe/Kyiv")
# A month's selection is tried on its day and on each of this many days after it (PRD AC-10).
RETRY_DAYS: Final = 6
# The hour trading-select.timer starts the command, Kyiv time: 09:00 Europe/Berlin, which is 10:00
# in Kyiv all year, since Ukraine and the EU change their clocks on the same days (sad §7).
SELECTION_HOUR_KYIV: Final = 10

# Whether today's run forms the month's selection, and why not when it does not:
# - DUE: on the month's day, or within its retries, with no selection of the month succeeded;
# - SUCCEEDED: the month's selection succeeded already;
# - BEFORE_ITS_DAY: the month's day has not come;
# - PAST_ITS_RETRIES: its last retry day has passed, and it never succeeded: next month's.
Due = Literal["DUE", "SUCCEEDED", "BEFORE_ITS_DAY", "PAST_ITS_RETRIES"]


def month_of(day: date) -> str:
    """`2026-11`: the form a selection's month is stored in."""
    return f"{day.year:04d}-{day.month:02d}"


def first_weekday(year: int, month: int, weekday: int) -> date:
    """The month's first ``weekday`` — Python's numbering, 0 Monday to 6 Sunday."""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7)


def due(today: date, *, weekday: int, succeeded: bool) -> Due:
    """Whether the month of ``today``, a Kyiv date, has its selection due today: from its first
    ``weekday`` to :data:`RETRY_DAYS` days after it, both included, while none of the month's
    succeeded — so up to six retries after a failure."""
    if succeeded:
        return "SUCCEEDED"
    day = first_weekday(today.year, today.month, weekday)
    if today < day:
        return "BEFORE_ITS_DAY"
    if today > day + timedelta(days=RETRY_DAYS):
        return "PAST_ITS_RETRIES"
    return "DUE"


def _next_month(day: date) -> tuple[int, int]:
    return (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)


def next_due(
    now: datetime,
    *,
    weekday: int,
    hour: int = SELECTION_HOUR_KYIV,
    succeeded_month: str | None,
) -> datetime:
    """The next moment a selection is due after ``now``, in Kyiv time: this month's day while the
    month has no successful selection — or its next daily retry within the six days after it —
    else the next month's day. ``succeeded_month`` is the month of the latest successful one."""
    if now.tzinfo is None:
        raise ValueError(f"a moment carries its time zone: {now!r}")
    local = now.astimezone(KYIV)
    at = time(hour)

    def on(day: date) -> datetime:
        return datetime.combine(day, at, tzinfo=KYIV)

    today = local.date()
    day = first_weekday(today.year, today.month, weekday)
    if succeeded_month != month_of(today):
        if local < on(day):
            return on(day)
        last = day + timedelta(days=RETRY_DAYS)
        retry = today if local < on(today) else today + timedelta(days=1)
        if retry <= last:
            return on(retry)
    year, month = _next_month(today)
    return on(first_weekday(year, month, weekday))
