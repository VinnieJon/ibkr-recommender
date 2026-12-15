"""Prices as traded from the broker's split-restated bars (data-model.md R-2), and the free
source's two queues served in turn (tracker O14)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from trading_agent.scoring.as_traded import in_turn, latest_fetch, promoted, settled_by_broker
from trading_agent.state.disclosure_store import DailyBar

EARLY = datetime(2026, 10, 1, tzinfo=timezone.utc)
LATE = datetime(2026, 10, 12, tzinfo=timezone.utc)


def bar(day: int, low: float | None = 9.8, high: float | None = 10.2, at: datetime = LATE) -> DailyBar:
    return DailyBar(
        instrument="0000000101",
        session=date(2024, 6, day),
        raw_open=None,
        raw_high=None,
        raw_low=None,
        raw_close=None,
        split_open=10.0,
        split_high=high,
        split_low=low,
        split_close=10.0,
        adj_open=9.9,
        adj_close=9.9,
        source="BROKER",
        fetched_at=at,
    )


@pytest.mark.parametrize(
    ("price", "low", "high", "settled"),
    [
        (10.0, 9.8, 10.2, True),
        (9.8, 9.8, 10.2, True),  # the ends are inside
        (10.2, 9.8, 10.2, True),
        (12.5, 9.8, 10.2, False),  # outside: a split since, or no market price
        # NUKO on 2024-06-06, as the broker restates it: filed at 1,205 before a 10-for-1 split.
        (1205.0, 118.32, 125.587, False),
        (124.0, 122.57, 126.88, True),  # after the split, inside
        (10.0, 9.0, 11.25, False),  # high exactly 1.25 times the low: a 5-for-4 could hide in it
        (10.0, 9.0, 11.24, True),
        (10.0, None, 10.2, False),  # no split-restated range: nothing to settle with
    ],
)
def test_the_broker_settles_a_purchase_only_on_a_narrow_day_with_its_price_inside(
    price: float, low: float | None, high: float | None, settled: bool
) -> None:
    assert settled_by_broker(price, bar(6, low, high)) is settled


def test_promoted_bars_carry_prices_as_traded_from_the_day_on_only() -> None:
    bars = [bar(5), bar(6), bar(7)]
    out = promoted(bars, date(2024, 6, 6))
    assert [b.raw_close for b in out] == [None, 10.0, 10.0]
    assert [(b.raw_low, b.raw_high) for b in out[1:]] == [(9.8, 10.2), (9.8, 10.2)]
    # Never written back: the stored rows keep no prices as traded.
    assert bars[1].raw_close is None


def test_the_latest_fetch_is_one_basis() -> None:
    bars = [bar(5, at=EARLY), bar(6), bar(7)]
    assert [b.session.day for b in latest_fetch(bars)] == [6, 7]
    assert latest_fetch([]) == []


def test_two_queues_are_served_one_of_each_then_the_rest() -> None:
    assert in_turn(["v1", "v2", "v3"], ["l1"]) == ["v1", "l1", "v2", "v3"]
    assert in_turn([], ["l1", "l2"]) == ["l1", "l2"]
    assert in_turn(["v1"], []) == ["v1"]
