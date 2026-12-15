"""Prices as traded, when the broker gives none (data-model.md R-2; Iter 4 t01, t20).

The broker's ``TRADES`` bars are restated for splits: on a session no split has followed they equal
the prices as traded, and on any other they are a split's ratio away. A purchase settles which: a
split since its day would have divided that day's whole range by the ratio — 1.25 at the least, a
5-for-4 — so a filed price inside a range narrower than that means no split since. Then the
company's split-restated bars from that day on stand for prices as traded, in memory only — never
stored as raw (t13). Any other purchase sends its company to the free source, which gives prices as
traded itself.

Nothing here reads or writes the database or the network.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import TypeVar

from trading_agent.scoring.method import SPLIT_GUARD
from trading_agent.state.disclosure_store import DailyBar

_T = TypeVar("_T")


def settled_by_broker(price: float, bar: DailyBar) -> bool:
    """Whether a filed ``price`` and the broker's split-restated ``bar`` of its day show that no
    split has followed the day: the day's range is narrower than ``SPLIT_GUARD`` and holds the
    price, ends included."""
    low, high = bar.split_low, bar.split_high
    if low is None or high is None:
        return False
    return high < SPLIT_GUARD * low and low <= price <= high


def promoted(bars: Sequence[DailyBar], since: date) -> list[DailyBar]:
    """The broker's bars with prices as traded filled in from the split-restated ones for every
    session from ``since`` on — sessions no split has followed — and left out before it. For the
    day-range check, the size class and the first price; never to be stored."""
    return [
        b.model_copy(
            update={
                "raw_open": b.split_open,
                "raw_high": b.split_high,
                "raw_low": b.split_low,
                "raw_close": b.split_close,
            }
        )
        if b.session >= since
        else b
        for b in bars
    ]


def latest_fetch(bars: Iterable[DailyBar]) -> list[DailyBar]:
    """The bars of the most recent fetch: one adjustment basis (rule R-1). A later fetch replaces
    the earlier one's sessions in the store, but not the sessions it no longer covers."""
    found = list(bars)
    if not found:
        return []
    newest = max(b.fetched_at for b in found)
    return [b for b in found if b.fetched_at == newest]


def in_turn(first: Sequence[_T], second: Sequence[_T]) -> list[_T]:
    """Two queues served one of each, the first's first; when one runs out, the other's rest (the
    owner's decision on the free source's symbols, 2026-10-12, tracker O14)."""
    merged: list[_T] = []
    for i in range(max(len(first), len(second))):
        merged.extend(queue[i] for queue in (first, second) if i < len(queue))
    return merged
