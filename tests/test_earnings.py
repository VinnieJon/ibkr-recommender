"""The earnings calendar (Iter 6 t13): an answer is a calendar only when it reads as one (AC-20)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from trading_agent.earnings.calendar import HEADER, CalendarUnreadable, parse
from trading_agent.state.disclosure_store import DisclosureStore
from trading_agent.state.migrations import apply_disclosures_migrations

FIXTURES = Path(__file__).parent / "fixtures" / "alphavantage"
HEAD = ",".join(HEADER)


def test_a_recorded_calendar_reads_whole() -> None:
    calendar = parse((FIXTURES / "earnings_calendar_3month.csv").read_text(encoding="utf-8"))
    assert len(calendar.rows) == 27 and calendar.duplicates == 0 and calendar.unknown_times == 0
    by_symbol = {r.symbol: r for r in calendar.rows}
    assert by_symbol["NUKO"].report_date == date(2026, 11, 18)
    assert by_symbol["NUKO"].time_of_day is None  # the source gives no time this far ahead
    assert by_symbol["AAPL"].time_of_day == "post-market"
    assert by_symbol["KO"].time_of_day == "pre-market"
    assert "BRK.B" in by_symbol  # the source's spelling; the broker's is BRK B
    # A name with a comma, quoted in the CSV, does not shift the columns.
    assert by_symbol["AERO"].report_date == date(2026, 10, 19)


def test_the_refusal_alpha_vantage_sends_as_a_success_is_refused() -> None:
    text = (FIXTURES / "error_no_key.csv").read_text(encoding="utf-8")
    with pytest.raises(CalendarUnreadable, match="E,r,r,o,r"):
        parse(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"Information": "Thank you for using Alpha Vantage! ..."}',
        HEAD + "\r\n",  # a header and no company
        HEAD.replace("timeOfTheDay", "time") + "\r\nNUKO,N,2026-11-18,2026-10-31,,USD,\r\n",
        HEAD + "\r\nNUKO,N,2026-11-18\r\n",  # a short row, and nothing else
        HEAD + "\r\nNUKO,N,18/11/2026,2026-10-31,,USD,\r\n",
        HEAD + "\r\n,N,2026-11-18,2026-10-31,,USD,\r\n",  # no symbol
        HEAD + "\rNUKO,N,2026-11-18,,,USD,\r",  # bare carriage returns: the csv module refuses
        HEAD + "\r\nNUKO," + "x" * 200_000 + ",2026-11-18,,,USD,\r\n",  # past the field limit
    ],
)
def test_anything_that_is_not_a_calendar_is_refused(text: str) -> None:
    with pytest.raises(CalendarUnreadable):
        parse(text)


def test_a_second_row_for_one_symbol_and_date_is_set_aside_and_counted() -> None:
    text = (
        HEAD
        + "\r\nNUKO,N,2026-11-18,2026-10-31,2.48,USD,"
        + "\r\nNUKO,N,2026-11-18,2026-07-31,2.10,USD,post-market"
        + "\r\nKO,K,2026-10-27,2026-09-30,0.87,USD,mid-session\r\n"
    )
    calendar = parse(text)
    assert [(r.symbol, r.fiscal_date_ending) for r in calendar.rows] == [
        ("NUKO", date(2026, 10, 31)),
        ("KO", date(2026, 9, 30)),
    ]
    assert (calendar.duplicates, calendar.unknown_times) == (1, 1)
    assert calendar.rows[1].time_of_day is None


def test_the_calendar_kept_is_replaced_whole(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    first = parse(HEAD + "\r\nNUKO,N,2026-11-18,,,USD,\r\nKO,K,2026-10-27,,,USD,\r\n")
    second = parse(HEAD + "\r\nAAPL,A,2026-11-02,,,USD,post-market\r\n")
    with DisclosureStore(db) as store:
        assert store.earnings_read_on() is None
        store.replace_earnings_calendar(first.rows, date(2026, 10, 18))
        store.replace_earnings_calendar(second.rows, date(2026, 10, 19))
        assert [r.symbol for r in store.earnings_calendar()] == ["AAPL"]
        assert store.earnings_read_on() == date(2026, 10, 19)


def test_only_a_running_collection_shows_a_sign_of_life(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as store:
        running = store.start_collection()
        store.touch_collection(running)
        store.finish_collection(running, "OK")
        before = store.conn.execute("SELECT alive_at FROM collections").fetchone()
        store.touch_collection(running)
        assert store.conn.execute("SELECT alive_at FROM collections").fetchone() == before


def _rows(n: int) -> str:
    return "".join(f"\r\nS{i},N,2026-11-18,,,USD," for i in range(n))


def test_a_few_rows_that_are_not_dates_are_let_go_and_counted() -> None:
    calendar = parse(HEAD + _rows(300) + "\r\nBAD,N,someday,,,USD,\r\n")
    assert (len(calendar.rows), calendar.unreadable) == (300, 1)


def test_more_than_one_in_a_hundred_refuses_the_answer() -> None:
    bad = "".join(f"\r\nB{i},N,someday,,,USD," for i in range(5))
    with pytest.raises(CalendarUnreadable, match="5 of 105 rows"):
        parse(HEAD + _rows(100) + bad)


def test_a_key_named_in_a_refusal_never_reaches_the_reason() -> None:
    # Alpha Vantage's limit message names the key it refused (research §1).
    text = '{"Information": "We have detected your API key as AVKEYABCDEF1234 and our limit is 25"}'
    with pytest.raises(CalendarUnreadable) as refused:
        parse(text)
    assert "AVKEYABCDEF1234" not in str(refused.value) and "***" in str(refused.value)
