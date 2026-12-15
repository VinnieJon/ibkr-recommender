"""What a cycle tells the user: its own step in the frame every run ends with
(:func:`trading_agent.notify.ending.finish`), which then sends what waits and reports the run (Iter 7
t12; iter7-notifications sad §6 flows 1, 2, 4; PRD AC-01 - AC-12, AC-18, N4).

``main`` hands in the run's id — read back here from ``state.db``, where it was just recorded with
how it ended — and what the cycle read and stored, when it got that far. This module reads what else
the rules need of the two stores and asks :mod:`trading_agent.notify.changes` what changed since the
user was told:

- the holdings: new, gone, or the empty reading as the state store applied it (AC-12, ADR 0023); a
  Flag changed (AC-01, AC-18), named as turned by the user's percent when it was (AC-11);
- a price refused (AC-10); a value on `Mine` refused, a percent of the user's applied (AC-11); a held
  company's report ahead (AC-13);
- the run itself: the first failed cycle in a row — the broker unreachable, a tab not written — with
  what still holds, one within the row of a class not told yet (:func:`failure_kind` — the broker,
  a crash, the tabs; the owner, 2026-10-26), or the first good one after failures (AC-07);
- after the day's last cycle, whatever its outcome, the day summary (AC-09): the cycles that
  succeeded of the day's eight and every one that failed, with why — each with its own reason, where
  a row's message names only its classes — the holdings on `WATCH` and `STOP TRIGGERED`, this
  cycle's or, when it could not read the broker, as the last reading left them, and the last
  collection — and, from candidates-additions drop 2, the candidates' report conclusions told on
  Findings since the summary before (AC-10). The day is the New York day of the cycle's start, read
  once.

Without the bot's credentials the frame queues nothing and opens no outbox (AC-19): a message kept
while notifications are off would reach the chat days late, and the first cycle with the
credentials starts afresh, with the holdings as they then are.

Only the cycle imports this module: it reads ``state.db``, which the collection and the selection
never open (PRD N7).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final

import structlog
from pydantic import BaseModel, ConfigDict

from trading_agent.candidates import report
from trading_agent.config import Settings
from trading_agent.dashboard.lines import collection_line
from trading_agent.dashboard.log import tabs_not_written
from trading_agent.dashboard.view import PositionView
from trading_agent.dashboard.words import CYCLE_STOPPED
from trading_agent.earnings.models import EarningsDate
from trading_agent.market import MARKET, MarketReading
from trading_agent.notify import changes, kinds
from trading_agent.notify.messages import (
    DayFailure,
    GoneSale,
    PriceRefusal,
    RunFailure,
    Written,
    plain,
    stops_shown_as_of,
)
from trading_agent.notify.schedule import CYCLES_A_DAY, NEW_YORK, ends_the_day, trading_day
from trading_agent.publish import last_known_views, read_disclosures
from trading_agent.reentry.plan import Plan
from trading_agent.state import candidate_store
from trading_agent.state.candidate_store import CandidateStore
from trading_agent.state.notification_store import NotificationStore, Outgoing
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.sold_store import SoldWatches
from trading_agent.state.store import AppliedReading, RunRecord, StateStore
from trading_agent.trailing import Outcome

log = structlog.get_logger(__name__)

# The runs read back: the day's eight and any run by hand, and, while cycles fail, far enough to
# find the last one that wrote Positions — twelve weekdays of failures.
RUNS_READ: Final = 100
# A holding gone is told with its sale when the sale is this recent (portfolio progress AC-18).
SALES_TOLD_WITHIN_DAYS: Final = 7
_FAILED: Final = frozenset({"FAILED", "PARTIAL"})



class CycleReading(BaseModel):
    """What the cycle read and stored this run, as its notifications need it: the rows on Positions,
    the reading as the state store applied it, the prices the gate refused, `Mine` resolved, and each
    holding's next expected report as the Earnings column shows it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    views: tuple[PositionView, ...]
    applied: AppliedReading
    refused: tuple[PriceRefusal, ...] = ()
    outcome: Outcome
    reports: dict[str, EarningsDate | None] = {}
    # The watches after a sale as this cycle decided them (ADR 0024); None when they could not be.
    watch_plan: Plan | None = None
    # The market reading of each holding at a stop Flag, by symbol, and the index it names
    # (market-or-stock AC-01 - AC-08); a holding without one is told without the line (AC-09).
    market: dict[str, MarketReading] = {}
    market_index: str = MARKET


def queue_cycle(
    outbox: NotificationStore,
    written: Written,
    *,
    settings: Settings,
    state: StateStore,
    run_id: int,
    reading: CycleReading | None,
    stopped_by: kinds.CycleFailure | None = None,
) -> None:
    """The cycle's step in :func:`~trading_agent.notify.ending.finish`: queue what the cycle
    ``run_id`` has to tell, in the order the user reads it — what its reading changed, the stops
    first; then the run's own failure or return; then, after the day's last cycle, the day summary.
    ``reading`` is None when the cycle stopped before it had its rows: the broker unreachable, or an
    error before its tabs were written. ``written`` carries the moment every message is written at.

    Raises what the stores raise; the frame decides what an error here costs the run — nothing (N3).
    """
    account = settings.secrets.ibkr_account_id
    runs = state.recent_runs(RUNS_READ)
    run = next((r for r in runs if r.id == run_id), None)
    if run is None:
        raise ValueError(f"run {run_id} is not among the {RUNS_READ} last recorded")

    if reading is not None:
        changed = _of_reading(state, outbox, account, reading, written)
        if changed:
            outbox.queue(changed)
    if run.status == "OK":
        returned = changes.back(outbox.standing("cycle"), run.started_at, written)
        if returned is not None:
            outbox.record_return(returned)
    else:
        failure = RunFailure(
            process="cycle", at=run.started_at, reason=failed_because(run), holds=_holds(runs)
        )
        build = changes.failed(failure, written)
        outbox.record_failure("cycle", build, {failure_kind(run, stopped_by)})
    # The cycle's own New York moment, read once: whether it ends the day, and which day it sums up.
    started = run.started_at.astimezone(NEW_YORK)
    if ends_the_day(started):
        if reading is not None:
            views: Sequence[PositionView] = reading.views
        else:
            views = last_known_views(state, account, settings.trailing.default_pct)
        day = started.date()
        day_runs = [r for r in runs if trading_day(r.started_at) == day]
        summary = changes.day_summary(
            views,
            outbox.told(account),
            written,
            day=day,
            fresh=reading is not None,
            # A cycle run by hand besides the timer's may succeed too: never more than scheduled.
            cycles_ok=min(sum(1 for r in day_runs if r.status == "OK"), CYCLES_A_DAY),
            cycles_scheduled=CYCLES_A_DAY,
            collection=_last_collection(settings, written.now),
            failed=_failures(day_runs),
            watched=changes.watched_stocks(
                list(SoldWatches(state).open(account).values()), settings.trailing.default_pct
            ),
            reported=candidates_reported(settings, outbox.last_happened("DAY_SUMMARY")),
        )
        outbox.queue([summary])


# What the summary names when the reports could not be read: the user looks on Findings.
REPORTS_UNREAD: Final = "not read this time, see Findings"


def candidates_reported(settings: Settings, since: datetime | None) -> tuple[str, ...]:
    """The candidates' report conclusions told on Findings since the last day summary — every one
    with none before — as the summary names them, "ITW 2 of 3 improved (estimate came)", each
    company once, as it was told last (candidates-additions AC-10): read-only from
    ``candidates.db``, as the tab reads it. None without a file or before version 4. A file that
    cannot be read this cycle never costs the summary: its line says so, and Findings holds the
    lines — the next summary counts from this one's."""
    path = settings.paths.candidates_db
    try:
        if not path.exists() or candidate_store.unreadable_reason(path) is not None:
            return ()
        with CandidateStore(path, read_only=True) as store:
            told = store.reports_told_since(since)
    except (sqlite3.DatabaseError, ValueError) as exc:
        log.warning("day_summary_reports_unread", reason=f"{type(exc).__name__}: {exc}")
        return (REPORTS_UNREAD,)
    latest = {t.ticker: f"{t.ticker} {report.summary_words(t.what)}" for t in told}
    return tuple(latest.values())


def failure_kind(run: RunRecord, stopped_by: kinds.CycleFailure | None) -> kinds.CycleFailure:
    """The class of a failed cycle (AC-07, the owner, 2026-10-26), which a row of failures tells
    once: ``stopped_by`` when the cycle knew it as it stopped — the broker, which ``main`` knows by
    the error itself, never by its name — else ``crash`` for a cycle stopped before its reading was
    stored and ``tabs`` for one that stored it and left a tab unwritten, a stop after the reading
    included."""
    if stopped_by is not None:
        return stopped_by
    return kinds.CRASH if run.status == "FAILED" else kinds.TABS


def failed_because(run: RunRecord) -> str:
    """A failed cycle's reason in plain words, as its record keeps it (AC-07): the error that
    stopped it, once, and the tabs it left; the tabs not written, each reason once; or the error
    that kept the reading from being stored."""
    if run.status == "PARTIAL" and run.error is not None:
        error = run.error.removeprefix(CYCLE_STOPPED)
        left = ", ".join(tab for tab, _ in run.not_written)
        tabs = f"; not written: {left}" if left else ""
        return f"the cycle stopped after storing the reading: {error}{tabs}"
    if run.status == "PARTIAL" and run.not_written:
        return (
            "the reading was stored, but not every tab was written — "
            f"{tabs_not_written(run.not_written)}"
        )
    return run.error or "it stopped without a reason recorded"


def _of_reading(
    state: StateStore,
    outbox: NotificationStore,
    account: str,
    reading: CycleReading,
    written: Written,
) -> list[Outgoing]:
    """What the reading changed, against what the user was told (t09, t10's wiring notes)."""
    applied = reading.applied
    # The percents the user changed, read back from where the state store recorded them, so a cycle
    # that stored one and died before telling it leaves it to this one (AC-11).
    recorded = state.trail_changes_since(account, written.now - changes.TRAIL_LOOK_BACK)
    queued = outbox.queued_keys(changes.trail_key(r) for r in recorded)
    out = changes.of_holdings(
        reading.views,
        outbox.told(account),
        written,
        kept=applied.kept,
        confirmed=applied.confirmed,
        closed=applied.closed,
        listed_again=applied.listed_again,
        shifts=changes.shifts(recorded, queued, written),
        watched=changes.watched_symbols(reading.watch_plan),
        sold=_gone_sales(state, account, reading.watch_plan, written.now),
        market_lines={
            symbol: r.line(plain(symbol), market=reading.market_index)
            for symbol, r in reading.market.items()
        },
    )
    out += changes.of_refused_prices(reading.refused, written)
    out += changes.of_mine(
        reading.outcome,
        state.refused_since(account),
        written,
        empty_reading=applied.kept or applied.confirmed,
    )
    out += changes.of_trail_changes(recorded, queued, written)
    out += changes.of_earnings(reading.reports, written)
    if reading.watch_plan is not None:
        out += changes.of_watches(
            reading.watch_plan, SoldWatches(state).refused_since(account), written
        )
    return out


def _gone_sales(
    state: StateStore, account: str, plan: Plan | None, now: datetime
) -> dict[str, GoneSale]:
    """Each stock's latest full sale of the last :data:`SALES_TOLD_WITHIN_DAYS` days that is its
    latest exit — on or after the last reading that listed it — by normalized symbol: what a
    holding gone is told with, and whether the plan watches it (portfolio progress AC-18)."""
    since = now.astimezone(NEW_YORK).date() - timedelta(days=SALES_TOLD_WITHIN_DAYS)
    sales = ProgressStore(state).latest_full_sales(account, since=since)
    listings = SoldWatches(state).listings(account, set(sales))
    watching = {w.symbol for w in plan.open} if plan is not None else set()
    stopped = set(plan.switched_off) if plan is not None else set()
    found: dict[str, GoneSale] = {}
    for symbol, s in sales.items():
        listing = listings.get(symbol)
        if listing is None or s.sold_on < listing.last_listed_on:
            continue  # held again after it: not the exit just told
        watched = True if symbol in watching else False if symbol in stopped else None
        found[symbol] = GoneSale(
            symbol=symbol, net_price=s.net_price, realized=s.realized, watched=watched
        )
    return found


def _holds(runs: Sequence[RunRecord]) -> str | None:
    """What still holds while cycles fail (AC-07): the stops of the last cycle that wrote Positions —
    this one, when it did before failing. None when no cycle ever did."""
    for r in runs:  # the newest first, this run among them
        wrote = r.tabs_written > 0 and all(tab != "positions" for tab, _ in r.not_written)
        if r.status in ("OK", "PARTIAL") and wrote:
            return stops_shown_as_of(r.started_at)
    return None


def _failures(day_runs: Sequence[RunRecord]) -> tuple[DayFailure, ...]:
    """The day's failed cycles, by reason, the first to fail first."""
    by_reason: dict[str, list[datetime]] = {}
    for r in sorted(day_runs, key=lambda r: r.started_at):
        if r.status in _FAILED:
            by_reason.setdefault(failed_because(r), []).append(r.started_at)
    return tuple(
        DayFailure(started=tuple(started), reason=reason) for reason, started in by_reason.items()
    )


def _last_collection(settings: Settings, now: datetime) -> str:
    """The last collection's outcome as the tabs word it (AC-09)."""
    d = read_disclosures(settings.paths.disclosures_db, log_only=True)
    if d.not_read is not None:
        return d.not_read
    return collection_line(d.latest, now, d.unreadable)
