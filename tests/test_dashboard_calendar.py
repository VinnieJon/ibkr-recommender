"""The Calendar tab and the Earnings column's dates (Iter 6 t14; PRD AC-19, AC-20)."""

from __future__ import annotations

from datetime import date, datetime, timezone

from trading_agent.dashboard.calendar import EXPECTED, calendar_tab, next_reports
from trading_agent.dashboard.cells import NO_CALENDAR, NO_DATE, serial_date
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.earnings.models import EarningsDate

UTC = timezone.utc
NOW = datetime(2026, 10, 19, 14, 46, tzinfo=UTC)  # Mon 17:46 Kyiv
CHECK = "Earnings: checked at …"


def _date(symbol: str, day: date, time: str | None = None) -> EarningsDate:
    return EarningsDate(symbol=symbol, report_date=day, time_of_day=time,  # type: ignore[arg-type]
                        fiscal_date_ending=None)


def test_each_holding_gets_its_next_report_from_today_matched_as_the_agent_matches() -> None:
    calendar = [
        _date("NUKO", date(2026, 8, 20)),  # past
        _date("NUKO", date(2027, 2, 24)),
        _date("NUKO", date(2026, 11, 18)),
        _date("BRK.B", date(2026, 11, 6)),
        _date("TSLA", date(2026, 10, 21)),  # not held
    ]
    reports = next_reports(["NUKO", "BRK B", "TSM"], calendar, NOW)
    assert reports.keys() == {"NUKO", "BRK B", "TSM"}
    assert reports["NUKO"] is not None and reports["NUKO"].report_date == date(2026, 11, 18)
    assert reports["BRK B"] is not None and reports["BRK B"].symbol == "BRK.B"
    assert reports["TSM"] is None


def test_today_is_the_users_day_in_kyiv() -> None:
    # 22:30 UTC on Monday is already Tuesday in Kyiv: Monday's report is past.
    late = datetime(2026, 10, 19, 22, 30, tzinfo=UTC)
    calendar = [_date("KO", date(2026, 10, 19)), _date("KO", date(2027, 1, 20))]
    assert next_reports(["KO"], calendar, NOW)["KO"] == calendar[0]
    assert next_reports(["KO"], calendar, late)["KO"] == calendar[1]


def test_the_calendar_shows_the_soonest_first_and_says_its_dates_are_expected() -> None:
    reports = {
        "NUKO": _date("NUKO", date(2026, 11, 18)),
        "TSM": None,
        "KO": _date("KO", date(2026, 10, 27), "pre-market"),
        "AAPL": _date("AAPL", date(2026, 10, 29), "post-market"),
    }
    tab = calendar_tab(
        reports, NOW, read_on=date(2026, 10, 19), collection="Collection finished …", check=CHECK
    )
    assert tab.lines[1:] == (
        "Collection finished …",
        EXPECTED,
        "Earnings: checked at … · showing the calendar read 19 Oct 2026",
    )
    assert tab.rows == (
        ("KO", serial_date(date(2026, 10, 27)), 8, "before the open"),
        ("AAPL", serial_date(date(2026, 10, 29)), 10, "after the close"),
        ("NUKO", serial_date(date(2026, 11, 18)), 30, None),
        ("TSM", NO_DATE, None, None),
    )


def test_a_failed_check_still_dates_the_calendar_the_tab_shows() -> None:
    failed = "Earnings: last succeeded at 16 Oct 2026 06:40 Kyiv; latest failed at …: limit"
    tab = calendar_tab({"KO": None}, NOW, read_on=date(2026, 10, 16), collection="…", check=failed)
    assert tab.lines[3] == f"{failed} · showing the calendar read 16 Oct 2026"


def test_before_any_calendar_every_holding_reads_no_calendar_yet_not_no_date() -> None:
    tab = calendar_tab({"NUKO": None, "KO": None}, NOW, read_on=None, collection="…",
                       check="Earnings: never checked")
    assert tab.rows == (("KO", NO_CALENDAR, None, None), ("NUKO", NO_CALENDAR, None, None))
    assert tab.lines[2] == EXPECTED  # always, calendar or not (AC-19)
    assert tab.lines[3] == "Earnings: never checked"


def test_beyond_the_limit_the_soonest_are_kept_and_the_rest_counted() -> None:
    limit = LAYOUTS["calendar"].max_rows
    reports: dict[str, EarningsDate | None] = {
        f"S{i:03}": _date(f"S{i:03}", date(2026, 11, 1)) for i in range(limit + 5)
    }
    tab = calendar_tab(reports, NOW, read_on=date(2026, 10, 19), collection="…", check=CHECK)
    assert len(tab.rows) == limit
    assert tab.rows[-2][0] == f"S{limit - 2:03}"
    assert tab.rows[-1] == ("6 more holdings not shown", None, None, None)
