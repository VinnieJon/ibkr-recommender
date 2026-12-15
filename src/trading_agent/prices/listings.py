"""Which listing of a ticker the free source can price (Iter 4 t14; sad.md §8 *Which company is
which*).

The free source publishes every ticker it carries with the dates it carried it, one row per listing.
A ticker used by two companies in turn has a row for each, and the prices it serves under that
ticker are the latest listing's only: asked for a window inside an earlier listing — ``AAC`` in
2015, when it was another company — it answers with no bars (recorded 2026-10-12, t14). So a
company is priced only when its date falls inside a US-dollar stock listing of its ticker, and only
when that listing is the ticker's latest of any kind — ``SHLD``, Sears's ticker until 2018, is an
exchange-traded fund's now. Anything else is refused here, before a request or a symbol of the
month is spent.

One way back for a company that went bankrupt (the owner's decision, 2026-10-12, tracker O18): the
source keeps it only under its last ticker, the one with ``Q`` appended that a bankrupt company
trades under — Bed Bath & Beyond's filings carry ``BBBY``, the source has only ``BBBYQ``, 1992 to
2023. When no listing of the filed ticker covers the date at all, the same ticker with ``Q`` is
tried, under the same rules, and accepted only if a listing of it covers the date. Two guards keep
it the same company: a reused ticker — a listing does cover the date, but another company's came
later — is not that case and stays refused; and a ``Q`` listing that overlaps in time any stock
listing of the filed ticker is another company, since a company trades under its bankruptcy ticker
only after it stopped trading under its own.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict, Field

# The list, as the free source publishes it: a zip holding one CSV.
LIST_URL = "https://apimedia.tiingo.com/docs/tiingo/daily/supported_tickers.zip"
_CSV = "supported_tickers.csv"
# Only shares priced in US dollars are what the method scores; the list also carries funds,
# mutual funds and other currencies under tickers a stock may share — kept, because a fund's later
# listing of a ticker makes an earlier stock's one unreachable.
_ASSET_TYPE = "Stock"
_CURRENCY = "USD"
# A listing whose last day is this close to the list's newest is still trading: its end date is only
# the day the list was last brought up to date — 2026-10-09 for NUKO in a list read on 2026-10-12.
_STILL_TRADING = timedelta(days=7)
# What a bankrupt company's ticker gains: BBBY became BBBYQ (O18).
_BANKRUPT = "Q"


class ListingsUnreadable(Exception):
    """The free source's list of tickers could not be read."""


class NoListing(Exception):
    """No listing the free source serves covers the date. Never sent, so no symbol is spent."""

    def __init__(self, ticker: str, reason: str, *, covered: bool = False) -> None:
        super().__init__(f"{ticker}: {reason}")
        self.ticker = ticker
        self.reason = reason
        # A listing of the ticker covers the day, but it is not the one the source serves: the
        # ticker was reused. Only an uncovered day is tried again with ``Q`` (O18).
        self.covered = covered


class Listing(BaseModel):
    """One period during which the free source carried a ticker for one company."""

    model_config = ConfigDict(frozen=True)

    ticker: str = Field(min_length=1)
    exchange: str
    asset_type: str
    currency: str
    start: date
    # The last day it has prices for. For a ticker still trading, only the day the list was last
    # updated: see ``Listings.still_trading``.
    end: date


class Listings(BaseModel):
    """Every listing by ticker, of any kind, each ticker's oldest first."""

    model_config = ConfigDict(frozen=True)

    by_ticker: dict[str, tuple[Listing, ...]]
    skipped: int = Field(ge=0, description="Rows without a ticker or readable dates")
    newest: date = Field(description="The latest last day of any listing: when the list was made")

    def still_trading(self, listing: Listing) -> bool:
        """Whether a listing is still open: its end is the list's date, not a last session."""
        return listing.end >= self.newest - _STILL_TRADING

    def stocks(self) -> int:
        """Tickers with at least one US-dollar stock listing."""
        return sum(1 for xs in self.by_ticker.values() if any(_priceable(x) for x in xs))

    def reused(self) -> int:
        """Stock tickers with more than one listing: each has periods the source cannot price by
        ticker."""
        return sum(
            1 for xs in self.by_ticker.values() if len(xs) > 1 and any(_priceable(x) for x in xs)
        )

    def listing_for(self, ticker: str, on: date) -> Listing:
        """The listing that covers ``on`` for a company filed under ``ticker``, if the free source
        can price it. Its ``ticker`` is the one to ask by: the filed one, or the same with ``Q``
        appended when only the bankrupt company's later ticker covers the day (O18).

        Raises :class:`NoListing` when no listing covers the day, or when the one that does is not
        the ticker's latest — the ticker was reused, and its prices are another company's. The
        latest is the one that ends last: listings of one ticker can overlap, and the one still
        served is the one still running. A listing still trading covers every day from its start.
        """
        filed = ticker.upper()
        try:
            return self._covering(filed, on)
        except NoListing as exc:
            if exc.covered:
                raise
            bankrupt = filed + _BANKRUPT
            try:
                found = self._covering(bankrupt, on)
            except NoListing as tried:
                # ``covered`` stays the filed ticker's: it says whether that one was reused.
                raise NoListing(filed, f"{exc.reason}; nor does {bankrupt}: {tried.reason}") from exc
            overlapping = [
                x
                for x in self.by_ticker.get(filed, ())
                if _priceable(x) and x.start <= found.end and found.start <= x.end
            ]
            if overlapping:
                spans = ", ".join(f"{x.start}..{x.end}" for x in overlapping)
                raise NoListing(
                    filed,
                    f"{exc.reason}; {bankrupt}'s listing of {found.start}..{found.end} overlaps "
                    f"{filed}'s of {spans}, so it is another company",
                ) from exc
            return found

    def _covering(self, ticker: str, on: date) -> Listing:
        listings = self.by_ticker.get(ticker, ())
        stocks = [x for x in listings if _priceable(x)]
        if not stocks:
            raise NoListing(ticker, "the free source does not list it as a US-dollar stock")
        covering = [
            x for x in stocks if x.start <= on and (on <= x.end or self.still_trading(x))
        ]
        if not covering:
            spans = ", ".join(f"{x.start}..{x.end}" for x in stocks)
            raise NoListing(ticker, f"no listing covers {on}: it was listed {spans}")
        latest = max(listings, key=lambda x: (x.end, x.start))
        if latest not in covering:
            earlier = covering[-1]
            raise NoListing(
                ticker,
                f"reused: the listing of {earlier.start}..{earlier.end} is not its latest, and "
                f"prices under the ticker are the latest's: {latest.asset_type}, from "
                f"{latest.start}",
                covered=True,
            )
        return latest


def _priceable(listing: Listing) -> bool:
    return listing.asset_type == _ASSET_TYPE and listing.currency == _CURRENCY


def read_listings(body: bytes) -> Listings:
    """The free source's list of tickers, from the zip it publishes."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            text = archive.read(_CSV).decode("utf-8")
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as exc:
        raise ListingsUnreadable(f"not the list of tickers: {type(exc).__name__}") from exc
    rows = csv.DictReader(io.StringIO(text))
    missing = {"ticker", "exchange", "assetType", "priceCurrency", "startDate", "endDate"} - set(
        rows.fieldnames or ()
    )
    if missing:
        raise ListingsUnreadable(f"the list lacks the columns {sorted(missing)}")
    found: dict[str, list[Listing]] = {}
    skipped = 0
    for row in rows:
        ticker = (row["ticker"] or "").strip().upper()
        if not ticker or not row["startDate"] or not row["endDate"]:
            skipped += 1
            continue
        try:
            listing = Listing(
                ticker=ticker,
                exchange=row["exchange"] or "",
                asset_type=row["assetType"] or "",
                currency=row["priceCurrency"] or "",
                start=date.fromisoformat(row["startDate"]),
                end=date.fromisoformat(row["endDate"]),
            )
        except ValueError:
            skipped += 1
            continue
        if listing.end < listing.start:
            skipped += 1
            continue
        found.setdefault(ticker, []).append(listing)
    if not found:
        raise ListingsUnreadable("the list holds no listing with dates")
    listings = Listings(
        by_ticker={t: tuple(sorted(xs, key=lambda x: (x.start, x.end))) for t, xs in found.items()},
        skipped=skipped,
        newest=max(x.end for xs in found.values() for x in xs),
    )
    if not listings.stocks():
        raise ListingsUnreadable("the list holds no US-dollar stock")
    return listings
