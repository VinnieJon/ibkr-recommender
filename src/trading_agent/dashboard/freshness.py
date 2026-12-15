"""When a tab was written and by when the next write is due (PRD AC-09, AC-13).

"By" is the next scheduled start plus the longest a healthy cycle runs, ten minutes (PRD N2): a
cycle still at work is never shown as late, and a past "by" means the agent stopped. The schedule is
the cycle timer's, held in config.CYCLE_TIMES_ET in New York time; the user reads Kyiv time.

The search for a timer's next start is shared with Iter 7's :mod:`trading_agent.notify.schedule`,
which imports it from here.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Final
from zoneinfo import ZoneInfo

from trading_agent.config import CYCLE_TIMES_ET, CYCLE_ZONE
from trading_agent.dashboard.cells import KYIV, aware, in_kyiv

GRACE: Final = timedelta(minutes=10)
_NEW_YORK: Final = ZoneInfo(CYCLE_ZONE)


def next_slot(
    after: datetime, times: tuple[time, ...], zone: ZoneInfo, *, weekdays_only: bool
) -> datetime:
    """The first of ``times`` in ``zone`` strictly after ``after``, in UTC.

    Compared in UTC: Python compares two moments in one zone by their wall clocks, so in the hour a
    clock is turned back a slot already past could read as still to come. A slot that hour holds
    twice is tried at both of its moments, the earlier first.
    """
    moment = aware(after).astimezone(timezone.utc)
    local_day = moment.astimezone(zone).date()
    for ahead in range(8):
        day = local_day + timedelta(days=ahead)
        if weekdays_only and day.weekday() >= 5:
            continue
        starts = sorted(
            {
                datetime.combine(day, at, tzinfo=zone).replace(fold=fold).astimezone(timezone.utc)
                for at in times
                for fold in (0, 1)
            }
        )
        for start in starts:
            if start > moment:
                return start
    raise AssertionError("a week always holds a weekday")  # pragma: no cover


def by_in_kyiv(due: datetime, now: datetime) -> str:
    """`18:55 Kyiv`, or `Mon 19 Oct 16:55 Kyiv` when ``due`` is not on ``now``'s day in Kyiv."""
    same_day = aware(due).astimezone(KYIV).date() == aware(now).astimezone(KYIV).date()
    return in_kyiv(due, with_day=not same_day)


def next_write_by(now: datetime) -> datetime:
    """The next scheduled start after ``now``, Monday to Friday in New York, plus the grace."""
    return next_slot(now, CYCLE_TIMES_ET, _NEW_YORK, weekdays_only=True) + GRACE


def freshness_line(now: datetime, *, prices: bool = False) -> str:
    """`Written Mon 19 Oct 17:46 Kyiv · next write by 18:55 Kyiv`, the day shown when it differs."""
    line = f"Written {in_kyiv(now)} · next write by {by_in_kyiv(next_write_by(now), now)}"
    return line + " · prices delayed about 15 minutes" if prices else line
