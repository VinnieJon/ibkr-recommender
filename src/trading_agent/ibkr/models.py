"""What crosses the connector's boundary.

Contract: ``docs/modules/broker/contracts.md``. These models report what the
broker said; judging a price belongs where the peak is written (PRD AC-11), not here.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# The SEC's ticker map names a company's exchange in its own words, and the broker matches a listing
# by its own primary exchange (ADR 0012): asked on "Nasdaq", it finds no listing. The map writes NYSE
# American's companies as NYSE (candidates t05). Shared by the selection and the post-sale watch.
BROKER_EXCHANGES: Final = {"NYSE": "NYSE", "Nasdaq": "NASDAQ", "NYSE American": "AMEX"}


def broker_exchange(name: str | None) -> str | None:
    """The broker's spelling of an exchange named either way — the SEC's or the broker's own — or
    None for one the broker is not asked on."""
    if name is None:
        return None
    if name in BROKER_EXCHANGES:
        return BROKER_EXCHANGES[name]
    return name if name in BROKER_EXCHANGES.values() else None


# A price the broker sent, refused here when it is not one: zero, negative, NaN or infinite.
_Price = Annotated[float, Field(gt=0, allow_inf_nan=False)]
# A volume the broker sent, refused here when it is not one: negative, NaN or infinite. Zero is one.
_Volume = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Position(BaseModel):
    """One holding, as the broker reports it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The broker's own contract id — the only thing a quote may be asked for by.
    instrument_id: int
    # For display only; never used to look anything up.
    symbol: str
    # May be fractional. NaN and infinity are refused here as for a quote's price: the client
    # library's NaN means "missing", and the connector must decide what that means, not pass it on.
    quantity: float = Field(allow_inf_nan=False)
    # Per unit, as the broker computes it, adjusted for corporate actions.
    average_cost: float = Field(allow_inf_nan=False)
    # The peak is keyed on (account, symbol).
    account_id: str


class Quote(BaseModel):
    """One price, or an explicit absence of one (PRD AC-10)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instrument_id: int
    # None is a first-class answer, not an error. NaN is refused so that absence has one spelling:
    # the client library reports a missing price as NaN, and the connector must turn it into None.
    price: float | None = Field(default=None, allow_inf_nan=False)
    # When the broker says the price is from. Must carry a timezone: three are in play here.
    as_of: AwareDatetime | None = None
    # The broker's previous close, from the same stream, asked by ``get_quote(…,
    # previous_close=True)``: on a day a stock first trades without a dividend, already net of it,
    # as exchanges publish it: a close of 100.00 and a dividend of 0.25 give 99.75 (market-or-stock
    # sad.md §4, proven on the live gateway on 13 Dec 2026). None when not asked, or when none came in time that is a price.
    close: _Price | None = None


class HistoryBar(BaseModel):
    """One session of a daily history, in the two kinds the broker gives (Iter 4 t01), and the
    ``TRADES`` bar's volume (Candidates t09)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The session's date, New York.
    session: date
    # ``ADJUSTED_LAST``: restated for splits and dividends, as of the fetch.
    adj_open: _Price
    adj_close: _Price
    # ``TRADES``: restated for splits only, as of the fetch — never prices as traded. None when the
    # broker sent no usable bar of this kind for the session.
    split_open: _Price | None = None
    split_high: _Price | None = None
    split_low: _Price | None = None
    split_close: _Price | None = None
    # ``TRADES``'s volume: shares in regular hours, restated for splits as the split prices are, so
    # ``split_close × split_volume`` is the session's traded value, which a split does not change.
    # The broker's own count: below the free price source's on all six sessions both hold (t09).
    # None when the broker sent no ``TRADES`` bar for the session, or marked its volume unknown
    # (-1) or sent no number: never 0 for any of these. A 0 is the broker's own: on the one-shot
    # request the connector makes, the library reads the field as sent and fills in no default, so
    # 0 is a session in which the broker says nothing traded, and is kept.
    split_volume: _Volume | None = None


class BrokerFill(BaseModel):
    """One filled trade of the day in the account, as the broker's record gives it (ADR 0027):
    what was already done, never what to do."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The broker's own id of the execution without its correction's number (`…01` of `…01.02`):
    # the same fill read by every cycle of its day, and a correction of it the same fill again.
    execution_id: str = Field(min_length=1)
    # The broker's spelling (`BRK B`), as a position's.
    symbol: str
    side: Literal["BUY", "SELL"]
    # When it filled, as the broker says, with its zone.
    filled_at: AwareDatetime
    quantity: _Price
    # Per share, before commission.
    price: _Price
    # None until the broker's commission report has come, which may be a cycle after the fill.
    commission: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # The broker's realized profit for a sell, commission included; None for a buy, and for a sell
    # whose report has not come.
    realized: float | None = Field(default=None, allow_inf_nan=False)


class FillsRecord(BaseModel):
    """The day's record of fills as one read gave it (ADR 0027): its fills, the account's stocks one
    of whose fills could not be read, or why the record did not come — never an empty day for that
    (portfolio progress AC-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fills: tuple[BrokerFill, ...] = ()
    unreadable: tuple[str, ...] = ()
    unread: str | None = None

    @model_validator(mode="after")
    def _unread_has_nothing(self) -> FillsRecord:
        if self.unread is not None and (self.fills or self.unreadable):
            raise ValueError("a record that did not come has no fills")
        return self


class DailyHistory(BaseModel):
    """One stock's or index fund's daily history, as the broker gave it in one fetch (ADR 0012).

    One fetch means one adjustment basis: every bar here may be compared with every other, and
    with no bar of another fetch (data-model.md rule R-1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The listing the history is of: the broker's own id, and the ticker and exchange it was asked
    # for by.
    instrument_id: int
    symbol: str
    primary_exchange: str
    # When the answer came: the adjustment basis.
    fetched_at: AwareDatetime
    # Oldest first, one per session.
    bars: tuple[HistoryBar, ...]
