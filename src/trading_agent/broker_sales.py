"""The broker's record of the day's fills, stored each cycle, and the sales it makes (portfolio
progress t05; ADR 0027; PRD AC-02 - AC-05, N1, N2, N4, N6).

Every cycle reads the whole record of the day, because the broker keeps no other: each fill whose
commission report is in is stored once, and the day's sales are decided again from all of them —
a part while the account still holds some of the stock, full once it holds none, bought back when
a buy follows and the account holds it again. A sale new or changed is said on the Log tab; one
whose reports are not all in waits for the next cycle. The session's point, made after this by the
last cycle, finds the sales stored here.

Nothing is concluded from a record that did not come (AC-05): no sale is recorded and none is
assumed missing. An empty reading kept unconfirmed (ADR 0023) stores the fills and decides no sale
until a reading the broker confirms. A failure here fails nothing and touches no peak, stop or
percent (N6).

Orchestration only: the rules are ``progress.sales``', the SQL ``state.progress_store``'s.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime

import structlog

from .config import Settings
from .dashboard.cells import day_in_words, two_places
from .ibkr.models import FillsRecord
from .progress.sales import Fill, Listing, Sale, sales_of, session_of
from .state.progress_store import ProgressStore
from .state.store import CycleEvent, Holding, Level, StateStore
from .trailing.percent import normalize_symbol

log = structlog.get_logger(__name__)

UNREAD_WORDS = "nothing is concluded from it, and the next cycle reads it again"


def record_sales(
    store: StateStore,
    run_id: int,
    settings: Settings,
    *,
    fills: FillsRecord,
    holdings: Sequence[Holding],
    kept: bool,
    now: datetime,
) -> tuple[Sale, ...]:
    """The day's fills stored and its sales decided, as the module says: the sales new or changed
    by this cycle. ``fills`` is the record as read, its fills in execution-id order. Never raises
    for its own sake (N6)."""
    if fills.unread is not None:
        # The connector has logged why; the Log tab is told here.
        _record(
            store,
            run_id,
            "fills_unread",
            "warning",
            f"the broker's record of today's fills was not read ({fills.unread}): {UNREAD_WORDS}",
        )
        return ()
    try:
        return _record_sales(store, run_id, settings, fills, holdings, kept=kept, now=now)
    # The store busy or damaged, a value a model refuses: this step's, never the cycle's.
    except (sqlite3.Error, ValueError) as exc:
        why = f"{type(exc).__name__}: {exc}"
        log.error("sales_not_recorded", error=why)
        _record(
            store,
            run_id,
            "progress_step_failed",
            "error",
            f"the day's fills and sales not stored: {why}; the next cycle reads them again",
        )
        return ()


def _record_sales(
    store: StateStore,
    run_id: int,
    settings: Settings,
    record: FillsRecord,
    holdings: Sequence[Holding],
    *,
    kept: bool,
    now: datetime,
) -> tuple[Sale, ...]:
    account = settings.secrets.ibkr_account_id
    within = settings.progress.stop_sale_within_pct
    progress = ProgressStore(store)
    # A stock one of whose fills could not be read has neither its fills stored nor its sale
    # decided: from the rest alone it would be wrong (AC-03). The next cycle reads it again.
    unreadable = {normalize_symbol(s) for s in record.unreadable}
    for symbol in sorted(unreadable):
        _record(
            store,
            run_id,
            "sale_not_recorded",
            "warning",
            f"{symbol}: a fill of it in the broker's record could not be read, so its sale is not "
            "decided from the rest; the next cycle reads the record again",
            symbol=symbol,
        )
    # The same fields under the progress rules' names: a field either side lacks fails loudly.
    fills = [
        Fill(key=f.execution_id, **f.model_dump(exclude={"execution_id"}))
        for f in record.fills
        if normalize_symbol(f.symbol) not in unreadable
    ]
    new_fills = progress.store_fills(account, fills, source="BROKER", seen_at=now)
    if kept or not any(f.side == "SELL" for f in fills):
        log.info("fills_stored", read=len(fills), new=new_fills, sales_decided=not kept)
        return ()
    day = sales_of(
        fills,
        _listings(progress, account, fills),
        {normalize_symbol(h.symbol): h.quantity for h in holdings},
        source="BROKER",
        stop_within_pct=within,
    )
    for symbol, sold_on, why in day.refused:
        log.warning("sale_not_recorded", symbol=symbol, day=sold_on.isoformat(), reason=why)
        _record(
            store,
            run_id,
            "sale_not_recorded",
            "warning",
            f"{symbol}'s sale of {day_in_words(sold_on)} not recorded: {why}",
            symbol=symbol,
        )
    before = {(s.symbol, s.sold_on): s for s in progress.sales(account, stop_within_pct=within)}
    today = session_of(now)
    told: list[Sale] = []
    for sale in day.sales:
        if not progress.save_sale(account, sale, today=today):
            continue
        if _same(before.get((sale.symbol, sale.sold_on)), sale):
            continue
        told.append(sale)
        log.info(
            "sale_recorded",
            symbol=sale.symbol,
            day=sale.sold_on.isoformat(),
            kind=sale.kind,
            quantity=sale.quantity,
            net_price=sale.net_price,
            commission=sale.commission,
            realized=sale.realized,
        )
        _record(store, run_id, "sale_recorded", "info", sale_detail(sale), symbol=sale.symbol)
    log.info(
        "fills_stored",
        read=len(fills),
        new=new_fills,
        sales=len(day.sales),
        told=len(told),
        waiting=[s for s, _ in day.waiting],
    )
    return tuple(told)


def _listings(progress: ProgressStore, account: str, fills: Sequence[Fill]) -> dict[str, Listing]:
    """Each sold stock's last reading before its first sell of the day: what its sale is set
    against, by normalized symbol. The broker keeps the current day only, so one day is read."""
    first_sell: dict[str, datetime] = {}
    for f in fills:
        if f.side == "SELL":
            symbol = normalize_symbol(f.symbol)
            if symbol not in first_sell or f.filled_at < first_sell[symbol]:
                first_sell[symbol] = f.filled_at
    listings: dict[str, Listing] = {}
    for symbol, moment in first_sell.items():
        listing = progress.last_listing_before(account, symbol, moment)
        if listing is not None:
            listings[symbol] = listing
    return listings


def _same(stored: Sale | None, sale: Sale) -> bool:
    """Whether the sale as decided now is the one already told: what the Log tab says of it — its
    kind, shares, the broker's figures and a re-buy's price to the cent, and the stop mark."""
    return stored is not None and _told(stored) == _told(sale)


def _told(sale: Sale) -> tuple[object, ...]:
    rebuy = None if sale.rebuy_price is None else two_places(sale.rebuy_price)
    return (
        sale.kind,
        sale.quantity,
        two_places(sale.net_price),
        two_places(sale.commission),
        two_places(sale.realized),
        rebuy,
        sale.stop_sale,
    )


def sale_detail(sale: Sale) -> str:
    """A sale as the Log tab says it: what the account did, never what to do."""
    how = {
        "FULL": "in full",
        "PART": "in part",
        "BOUGHT_BACK": (
            f"and bought back at {two_places(sale.rebuy_price)}"
            if sale.rebuy_price is not None
            else "and bought back"
        ),
    }[sale.kind]
    stop = " · at its stop" if sale.stop_sale else ""
    return (
        f"{sale.symbol} sold {how} on {day_in_words(sale.sold_on)}: {sale.quantity:g} at "
        f"{two_places(sale.net_price)} net of {two_places(sale.commission)} commission · realized "
        f"{two_places(sale.realized)} $, the broker's{stop}"
    )


def _record(
    store: StateStore,
    run_id: int,
    event: CycleEvent,
    level: Level,
    detail: str,
    *,
    symbol: str | None = None,
) -> None:
    """The Log tab's row, unless the store refuses it too: the log line stands (N6)."""
    try:
        store.record_event(run_id, event, level, detail, symbol=symbol)
    except sqlite3.Error as exc:
        log.error("sales_event_unrecorded", about=event, error=f"{type(exc).__name__}: {exc}")
