"""A session's point (PRD AC-11, AC-12, AC-16; data-model.md ``session_points``, ``point_holdings``).

Made by the session's last cycle from that cycle's prices, written once and never rewritten: the
realized profit of every sale to that close, the profit held at it — each holding's close less the
broker's average cost, times its shares — and what the chained return needs. The holdings it was
made from are kept beside it, for the table of each stock and for the next point.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.progress.sales import SHARE_EPSILON
from trading_agent.trailing.percent import normalize_symbol

MadeBy = Literal["CYCLE", "FILLED"]


class HeldAtClose(BaseModel):
    """One holding at a session's close: its shares, the broker's average cost, and the price the
    point was made at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    quantity: float = Field(gt=0, allow_inf_nan=False)
    avg_cost: float = Field(gt=0, allow_inf_nan=False)
    close: float = Field(gt=0, allow_inf_nan=False)

    @property
    def value(self) -> float:
        return self.close * self.quantity

    @property
    def profit(self) -> float:
        """Its profit held: the close less the broker's average cost, times its shares."""
        return (self.close - self.avg_cost) * self.quantity


class SessionPoint(BaseModel):
    """One session's close, as the progress tab and its charts read it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session: date
    realized_total: float = Field(allow_inf_nan=False)
    held_profit: float = Field(allow_inf_nan=False)
    value_at_close: float = Field(ge=0, allow_inf_nan=False)
    flows_in: float = Field(ge=0, allow_inf_nan=False)
    flows_out: float = Field(ge=0, allow_inf_nan=False)
    # None when the period's return cannot be known (data-model.md "Rules the code keeps").
    period_factor: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    benchmark_close: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # The session's last cycle, or filled in later from stored readings (t15).
    made_by: MadeBy = "CYCLE"

    @property
    def total(self) -> float:
        """The profit to check against the broker's statement for that day (AC-11)."""
        return self.realized_total + self.held_profit


def make_point(
    session: date,
    held: Sequence[HeldAtClose],
    *,
    realized_total: float,
    flows: tuple[float, float] = (0.0, 0.0),
    period_factor: float | None = None,
    benchmark_close: float | None = None,
    made_by: MadeBy = "CYCLE",
) -> SessionPoint:
    """The session's point from its holdings at the close and the sales to it. ``held`` names each
    stock once: two rows of one stock would count its shares twice, so they are refused."""
    symbols = [normalize_symbol(h.symbol) for h in held]
    if len(set(symbols)) != len(symbols):
        raise ValueError(f"a point's holdings name each stock once: {sorted(symbols)}")
    flows_in, flows_out = flows
    return SessionPoint(
        session=session,
        realized_total=realized_total,
        held_profit=sum(h.profit for h in held),
        value_at_close=sum(h.value for h in held),
        flows_in=flows_in,
        flows_out=flows_out,
        period_factor=period_factor,
        benchmark_close=benchmark_close,
        made_by=made_by,
    )


def unexplained_falls(
    before: Mapping[str, float], held: Sequence[HeldAtClose], sold: Collection[str]
) -> list[str]:
    """The stocks held in fewer shares than ``before`` with no sale of them stored since: their
    realized profit is not known yet, so a point made now would show a fall that is not one, for
    good (AC-12). By normalized symbol, in order."""
    now = {normalize_symbol(h.symbol): h.quantity for h in held}
    sold_now = {normalize_symbol(s) for s in sold}
    return sorted(
        symbol
        for symbol, quantity in ((normalize_symbol(s), q) for s, q in before.items())
        if now.get(symbol, 0.0) < quantity - SHARE_EPSILON and symbol not in sold_now
    )
