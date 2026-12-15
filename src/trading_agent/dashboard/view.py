"""One holding as the cycle saw it: the row Positions is written from, and the numbers a message
about it gives (Iter 7 t08, AC-04). A leaf, like `dashboard.words`: it loads no store.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from trading_agent.trailing import Flag


class PositionView(BaseModel):
    """One holding as the cycle saw it, with its recommendation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    flag: Flag
    dist: float | None  # a fraction
    last: float | None  # the last accepted price
    last_as_of: datetime | None  # the broker's time for it
    stop: float | None
    peak: float | None
    pct: float  # the trailing percent in force, in percent: 8.0
    qty: float
    earnings: date | None = None
    # Empty when this cycle's price was taken; otherwise why not, or that it has none at all (AC-07).
    price_note: str | None = None
    # The broker's average cost per share, commission included (ADR 0027): Positions' Avg Cost.
    avg_cost: float | None = None
