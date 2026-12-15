"""Size class (Iter 4 t16; CONTEXT.md: size class, sad.md §8, data-model.md rule R-2).

Synthetic identifiers only (data-model.md § Test fixtures). 50 million shares at $100.00 is exactly
the $5 billion boundary.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from trading_agent.scoring.sessions import SessionCalendar
from trading_agent.scoring.method import SIZE_BOUNDARY_USD
from trading_agent.scoring.size import size_class
from trading_agent.state.disclosure_store import DailyBar, SharesOutstanding

ISSUER = "0000000001"
OTHER = "0000000002"
FETCHED = datetime(2026, 1, 31, 6, 0, tzinfo=timezone.utc)
# Monday 24 to Wednesday 26 November 2025, then Friday 28: Thanksgiving is no session.
SESSIONS = [date(2025, 11, d) for d in (21, 24, 25, 26, 28)]
PURCHASED = date(2025, 11, 26)
PREVIOUS = date(2025, 11, 25)


def bar(session: date = PREVIOUS, **overrides: Any) -> DailyBar:
    row: dict[str, Any] = {
        "instrument": ISSUER,
        "session": session,
        "raw_open": 99.0,
        "raw_high": 101.0,
        "raw_low": 98.0,
        "raw_close": 100.0,
        "adj_open": 49.5,
        "adj_close": 50.0,
        "source": "BROKER",
        "fetched_at": FETCHED,
    }
    return DailyBar(**(row | overrides))


def shares(as_of: date = date(2025, 10, 20), **overrides: Any) -> SharesOutstanding:
    # Filed a week after its cover date unless a test says otherwise, as a 10-Q usually is.
    row: dict[str, Any] = {
        "issuer_cik": ISSUER,
        "as_of": as_of,
        "shares": 50_000_000.0,
        "accession": "0000000001-25-000099",
        "filed_date": as_of + timedelta(days=7),
        "basis": "COVER",
    }
    return SharesOutstanding(**(row | overrides))


@pytest.fixture
def calendar() -> SessionCalendar:
    return SessionCalendar(SESSIONS)


def test_the_boundary_is_five_billion() -> None:
    assert SIZE_BOUNDARY_USD == 5_000_000_000


@pytest.mark.parametrize(
    ("raw_close", "expected"),
    [
        pytest.param(99.99, "SMALL", id="just below"),
        pytest.param(100.0, "LARGE", id="at"),
        pytest.param(100.01, "LARGE", id="just above"),
    ],
)
def test_size_class_against_the_boundary(
    calendar: SessionCalendar, raw_close: float, expected: str
) -> None:
    result = size_class(ISSUER, [shares()], [bar(raw_close=raw_close)], calendar, PURCHASED)
    assert result == expected


def test_no_reported_shares_gives_no_size_class(calendar: SessionCalendar) -> None:
    assert size_class(ISSUER, [], [bar()], calendar, PURCHASED) is None


def test_shares_filed_on_or_after_the_purchase_are_not_used(calendar: SessionCalendar) -> None:
    later = [
        shares(as_of=date(2025, 11, 14), filed_date=PURCHASED),
        shares(as_of=date(2025, 11, 20), filed_date=date(2025, 11, 27)),
        shares(as_of=date(2025, 12, 31)),
    ]
    assert size_class(ISSUER, later, [bar()], calendar, PURCHASED) is None


def test_a_balance_sheet_count_sizes_the_company_like_a_cover_count(
    calendar: SessionCalendar,
) -> None:
    # A company with no cover-page count is sized from its balance sheet's (tracker O16): the count
    # is dated at the period's end, and used from its filing date like any other.
    balance = [shares(as_of=date(2025, 9, 30), filed_date=PREVIOUS, basis="BALANCE_SHEET")]
    assert size_class(ISSUER, balance, [bar()], calendar, PURCHASED) == "LARGE"


def test_a_count_filed_the_day_before_the_purchase_is_used(calendar: SessionCalendar) -> None:
    filed = [shares(as_of=date(2025, 11, 20), filed_date=PREVIOUS)]
    assert size_class(ISSUER, filed, [bar()], calendar, PURCHASED) == "LARGE"


# O9, the owner's decision of 2026-10-12: a 10-Q dated 1 November but filed on 7 November is not
# public on 4 November. 60 million shares at $100 is large; 40 million, small.
NOVEMBER = SessionCalendar([date(2025, 10, 31), *(date(2025, 11, d) for d in (3, 4, 5, 6, 7, 10))])
SUMMER = shares(as_of=date(2025, 7, 25), filed_date=date(2025, 8, 1), shares=60_000_000.0)
AUTUMN = shares(as_of=date(2025, 11, 1), filed_date=date(2025, 11, 7), shares=40_000_000.0)


@pytest.mark.parametrize(
    ("purchased_on", "expected"),
    [
        pytest.param(date(2025, 11, 4), "LARGE", id="after the cover date, before the filing"),
        pytest.param(date(2025, 11, 7), "LARGE", id="on the filing day"),
        pytest.param(date(2025, 11, 10), "SMALL", id="after the filing"),
    ],
)
def test_a_count_is_used_only_once_it_was_filed(purchased_on: date, expected: str) -> None:
    previous = NOVEMBER.previous_session(purchased_on)
    assert previous is not None
    bars = [bar(previous)]
    assert size_class(ISSUER, [SUMMER, AUTUMN], bars, NOVEMBER, purchased_on) == expected


def test_the_latest_report_before_the_purchase_counts(calendar: SessionCalendar) -> None:
    # An older report of 60 million would make it large; the newer one of 40 million, small.
    reports = [
        shares(as_of=date(2025, 7, 20), shares=60_000_000.0),
        shares(as_of=date(2025, 10, 20), shares=40_000_000.0),
        shares(as_of=date(2026, 1, 20), shares=90_000_000.0),
    ]
    assert size_class(ISSUER, reports, [bar()], calendar, PURCHASED) == "SMALL"


def test_the_close_is_the_raw_one_of_the_session_before(calendar: SessionCalendar) -> None:
    # The adjusted close (50.0) would make it small, and so would the purchase day's own close.
    bars = [bar(PREVIOUS), bar(PURCHASED, raw_close=90.0)]
    assert size_class(ISSUER, [shares()], bars, calendar, PURCHASED) == "LARGE"


def test_a_monday_purchase_uses_friday(calendar: SessionCalendar) -> None:
    bars = [bar(date(2025, 11, 21), raw_close=120.0)]
    assert size_class(ISSUER, [shares()], bars, calendar, date(2025, 11, 24)) == "LARGE"


def test_after_a_holiday_the_session_before_it(calendar: SessionCalendar) -> None:
    bars = [bar(date(2025, 11, 26), raw_close=80.0)]
    assert size_class(ISSUER, [shares()], bars, calendar, date(2025, 11, 28)) == "SMALL"


def test_no_close_on_the_session_before_gives_no_size_class(calendar: SessionCalendar) -> None:
    # A halted stock, or a day not fetched: never another day's close.
    assert size_class(ISSUER, [shares()], [bar(date(2025, 11, 24))], calendar, PURCHASED) is None


def test_no_raw_close_gives_no_size_class(calendar: SessionCalendar) -> None:
    # The source gave only adjusted prices (rule R-2): they are never used for market value.
    assert size_class(ISSUER, [shares()], [bar(raw_close=None)], calendar, PURCHASED) is None


def test_a_correction_counts_once_it_was_filed(calendar: SessionCalendar) -> None:
    # 50 million as first filed on 27 October: large at $100. A 10-Q/A for the same cover date,
    # filed on 24 November, says 40 million: small — from the day after its filing.
    corrected = shares(shares=40_000_000.0, filed_date=date(2025, 11, 24))
    reports = [shares(), corrected]
    friday = [bar(date(2025, 11, 21))]
    assert size_class(ISSUER, reports, friday, calendar, date(2025, 11, 24)) == "LARGE"
    assert size_class(ISSUER, reports, [bar()], calendar, PURCHASED) == "SMALL"


def test_two_share_counts_on_one_date_are_refused(calendar: SessionCalendar) -> None:
    reports = [shares(), shares(shares=40_000_000.0, accession="0000000001-25-000100")]
    with pytest.raises(ValueError, match="2 share counts"):
        size_class(ISSUER, reports, [bar()], calendar, PURCHASED)


def test_one_count_given_twice_is_one_count(calendar: SessionCalendar) -> None:
    reports = [shares(), shares(accession="0000000001-25-000100")]
    assert size_class(ISSUER, reports, [bar()], calendar, PURCHASED) == "LARGE"


def test_two_bars_for_one_session_are_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="2 bars"):
        size_class(ISSUER, [shares()], [bar(), bar(raw_close=10.0)], calendar, PURCHASED)


@pytest.mark.parametrize(
    ("reports", "bars"),
    [
        pytest.param([shares(issuer_cik=OTHER)], [bar()], id="shares"),
        pytest.param([shares()], [bar(instrument=OTHER)], id="bars"),
        pytest.param([shares()], [bar(instrument="SPY")], id="the index"),
    ],
)
def test_another_company_s_rows_are_refused(
    calendar: SessionCalendar, reports: list[SharesOutstanding], bars: list[DailyBar]
) -> None:
    with pytest.raises(ValueError, match="passed to size"):
        size_class(ISSUER, reports, bars, calendar, PURCHASED)


def test_a_calendar_that_ends_before_the_purchase_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="calendar ends"):
        size_class(ISSUER, [shares()], [bar()], calendar, date(2025, 12, 2))


def test_a_monday_purchase_after_the_calendar_s_last_friday(calendar: SessionCalendar) -> None:
    # The calendar ends on Friday 28 November; the weekend after it holds no session.
    bars = [bar(date(2025, 11, 28), raw_close=120.0)]
    assert size_class(ISSUER, [shares()], bars, calendar, date(2025, 12, 1)) == "LARGE"


def test_a_calendar_that_starts_at_the_purchase_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="no session before"):
        size_class(ISSUER, [shares()], [bar()], calendar, SESSIONS[0])
