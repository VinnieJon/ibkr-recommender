"""What the post-sale watch remembers between cycles (data-model.md § state.db version 8).

Plain models, no rules: the store reads and writes them, the rules (:mod:`.rules`) and the cycle's
plan decide them. Prices are on the watch's current basis: the typed values divided by
``split_ratio`` (AC-08).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from trading_agent.reentry.rules import Typed, current_low

# Why a watch ended: its sale price cleared on Mine, the stock held again, or `no` typed in its
# Sold at (portfolio progress, ADR 0027; state.db version 9).
EndWhy = Literal["CLEARED", "HELD_AGAIN", "SWITCHED_OFF"]

_Price = Field(default=None, gt=0, allow_inf_nan=False)


class WatchState(BaseModel):
    """One open watch, as stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str  # normalized
    # The sale's New York day, or, for a price typed, the last reading's that listed the stock.
    sold_on: date
    # The broker's net sale price and average cost, or a price typed with the broker's cost (or,
    # before ADR 0027, the cost typed too); a split divides them by ``split_ratio``.
    sale_price: float = Field(gt=0, allow_inf_nan=False)
    avg_cost: float = Field(gt=0, allow_inf_nan=False)
    split_ratio: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    instrument_id: int | None = None
    exchange: str | None = None
    history_on: date | None = None
    history_low: float | None = _Price
    history_low_on: date | None = None
    quote_low: float | None = _Price
    quote_low_at: AwareDatetime | None = None
    last_price: float | None = _Price
    last_price_at: AwareDatetime | None = None
    signalled_low: float | None = _Price
    unpriced_since: AwareDatetime | None = None
    started_at: AwareDatetime

    @property
    def typed(self) -> Typed:
        return Typed(sale_price=self.sale_price, avg_cost=self.avg_cost)

    @property
    def current_sale_price(self) -> float:
        """The sale price on the current basis, a split allowed for (AC-08)."""
        return self.sale_price / self.split_ratio

    @property
    def current_avg_cost(self) -> float:
        """The cost on the current basis, a split allowed for (AC-08)."""
        return self.avg_cost / self.split_ratio

    @property
    def low(self) -> float:
        """The low since the sale, on the current basis (AC-05)."""
        return current_low(self.sale_price, self.split_ratio, self.history_low, self.quote_low)


class Listing(BaseModel):
    """What the agent's own readings say of a stock it held: the last one that listed it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    # New York date of the last reading that listed it: the sale's day once it has left.
    last_listed_on: date
    # The last price a reading recorded for it, if any did.
    last_price: float | None = _Price
    # The broker's id, from the latest reading that recorded one (none before state.db version 8).
    instrument_id: int | None = None
    # The broker's average cost at the last reading that listed it: a typed price's cost (AC-06).
    avg_cost: float | None = _Price


class BrokerSale(BaseModel):
    """A stock's latest full sale, as stored from the broker's record or statement (ADR 0027): what
    a watch begins from (portfolio progress AC-02)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str  # normalized
    sold_on: date  # its New York day
    net_price: float = Field(gt=0, allow_inf_nan=False)  # per share, net of commission
    # The broker's average cost at the last reading before it; None when no reading gave one.
    avg_cost: float | None = _Price


class EndedWatch(BaseModel):
    """A watch that ended, kept for "the same sale price as the previous watch" (AC-07)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    sold_on: date
    sale_price: float = Field(gt=0, allow_inf_nan=False)
    why: EndWhy
    ended_at: AwareDatetime
