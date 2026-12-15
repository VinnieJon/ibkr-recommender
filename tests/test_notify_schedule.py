"""notify/schedule.py: when each process is next due, and the promise (Iter 7 t07).

Fixed moments only. The clocks this autumn: Kyiv and Berlin turned back on Sunday 25 October 2026
at 01:00 UTC (Kyiv EEST +3 → EET +2, Berlin CEST +2 → CET +1); New York on Sunday 1 November at
06:00 UTC (EDT −4 → EST −5). So the cycles run 15:45–22:15 Kyiv in the week between, and 16:45–23:15
from 2 November.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest

from trading_agent.config import CYCLE_TIMES_ET, NotifyConfig, NotifyProcess
from trading_agent.dashboard.cells import in_kyiv
from trading_agent.dashboard.freshness import next_slot
from trading_agent.notify.schedule import (
    CYCLES_A_DAY,
    ends_the_day,
    next_start,
    next_summary,
    promise,
    trading_day,
)


def utc(month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, second, tzinfo=timezone.utc)


DEFAULTS = NotifyConfig()


def test_after_fridays_last_cycle_the_next_is_mondays_first() -> None:
    # Friday 30 Oct, 16:16 EDT, the week's last cycle just reported. Monday's first cycle is 09:45
    # EST, the first after New York's change: 14:45 UTC — the watcher's deadline counts from it.
    friday = utc(10, 30, 20, 16)
    assert next_start("cycle", friday) == utc(11, 2, 14, 45)
    assert in_kyiv(next_start("cycle", friday)) == "Mon 2 Nov 16:45 Kyiv"


def test_the_european_change_moves_the_cycle_an_hour_earlier_in_kyiv() -> None:
    # Friday 23 Oct the first cycle is at 16:45 Kyiv (EEST); Monday 26 Oct at 15:45 (EET), the same
    # 09:45 in New York, which has not changed yet.
    assert in_kyiv(next_start("cycle", utc(10, 23, 12))) == "Fri 23 Oct 16:45 Kyiv"
    assert in_kyiv(next_start("cycle", utc(10, 23, 20, 16))) == "Mon 26 Oct 15:45 Kyiv"


def test_the_american_change_moves_it_back_an_hour_in_kyiv() -> None:
    # Friday 30 Oct the last cycle is 16:15 EDT, 22:15 Kyiv; Monday 2 Nov it is 16:15 EST, 23:15.
    assert in_kyiv(next_start("cycle", utc(10, 30, 20))) == "Fri 30 Oct 22:15 Kyiv"
    assert in_kyiv(next_start("cycle", utc(11, 2, 21))) == "Mon 2 Nov 23:15 Kyiv"


def test_a_run_early_in_the_day_and_one_late() -> None:
    # 09:46 EDT: the next cycle is 10:45, an hour away.
    early = utc(10, 27, 13, 46)
    assert next_start("cycle", early) == utc(10, 27, 14, 45)
    # 15:46 EDT: the next is the day's last, at 16:15, half an hour away.
    late = utc(10, 27, 19, 46)
    assert next_start("cycle", late) == utc(10, 27, 20, 15)


def test_a_start_is_strictly_after_the_moment() -> None:
    # Asked at 09:45:00 EDT exactly — the cycle starting now is not the next one.
    assert next_start("cycle", utc(10, 27, 13, 45)) == utc(10, 27, 14, 45)


def test_us_holidays_are_not_skipped() -> None:
    # Thanksgiving, Thursday 26 Nov: the timer starts the cycle anyway, so it is due.
    assert next_start("cycle", utc(11, 25, 21, 30)) == utc(11, 26, 14, 45)


@pytest.mark.parametrize(
    ("after", "start"),
    [
        # Saturday 24 Oct 03:30 CEST: 01:30 UTC, 04:30 Kyiv.
        pytest.param(utc(10, 23, 12), utc(10, 24, 1, 30), id="before the change"),
        # Sunday 25 Oct 03:30 CET, after Berlin's clock went back at 03:00: 02:30 UTC, 04:30 Kyiv.
        pytest.param(utc(10, 24, 12), utc(10, 25, 2, 30), id="the day of the change"),
        pytest.param(utc(10, 26, 12), utc(10, 27, 2, 30), id="after the change"),
    ],
)
def test_the_collection_at_0330_berlin_is_0430_kyiv_either_side(
    after: datetime, start: datetime
) -> None:
    assert next_start("collection", after) == start
    assert in_kyiv(start, with_day=False) == "04:30 Kyiv"


def test_the_selection_runs_daily_at_ten_kyiv() -> None:
    # 10:00 Kyiv is 08:00 UTC after 25 Oct, the weekend included.
    assert next_start("selection", utc(11, 7, 7)) == utc(11, 7, 8)
    assert next_start("selection", utc(11, 7, 8)) == utc(11, 8, 8)


@pytest.mark.parametrize(
    ("now", "line"),
    [
        # Before the open: today's summary — the 16:15 EDT cycle, its usual 5 minutes, the
        # dashboard's 10 — by 22:30 Kyiv.
        pytest.param(utc(10, 26, 12), "next by Mon 26 Oct 22:30 Kyiv", id="a morning"),
        # During the day, the same.
        pytest.param(utc(10, 26, 17), "next by Mon 26 Oct 22:30 Kyiv", id="midday"),
        # The last cycle itself, sending today's summary: it promises tomorrow's.
        pytest.param(utc(10, 26, 20, 15, 30), "next by Tue 27 Oct 22:30 Kyiv", id="the summary"),
        # After the close, still Monday in Kyiv.
        pytest.param(utc(10, 26, 20, 16), "next by Tue 27 Oct 22:30 Kyiv", id="after the close"),
        # After midnight in Kyiv, before the open: today's. The day is shown all the same: a message
        # may be delivered a day late (AC-03).
        pytest.param(utc(10, 27, 2), "next by Tue 27 Oct 22:30 Kyiv", id="the night"),
        # Friday after the close: Monday's, the first after New York's change.
        pytest.param(utc(10, 30, 20, 16), "next by Mon 2 Nov 23:30 Kyiv", id="the weekend"),
        pytest.param(utc(10, 31, 12), "next by Mon 2 Nov 23:30 Kyiv", id="Saturday"),
    ],
)
def test_the_promise_is_the_next_summarys_time(now: datetime, line: str) -> None:
    assert promise(now, DEFAULTS) == line


def test_the_next_summary_is_the_last_cycle_its_usual_time_and_the_dashboards_grace() -> None:
    # 16:15 EST + 5 + 10 minutes = 21:30 UTC.
    assert next_summary(utc(11, 2, 12), DEFAULTS) == utc(11, 2, 21, 30)


def test_a_slower_cycle_in_the_settings_moves_the_promise() -> None:
    # The promise is the latest time (AC-05): 16:15 EDT + 15 + 10 minutes, 22:40 Kyiv.
    slower = NotifyConfig.model_validate({"usual_minutes": {"cycle": 15}})
    assert next_summary(utc(10, 26, 12), slower) == utc(10, 26, 20, 40)
    assert promise(utc(10, 26, 12), slower) == "next by Mon 26 Oct 22:40 Kyiv"


def test_the_last_cycle_is_the_latest_time_whatever_the_order() -> None:
    assert max(CYCLE_TIMES_ET) == time(16, 15)
    assert CYCLES_A_DAY == 8


@pytest.mark.parametrize(
    ("started", "ends"),
    [
        # The 16:15 EDT cycle, started a few seconds late as a timer's are: the day's last.
        pytest.param(utc(10, 26, 20, 15, 4), True, id="the 16:15 cycle"),
        pytest.param(utc(10, 26, 19, 45, 4), False, id="the 15:45 cycle"),
        # One started by hand later the same evening is too — its summary's key tells it once a day.
        pytest.param(utc(10, 26, 23, 50), True, id="by hand at 19:50"),
        # 20:30 in New York is Tuesday in UTC, and still Monday's evening.
        pytest.param(utc(10, 27, 0, 30), True, id="Monday evening, Tuesday in UTC"),
        # After New York's midnight, before the open.
        pytest.param(utc(10, 27, 5), False, id="the night"),
        # Saturday at the hour: no cycle is scheduled, no summary.
        pytest.param(utc(10, 31, 20, 15, 4), False, id="Saturday"),
        # After New York's change, 16:15 EST is 21:15 UTC.
        pytest.param(utc(11, 2, 20, 15, 4), False, id="15:15 EST"),
        pytest.param(utc(11, 2, 21, 15, 4), True, id="16:15 EST"),
    ],
)
def test_the_day_ends_with_its_last_cycle(started: datetime, ends: bool) -> None:
    assert ends_the_day(started) is ends


def test_a_cycles_day_is_new_yorks() -> None:
    # 20:30 in New York on Monday is Tuesday in UTC and in Kyiv: the summary sums up Monday.
    assert trading_day(utc(10, 27, 0, 30)) == date(2026, 10, 26)
    assert trading_day(utc(10, 27, 13, 45)) == date(2026, 10, 27)


_BERLIN = ZoneInfo("Europe/Berlin")
_REPEATED = (time(2, 30),)  # 02:30 Berlin happens twice on 25 Oct: 00:30 UTC, then 01:30 UTC


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        pytest.param(utc(10, 25, 0, 15), utc(10, 25, 0, 30), id="before the first 02:30"),
        pytest.param(utc(10, 25, 0, 45), utc(10, 25, 1, 30), id="between the two"),
        # 02:15 the second time round: by the wall clock 02:30 is still to come, but its first
        # moment, 00:30 UTC, has passed — a search comparing in Berlin would return the past.
        pytest.param(utc(10, 25, 1, 15), utc(10, 25, 1, 30), id="after the first, wall clock lies"),
        pytest.param(utc(10, 25, 1, 45), utc(10, 26, 1, 30), id="after both"),
    ],
)
def test_a_slot_the_turned_back_hour_holds_twice(after: datetime, expected: datetime) -> None:
    found = next_slot(after, _REPEATED, _BERLIN, weekdays_only=False)
    assert found == expected
    assert found > after


@pytest.mark.parametrize("process", ["cycle", "collection", "selection"])
def test_a_moment_without_its_zone_is_refused(process: NotifyProcess) -> None:
    with pytest.raises(ValueError, match="time zone"):
        next_start(process, datetime(2026, 10, 27, 12))
    with pytest.raises(ValueError, match="time zone"):
        promise(datetime(2026, 10, 27, 12), DEFAULTS)
    with pytest.raises(ValueError, match="time zone"):
        ends_the_day(datetime(2026, 10, 27, 12))
