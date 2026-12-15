"""The post-sale watch's rules (PRD AC-01 - AC-08, N2; ADR 0024, amended by ADR 0027; sad.md §4, §6).

After a holding is sold in full, the agent follows the stock's low since the sale and signals when
the price is the default trailing percent above it, with the percent that keeps a re-buy's loss
within the sale's profit. The sale is the broker's, read from its record of fills (portfolio progress
t06); a sale price typed in `Sold at` on `Mine` stands in only when the record showed none, set
against the broker's average cost at the last reading that listed the stock, and `no` there stops
the watch.

Pure: no spreadsheet, no store, no broker. The cycle hands in what it read and records what comes
back, as with the trailing stop (``trailing``).

Every price here is on the watch's *current basis*: typed values divided by the split ratio found so
far (AC-08), so a split never reads as a crash.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.trailing.percent import CellValue

# A price typed as text: digits, then at most four decimals after a point, or two after a comma.
# "1,000" is a thousands separator, not a price of 1.
_TYPED_PRICE = re.compile(r"\d+(?:\.\d{1,4}|,\d{1,2})?")

# Two typed prices are the same sale price when they agree to the cent.
_CENT = 0.005

# The ratios splits are made in: n-for-1 and 1-for-n up to 50, and the usual fractions. A measured
# ratio is read as the nearest of them within its tolerance, or kept as measured.
_SPLITS: tuple[float, ...] = tuple(
    sorted(
        {float(n) for n in range(2, 51)}
        | {1 / n for n in range(2, 51)}
        | {3 / 2, 4 / 3, 5 / 4, 5 / 3, 5 / 2, 7 / 4, 2 / 3, 3 / 4, 4 / 5, 3 / 5, 2 / 5, 4 / 7}
    )
)

RefusedWhy = Literal[
    "not_a_number",  # Sold at is neither a number nor `no`
    "not_positive",  # Sold at is zero or below
    "no_cost",  # the broker gave no average cost at the last reading that listed the stock
    "broker_price_used",  # Sold at differs from the broker's own sale price, which is used (AC-07)
    "never_held",  # the account never held the stock, by the agent's readings
    "far_from_last",  # further than the typo bound from the agent's own last price
    "same_as_before",  # the previous watch's sale price, after a re-buy and a new sale
    "too_many",  # the most watches at once are already open
    "listed_twice",  # more than one row of `Mine` gives the stock a sale price
]

_WHY: dict[RefusedWhy, str] = {
    "not_a_number": "neither a sale price nor no",
    "not_positive": "the sale price is not above zero",
    "no_cost": "the broker gave no average cost for it",
    "broker_price_used": "the broker's own sale price is used",
    "never_held": "never held in the account",
    "far_from_last": "too far from the last price the agent read",
    "same_as_before": "the sale price of the previous watch: type this sale's",
    "too_many": "the most stocks watched at once are watched already",
    "listed_twice": "more than one row of Mine gives it a sale price",
}


def why(reason: RefusedWhy) -> str:
    """A refusal's reason in words, for the Log tab and the message (AC-07)."""
    return _WHY[reason]


class SoldCells(BaseModel):
    """One row of `Mine` as read for the watch: its symbol and `Sold at` cells, as Google hands them
    back unformatted (ADR 0024; the cost no longer read, ADR 0027)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: CellValue
    sold_at: CellValue


class SoldRow(BaseModel):
    """One row of `Mine` with something in its `Sold at` cell, as read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str  # normalized
    sold_at: CellValue

    @property
    def switched_off(self) -> bool:
        """`no` in `Sold at`: no watch of the stock while it stands (AC-08)."""
        return is_no(self.sold_at)


class Typed(BaseModel):
    """A watch's sale price and the cost its profit is weighed by, as numbers: the broker's, or a
    price typed with the broker's cost."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sale_price: float = Field(gt=0, allow_inf_nan=False)
    avg_cost: float = Field(gt=0, allow_inf_nan=False)


class Known(BaseModel):
    """What the agent knows of a symbol's sales, from its own records."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    held: bool  # the account lists it now
    ever_held: bool  # any reading ever listed it
    # The last price the agent read for it before it left the account, when it has left.
    last_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # The broker's average cost at the last reading that listed it: what a typed price is set
    # against (AC-06).
    cost: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # The open watch's values, when one is open.
    open: Typed | None = None
    # The sale price of the last watch an earlier sale ended, for "the same as before".
    previous_sale_price: float | None = None
    # The sale price of the last watch a re-buy ended, while the stock is held again.
    rebought_sale_price: float | None = None


class Take(BaseModel):
    """Begin a watch with these values, or change the open one's to them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["take"] = "take"
    typed: Typed
    changes_open: bool


class Keep(BaseModel):
    """The open watch's values, unchanged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["keep"] = "keep"


class Wait(BaseModel):
    """The stock is still held: the value waits for the account's sale, said once (AC-07b)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["wait"] = "wait"
    typed: Typed


class PassOver(BaseModel):
    """The sale price of a watch a re-buy ended, left in its cell: nothing to say (AC-07b)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["pass_over"] = "pass_over"


class Refuse(BaseModel):
    """A value the agent cannot use; told once while the cell stays (AC-07)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["refuse"] = "refuse"
    reason: RefusedWhy
    value: str  # the sale price as typed
    # The broker's own sale price, used in place of a different one typed (AC-07).
    instead: float | None = None
    # The broker's sale itself, not a value typed, is what cannot be watched: ``value`` is its
    # price (the most stocks watched already, AC-02).
    broker_sale: bool = False

    @property
    def message(self) -> str:
        return why(self.reason)


Judgement = Take | Keep | Wait | PassOver | Refuse


def parse_price(value: CellValue) -> float | None:
    """A number, or None when the cell holds anything else. A decimal comma is read as a point."""
    if isinstance(value, bool):  # a tick box: bool is an int to Python, never a price
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not _TYPED_PRICE.fullmatch(text):
            return None
        number = float(text.replace(",", "."))
    else:  # pragma: no cover -- CellValue admits nothing else
        return None
    return number if math.isfinite(number) else None


def is_no(value: CellValue) -> bool:
    """`no` typed in `Sold at`, in any case: the watch switched off (AC-08)."""
    return isinstance(value, str) and value.strip().lower() == "no"


def same_price(a: float, b: float) -> bool:
    """Two prices the same to the cent."""
    return abs(a - b) < _CENT


def _text(value: CellValue) -> str:
    return "" if value is None else str(value).strip()


def judge(
    row: SoldRow,
    known: Known,
    *,
    open_count: int,
    max_watches: int,
    typo_pct: float,
) -> Judgement:
    """What one row with a sale price typed does this cycle, when the broker's record showed no
    sale of the stock (AC-01, AC-06, AC-07, AC-07b): set against the broker's average cost at the
    last reading that listed it. ``open_count`` is how many watches are open, this symbol's included
    when it has one."""
    sale = parse_price(row.sold_at)
    if sale is None:
        return Refuse(reason="not_a_number", value=_text(row.sold_at))
    if sale <= 0:
        return Refuse(reason="not_positive", value=_text(row.sold_at))
    if not known.ever_held:
        return Refuse(reason="never_held", value=_text(row.sold_at))
    if known.held:
        if known.rebought_sale_price is not None and same_price(sale, known.rebought_sale_price):
            return PassOver()
        if known.cost is None:
            return Refuse(reason="no_cost", value=_text(row.sold_at))
        return Wait(typed=Typed(sale_price=sale, avg_cost=known.cost))
    if known.open is not None and same_price(sale, known.open.sale_price):
        return Keep()  # the open watch's cost stands: a cost typed before ADR 0027 is kept
    if known.cost is None:
        return Refuse(reason="no_cost", value=_text(row.sold_at))
    typed = Typed(sale_price=sale, avg_cost=known.cost)
    if known.open is None and (
        known.previous_sale_price is not None and same_price(sale, known.previous_sale_price)
    ):
        return Refuse(reason="same_as_before", value=_text(row.sold_at))
    if known.last_price is not None and (
        abs(sale - known.last_price) / known.last_price * 100 > typo_pct
    ):
        return Refuse(reason="far_from_last", value=_text(row.sold_at))
    if known.open is None and open_count >= max_watches:
        return Refuse(reason="too_many", value=_text(row.sold_at))
    return Take(typed=typed, changes_open=known.open is not None)


# ------------------------------------------------------------------------------ the low and level
def session_low(
    lows: Iterable[tuple[date, float | None]], after: date
) -> tuple[float, date] | None:
    """The lowest session low after ``after``, the sale's day, and its session: the sale's own day
    is left out, since part of it may come before the sale (AC-05). Sessions without a low are
    passed over."""
    best: tuple[float, date] | None = None
    for session, low in lows:
        if session <= after or low is None:
            continue
        if best is None or low < best[0]:
            best = (low, session)
    return best


def current_low(
    sale_price: float, split_ratio: float, history_low: float | None, quote_low: float | None
) -> float:
    """The low since the sale: the smallest of the sale price, the session lows and the quotes read
    while watching (AC-01, AC-05), on the current basis."""
    return min(v for v in (sale_price / split_ratio, history_low, quote_low) if v is not None)


def level(low: float, rebound_pct: float) -> float:
    """The re-entry level: the low raised by the default trailing percent (AC-01)."""
    return low * (1 + rebound_pct / 100)


def distance_pct(last: float, to: float) -> float:
    """How far the last price is below the level, as a percent of the last price; 0 or below once
    it is reached."""
    return (to - last) / last * 100


def signal_due(price: float, at_level: float, low: float, signalled_low: float | None) -> bool:
    """A signal is due when the price reaches the level and none was sent at this low or a lower one
    (AC-05): a price moving about the level is told once per low."""
    return price >= at_level and (signalled_low is None or low < signalled_low)


# ------------------------------------------------------------------------------ the suggestion
SuggestionKind = Literal[
    "LIMITED",  # the profit's percent, below the default: the loss at the level is the profit
    "CAPPED",  # the default, smaller than the profit's percent: the profit is a ceiling
    "TOO_SMALL",  # a profit below the floor: the default, part of its risk the user's own money
    "NO_PROFIT",  # sold at or below the cost: the default, all of its risk the user's own money
]


class Suggestion(BaseModel):
    """The trailing percent suggested for a re-buy at the level, and what it risks per share."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SuggestionKind
    pct: float
    stop: float
    risk: float  # the loss per share of a re-buy at the level, stopped at the stop
    from_profit: float  # how much of the risk is the sale's profit
    own: float  # how much of it is the user's own money


def profit_per_share(typed: Typed, split_ratio: float) -> float:
    """The sale price less the cost, on the current basis."""
    return (typed.sale_price - typed.avg_cost) / split_ratio


def _floor_to_tenth(numerator: float, denominator: float) -> float:
    """``numerator / denominator × 100``, rounded down to one decimal, exactly: rounding never
    widens the risk."""
    exact = Decimal(numerator) / Decimal(denominator) * 100
    return float(exact.quantize(Decimal("0.1"), rounding=ROUND_FLOOR))


def suggest(profit: float, at_level: float, default_pct: float, floor_pct: float) -> Suggestion:
    """The percent to type on `Mine` for a re-buy at the level (AC-03, AC-04, N2).

    From a profit of ``floor_pct`` of the level up, the smaller of the profit's percent, rounded down
    to one decimal, and the default: a re-buy at the level loses no more than the profit. Below it,
    or with no profit, the default, with how much of its risk is the user's own money."""
    if profit > 0 and profit / at_level * 100 >= floor_pct:
        profit_pct = _floor_to_tenth(profit, at_level)
        pct = min(profit_pct, default_pct)
        kind: SuggestionKind = "LIMITED" if profit_pct < default_pct else "CAPPED"
        risk = at_level * pct / 100
        return Suggestion(
            kind=kind,
            pct=pct,
            stop=at_level - risk,
            risk=risk,
            from_profit=risk,
            own=0.0,
        )
    risk = at_level * default_pct / 100
    from_profit = max(profit, 0.0)
    return Suggestion(
        kind="TOO_SMALL" if profit > 0 else "NO_PROFIT",
        pct=default_pct,
        stop=at_level - risk,
        risk=risk,
        from_profit=from_profit,
        own=risk - from_profit,
    )


# ------------------------------------------------------------------------------ a split
def split_ratio(own_price: float, restated_close: float, tolerance_pct: float) -> float:
    """How far the broker's history for the sale's day is restated against the agent's own price
    that day (AC-08): 1 within ``tolerance_pct``; otherwise the ratio, read as the nearest split
    made within the tolerance of it — 2 for a 2-for-1 split, 0.1 for a 1-for-10 — or as measured."""
    measured = own_price / restated_close
    if abs(measured - 1) * 100 <= tolerance_pct:
        return 1.0
    nearest = min(_SPLITS, key=lambda ratio: abs(math.log(measured / ratio)))
    if abs(measured / nearest - 1) * 100 <= tolerance_pct:
        return nearest
    return measured


def known_split(ratio: float) -> bool:
    """Whether ``ratio`` is one splits are made in — 2, 0.1, 3/2 — rather than a move measured: a
    sale's own price against its day's close may differ by more than the tolerance on a day it
    fell, which is no split."""
    return any(math.isclose(ratio, split, rel_tol=1e-9) for split in _SPLITS)


# ------------------------------------------------------------------------------ an unpriced watch
UNPRICED_SESSIONS = 5


def sessions_since(start: date, today: date) -> int:
    """Weekdays after ``start`` up to ``today``: how many sessions a watch has gone unpriced, to
    within the market's holidays (AC-13)."""
    days, day = 0, start
    while day < today:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days += 1
    return days
