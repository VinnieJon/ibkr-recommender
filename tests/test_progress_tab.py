"""The Progress tab (portfolio progress t11, t16; PRD AC-11 - AC-16, AC-19;
contracts/sheets-template.md § Progress). Synthetic values."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from trading_agent.dashboard.cells import ordinal, serial_date
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.progress import (
    NOT_INCLUDED,
    ProgressRead,
    next_close_by,
    no_sale_yet,
    progress_tab,
    stops_line,
    total_line,
)
from trading_agent.progress.points import HeldAtClose, SessionPoint
from trading_agent.progress.sales import Sale
from trading_agent.progress.verdicts import SaleVerdict, Verdict

NY = ZoneInfo("America/New_York")
# Tuesday 8 December 2026, 10:46 New York (17:46 Kyiv): the day after Monday's point.
TUESDAY = datetime(2026, 12, 8, 10, 46, tzinfo=NY)
POINT = SessionPoint(
    session=date(2026, 12, 7),
    realized_total=1.49,
    held_profit=52.0,
    value_at_close=2500.0,
    flows_in=0.0,
    flows_out=0.0,
)


def test_the_first_line_is_the_total_at_the_last_close_with_what_it_leaves_out() -> None:
    read = ProgressRead(points=(POINT,), first_trade=date(2026, 6, 3))
    assert total_line(read, TUESDAY) == (
        "Profit at the close of Mon 7 Dec 2026: 53.49 $ = realized 1.49 $ (sales since "
        "3 Jun 2026) + held 52.00 $ · dividends, interest and fees not included"
    )


def test_a_loss_keeps_its_sign_and_no_trade_stored_is_said() -> None:
    loss = POINT.model_copy(update={"realized_total": -11.86, "held_profit": -2.0})
    assert total_line(ProgressRead(points=(loss,)), TUESDAY) == (
        "Profit at the close of Mon 7 Dec 2026: -13.86 $ = realized -11.86 $ (no trade recorded "
        "yet) + held -2.00 $ · dividends, interest and fees not included"
    )


def test_before_the_first_point_the_line_says_when_it_comes() -> None:
    # Saturday 5 December, 21:30 Kyiv: Monday's last cycle, 16:15 New York, by 23:25 Kyiv.
    saturday = datetime(2026, 12, 5, 14, 30, tzinfo=NY)
    assert total_line(ProgressRead(), saturday) == (
        "No session closed yet: the first total comes with a session's last cycle, by "
        f"Mon 7 Dec 23:25 Kyiv · {NOT_INCLUDED}"
    )


def test_the_next_close_passes_over_a_day_the_exchange_is_closed() -> None:
    # Wednesday 25 November's last cycle has run: Thanksgiving is closed, so Friday's is next.
    after = datetime(2026, 11, 25, 17, 0, tzinfo=NY)
    assert next_close_by(after) == datetime(2026, 11, 27, 16, 25, tzinfo=NY)
    # Before it runs, the same day's.
    assert next_close_by(datetime(2026, 11, 25, 10, 0, tzinfo=NY)) == datetime(
        2026, 11, 25, 16, 25, tzinfo=NY
    )


def test_the_tab_before_any_point_has_its_lines_and_no_rows() -> None:
    tab = progress_tab(ProgressRead(), TUESDAY)
    assert tab.tab == "progress"
    assert tab.lines[0].startswith("Written Tue 8 Dec 17:46 Kyiv · next write by ")
    assert tab.lines[1].startswith("No session closed yet")
    assert tab.lines[2] == no_sale_yet(20) == "No full sale yet: each gets a verdict 20 sessions after it"
    assert tab.lines[3].startswith("Return beside the S&P 500: from the second session's close on")
    assert tab.rows == ()
    assert len(tab.lines) == LAYOUTS["progress"].top_lines


# --------------------------------------------------------------------------- t16: the tables
def sale(symbol: str, day: date, **kw: object) -> Sale:
    base: dict[str, object] = {
        "symbol": symbol,
        "sold_on": day,
        "source": "BROKER",
        "kind": "FULL",
        "quantity": 2.0,
        "net_price": 100.0,
        "commission": 1.0,
        "realized": 10.0,
        "stop_sale": True,
    }
    base.update(kw)
    return Sale.model_validate(base)


def fixed(value: float, price: float, on: date, by: str = "CLOSE") -> Verdict:
    return Verdict(
        fixed=True, price=price, on=on, compared_with=by, sessions=20, value=value  # type: ignore[arg-type]
    )


def point(day: date, realized: float, held: float, factor: float | None, spy: float | None) -> SessionPoint:
    return SessionPoint(
        session=day,
        realized_total=realized,
        held_profit=held,
        value_at_close=1000.0,
        flows_in=0.0,
        flows_out=0.0,
        period_factor=factor,
        benchmark_close=spy,
    )


MON, TUE, WED, THU = (date(2026, 12, d) for d in (7, 8, 9, 10))
SALES = (
    sale("RUNE", date(2026, 11, 16), realized=13.35),
    sale("RUNE", date(2026, 12, 3), realized=-11.86, stop_sale=False),
    sale("ACFN", date(2026, 11, 20), realized=-30.0, stop_sale=None, source="TYPED"),
)
VERDICTS = (
    SaleVerdict(sale=SALES[0], verdict=fixed(13.0, 93.5, date(2026, 12, 4), "REBUY")),
    SaleVerdict(
        sale=SALES[2],
        verdict=Verdict(fixed=False, price=96.0, on=WED, compared_with="CLOSE", sessions=13, value=8.0),
    ),
    SaleVerdict(sale=SALES[1]),
)
READ = ProgressRead(
    points=(point(MON, 1.49, 20.0, None, 600.0), point(WED, -28.51, 40.0, 1.02, 606.0), point(THU, -28.51, 30.0, None, 603.0)),
    last_held=(HeldAtClose(symbol="NUKO", quantity=4.0, avg_cost=180.0, close=187.5),),
    sales=SALES,
    verdicts=VERDICTS,
    first_trade=date(2026, 6, 3),
)


def test_the_stop_sales_line_totals_the_fixed_stop_sales_only() -> None:
    assert stops_line(READ) == (
        "Stop sales: 1 fixed, saved 13.00 $ in all; 0 pending · 1 manual, 1 with the stop not "
        "known on the rows"
    )
    cost = SaleVerdict(sale=SALES[0], verdict=fixed(-4.0, 102.0, date(2026, 12, 14)))
    pending = SaleVerdict(sale=sale("CEZ", WED))
    assert stops_line(ProgressRead(verdicts=(cost, pending))) == (
        "Stop sales: 1 fixed, cost 4.00 $ in all; 1 pending"
    )
    assert stops_line(ProgressRead(verdicts=(pending,))) == "Stop sales: none fixed yet; 1 pending"


def test_the_return_line_beside_the_sp_500_says_what_it_left_out() -> None:
    tab = progress_tab(READ, TUESDAY)
    # Wednesday's period chains from Monday (Tuesday no point); Thursday's is left out.
    assert tab.lines[3] == (
        "Return since 7 Dec 2026: +2.0% · S&P 500 +1.0% over the same sessions · prices only · "
        "1 session left out of both — holdings changed with no trade seen, nothing held, or no "
        "S&P 500 close"
    )


def test_three_tables_side_by_side_a_blank_column_between() -> None:
    tab = progress_tab(READ, TUESDAY)
    width = LAYOUTS["progress"].agent_columns
    assert all(len(r) == width for r in tab.rows)
    stocks = [r[0:4] for r in tab.rows if r[0] is not None]
    assert [r[0] for r in stocks] == ["NUKO", "RUNE", "ACFN"]  # the largest gain first
    assert stocks[0][1:] == (0.0, pytest.approx(30.0), pytest.approx(30.0))
    assert stocks[1][1:] == (pytest.approx(1.49), None, pytest.approx(1.49))
    assert all(r[4] is None and r[13] is None for r in tab.rows)  # the blank columns
    sales = [r[5:13] for r in tab.rows if r[5] is not None]
    assert [r[1] for r in sales] == ["RUNE", "ACFN", "RUNE"]  # the newest first
    assert sales[0] == (
        serial_date(date(2026, 12, 3)),
        "RUNE",
        2.0,
        100.0,
        "manual",
        None,
        None,
        "pending: 5 of 20 sessions, no close yet",
    )
    assert sales[1] == (
        serial_date(date(2026, 11, 20)),
        "ACFN",
        2.0,
        100.0,
        "stop not known",
        96.0,
        8.0,
        "pending: 13 of 20 sessions · price typed",
    )
    assert sales[2][4:] == ("stop sale", 93.5, 13.0, "fixed: bought back 4 Dec 2026")


def test_the_review_of_t16_the_lines_say_only_what_holds() -> None:
    manual = SaleVerdict(sale=sale("CEZ", WED, stop_sale=False))
    assert stops_line(ProgressRead(verdicts=(manual,))) == "No stop sale yet · 1 manual on the rows"
    assert stops_line(ProgressRead(verdict_sessions=10)) == no_sale_yet(10)
    # Every period after the first left out: the line still starts, at zero, and says so.
    both = (point(MON, 0.0, 0.0, None, 600.0), point(TUE, 0.0, 0.0, None, 601.0))
    assert progress_tab(ProgressRead(points=both), TUESDAY).lines[3].startswith(
        "Return since 7 Dec 2026: +0.0% · S&P 500 +0.0% over the same sessions · prices only · "
        "1 session left out of both"
    )
    # A verdict fixed at a close says the close's day, never a count that may differ.
    closed = SaleVerdict(sale=SALES[0], verdict=fixed(2.0, 99.0, date(2027, 1, 5)))
    tab = progress_tab(ProgressRead(points=(POINT,), verdicts=(closed,), sales=SALES), TUESDAY)
    assert tab.rows[0][12] == "fixed: close of 5 Jan 2027"
    # A point on a day the calendar thinks closed still has its row.
    christmas = point(date(2026, 12, 25), 0.0, 1.0, None, None)
    rows = progress_tab(ProgressRead(points=(point(THU, 0.0, 0.0, None, 600.0), christmas)), TUESDAY).rows
    assert serial_date(date(2026, 12, 25)) in [r[14] for r in rows]


def test_a_session_without_a_point_is_a_row_with_its_date_alone() -> None:
    tab = progress_tab(READ, TUESDAY)
    sessions = [r[14:20] for r in tab.rows if r[14] is not None]
    assert [r[0] for r in sessions] == [serial_date(d) for d in (MON, TUE, WED, THU)]
    assert sessions[0] == (serial_date(MON), pytest.approx(21.49), 1.49, 20.0, 0.0, 0.0)
    assert sessions[1] == (serial_date(TUE), None, None, None, None, None)  # a gap, never a zero
    assert sessions[2][4:] == (pytest.approx(0.02), pytest.approx(0.01))
    assert sessions[3][1] == pytest.approx(1.49) and sessions[3][4:] == (None, None)


def test_past_the_tabs_rows_the_newest_sessions_are_kept() -> None:
    from trading_agent.progress.sessions import sessions_from

    days = sessions_from(date(2022, 1, 3), date(2026, 12, 10))
    points = tuple(point(d, 0.0, 0.0, 1.0, 600.0) for d in days)
    tab = progress_tab(ProgressRead(points=points), TUESDAY)
    assert len(tab.rows) == LAYOUTS["progress"].max_rows
    assert tab.rows[-1][14] == serial_date(date(2026, 12, 10))


@pytest.mark.parametrize(
    ("n", "said"), [(1, "1st"), (2, "2nd"), (3, "3rd"), (11, "11th"), (20, "20th"), (22, "22nd")]
)
def test_ordinals(n: int, said: str) -> None:
    assert ordinal(n) == said
