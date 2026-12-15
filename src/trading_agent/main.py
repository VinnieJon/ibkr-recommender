"""Entry point: orchestration only, no business logic.

    python -m trading_agent.main

One cycle (ARCHITECTURE.md §6; Iter 6 sad.md §6). First the network: health, positions and every
price, writing nothing. Then the store: the whole reading applied in one transaction — a cycle that
fails before that leaves no trace but its failed run record (AC-08), and writes the Log tab only
(AC-11). ADR 0008: there is no mode without the broker. Then publishing: `Mine` read, each
holding's percent resolved and stored; `Rules` read, the user's portfolio rules checked and stored
(candidates AC-19); the tabs built and each written whole. A tab not written leaves the reading
stored and the run ``PARTIAL`` with the tab and why (AC-12); the next cycle rewrites every tab. A
tab of Iter 5 the settings give no id for is passed over, said once in the run's record, and fails
nothing (candidates t12). The rules live in ``trailing``, ``candidates``, ``dashboard`` and
``state``; what the tabs read, in ``publish``; Google, in ``sheets``.

Last, once the run is recorded, whatever its outcome, the notifications (Iter 7 t12; its sad §6 flows
1, 2, 4): what changed since the user was told, the run's own failure or return, and after the day's
last cycle the day summary, queued in ``notifications.db``; then everything waiting sent to the chat
and the run reported to the watcher, in the frame every run ends with (``notify.ending``). What to
say is ``notify``'s. Without the bot's credentials nothing is queued and the outbox is not opened
(AC-19). A notification never changes the run's status, its exit code or the dashboard (AC-03, N3):
what it needs of the reading is built once the tabs are written, and an error in the step is logged
and costs the run nothing; a run stopped by a signal sends nothing.

Exit codes: 0 every tab written; 1 the broker could not be read, nothing stored; 2 the reading
stored and a tab not written; 3 an unexpected error — recorded when a run had begun, ``FAILED``
before the reading was stored and ``PARTIAL`` after — as the collection's 3 is.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Final

import structlog

from .broker_sales import record_sales
from .config import PROJECT_ROOT, Settings, load_settings, log_retired_keys
from .dashboard.content import TabContent
from .dashboard.words import CYCLE_STOPPED, KEPT_DETAIL, LISTED_AGAIN_DETAIL, closed_detail
from .ibkr import BrokerError, FillsRecord, IbkrConnector, Quote
from .logging_setup import setup_logging
from .market import index_name
from .market.holdings import read_holdings
from .market.log import record_left_out
from .notify import ending
from .notify.cycle import CycleReading, queue_cycle
from .notify.kinds import BROKER, CycleFailure
from .publish import (
    Candidates,
    RulesRecorded,
    earnings_for,
    insider_window,
    overrides_detail,
    position_views,
    price_decisions,
    read_candidates,
    read_disclosures,
    read_notices,
    read_progress,
    record_rules,
    refusal_detail,
    refused_detail,
    refused_prices,
    skipped,
    skipped_detail,
    stops_for_changes,
    tab_builders,
)
from .reentry.plan import Pricing
from .reentry.state import WatchState
from .session_close import ClosePrices, Closing, close_session, closing, price_close
from .sheets import KeyRefused, NoSpreadsheet, Sheets, Spreadsheet, connect
from .shutdown import stop_on_sigterm
from .sold import decide, price_watches
from .state.migrations import apply_migrations
from .state.sold_store import SoldWatches
from .state.store import AppliedReading, Holding, PeakRecord, StateStore, Tab, TabOutcome
from .trailing import resolve

log = structlog.get_logger(__name__)

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_PARTIAL: Final = 2
EXIT_FATAL: Final = 3
# No tab is begun after this much of the run, so the unit's 10-minute limit never ends a healthy
# cycle: a tab left is recorded as not written for want of time (sad.md §6).
PUBLISH_WITHIN_S: Final = 7 * 60
# Positions first, the stops; the Log tab last, so it shows what this cycle recorded before it.
ORDER: Final[tuple[Tab, ...]] = (
    "positions",
    "calendar",
    "scorecard",
    "candidates",
    "findings",
    "sold",
    "progress",
    "log",
)
OUT_OF_TIME: Final = "not written for want of time: the cycle ran past its seventh minute"
NO_SPREADSHEET: Final = (
    "no spreadsheet in the secrets: GOOGLE_SERVICE_ACCOUNT_JSON_PATH and SHEETS_SPREADSHEET_ID"
)


def _read_broker(
    settings: Settings, watches: dict[str, WatchState], wanted: Closing | None = None
) -> tuple[list[Holding], dict[str, Pricing], ClosePrices | None, FillsRecord, Quote | None]:
    """The holdings, the day's fills and the holdings' quotes with their previous closes, then the
    S&P 500 fund's quote for the market reading, then the stocks watched after a sale, then — in a
    session's last cycle — SPY's history and the sales waiting for their verdicts, in the one
    connection (ADR 0006): neither the fills, nor the fund's quote, nor the watches' pricing, nor
    the close's ever fails the reading (portfolio progress AC-05, N6; post-sale watch N5;
    market-or-stock N2). The fills are read right after the positions, so the two agree, and their
    time is given back to the read budget."""
    with IbkrConnector(settings) as broker:
        broker.health_check()  # AC-09: an unhealthy connection fails before anything is read
        positions = broker.get_positions()
        fills = broker.get_fills()
        quotes = [broker.get_quote(p.instrument_id, previous_close=True) for p in positions]
        pricing = price_watches(
            broker, watches, now=_now(), budget_s=settings.sold.pricing_budget_s
        )
        # After the watches, so the least needed read never costs them their prices (review of
        # #213); its price is the close's too, so the fund is not asked twice at the last cycle.
        market = _quote_market(broker, settings)
        closes = (
            None
            if wanted is None
            else price_close(
                broker,
                wanted,
                benchmark=(settings.progress.benchmark_symbol, settings.progress.benchmark_exchange),
                fund_now=None if market is None else market.price,
            )
        )
    log.info("positions_read", count=len(positions))
    holdings = [
        Holding(
            symbol=p.symbol,
            quantity=p.quantity,
            average_cost=p.average_cost,
            price=q.price,
            price_as_of=q.as_of,
            instrument_id=p.instrument_id,
            previous_close=q.close,
        )
        for p, q in zip(positions, quotes, strict=True)
    ]
    return holdings, pricing, closes, fills, market


def _quote_market(broker: IbkrConnector, settings: Settings) -> Quote | None:
    """The S&P 500 fund's quote with its previous close, or None when the broker failed it: the
    market reading is left out then, and nothing else is (market-or-stock AC-09, N2)."""
    try:
        return broker.get_quote(settings.progress.benchmark_id, previous_close=True)
    except BrokerError as exc:  # its own; the watches and the close are still asked
        log.warning("market_unpriced", error=f"{type(exc).__name__}: {exc}")
        return None


def open_spreadsheet(settings: Settings) -> Spreadsheet:
    """The dashboard's spreadsheet, or a stand-in that says why there is none this cycle."""
    key = settings.secrets.google_service_account_json_path
    spreadsheet_id = settings.secrets.sheets_spreadsheet_id
    if not key or not spreadsheet_id:
        return NoSpreadsheet(NO_SPREADSHEET)
    # Relative to the checkout, as every path in the settings is, whatever directory runs it.
    key_file = Path(key) if Path(key).is_absolute() else PROJECT_ROOT / key
    try:
        return Sheets(connect(key_file, spreadsheet_id), settings.sheets)
    except KeyRefused as exc:
        return NoSpreadsheet(exc.reason)


def _now() -> datetime:
    return datetime.now(UTC)


def main() -> int:
    """Run one cycle. Returns a process exit code."""
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, settings.secrets.log_level, "cycle")
    log_retired_keys(settings)
    apply_migrations(settings.paths.state_db)

    with StateStore(settings.paths.state_db) as store:
        run_id = store.start_run()
        reading: CycleReading | None = None
        stopped_by: CycleFailure | None = None
        failure: Exception | None = None
        try:
            code, reading, stopped_by = _cycle(settings, store, run_id)
        # Recorded FAILED or PARTIAL on the way; told below, then raised to the top-level guard. A
        # stop by a signal is no Exception: it leaves at once and sends nothing.
        except Exception as exc:  # noqa: BLE001 -- re-raised once the run's last step has run
            failure, code = exc, EXIT_FATAL
        # The one last step, once the run is recorded, whatever its outcome (sad §6 flows 1, 2, 4).
        _notify(settings, store, run_id, reading, stopped_by)
        if failure is not None:
            raise failure
        return code


def _cycle(
    settings: Settings, store: StateStore, run_id: int
) -> tuple[int, CycleReading | None, CycleFailure | None]:
    """The cycle itself, its run recorded however it ends: the exit code, what the reading was when
    it got as far as its tabs, and the class of its failure when it knows it as it stops — the
    broker's, told apart by the error itself (AC-07)."""
    account = settings.secrets.ibkr_account_id
    started = time.monotonic()
    try:
        # The stocks watched after a sale, priced with the holdings (post-sale watch sad §6).
        watches = SoldWatches(store).open(account)
        # A session's last cycle asks the broker for its close too (portfolio progress N5); the
        # close itself is judged at this same moment, so the two never disagree on the session.
        closing_at = _now()
        wanted = closing(store, settings, closing_at)
        holdings, pricing, closes, fills, market = _read_broker(settings, watches, wanted)
        # The peaks before this reading: a changed percent records the stop the user last saw.
        before = store.peaks(account)
        applied = store.apply_reading(account, holdings, run_id=run_id)
    except BaseException as exc:
        # BaseException, so Ctrl-C and a stop by systemd (SIGTERM, shutdown) are recorded too
        # rather than leaving the run RUNNING for ever. The type name keeps an empty message from
        # recording nothing.
        reason = f"{type(exc).__name__}: {exc}"
        store.finish_run(run_id, status="FAILED", error=reason)
        log.critical("run_failed", error=reason)
        if isinstance(exc, BrokerError):
            # Expected, and already logged by the connector: exit 1, no traceback (AC-02).
            _write_log_only(settings, store, run_id, started)
            return EXIT_FAILED, None, BROKER
        raise
    code, reading = _publish(
        settings,
        store,
        run_id,
        started,
        holdings,
        applied,
        before,
        watches,
        pricing,
        closes,
        closing_at,
        fills,
        market,
    )
    return code, reading, None


def _notify(
    settings: Settings,
    store: StateStore,
    run_id: int,
    reading: CycleReading | None,
    stopped_by: CycleFailure | None = None,
) -> None:
    """The cycle's step in the frame every run ends with (:func:`notify.ending.finish`): what it has
    to tell queued, what waits sent, the run reported; off without the bot's credentials, the
    outbox not opened (AC-19). It never changes the run's status, exit code or dashboard (sad §4)."""
    step = partial(
        queue_cycle,
        settings=settings,
        state=store,
        run_id=run_id,
        reading=reading,
        stopped_by=stopped_by,
    )
    ending.finish("cycle", settings, step, now=_now)


def _publish(
    settings: Settings,
    store: StateStore,
    run_id: int,
    started: float,
    holdings: list[Holding],
    applied: AppliedReading,
    before: dict[str, PeakRecord],
    watches: dict[str, WatchState] | None = None,
    pricing: dict[str, Pricing] | None = None,
    closes: ClosePrices | None = None,
    closing_at: datetime | None = None,
    fills: FillsRecord | None = None,
    market: Quote | None = None,
) -> tuple[int, CycleReading]:
    """The reading is stored: from here a stop or an error leaves the run ``PARTIAL``. The exit
    code, and the reading as the cycle's notifications take it, built once the tabs are written."""
    account = settings.secrets.ibkr_account_id
    outcomes: dict[Tab, TabOutcome] = {}
    sheets: Spreadsheet = NoSpreadsheet("not opened")
    passed_over = skipped(settings.sheets)
    order = [tab for tab in ORDER if tab not in passed_over]
    try:
        if applied.kept:
            # An empty reading the next one has not confirmed (ADR 0023): the positions stay, with
            # their peaks and percents, and are shown as kept rather than gone.
            holdings = store.kept_holdings(account)
            log.warning("positions_kept", held=len(holdings))
            store.record_event(run_id, "positions_kept", "warning", KEPT_DETAIL)
        if applied.confirmed:
            # The empty reading confirmed the one before: every open peak closed, which no repair
            # undoes — said aloud on the Log tab, and that the positions kept are gone when none
            # had a peak open.
            log.warning("positions_all_closed", closed=applied.closed)
            store.record_event(
                run_id, "positions_all_closed", "warning", closed_detail(applied.closed)
            )
        if applied.listed_again:
            # The reading after a kept one lists positions again: the empty one closed nothing.
            log.info("positions_listed_again", held=len(holdings))
            store.record_event(run_id, "positions_listed_again", "info", LISTED_AGAIN_DETAIL)
        now = _now()
        by_symbol = price_decisions(holdings, applied.decisions)
        # The day's fills stored and its sales decided, before the session's point that counts
        # them; nothing here fails the cycle or touches a peak, stop or percent (portfolio
        # progress t05, AC-05, N6).
        if fills is not None:
            record_sales(
                store,
                run_id,
                settings,
                fills=fills,
                holdings=holdings,
                kept=applied.kept,
                now=now,
            )
        # The session's point, made by its last cycle once the reading is stored and before
        # anything is asked of Google, so a spreadsheet that fails never costs it; it fails
        # nothing and touches no peak, stop or percent (portfolio progress N6).
        close_session(
            store,
            run_id,
            settings,
            holdings=holdings,
            decisions=by_symbol,
            kept=applied.kept,
            now=closing_at or now,
            prices=closes,
        )
        sheets = open_spreadsheet(settings)
        peaks = store.peaks(account)
        refused = refused_prices(holdings, by_symbol, peaks)
        for price in refused:
            store.record_event(
                run_id, "price_refused", "warning", refused_detail(price), symbol=price.symbol
            )

        mine = sheets.read_mine()
        if mine.reason is not None:
            log.warning("mine_unread", reason=mine.reason)
            store.record_event(run_id, "mine_unread", "warning", mine.reason)
        outcome = resolve(
            [h.symbol for h in holdings],
            mine.rows,
            store.percents_in_force(account),
            settings.trailing.default_pct,
        )
        stops = stops_for_changes(outcome, before, peaks)
        refusals = store.apply_percents(run_id, account, outcome, stops)
        for r in outcome.held:
            if r.change is not None:
                log.info(
                    "trail_pct_changed",
                    symbol=r.symbol,
                    old_pct=r.change.old.pct,
                    old_source=r.change.old.source,
                    new_pct=r.change.new.pct,
                    new_source=r.change.new.source,
                    old_stop=stops[r.symbol].old_stop,
                    new_stop=stops[r.symbol].new_stop,
                )
        for refusal in refusals:
            log.warning(
                "mine_value_refused",
                symbol=refusal.symbol,
                value=refusal.value,
                reason=refusal.reason,
            )
            store.record_event(
                run_id,
                "mine_value_refused",
                "warning",
                refusal_detail(refusal),
                symbol=refusal.symbol,
            )
        overrides = sorted(settings.trailing.per_ticker_overrides)
        if overrides:
            log.warning("trailing_overrides_unused", symbols=overrides)
            store.record_event(
                run_id, "trailing_overrides_unused", "warning", overrides_detail(overrides)
            )
        # The stocks watched after a sale (ADR 0024): decided once `Mine` is read, stored in a
        # transaction of their own; a failure there is recorded and fails nothing (N5).
        decided = decide(
            store,
            run_id,
            settings,
            cells=mine.sold,
            unread=mine.sold_reason,
            held=[h.symbol for h in holdings],
            open_watches=watches or {},
            pricing=pricing or {},
            now=now,
        )
        if passed_over:
            log.info("tabs_skipped", tabs=list(passed_over))
            store.record_event(run_id, "tabs_skipped", "info", skipped_detail(passed_over))
        if "rules" not in passed_over:
            _log_rules(record_rules(store, run_id, sheets.read_rules()))

        writes_candidates = "candidates" in order or "findings" in order
        disclosures = read_disclosures(
            settings.paths.disclosures_db,
            insiders=insider_window(now) if "candidates" in order else None,
        )
        # The Log tab words the monthly selections too (candidates AC-10, t11), as it does
        # collections: with the two tabs passed over, only the selections attempted are read.
        candidates = (
            read_candidates(settings.paths.candidates_db)
            if writes_candidates
            else read_candidates(settings.paths.candidates_db, log_only=True)
            if "log" in order
            else Candidates()
        )
        reports = earnings_for(disclosures, [h.symbol for h in holdings], now)
        views = position_views(holdings, by_symbol, peaks, outcome, reports, kept=applied.kept)
        # The market reading of each holding at a stop Flag, before the Log tab is written, so a
        # reading left out is on it this cycle (market-or-stock AC-09).
        index = index_name(settings.progress.benchmark_symbol)
        market_read = read_holdings(
            views,
            {h.symbol: h.previous_close for h in holdings},
            {symbol for symbol, d in by_symbol.items() if d.accepted},
            None if market is None else market.price,
            None if market is None else market.close,
            settings.market,
            index,
        )
        record_left_out(store, run_id, market_read.left_out, now)
        builders = tab_builders(
            store,
            now,
            views=views,
            reports=reports,
            disclosures=disclosures,
            candidates=candidates,
            schedule=settings.candidates,
            notices=partial(
                read_notices, settings.paths.notifications_db, settings.notifications
            ),
            watches=None if decided is None else decided.plan.open,
            sold_limits=(settings.trailing.default_pct, settings.sold.profit_floor_pct),
            progress=partial(read_progress, store, account, settings.progress),
        )
        for tab in order:
            outcomes[tab] = _write_tab(tab, builders[tab], sheets, started)
            _record_not_written(store, run_id, outcomes[tab])
    except BaseException as exc:
        why = f"{CYCLE_STOPPED}{type(exc).__name__}: {exc}"
        for tab in order:
            outcomes.setdefault(tab, TabOutcome(tab=tab, written=False, reason=why))
        store.finish_run(run_id, status="PARTIAL", error=why, tabs=list(outcomes.values()))
        log.warning("cycle_partial", reason=why, requests=sheets.requests_sent)
        raise

    tabs = list(outcomes.values())
    unwritten = [t for t in tabs if not t.written]
    if unwritten:
        store.finish_run(run_id, status="PARTIAL", tabs=tabs)
        log.warning(
            "cycle_partial",
            not_written={t.tab: t.reason for t in unwritten},
            requests=sheets.requests_sent,
        )
    else:
        store.finish_run(run_id, status="OK", tabs=tabs)
        log.info("cycle_finished", tabs_written=len(tabs), requests=sheets.requests_sent)
    # What the notifications take of the reading: built once the dashboard is done, so nothing of
    # theirs can cost it a tab (sad §4).
    reading = CycleReading(
        views=tuple(views),
        applied=applied,
        refused=tuple(refused),
        outcome=outcome,
        reports=reports,
        watch_plan=None if decided is None else decided.plan,
        market=market_read.readings,
        market_index=index,
    )
    return (EXIT_PARTIAL if unwritten else EXIT_OK), reading


def _log_rules(recorded: RulesRecorded) -> None:
    """The log's lines for what this cycle recorded of `Rules` (candidates AC-19)."""
    for change in recorded.changes:
        log.info("rules_changed", rule=change.rule, old_pct=change.old_pct, new_pct=change.new_pct)
    for refusal in recorded.refused:
        log.warning(
            "rules_value_refused", rule=refusal.rule, value=refusal.value, reason=refusal.reason
        )
    for unread in recorded.unread:
        log.warning("rules_unread", rule=unread.rule, reason=unread.reason)


def _write_tab(
    tab: Tab,
    build: Callable[[], TabContent | str],
    sheets: Spreadsheet,
    started: float,
) -> TabOutcome:
    if time.monotonic() - started > PUBLISH_WITHIN_S:
        return TabOutcome(tab=tab, written=False, reason=OUT_OF_TIME)
    try:
        content = build()
    # One tab's content that cannot be built — a row its model refuses, a store read that fails —
    # costs that tab only: the tabs after it, the Log among them, are still written.
    except (ValueError, sqlite3.Error) as exc:
        return TabOutcome(tab=tab, written=False, reason=f"not built: {type(exc).__name__}: {exc}")
    if isinstance(content, str):  # left as it was: its source could not be read this cycle
        return TabOutcome(tab=tab, written=False, reason=content)
    return sheets.write(content)


def _record_not_written(store: StateStore, run_id: int, outcome: TabOutcome) -> None:
    if outcome.written:
        return
    detail = f"{outcome.tab}: {outcome.reason}"
    log.error("tab_not_written", tab=outcome.tab, reason=outcome.reason)
    store.record_event(run_id, "tab_not_written", "error", detail)


def _write_log_only(settings: Settings, store: StateStore, run_id: int, started: float) -> None:
    """A failed reading still tells the user, on the Log tab, if Google answers (AC-11): only the
    collections are read of ``disclosures.db``, and nothing at all without a spreadsheet."""
    sheets = open_spreadsheet(settings)
    if isinstance(sheets, NoSpreadsheet):
        outcome = TabOutcome(tab="log", written=False, reason=sheets.reason)
    else:
        now = _now()
        disclosures = read_disclosures(settings.paths.disclosures_db, log_only=True)
        notices = partial(read_notices, settings.paths.notifications_db, settings.notifications)
        build = tab_builders(
            store, now, views=[], reports={}, disclosures=disclosures, notices=notices
        )["log"]
        outcome = _write_tab("log", build, sheets, started)
    _record_not_written(store, run_id, outcome)


if __name__ == "__main__":
    stop_on_sigterm()
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 -- top-level guard, already logged
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        sys.exit(EXIT_FATAL)
