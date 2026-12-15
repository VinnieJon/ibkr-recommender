"""Each stock's share of the profit (portfolio progress PRD AC-13).

At a session's close: each stock's realized profit — every sale of it to that close, the broker's
figures — and the profit it held then, from the holdings the session's point was made from. The
largest gain first, the largest loss last.

Pure: no clock, no store.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.progress.points import HeldAtClose
from trading_agent.progress.sales import Sale
from trading_agent.trailing.percent import normalize_symbol


class StockShare(BaseModel):
    """One stock's realized profit, its profit held — None when not held — and their sum."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    realized: float = Field(allow_inf_nan=False)
    held: float | None = Field(default=None, allow_inf_nan=False)

    @property
    def total(self) -> float:
        return self.realized + (self.held or 0.0)


def shares(sales: Sequence[Sale], held: Sequence[HeldAtClose], *, through: date) -> list[StockShare]:
    """Every stock sold to ``through`` or held at its close, the largest total first."""
    realized: dict[str, float] = defaultdict(float)
    for sale in sales:
        if sale.sold_on <= through:
            realized[normalize_symbol(sale.symbol)] += sale.realized
    holding = {normalize_symbol(h.symbol): h.profit for h in held}
    rows = [
        StockShare(symbol=symbol, realized=realized.get(symbol, 0.0), held=holding.get(symbol))
        for symbol in sorted(realized.keys() | holding.keys())
    ]
    return sorted(rows, key=lambda r: -r.total)  # stable: a tie stays in symbol order
