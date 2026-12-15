"""The market reading (PRD AC-01 - AC-05, N3, N5; the glossary term approved on 2026-12-13, PRD §9):
a holding's move today beside the S&P 500 fund's, and which of the two moved it.

Today's move is the price over the broker's previous close, less one, in decimal arithmetic from the
prices as the broker gave them: 59.43 against 60.00 is exactly −0.95%, which prints −1.0% as the user
would round it by hand, where binary floating point would make it −0.9499… and print −0.9%. On a day
a stock trades without a dividend, the broker's previous close is already net of it (sad.md §4), so a
payout is counted and never read as a fall.

The reading is decided on the numbers as the line prints them — each move to one decimal, the
multiple to one decimal — so what the user reads and what the rule decided never disagree (AC-05).
By the owner's rule of 2026-12-13, with ``fall_pct`` 1.0 and ``times`` 3.0 (`config.MarketConfig`):

- the holding fell less than ``fall_pct`` percent, or rose: a little move today;
- else the market fell less than ``fall_pct`` percent, or rose: the holding's own move;
- else, both having fallen: a smaller fall than the market's is with the market and less than it;
  otherwise the multiple, the holding's fall over the market's — up to ``times`` with the market,
  beyond mostly its own.

What a reading never is: advice. The words say what moved, never what to do (AC-06).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.config import MarketConfig

Reading = Literal["little", "own", "less", "with", "mostly"]

# The index the owner's rule names (PRD §1); the fund read for it is `progress.benchmark_symbol`.
MARKET: Final = "S&P 500"

_TENTH: Final = Decimal("0.1")
_HUNDRED: Final = Decimal(100)
# Each reading's words; `{times}` is the printed multiple.
_WORDS: Final[dict[Reading, str]] = {
    "little": "little move today: the fall came on earlier days",
    "own": "own move, not the market's",
    "less": "with the market, less than it",
    "with": "with the market ({times}× its fall)",
    "mostly": "mostly its own ({times}× its fall)",
}
_WITH_TIMES: Final = frozenset({"with", "mostly"})


def index_name(fund_symbol: str) -> str:
    """The index a reading names for the fund it is read against: ``S&P 500`` for SPY, the fund's
    own symbol for any other, so the label never claims an index the numbers are not (review of
    #210)."""
    return MARKET if fund_symbol == "SPY" else fund_symbol


def day_move(price: float, previous_close: float) -> Decimal:
    """Today's move as an exact fraction: ``Decimal('-0.0095')`` for 59.43 against 60.00. Both prices
    are the broker's, positive and finite; each is taken at its shortest decimal form."""
    p, c = _number(price), _number(previous_close)
    if not (p > 0 and c > 0):
        raise ValueError(f"a day's move needs two positive prices, not {price} and {previous_close}")
    return p / c - 1


def printed(move: Decimal | float) -> Decimal:
    """A move as the line prints it, in percent to one decimal, half-up: ``Decimal('-1.0')`` for
    ``-0.0095``; never ``-0.0``."""
    shown = (_number(move) * _HUNDRED).quantize(_TENTH, rounding=ROUND_HALF_UP)
    return shown if shown else Decimal("0.0")


class MarketReading(BaseModel):
    """One holding's reading for one cycle: the two printed moves, the multiple when it is shown, and
    which moved it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    holding: Decimal  # percent to one decimal: Decimal('-7.4')
    market: Decimal
    multiple: Decimal | None  # one decimal; shown, and only then present, for "with" and "mostly"
    reading: Reading

    @model_validator(mode="after")
    def _as_printed(self) -> MarketReading:
        for name, value in (("holding", self.holding), ("market", self.market)):
            if not value.is_finite() or value.as_tuple().exponent != -1:
                raise ValueError(f"{name} is a percent to one decimal, not {value}")
        if (self.multiple is not None) != (self.reading in _WITH_TIMES):
            raise ValueError(f"a multiple is shown for 'with' and 'mostly' only, not '{self.reading}'")
        if self.multiple is not None and (
            not self.multiple.is_finite() or self.multiple.as_tuple().exponent != -1
        ):
            raise ValueError(f"the multiple is to one decimal, not {self.multiple}")
        return self

    def line(self, shown_symbol: str, market: str = MARKET) -> str:
        """The message's line: ``Today: CEZ -7.4% · S&P 500 +0.3% → own move, not the market's``.

        ``shown_symbol`` is the symbol as the message shows it — outside text already made plain by
        the notifier (``notify.messages.plain``); the finished line is not, since plain() would turn
        its decimal points into another character. ``market`` names the index read."""
        words = _WORDS[self.reading].format(times=self.multiple)
        return (
            f"Today: {shown_symbol} {_signed(self.holding)} · {market} {_signed(self.market)}"
            f" → {words}"
        )


def read(
    holding_move: Decimal | float,
    market_move: Decimal | float,
    rule: MarketConfig,
) -> MarketReading:
    """The reading of a holding's move today against the market's, both as fractions, by the owner's
    rule as the settings hold it."""
    limit = _number(rule.fall_pct)
    holding, market = printed(holding_move), printed(market_move)
    multiple: Decimal | None = None
    reading: Reading
    if holding > -limit:
        reading = "little"
    elif market > -limit:
        reading = "own"
    elif holding > market:  # both fell, the holding by less: no multiple to show
        reading = "less"
    else:
        multiple = (holding / market).quantize(_TENTH, rounding=ROUND_HALF_UP)
        reading = "with" if multiple <= _number(rule.times) else "mostly"
    return MarketReading(holding=holding, market=market, multiple=multiple, reading=reading)


def _number(value: Decimal | float) -> Decimal:
    """A finite number at its shortest decimal form; anything else is refused as a ValueError, so a
    caller guarding one holding's line catches every bad input with one except clause (N2)."""
    number = value if isinstance(value, Decimal) else Decimal(repr(value))
    if not number.is_finite():
        raise ValueError(f"not a finite number: {value}")
    return number


def _signed(shown: Decimal) -> str:
    """``+0.3%``, ``-7.4%``, and ``0.0%`` for no move either way."""
    return f"{shown:+}%" if shown else "0.0%"
