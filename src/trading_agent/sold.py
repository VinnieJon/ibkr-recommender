"""The cycle's steps for the watches after a sale (ADR 0024; post-sale watch sad.md §6).

Two steps, in the cycle's own phases. In the broker phase, after the holdings, each watched stock is
priced inside the one connection (ADR 0006), within a time of its own: a daily history the first time
in a New York day, then a quote. Nothing the broker does while pricing a watch fails the cycle: a
refused history leaves the quote, a lost connection stops the pricing of watches and keeps the
holdings' reading (PRD N5). Once `Mine` is read, the watches are decided (``reentry.plan``), stored
in one transaction of their own and recorded for the Log tab.

Since ADR 0027 a watch begins from the broker's sale, which the cycle has stored before this step
(``broker_sales``): each stock's latest full sale is handed to the plan beside `Mine`'s `Sold at`.

What to decide is ``reentry``'s; the SQL, ``state``'s; Google, ``sheets``'.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Collection, Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from trading_agent.config import Settings
from trading_agent.ibkr import (
    BrokerError,
    BrokerNotReady,
    DailyHistory,
    HistoryFailed,
    HistoryRefused,
    Quote,
)
from trading_agent.ibkr.models import broker_exchange
from trading_agent.reentry import SoldCells, why
from trading_agent.reentry.plan import (
    History,
    Limits,
    Plan,
    Pricing,
    plan,
    relevant_sales,
    watched_symbols,
)
from trading_agent.reentry.state import BrokerSale, EndWhy, WatchState
from trading_agent.state.disclosure_store import DisclosureStore, unreadable_reason
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.sold_store import SoldWatches
from trading_agent.state.store import StateStore
from trading_agent.trailing.percent import normalize_symbol

log = structlog.get_logger(__name__)

_NEW_YORK = ZoneInfo("America/New_York")

# The Log tab's words for why a watch ended, one per EndWhy.
_ENDED_DETAIL: dict[EndWhy, str] = {
    "CLEARED": "sale price cleared on Mine",
    "HELD_AGAIN": "held again: bought back",
    "SWITCHED_OFF": "switched off: no in Sold at on Mine",
}

OUT_OF_TIME = "not priced: the cycle's time for watched stocks ran out"
NO_ID = "not priced yet: no broker id until its daily history is read"


class WatchBroker(Protocol):
    """The two reads a watched stock is priced with (``IbkrConnector``'s)."""

    def get_quote(self, instrument_id: int) -> Quote: ...

    def get_daily_history(
        self, symbol: str, primary_exchange: str, since: date
    ) -> DailyHistory: ...


def history_symbol(symbol: str) -> str:
    """The ticker a daily history is asked for by: a share class as the SEC spells it, ``BRK-B``."""
    return symbol.replace(" ", "-")


def _history(read: DailyHistory) -> History:
    return History(
        instrument_id=read.instrument_id,
        fetched_on=read.fetched_at.astimezone(_NEW_YORK).date(),
        lows=tuple((b.session, b.split_low) for b in read.bars),
        closes=tuple((b.session, b.split_close) for b in read.bars),
    )


def price_watches(
    broker: WatchBroker,
    watches: Mapping[str, WatchState],
    *,
    now: datetime,
    budget_s: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Pricing]:
    """Each open watch priced, in symbol order, within ``budget_s`` seconds; never raises for the
    broker's sake (N5)."""
    today = now.astimezone(_NEW_YORK).date()
    deadline = clock() + budget_s
    priced: dict[str, Pricing] = {}
    stopped: str | None = None
    for symbol, watch in sorted(watches.items()):
        if stopped is None and clock() > deadline:
            stopped = OUT_OF_TIME
        if stopped is not None:
            priced[symbol] = Pricing(error=stopped)
            continue
        history: History | None = None
        error: str | None = None
        # The listing's id when the bars failed after it was found: enough for a quote.
        found_id: int | None = None
        quote: Quote | None = None
        try:
            # The quote first when the watch has its id: a history the broker is slow to give —
            # a year of bars timed out at 60 s for RUNE on 17 Nov 2026 — would use up the cycle's
            # read budget the quote is asked within, and the stock would go unpriced.
            if watch.instrument_id is not None:
                quote = broker.get_quote(watch.instrument_id)
            # The broker's spelling, whichever a watch stored: watches begun before 17 Nov hold
            # the SEC's "Nasdaq", on which the broker finds no listing.
            exchange = broker_exchange(watch.exchange)
            if exchange is not None and watch.history_on != today:
                try:
                    history = _history(
                        broker.get_daily_history(history_symbol(symbol), exchange, watch.sold_on)
                    )
                except BrokerNotReady:
                    raise
                except (HistoryRefused, HistoryFailed) as exc:
                    # The history refused or failed: the quote may still come. A watch begun
                    # before its holding's id was recorded has only the listing's id to ask by.
                    error = f"history: {type(exc).__name__}: {exc}"
                    found_id = exc.instrument_id
            instrument = watch.instrument_id
            if quote is None:
                instrument = history.instrument_id if history else found_id
                if instrument is None:
                    priced[symbol] = Pricing(history=history, error=error or NO_ID)
                    continue
                quote = broker.get_quote(instrument)
            elif (
                quote.price is None and history is not None and history.instrument_id != instrument
            ):
                # A stored id gone stale gives no price: the listing the history found is asked,
                # and kept (the review of PR #165).
                instrument = history.instrument_id
                quote = broker.get_quote(instrument)
        except BrokerError as exc:
            stopped = f"not priced: the broker stopped answering — {type(exc).__name__}: {exc}"
            log.warning("watch_pricing_stopped", symbol=symbol, reason=stopped)
            priced[symbol] = Pricing(history=history, error=stopped)
            continue
        priced[symbol] = Pricing(
            quote=quote.price,
            quote_at=quote.as_of,
            history=history,
            # Kept on the watch, so its next quotes come first and need no history.
            instrument_id=instrument if instrument != watch.instrument_id else None,
            error=error if quote.price is not None else (error or "the broker gave no price"),
        )
    return priced


class Decided(BaseModel):
    """What the cycle decided of its watches, for the Sold tab and the messages."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: Plan
    # The symbols whose refused or waiting value is new this cycle: told once (AC-07, AC-07b).
    new_refusals: tuple[str, ...] = ()


def exchanges_for(path: Path, symbols: Collection[str]) -> dict[str, str]:
    """The primary exchange of each symbol, from ``disclosures.db``'s map of the SEC's; none when the
    file cannot be read this cycle — a watch then lives on hourly prices (sad.md §11 R3)."""
    if not symbols or unreadable_reason(path) is not None:
        return {}
    try:
        with DisclosureStore(path, read_only=True) as store:
            found = store.exchanges(symbols)
    except sqlite3.DatabaseError as exc:
        log.warning("watch_exchange_unread", reason=f"{type(exc).__name__}: {exc}")
        return {}
    # In the broker's words: the SEC's "Nasdaq" is the broker's "NASDAQ" (ADR 0012). One the broker
    # is not asked on is left out, and the watch lives on hourly prices.
    named = {symbol: broker_exchange(exchange) for symbol, exchange in found.items()}
    return {symbol: exchange for symbol, exchange in named.items() if exchange is not None}


def latest_sales(store: StateStore, account: str) -> dict[str, BrokerSale]:
    """Each stock's latest full sale, as stored from the broker's record or its statement, by
    normalized symbol: what a watch begins from (ADR 0027)."""
    return {
        symbol: BrokerSale(
            symbol=s.symbol, sold_on=s.sold_on, net_price=s.net_price, avg_cost=s.avg_cost
        )
        for symbol, s in ProgressStore(store).latest_full_sales(account).items()
    }


def limits(settings: Settings) -> Limits:
    s = settings.sold
    return Limits(
        rebound_pct=settings.trailing.default_pct,
        profit_floor_pct=s.profit_floor_pct,
        typo_pct=s.typo_pct,
        split_tolerance_pct=s.split_tolerance_pct,
        max_watches=s.max_watches,
    )


def decide(
    store: StateStore,
    run_id: int,
    settings: Settings,
    *,
    cells: tuple[SoldCells, ...] | None,
    unread: str | None,
    held: Collection[str],
    open_watches: Mapping[str, WatchState],
    pricing: Mapping[str, Pricing],
    now: datetime,
) -> Decided | None:
    """The watches decided, stored and recorded; None, recorded, when that fails (N5): the cycle
    goes on, and the watches stand as they were."""
    account = settings.secrets.ibkr_account_id
    sold = SoldWatches(store)
    try:
        every = latest_sales(store, account)
        today = now.astimezone(_NEW_YORK).date()
        sales = relevant_sales(every, open_watches, sold.ended(account, set(every)), today)
        symbols = watched_symbols(cells, open_watches, sales)
        listings = sold.listings(account, symbols)
        ended = sold.ended(account, symbols)
        new = symbols - set(open_watches)
        exchanges = exchanges_for(settings.paths.disclosures_db, new)
        decided = plan(
            cells=cells,
            held={normalize_symbol(s) for s in held},
            open_watches=open_watches,
            listings=listings,
            ended=ended,
            pricing=pricing,
            exchanges=exchanges,
            limits=limits(settings),
            now=now,
            sales=sales,
        )
        new_refusals = sold.save(
            account, ended=decided.ended_pairs, open_watches=decided.open, refusals=decided.refusals
        )
    except (sqlite3.Error, ValueError, ValidationError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        log.error("watches_not_decided", reason=reason)
        store.record_event(run_id, "watches_not_decided", "error", reason)
        return None
    result = Decided(plan=decided, new_refusals=tuple(new_refusals))
    _record(store, run_id, result, unread, pricing)
    return result


def _money(value: float) -> str:
    return f"{value:,.2f}"


def _record(
    store: StateStore,
    run_id: int,
    decided: Decided,
    unread: str | None,
    pricing: Mapping[str, Pricing],
) -> None:
    """What the Log tab shows of this cycle's watches."""
    p = decided.plan
    if unread is not None:
        log.warning("watch_columns_unread", reason=unread)
        store.record_event(run_id, "watch_columns_unread", "warning", unread)
    for b in p.begun:
        detail = (
            f"watched from the sale at {_money(b.sale_price)}: low {_money(b.low)}, "
            f"re-entry at {_money(b.level)}; priced from the next cycle"
        )
        log.info("watch_begun", symbol=b.symbol, sale_price=b.sale_price, level=b.level)
        store.record_event(run_id, "watch_begun", "info", detail, symbol=b.symbol)
    for symbol in p.changed:
        log.info("watch_changed", symbol=symbol)
        store.record_event(
            run_id, "watch_changed", "info", "cost or sale price changed on Mine", symbol=symbol
        )
    for e in p.ended:
        detail = _ENDED_DETAIL[e.why]
        log.info("watch_ended", symbol=e.symbol, why=e.why)
        store.record_event(run_id, "watch_ended", "info", detail, symbol=e.symbol)
    told = set(decided.new_refusals)
    for r in p.refused:
        if r.symbol in told:
            detail = f"Sold at {r.refusal.value}: {why(r.refusal.reason)}"
            if r.refusal.broker_sale:
                detail = f"no watch begun after the sale at {r.refusal.value}: {why('too_many')}"
            if r.refusal.instead is not None:
                detail = (
                    f"Sold at {r.refusal.value} not used: the broker's own sale price "
                    f"{_money(r.refusal.instead)} is"
                )
            log.warning(
                "watch_value_refused",
                symbol=r.symbol,
                value=r.refusal.value,
                reason=r.refusal.reason,
            )
            store.record_event(run_id, "watch_value_refused", "warning", detail, symbol=r.symbol)
    for w in p.waiting:
        if w.symbol in told:
            detail = (
                f"Sold at {_money(w.typed.sale_price)} waits: the account still holds it; "
                "the watch begins once it is sold"
            )
            log.info("watch_waiting", symbol=w.symbol)
            store.record_event(run_id, "watch_waiting", "info", detail, symbol=w.symbol)
    for s in p.splits:
        detail = f"a split found in the broker's history: prices divided by {s.ratio:g}"
        log.warning("watch_split", symbol=s.symbol, ratio=s.ratio)
        store.record_event(run_id, "watch_split", "warning", detail, symbol=s.symbol)
    for g in p.signals:
        detail = (
            f"up {_money(g.price)} from its low {_money(g.low)}: re-entry level "
            f"{_money(g.level)} reached; suggested Trail % {g.suggestion.pct:g}, "
            f"stop {_money(g.suggestion.stop)}"
        )
        log.info("watch_signalled", symbol=g.symbol, price=g.price, level=g.level)
        store.record_event(run_id, "watch_signalled", "info", detail, symbol=g.symbol)
    for u in p.unpriced:
        log.warning("watch_unpriced", symbol=u.symbol, since=u.since.isoformat())
    stopped = sorted(
        {q.error for q in pricing.values() if q.error and q.error.startswith("not priced: the")}
    )
    for reason in stopped:
        store.record_event(run_id, "watch_pricing_stopped", "warning", reason)
