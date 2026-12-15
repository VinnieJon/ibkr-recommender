"""The holdings' return beside the S&P 500, and each stock's share (portfolio progress t14; PRD
AC-13, AC-16; data-model.md ``period_factor``). Synthetic values."""

from __future__ import annotations

from datetime import date

import pytest

from trading_agent.progress.points import HeldAtClose, SessionPoint, make_point
from trading_agent.progress.returns import ReturnPoint, chained, period_factor
from trading_agent.progress.sales import Sale
from trading_agent.progress.shares import StockShare, shares

MON, TUE, WED, THU = (date(2026, 12, d) for d in (7, 8, 9, 10))


def held(symbol: str, qty: float, close: float, cost: float = 100.0) -> HeldAtClose:
    return HeldAtClose(symbol=symbol, quantity=qty, avg_cost=cost, close=close)


MONDAY_HELD = [held("NUKO", 4, 100.0), held("WEBO", 10, 50.0)]  # 900 $
MONDAY = make_point(MON, MONDAY_HELD, realized_total=0.0)


# --------------------------------------------------------------------------- the period's factor
def test_held_shares_alone_move_the_factor() -> None:
    tuesday = [held("NUKO", 4, 110.0), held("WEBO", 10, 50.0)]  # 940 $
    factor = period_factor(
        MONDAY, MONDAY_HELD, tuesday, flows=(0.0, 0.0), net_bought={}, follows_previous=True
    )
    assert factor == pytest.approx(940 / 900)


def test_a_purchase_does_not_move_the_return() -> None:
    # 1,000 $ of a new stock bought on Tuesday, unchanged by the close, with a 1 $ commission.
    tuesday = [*MONDAY_HELD, held("CEZ", 10, 100.0)]
    factor = period_factor(
        MONDAY,
        MONDAY_HELD,
        tuesday,
        flows=(1001.0, 0.0),
        net_bought={"CEZ": 10},
        follows_previous=True,
    )
    assert factor == pytest.approx(899 / 900)  # the commission alone, never a 1,000 $ gain


def test_a_sale_does_not_move_it_either() -> None:
    # The WEBO sold at 51, 1 $ commission: 509 $ out, the shares gone from the close.
    tuesday = [held("NUKO", 4, 100.0)]
    factor = period_factor(
        MONDAY,
        MONDAY_HELD,
        tuesday,
        flows=(0.0, 509.0),
        net_bought={"WEBO": -10},
        follows_previous=True,
    )
    assert factor == pytest.approx(909 / 900)


def test_a_holding_changed_with_no_fill_to_explain_it_is_left_out() -> None:
    # Bought before the fills were read (t05), or a 2-for-1 split: the shares changed alone.
    tuesday = [held("NUKO", 8, 50.0), held("WEBO", 10, 50.0)]
    assert (
        period_factor(MONDAY, MONDAY_HELD, tuesday, flows=(0, 0), net_bought={}, follows_previous=True)
        is None
    )
    # A fill the holdings do not show is no explanation either.
    assert (
        period_factor(
            MONDAY, MONDAY_HELD, MONDAY_HELD, flows=(500, 0), net_bought={"CEZ": 5}, follows_previous=True
        )
        is None
    )


def test_a_gap_without_a_holding_change_chains_across_it() -> None:
    # Tuesday had no point; Wednesday's holdings are Monday's: the price change over both days.
    wednesday = [held("NUKO", 4, 105.0), held("WEBO", 10, 50.0)]
    factor = period_factor(
        MONDAY, MONDAY_HELD, wednesday, flows=(0, 0), net_bought={}, follows_previous=False
    )
    assert factor == pytest.approx(920 / 900)


def test_a_gap_with_a_holding_change_is_left_out() -> None:
    wednesday = [*MONDAY_HELD, held("CEZ", 10, 100.0)]
    factor = period_factor(
        MONDAY,
        MONDAY_HELD,
        wednesday,
        flows=(1000.0, 0.0),
        net_bought={"CEZ": 10},
        follows_previous=False,
    )
    assert factor is None


def test_nothing_held_before_or_no_point_before_is_no_period() -> None:
    empty = make_point(MON, [], realized_total=5.0)
    tuesday = [held("CEZ", 10, 100.0)]
    assert (
        period_factor(empty, [], tuesday, flows=(1000, 0), net_bought={"CEZ": 10}, follows_previous=True)
        is None
    )
    assert period_factor(None, [], tuesday, flows=(0, 0), net_bought={}, follows_previous=True) is None


def test_symbols_are_compared_as_mine_is() -> None:
    tuesday = [held("nuko", 4, 100.0), held(" WEBO ", 10, 50.0)]
    factor = period_factor(
        MONDAY, MONDAY_HELD, tuesday, flows=(0, 0), net_bought={}, follows_previous=True
    )
    assert factor == pytest.approx(1.0)


# --------------------------------------------------------------------------- the chained lines
def point(day: date, factor: float | None, spy: float | None) -> SessionPoint:
    return SessionPoint(
        session=day,
        realized_total=0.0,
        held_profit=0.0,
        value_at_close=1000.0,
        flows_in=0.0,
        flows_out=0.0,
        period_factor=factor,
        benchmark_close=spy,
    )


def test_both_lines_start_at_zero_and_chain_over_the_same_periods() -> None:
    got = chained([point(MON, None, 600.0), point(TUE, 1.02, 606.0), point(WED, 1.01, 600.0)])
    assert got.left_out == 0
    assert got.points[0] == ReturnPoint(session=MON, holdings=0.0, benchmark=0.0)
    assert got.points[1].holdings == pytest.approx(0.02)
    assert got.points[1].benchmark == pytest.approx(0.01)
    assert got.points[2].holdings == pytest.approx(1.02 * 1.01 - 1)
    assert got.points[2].benchmark == pytest.approx(0.0)
    assert got.last == got.points[2]


def test_a_period_left_out_is_left_out_of_both_lines_and_the_chain_goes_on() -> None:
    got = chained(
        [
            point(MON, None, 600.0),
            point(TUE, None, 612.0),  # bought before the fills were read: not known
            point(WED, 1.01, 618.12),
            point(THU, 1.03, None),  # the fund's history failed: left out of both
        ]
    )
    assert got.left_out == 2
    assert got.points[1] == ReturnPoint(session=TUE)
    # Tuesday's 2% of the S&P 500 is not counted, as the holdings' Tuesday is not.
    assert got.points[2].holdings == pytest.approx(0.01)
    assert got.points[2].benchmark == pytest.approx(0.01)
    assert got.points[3] == ReturnPoint(session=THU)
    assert got.last == got.points[2]


def test_no_points_no_lines() -> None:
    assert chained([]).points == () and chained([]).last is None


# --------------------------------------------------------------------------- each stock's share
def sale(symbol: str, day: date, realized: float) -> Sale:
    return Sale(
        symbol=symbol,
        sold_on=day,
        source="STATEMENT",
        kind="FULL",
        quantity=1.0,
        net_price=200.0,
        commission=1.0,
        realized=realized,
    )


def test_each_stock_realized_and_held_the_largest_gain_first_the_largest_loss_last() -> None:
    sales = [
        sale("RUNE", date(2026, 11, 16), 13.35),
        sale("RUNE", date(2026, 12, 3), -11.86),
        sale("ACFN", date(2026, 11, 20), -30.0),
        sale("CEZ", date(2026, 12, 9), 99.0),  # after the close asked for: not counted
    ]
    at_close = [held("NUKO", 4, 110.0), held("CEZ", 1, 90.0)]
    got = shares(sales, at_close, through=MON)
    assert [r.model_dump() for r in got] == [
        {"symbol": "NUKO", "realized": 0.0, "held": pytest.approx(40.0)},
        {"symbol": "RUNE", "realized": pytest.approx(1.49), "held": None},
        {"symbol": "CEZ", "realized": 0.0, "held": pytest.approx(-10.0)},
        {"symbol": "ACFN", "realized": -30.0, "held": None},
    ]
    assert isinstance(got[0], StockShare)
    assert [round(r.total, 2) for r in got] == [40.0, 1.49, -10.0, -30.0]


# --------------------------------------------------------------------------- the review of t14
def test_two_spellings_of_one_stock_are_summed_never_overwritten() -> None:
    tuesday = [*MONDAY_HELD, held("CEZ", 10, 100.0)]
    factor = period_factor(
        MONDAY,
        MONDAY_HELD,
        tuesday,
        flows=(1000.0, 0.0),
        net_bought={"cez": 5, "CEZ": 5},
        follows_previous=True,
    )
    assert factor == pytest.approx(1.0)
    split = [held("NUKO", 2, 100.0), held(" nuko", 2, 100.0), held("WEBO", 10, 50.0)]
    assert period_factor(
        MONDAY, split, MONDAY_HELD, flows=(0, 0), net_bought={}, follows_previous=True
    ) == pytest.approx(1.0)
