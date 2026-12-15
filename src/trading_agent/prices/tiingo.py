"""Daily prices from the free source, Tiingo (Iter 4 t14; PRD N5; sad.md §8; data-model.md R-2).

For a company that no longer trades — and for a living one whose purchase the broker's
split-restated bars cannot settle (data-model.md R-2) — the free source gives daily bars as traded
and adjusted for splits and dividends, by ticker. Each is stored as a ``TIINGO`` row of
``daily_bars`` under the company's CIK, so the broker's rows for the same sessions stay as they are.

Three limits are kept. The listing: a company is asked for only by a ticker whose latest listing
covers its first day — the filed one, or a bankrupt company's with ``Q`` appended (O18;
:mod:`trading_agent.prices.listings`). The month: the plan allows so many distinct symbols a
calendar month — the free one 500 — counted in ``disclosures.db`` and checked before every request,
never after (the plans: ``config.PricesConfig``, t25). The hour and the day: paced by
:class:`~trading_agent.fetch.Fetcher`; when keeping them would mean waiting, pricing stops for this
collection instead, and what is left waits for the next. The key travels in a header the fetcher
sets and never appears in a URL, a log line or an error.

The selection's stage 2 (Candidates t10) asks the same source, under the same three limits and the
same month's count, for a company the broker cannot price: :meth:`FreePrices.traded` gives each
session's close and volume as traded, read from the answer and never stored.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import NamedTuple, NoReturn, cast
from zoneinfo import ZoneInfo

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trading_agent.config import Settings
from trading_agent.fetch import Fetcher, LimitReached, Refused
from trading_agent.prices.listings import LIST_URL, Listings, NoListing, read_listings
from trading_agent.state.disclosure_store import DailyBar, DisclosureStore

log = structlog.get_logger(__name__)

PRICES_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices?startDate={first}&endDate={last}"
# The price fields a bar is made of; one missing or not positive leaves that session out.
_FIELDS = ("open", "high", "low", "close", "adjOpen", "adjClose")
# A ticker as it goes into the URL path: the source's own spelling of a share class is BRK-B. Any
# other character — a slash, a question mark — would change which request is made.
_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,15}")
# What a bar is stored under: a company's CIK, as everywhere (DailyBar).
_INSTRUMENT = re.compile(r"\d{10}|[A-Z]{1,5}")
# Which calendar month the plan's symbols are counted in is not published. Near a month's
# turn the month in UTC and in New York differ for a few hours; a symbol asked for then is counted
# in both, so the allowance holds whichever the source uses.
_NEW_YORK = ZoneInfo("America/New_York")


class NotPriced(Exception):
    """The free source cannot price this company; the others go on."""

    def __init__(self, ticker: str, reason: str, *, symbol_spent: bool) -> None:
        super().__init__(f"{ticker}: {reason}")
        self.ticker = ticker
        self.reason = reason
        self.symbol_spent = symbol_spent


class PricingPaused(Exception):
    """No more requests to the free source in this collection: the month's symbols are spent, or
    the next request would have to wait for the hourly or daily limit. Not a failure — what is left
    is priced by a later collection."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Priced(BaseModel):
    """One company's bars, as stored."""

    model_config = ConfigDict(frozen=True)

    instrument: str
    # The ticker asked by: the filed one, or with ``Q`` appended (O18).
    ticker: str
    filed_ticker: str
    sessions: int = Field(ge=1)
    first: date
    last: date
    new: int = Field(ge=0, description="Bars stored for the first time; a refetch updates in place")
    skipped: int = Field(ge=0, description="Sessions left out for a missing or non-positive price")


class TradedBar(BaseModel):
    """One session as traded, for the selection (Candidates t10): its close and its volume in the
    shares of that day, so ``close × volume`` is the session's traded value, which a split does not
    change. The source's volume is the whole day's, all venues; the broker's is regular hours only,
    and was 55–81% of this one on the six sessions both hold (t09)."""

    model_config = ConfigDict(frozen=True)

    session: date
    close: float = Field(gt=0, allow_inf_nan=False)
    # Zero is a session in which nothing traded, and is kept, as the broker's zero is (t09).
    volume: float = Field(ge=0, allow_inf_nan=False)


class Traded(BaseModel):
    """One company's sessions as traded, oldest first: read for the selection, never stored."""

    model_config = ConfigDict(frozen=True)

    instrument: str
    # The ticker asked by: the filed one, or with ``Q`` appended (O18).
    ticker: str
    filed_ticker: str
    bars: tuple[TradedBar, ...] = Field(min_length=1)
    skipped: int = Field(ge=0, description="Sessions left out for a missing or unusable field")


def _rows(body: bytes) -> list[object]:
    """The answer's rows: a JSON list, or a ValueError saying what it is instead."""
    try:
        rows = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"the answer is not JSON: {type(exc).__name__}") from exc
    if not isinstance(rows, list):
        raise ValueError(f"the answer is not a list of bars but a {type(rows).__name__}")
    return rows


def read_traded(body: bytes) -> tuple[list[TradedBar], int]:
    """Sessions as traded from one answer of the price endpoint — the ``close`` and ``volume``
    fields, neither adjusted — and how many sessions were left out: a close missing or not
    positive, a volume missing, negative or not a number."""
    bars: dict[date, TradedBar] = {}
    skipped = 0
    for row in _rows(body):
        if not isinstance(row, dict) or not isinstance(row.get("date"), str):
            skipped += 1
            continue
        close, volume = _positive(row.get("close")), _count(row.get("volume"))
        if close is None or volume is None:
            skipped += 1
            continue
        try:
            bar = TradedBar(session=date.fromisoformat(row["date"][:10]), close=close, volume=volume)
        except (ValueError, ValidationError):
            skipped += 1
            continue
        kept = bars.setdefault(bar.session, bar)
        if kept != bar:
            raise ValueError(f"two different bars for {bar.session}")
        if kept is not bar:
            skipped += 1
    return sorted(bars.values(), key=lambda b: b.session), skipped


def read_bars(body: bytes, instrument: str, fetched_at: datetime) -> tuple[list[DailyBar], int]:
    """Bars from one answer of the price endpoint, and how many sessions were left out."""
    rows = _rows(body)
    bars: dict[date, DailyBar] = {}
    skipped = 0
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("date"), str):
            skipped += 1
            continue
        values = [_positive(row.get(name)) for name in _FIELDS]
        if None in values:
            skipped += 1
            continue
        raw_open, raw_high, raw_low, raw_close, adj_open, adj_close = cast(list[float], values)
        try:
            bar = DailyBar(
                instrument=instrument,
                # '2024-06-10T00:00:00.000Z': the session's own date, in New York.
                session=date.fromisoformat(row["date"][:10]),
                raw_open=raw_open,
                raw_high=raw_high,
                raw_low=raw_low,
                raw_close=raw_close,
                adj_open=adj_open,
                adj_close=adj_close,
                source="TIINGO",
                fetched_at=fetched_at,
            )
        except (ValueError, ValidationError):
            skipped += 1
            continue
        kept = bars.setdefault(bar.session, bar)
        if kept != bar:
            # Which of two different bars is the session's would depend on their order.
            raise ValueError(f"two different bars for {bar.session}")
        if kept is not bar:
            skipped += 1
    return sorted(bars.values(), key=lambda b: b.session), skipped


def _positive(value: object) -> float | None:
    """A finite positive price, or None: a zero, a negative, text or a missing field."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _count(value: object) -> float | None:
    """A finite volume of zero or more, or None: a negative, text or a missing field."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


class _Answer(NamedTuple):
    """One window's answer: the ticker as filed and as asked by, where the window ends, the body."""

    filed: str
    asked: str
    until: date
    body: bytes


class FreePrices:
    """The free source for one collection. Reads the list of tickers once, on first use."""

    def __init__(
        self,
        settings: Settings,
        fetcher: Fetcher,
        store: DisclosureStore,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._allowance = settings.prices.max_symbols_per_month
        self._fetcher = fetcher
        self._store = store
        self._now = now
        self._listings: Listings | None = None

    def listings(self) -> Listings:
        """The free source's list of tickers, read once per collection. Not a symbol."""
        if self._listings is None:
            try:
                fetched = self._fetcher.get(LIST_URL)
            except LimitReached as exc:
                self._paused(exc.reason)
            self._listings = read_listings(fetched.body)
            log.info(
                "free_listings_read",
                stocks=self._listings.stocks(),
                reused=self._listings.reused(),
                skipped=self._listings.skipped,
            )
        return self._listings

    def price(self, instrument: str, ticker: str, first: date, last: date) -> Priced:
        """Daily bars of one company from ``first`` to ``last``, stored under ``instrument``, its
        CIK. The window ends early where the listing does: a company that stopped trading inside
        it has no bars after its last session (sad.md §8, O12).

        Raises :class:`NotPriced` for this company alone, and :class:`PricingPaused` when nothing
        more is to be asked of the free source in this collection. Any other failure of the fetch
        — a refusal for rate, a source that does not answer — is raised as it is: the check fails.
        """
        answer = self._ask(instrument, ticker, first, last)
        try:
            answered, skipped = read_bars(answer.body, instrument, self._now())
        except ValueError as exc:
            self._refused(instrument, answer.filed, str(exc), symbol_spent=True, asked=answer.asked)
        # A bar outside the window asked for is not the source's answer to it.
        bars = [b for b in answered if first <= b.session <= answer.until]
        skipped += len(answered) - len(bars)
        if not bars:
            self._no_bars(instrument, answer, first)
        new = self._store.store_bars(bars)
        priced = Priced(
            instrument=instrument,
            ticker=answer.asked,
            filed_ticker=answer.filed,
            sessions=len(bars),
            first=min(b.session for b in bars),
            last=max(b.session for b in bars),
            new=new,
            skipped=skipped,
        )
        log.info(
            "free_prices_read",
            instrument=instrument,
            ticker=answer.asked,
            filed_ticker=answer.filed,
            sessions=priced.sessions,
            first=priced.first.isoformat(),
            last=priced.last.isoformat(),
            new=new,
            skipped=skipped,
        )
        return priced

    def traded(self, instrument: str, ticker: str, first: date, last: date) -> Traded:
        """One company's sessions from ``first`` to ``last`` as traded — each one's close and
        volume — for the selection's price and trading floor (Candidates t10). Asked for, counted
        against the month and refused exactly as :meth:`price` is; nothing is stored.

        Raises :class:`NotPriced` for this company alone, :class:`PricingPaused` when nothing more
        is to be asked of the free source, and any other failure of the fetch as it is.
        """
        answer = self._ask(instrument, ticker, first, last)
        try:
            answered, skipped = read_traded(answer.body)
        except ValueError as exc:
            self._refused(instrument, answer.filed, str(exc), symbol_spent=True, asked=answer.asked)
        bars = [b for b in answered if first <= b.session <= answer.until]
        skipped += len(answered) - len(bars)
        if not bars:
            self._no_bars(instrument, answer, first)
        traded = Traded(
            instrument=instrument,
            ticker=answer.asked,
            filed_ticker=answer.filed,
            bars=tuple(bars),
            skipped=skipped,
        )
        log.info(
            "free_sessions_read",
            instrument=instrument,
            ticker=answer.asked,
            filed_ticker=answer.filed,
            sessions=len(bars),
            first=bars[0].session.isoformat(),
            last=bars[-1].session.isoformat(),
            skipped=skipped,
        )
        return traded

    def _ask(self, instrument: str, ticker: str, first: date, last: date) -> _Answer:
        """The source's answer for one company's window, its symbol of the month counted first."""
        if last < first:
            raise ValueError(f"a window ends on or after it starts, not {first}..{last}")
        if _INSTRUMENT.fullmatch(instrument) is None:
            # The caller's mistake, found before a symbol is spent on bars that could not be kept.
            raise ValueError(f"bars are stored under a 10-digit CIK, not {instrument!r}")
        ticker = ticker.strip().upper()
        if _TICKER.fullmatch(ticker) is None:
            self._refused(instrument, ticker, "not a ticker", symbol_spent=False)
        try:
            listing = self.listings().listing_for(ticker, first)
        except NoListing as exc:
            self._refused(instrument, ticker, exc.reason, symbol_spent=False)
        # The ticker the source keeps the company under — the filed one, or with ``Q`` appended
        # (O18): what is asked for, and what a symbol of the month is.
        asked = listing.ticker
        until = last if self.listings().still_trading(listing) else min(last, listing.end)
        now = self._now()
        months = sorted(
            {
                now.astimezone(timezone.utc).strftime("%Y-%m"),
                now.astimezone(_NEW_YORK).strftime("%Y-%m"),
            }
        )
        # Counted before the request, never after: a request the pace then holds back has cost a
        # place it did not use — the safe side of an allowance that must not be exceeded.
        if not self._store.admit_price_symbol(months, asked, self._allowance):
            self._paused(f"the {self._allowance} symbols of {' and '.join(months)} are spent")
        url = PRICES_URL.format(ticker=asked, first=first.isoformat(), last=until.isoformat())
        try:
            fetched = self._fetcher.get(url)
        except LimitReached as exc:
            self._paused(exc.reason)
        except Refused as exc:
            if exc.status != 404:
                raise
            self._refused(
                instrument, ticker, "the free source does not know it", symbol_spent=True, asked=asked
            )
        return _Answer(filed=ticker, asked=asked, until=until, body=fetched.body)

    def _no_bars(self, instrument: str, answer: _Answer, first: date) -> NoReturn:
        self._refused(
            instrument,
            answer.filed,
            f"no bars between {first} and {answer.until}",
            symbol_spent=True,
            asked=answer.asked,
        )

    def _refused(
        self,
        instrument: str,
        ticker: str,
        reason: str,
        *,
        symbol_spent: bool,
        asked: str | None = None,
    ) -> NoReturn:
        """Refuse one company. ``ticker`` is the one filed, what the caller knows it by; ``asked``,
        the one the source was asked by when it differs or was reached (O18)."""
        log.warning(
            "free_prices_refused",
            instrument=instrument,
            ticker=asked or ticker,
            filed_ticker=ticker,
            reason=reason,
            symbol_spent=symbol_spent,
        )
        raise NotPriced(ticker, reason, symbol_spent=symbol_spent)

    def _paused(self, reason: str) -> NoReturn:
        log.warning("free_prices_paused", reason=reason)
        raise PricingPaused(reason)
