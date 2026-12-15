"""The market reading of each holding a stop message may name (market-or-stock t04; PRD AC-01 -
AC-09): the holdings at `WATCH` or `STOP TRIGGERED`, each read against the index fund, or left out
with why.

A reading needs four prices of this cycle: the holding's price as the gate took it this cycle — not
a price kept from before, which is not the one the message prints — and the broker's previous close
from the same quote; the fund's price and its previous close. Without any of them the reading is
left out, never guessed (AC-09): the message goes without it. The broker's previous close is the
last session the stock traded, by the broker's own definition, so it is never older than that.

Pure: no broker, no store, no chat (sad.md §5). Telling the Log tab is :mod:`market.log`'s.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from datetime import datetime, time
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from trading_agent.config import MarketConfig
from trading_agent.dashboard.view import PositionView
from trading_agent.market.reading import MARKET, MarketReading, day_move, read

_NEW_YORK: Final = ZoneInfo("America/New_York")

# The Flags whose messages carry the reading (owner, 2026-12-13; AC-08). The message reads this set.
READ_FLAGS: Final = frozenset({"WATCH", "STOP TRIGGERED"})

NO_PRICE: Final = "no price taken for it this cycle"
NO_CLOSE: Final = "no previous close from the broker for it this cycle"


class HoldingsReading(BaseModel):
    """The cycle's readings by symbol, and the holdings at a stop Flag left without one, with why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readings: dict[str, MarketReading] = {}
    left_out: dict[str, str] = {}


def read_holdings(
    views: Sequence[PositionView],
    closes: Mapping[str, float | None],
    taken: Set[str],
    fund_price: float | None,
    fund_close: float | None,
    rule: MarketConfig,
    index: str = MARKET,
) -> HoldingsReading:
    """Each `WATCH` or `STOP TRIGGERED` holding in ``views`` read against the fund. ``closes`` are
    the holdings' previous closes from this cycle's quotes, ``taken`` the symbols whose price the
    gate accepted this cycle, ``index`` the name the reasons give the fund."""
    at_stop = [v for v in views if v.flag in READ_FLAGS]
    if not at_stop:
        return HoldingsReading()
    fund_move, fund_why = _fund_move(fund_price, fund_close, index)
    readings: dict[str, MarketReading] = {}
    left_out: dict[str, str] = {}
    for v in at_stop:
        if fund_move is None:
            left_out[v.symbol] = fund_why
            continue
        close = closes.get(v.symbol)
        if v.last is None or v.symbol not in taken:
            left_out[v.symbol] = NO_PRICE
        elif close is None:
            left_out[v.symbol] = NO_CLOSE
        else:
            try:
                readings[v.symbol] = read(day_move(v.last, close), fund_move, rule)
            except ValueError as exc:  # every bad number the rule meets is one (reading.py)
                left_out[v.symbol] = f"its prices could not be read: {exc}"
    return HoldingsReading(readings=readings, left_out=left_out)


def _fund_move(price: float | None, close: float | None, index: str) -> tuple[Decimal | None, str]:
    """The fund's move today, or None with why — said of the fund, not of a holding."""
    if price is None:
        return None, f"no price for the {index} fund this cycle"
    if close is None:
        return None, f"no previous close for the {index} fund this cycle"
    try:
        return day_move(price, close), ""
    except ValueError as exc:
        return None, f"the {index} fund's prices could not be read: {exc}"


def new_york_midnight(moment: datetime) -> datetime:
    """The start of ``moment``'s New York day, as an aware time: since when a reading left out was
    already told on the Log tab."""
    day = moment.astimezone(_NEW_YORK).date()
    return datetime.combine(day, time(0), tzinfo=_NEW_YORK)
