"""A session's point from its holdings at the close (portfolio progress t11; PRD AC-11, AC-12).
Synthetic values."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from trading_agent.progress.points import HeldAtClose, make_point, unexplained_falls

MONDAY = date(2026, 12, 7)


def test_the_point_sums_the_realized_and_the_profit_held_at_the_close() -> None:
    held = [
        HeldAtClose(symbol="NUKO", quantity=4.0, avg_cost=180.0, close=185.5),  # +22.00
        HeldAtClose(symbol="WEBO", quantity=1.0, avg_cost=100.0, close=98.0),  # -2.00
        HeldAtClose(symbol="CEZ", quantity=0.5, avg_cost=80.0, close=90.0),  # +5.00, a fraction
    ]
    point = make_point(MONDAY, held, realized_total=1.49, flows=(100.0, 50.0))
    assert point.held_profit == pytest.approx(25.0)
    assert point.value_at_close == pytest.approx(742.0 + 98.0 + 45.0)
    assert point.total == pytest.approx(26.49)
    assert (point.flows_in, point.flows_out) == (100.0, 50.0)
    assert (point.period_factor, point.benchmark_close, point.made_by) == (None, None, "CYCLE")


def test_nothing_held_is_a_point_of_the_realized_alone() -> None:
    point = make_point(MONDAY, [], realized_total=-11.86)
    assert (point.held_profit, point.value_at_close, point.total) == (0.0, 0.0, -11.86)


def test_a_stock_named_twice_would_count_its_shares_twice_so_is_refused() -> None:
    one = HeldAtClose(symbol="NUKO", quantity=4.0, avg_cost=180.0, close=185.5)
    with pytest.raises(ValueError, match="each stock once"):
        make_point(MONDAY, [one, one.model_copy(update={"symbol": "nuko"})], realized_total=0.0)


@pytest.mark.parametrize("field", ["quantity", "avg_cost", "close"])
def test_a_holding_at_the_close_has_shares_a_cost_and_a_price(field: str) -> None:
    values = {"symbol": "NUKO", "quantity": 4.0, "avg_cost": 180.0, "close": 185.5, field: 0.0}
    with pytest.raises(ValidationError):
        HeldAtClose(**values)  # type: ignore[arg-type]


def test_a_fall_in_shares_with_no_sale_stored_is_unexplained() -> None:
    now = [HeldAtClose(symbol="NUKO", quantity=3.0, avg_cost=180.0, close=185.5)]
    before = {"NUKO": 4.0, "webo": 1.0, "CEZ": 1.0}
    assert unexplained_falls(before, now, sold={"CEZ"}) == ["NUKO", "WEBO"]
    assert unexplained_falls(before, now, sold={"nuko", "WEBO", "CEZ"}) == []
    # A rise is a purchase: it hides no profit. Rounding left by the broker is no fall.
    assert unexplained_falls({"NUKO": 3.0000000001}, now, sold=()) == []
    assert unexplained_falls({"NUKO": 2.0}, now, sold=()) == []
