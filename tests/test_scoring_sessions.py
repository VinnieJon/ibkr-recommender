"""Sessions, entry and exit (Iter 4 t16; sad.md §8 and §10, PRD AC-03 and N6).

The calendar is an index fund's history built to match the exchange's own from June 2025 to
January 2026: weekdays without Juneteenth, Independence Day, Labor Day, Thanksgiving, Christmas,
New Year's Day and Martin Luther King Jr. Day. Moments are written in New York time, through a
zone, so the tests cover both standard and daylight time.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from trading_agent.scoring.method import NEW_YORK, SESSION_OPEN, WINDOW_DAYS
from trading_agent.scoring.sessions import SessionCalendar
from trading_agent.state.disclosure_store import DailyBar

FIRST = date(2025, 6, 2)
LAST = date(2026, 1, 30)
HOLIDAYS = frozenset(
    {
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
        date(2026, 1, 1),
        date(2026, 1, 19),
    }
)
FETCHED = datetime(2026, 1, 31, 6, 0, tzinfo=timezone.utc)


def index_bar(session: date, **overrides: Any) -> DailyBar:
    row: dict[str, Any] = {
        "instrument": "SPY",
        "session": session,
        "raw_open": 600.0,
        "raw_high": 605.0,
        "raw_low": 598.0,
        "raw_close": 603.0,
        "adj_open": 600.0,
        "adj_close": 603.0,
        "source": "BROKER",
        "fetched_at": FETCHED,
    }
    return DailyBar(**(row | overrides))


def exchange_days(first: date = FIRST, last: date = LAST) -> list[date]:
    days = (first + timedelta(days=n) for n in range((last - first).days + 1))
    return [d for d in days if d.weekday() < 5 and d not in HOLIDAYS]


@pytest.fixture
def calendar() -> SessionCalendar:
    return SessionCalendar.from_bars([index_bar(d) for d in exchange_days()])


def ny(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=NEW_YORK)


# ------------------------------------------------------------------------ the calendar
def test_the_calendar_is_the_index_history(calendar: SessionCalendar) -> None:
    assert calendar.first == FIRST
    assert calendar.last == LAST


def test_bars_of_two_instruments_are_refused() -> None:
    with pytest.raises(ValueError, match="one index fund"):
        SessionCalendar.from_bars([index_bar(FIRST), index_bar(FIRST, instrument="IWM")])


def test_a_company_s_bars_are_refused() -> None:
    # A halted company's missing days would become holidays.
    with pytest.raises(ValueError, match="one index fund"):
        SessionCalendar.from_bars([index_bar(FIRST, instrument="0000000001")])


def test_an_empty_history_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one session"):
        SessionCalendar.from_bars([])


def test_sessions_are_sorted_and_deduplicated() -> None:
    days = [date(2025, 6, 4), date(2025, 6, 2), date(2025, 6, 4), date(2025, 6, 3)]
    calendar = SessionCalendar(days)
    assert (calendar.first, calendar.last) == (date(2025, 6, 2), date(2025, 6, 4))
    assert calendar.previous_session(date(2025, 6, 4)) == date(2025, 6, 3)


# ------------------------------------------------------------------------ entry (AC-03, N6)
# The four acceptance times of sad.md §10, on Tuesday 25 November 2025 (standard time).
@pytest.mark.parametrize(
    ("accepted_at", "entry"),
    [
        pytest.param(ny(2025, 11, 25, 8), date(2025, 11, 25), id="before the open"),
        pytest.param(ny(2025, 11, 25, 11), date(2025, 11, 26), id="during the session"),
        pytest.param(ny(2025, 11, 25, 16, 30), date(2025, 11, 26), id="after the close"),
        pytest.param(ny(2025, 11, 25, 21, 30), date(2025, 11, 26), id="21:30 carrying that date"),
    ],
)
def test_entry_is_the_first_open_after_acceptance(
    calendar: SessionCalendar, accepted_at: datetime, entry: date
) -> None:
    assert calendar.entry_session(accepted_at) == entry


def test_entry_skips_a_holiday(calendar: SessionCalendar) -> None:
    # Accepted the evening before Thanksgiving: Thursday is no session, so Friday's open.
    assert calendar.entry_session(ny(2025, 11, 26, 17)) == date(2025, 11, 28)
    # The morning of the holiday itself, before what would have been the open.
    assert calendar.entry_session(ny(2025, 11, 27, 8)) == date(2025, 11, 28)


def test_entry_after_a_weekend(calendar: SessionCalendar) -> None:
    assert calendar.entry_session(ny(2025, 11, 21, 18)) == date(2025, 11, 24)
    assert calendar.entry_session(ny(2025, 11, 22, 10)) == date(2025, 11, 24)


def test_an_acceptance_at_the_open_enters_at_the_next_one(calendar: SessionCalendar) -> None:
    at_open = datetime.combine(date(2025, 11, 25), SESSION_OPEN, tzinfo=NEW_YORK)
    assert calendar.entry_session(at_open) == date(2025, 11, 26)
    assert calendar.entry_session(at_open - timedelta(seconds=1)) == date(2025, 11, 25)
    assert calendar.entry_session(at_open + timedelta(microseconds=1)) == date(2025, 11, 26)


@pytest.mark.parametrize(
    ("accepted_at", "entry"),
    [
        # 13:45 UTC is 08:45 in standard time, before the open ...
        pytest.param(
            datetime(2025, 11, 25, 13, 45, tzinfo=timezone.utc), date(2025, 11, 25), id="EST"
        ),
        # ... and 09:45 in daylight time, after it.
        pytest.param(
            datetime(2025, 7, 8, 13, 45, tzinfo=timezone.utc), date(2025, 7, 9), id="EDT"
        ),
        # 21:30 in New York is already the next day in UTC; the entry is still the next session.
        pytest.param(
            datetime(2025, 11, 26, 2, 30, tzinfo=timezone.utc), date(2025, 11, 26), id="UTC date"
        ),
    ],
)
def test_entry_is_judged_in_new_york_time(
    calendar: SessionCalendar, accepted_at: datetime, entry: date
) -> None:
    assert calendar.entry_session(accepted_at) == entry


def test_no_entry_is_ever_before_acceptance(calendar: SessionCalendar) -> None:
    # N6, swept: every half hour from Monday 24 November to the Monday after Thanksgiving.
    moment = ny(2025, 11, 24, 0)
    while moment < ny(2025, 12, 1, 0):
        entry = calendar.entry_session(moment)
        assert entry is not None
        assert datetime.combine(entry, SESSION_OPEN, tzinfo=NEW_YORK) > moment
        moment += timedelta(minutes=30)


def test_entry_past_the_calendar_is_not_yet_known(calendar: SessionCalendar) -> None:
    # After the last session's open, the next session is not in the history yet.
    assert calendar.entry_session(ny(2026, 1, 30, 10)) is None
    assert calendar.entry_session(ny(2026, 2, 2, 8)) is None
    assert calendar.entry_session(ny(2026, 1, 30, 9)) == LAST


def test_entry_before_the_calendar_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="before the calendar's first session"):
        calendar.entry_session(ny(2025, 5, 30, 18))


def test_a_naive_acceptance_time_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="timezone"):
        calendar.entry_session(datetime(2025, 11, 25, 8))


# ------------------------------------------------------------------------ exit
def test_the_window_is_thirty_calendar_days() -> None:
    assert WINDOW_DAYS == 30


@pytest.mark.parametrize(
    ("entry", "exit_"),
    [
        # Day 30 is Sunday 23 November: the Friday before.
        pytest.param(date(2025, 10, 24), date(2025, 11, 21), id="across a weekend"),
        # Day 30 is Thanksgiving: the Wednesday before.
        pytest.param(date(2025, 10, 28), date(2025, 11, 26), id="across a holiday"),
        # Day 30 is New Year's Day.
        pytest.param(date(2025, 12, 2), date(2025, 12, 31), id="across New Year"),
        # Day 30 is a session: that one.
        pytest.param(date(2025, 11, 3), date(2025, 12, 3), id="on a session"),
    ],
)
def test_exit_is_the_last_session_by_day_thirty(
    calendar: SessionCalendar, entry: date, exit_: date
) -> None:
    assert calendar.exit_session(entry) == exit_


def test_exit_past_the_calendar_is_not_yet_known(calendar: SessionCalendar) -> None:
    # Day 30 of 5 January is Wednesday 4 February, after the last session: one may still come.
    assert calendar.exit_session(date(2026, 1, 5)) is None
    # Day 30 of 31 December is 30 January, the last session itself.
    assert calendar.exit_session(date(2025, 12, 31)) == LAST


def test_exit_on_the_weekend_after_the_calendar_is_known(calendar: SessionCalendar) -> None:
    # Day 30 of 2 January is Sunday 1 February: no session can fall between it and Friday's.
    assert calendar.exit_session(date(2026, 1, 2)) == LAST


def test_exit_from_a_day_that_is_not_a_session_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="not a session"):
        calendar.exit_session(date(2025, 11, 27))


# ------------------------------------------------------------------------ previous session
@pytest.mark.parametrize(
    ("day", "previous"),
    [
        pytest.param(date(2025, 11, 25), date(2025, 11, 24), id="a weekday"),
        pytest.param(date(2025, 11, 24), date(2025, 11, 21), id="a Monday"),
        pytest.param(date(2025, 11, 28), date(2025, 11, 26), id="after a holiday"),
        pytest.param(date(2025, 11, 22), date(2025, 11, 21), id="a Saturday"),
        pytest.param(date(2026, 1, 31), LAST, id="the day after the last session"),
    ],
)
def test_previous_session(calendar: SessionCalendar, day: date, previous: date) -> None:
    assert calendar.previous_session(day) == previous


def test_previous_session_past_the_calendar_is_not_yet_known(calendar: SessionCalendar) -> None:
    # Monday 2 February: the weekend before it is known to hold no session, so Friday's.
    assert calendar.previous_session(date(2026, 2, 2)) == LAST
    # Tuesday 3 February: Monday's session is not in the history yet.
    assert calendar.previous_session(date(2026, 2, 3)) is None


def test_a_calendar_ending_on_a_thursday_vouches_for_nothing_after_it() -> None:
    # Friday may be a holiday or simply not fetched yet; only a weekend is never a session.
    calendar = SessionCalendar(exchange_days(last=date(2025, 11, 20)))
    assert calendar.previous_session(date(2025, 11, 21)) == date(2025, 11, 20)
    assert calendar.previous_session(date(2025, 11, 22)) is None
    assert calendar.exit_session(date(2025, 10, 22)) is None  # day 30 is that Friday


def test_previous_session_before_the_calendar_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="no session before"):
        calendar.previous_session(FIRST)
