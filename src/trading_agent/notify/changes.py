"""What changed since the user was last told, as the messages to queue (PRD AC-01, AC-02, AC-07,
AC-08, AC-10 - AC-14, AC-18; iter7-notifications data-model.md § What counts as a change, § Told
once, § Failing and back).

A Flag is judged against what the user was told, never against the last cycle (AC-02): the store's
:meth:`~trading_agent.state.notification_store.NotificationStore.told` — the Flags delivered with,
on top, what the messages still waiting in the outbox carry. A change whose message did not arrive
is still a change: it waits in the outbox until the chat confirms it (AC-03), and is not queued again
at each cycle meanwhile; a waiting message cleared by hand takes its change with it, and the next
cycle tells the change again.

The rules (AC-01, AC-12, AC-18):
- every change to or from `STOP TRIGGERED` is told;
- an entry into `WATCH` is told the first time that New York day, never again the same day; a return
  from `WATCH` to `OK` is not told on its own — the day summary shows it, and delivers every holding's
  Flag as it then stands, so the next entry into `WATCH` is told again;
- a holding the user was not told of is new: the cycle's holdings message lists it and delivers its
  `NEW`; its turning `OK` is not told, its turning `WATCH` or `STOP TRIGGERED` is;
- a holding told of and no longer listed is gone, in the same holdings message;
- before anything was ever told — notifications starting — no holding is new: one message lists them
  all with their stops as they are now;
- a reading that listed no positions is told as the store applied it (ADR 0023): kept, until the next
  reading confirms it or lists them again; confirmed, when every holding told of goes with it.

And what changed besides the Flags (t10):
- a price the gates refused, each time one is (AC-10): a refusal lasts a reading, so it carries no
  once-only key (data-model.md § Told once);
- a value on `Mine` refused, once while it stays refused: its key carries when it was first refused,
  so the same value refused again after it was put right is told again (AC-11);
- a percent of the user's applied that moved a stop, read back from the changes the state store
  recorded, so one a cycle stored and died before telling is told by the next (AC-11);
- a held company's expected report, from the second trading day (NYSE, by rule) before it, once per
  company and date: a date that moves is a new key (AC-13);
- a run's failure and its return, for the store's standing, which tells the first failure of a row
  and the first good run after it (AC-07, AC-08);
- the month's selection: each failed try, a day apart with its own next try, and the success with
  the tries that failed before it (AC-14, AC-08).

Pure but for one warning: no network, no database, no clock — the stores' readings and the run's
moment are handed in, and a message that cannot be written is left out with a log line, never
failing the run (sad §4).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Final
from zoneinfo import ZoneInfo

import structlog

from trading_agent.config import CYCLE_ZONE, NotifyProcess
from trading_agent.dashboard.view import PositionView
from trading_agent.earnings.models import EarningsDate
from trading_agent.notify.holidays import close_time, is_trading_day
from trading_agent.notify.messages import (
    DayFailure,
    DaySummary,
    EarningsAhead,
    EmptyReading,
    FlagChange,
    GoneSale,
    HoldingsChange,
    HoldingsStart,
    ListedAgain,
    Message,
    MineRefusal,
    NewHolding,
    PriceRefusal,
    ReentrySignal,
    RunFailure,
    RunReturn,
    SelectionFailed,
    SelectionReady,
    SoldRefusal,
    TrailChange,
    TrailShift,
    WatchedStock,
    WatchNote,
    Written,
    day_summary_message,
    earnings_message,
    flag_message,
    holdings_message,
    mine_refused_message,
    price_refused_message,
    reentry_message,
    run_back_message,
    run_failed_message,
    selection_failed_message,
    selection_ready_message,
    sold_refused_message,
    trail_changed_message,
    watch_note_message,
)
from trading_agent.reentry import distance_pct, level
from trading_agent.reentry.plan import Plan
from trading_agent.reentry.state import WatchState
from trading_agent.state.migrations import utc_text
from trading_agent.state.notification_store import Outgoing, Standing, Told, ToldFlag
from trading_agent.trailing import Flag, InForce, Outcome, normalize_symbol, recommend

if TYPE_CHECKING:
    # The cycle's store, for its record's type only: the collection and the selection import this
    # module and never load `state.db`'s (PRD N7).
    from trading_agent.state.store import TrailChangeRecord

log = structlog.get_logger(__name__)

# The day WATCH is told once in is New York's (AC-18), as the store records it.
_NEW_YORK: Final = ZoneInfo(CYCLE_ZONE)
# A holding the user has not been told of: its holdings message, queued ahead, delivers `NEW`.
_UNTOLD: Final = ToldFlag(flag="NEW")
# Within a cycle, the stops first. `NEW` is never told as a Flag of its own.
_URGENCY: Final[dict[Flag, int]] = {"STOP TRIGGERED": 0, "WATCH": 1, "OK": 2}
# An expected report is told on the second trading day (NYSE, by rule) before its date (AC-13).
NOTICE_TRADING_DAYS: Final = 2
# How far back a percent change recorded and not told is still told: from Friday's last cycle to
# Tuesday's first, across a long weekend, while a change days old would be stale news.
TRAIL_LOOK_BACK: Final = timedelta(days=4)


def of_holdings(
    views: Sequence[PositionView],
    told: Told,
    written: Written,
    *,
    kept: bool,
    confirmed: bool,
    closed: int,
    listed_again: bool,
    shifts: Mapping[str, TrailShift] | None = None,
    watched: AbstractSet[str] = frozenset(),
    sold: Mapping[str, GoneSale] | None = None,
    market_lines: Mapping[str, str] | None = None,
) -> list[Outgoing]:
    """What a cycle has to tell of its holdings, in the order to queue it: the holdings messages
    first, then one Flag message per change, the stops first.

    ``views`` are the cycle's rows on Positions; ``told`` the store's :meth:`told` for the account.
    ``kept``, ``confirmed``, ``closed`` and ``listed_again`` are the reading as the state store
    applied it (``state.store.AppliedReading``; ADR 0023). ``shifts`` are the percents the user
    changed on `Mine` this cycle, by symbol: a Flag's message names one only when the Flag would not
    have changed under the old percent (AC-11). The cycle's moment is ``written.now``. ``watched``
    are the symbols with a sale price on `Mine` or a watch open; ``sold`` the full sales the
    broker's record shows of holdings, by normalized symbol. A holding gone with its sale is told it with the
    broker's figures; one with neither a sale nor a watch is told how to watch it (portfolio
    progress AC-06, AC-18).
    """
    if kept:
        # Nothing closed and nothing judged: the rows are the holdings kept, and the next reading
        # confirms the empty one or lists them again.
        return [_holdings(EmptyReading(), {}, written)]
    if confirmed:
        gone = {symbol: None for symbol in told.flags}
        return [_holdings(EmptyReading(closed=closed), gone, written)]

    out: list[Outgoing] = []
    if listed_again:
        out.append(_holdings(ListedAgain(), {}, written))
    ordered = sorted(views, key=lambda v: v.symbol)
    held = {v.symbol for v in ordered}
    new = [v for v in ordered if v.symbol not in told.flags]
    gone_symbols = sorted(symbol for symbol in told.flags if symbol not in held)
    listed = tuple(NewHolding(symbol=v.symbol, qty=v.qty, stop=v.stop) for v in new)
    change: HoldingsChange | HoldingsStart | None = None
    if not told.started and listed:
        change = HoldingsStart(held=listed)  # nothing told before: none of them is new to the user
    elif listed or gone_symbols:
        found = sold or {}
        sales = tuple(
            found[normalize_symbol(s)].model_copy(update={"symbol": s})
            for s in gone_symbols
            if normalize_symbol(s) in found
        )
        unwatched = tuple(
            s
            for s in gone_symbols
            if normalize_symbol(s) not in found and normalize_symbol(s) not in watched
        )
        change = HoldingsChange(
            new=listed, gone=tuple(gone_symbols), sold=sales, unwatched=unwatched
        )
    if change is not None:
        carries: dict[str, Flag | None] = {v.symbol: "NEW" for v in new}
        carries.update({symbol: None for symbol in gone_symbols})
        out.append(_holdings(change, carries, written))

    today = _new_york_day(written.now)
    flags: list[FlagChange] = []
    for v in ordered:
        before = told.flags.get(v.symbol, _UNTOLD)
        if _tells(v.flag, before, today):
            shift = _turned_by(v, (shifts or {}).get(v.symbol))
            flags.append(
                FlagChange(
                    old=before.flag,
                    view=v,
                    because=shift,
                    market_line=(market_lines or {}).get(v.symbol),
                )
            )
    flags.sort(key=lambda c: _URGENCY[c.view.flag])  # stable: by symbol within each
    out.extend(_flag(change, written) for change in flags)
    return out


def day_summary(
    views: Sequence[PositionView],
    told: Told,
    written: Written,
    *,
    day: date,
    fresh: bool,
    cycles_ok: int,
    cycles_scheduled: int,
    collection: str,
    failed: Sequence[DayFailure] = (),
    watched: Sequence[WatchedStock] = (),
    reported: Sequence[str] = (),
) -> Outgoing:
    """The day summary after the day's last cycle (AC-09), delivering the Flag of every holding the
    user was told of as it then stands (AC-18): a return from `WATCH` told only here, and the next
    entry told again. A holding not told of yet is left to its holdings message; one still `NEW` is
    named as not priced yet and keeps the Flag it was told.

    ``views`` are the holdings as they stand; ``told`` the store's :meth:`told`; ``day`` the New
    York day it sums up, its sending cycle's; ``collection`` the last collection's outcome as the
    dashboard words it; ``failed`` the day's failed cycles by reason; ``reported`` the candidates'
    report conclusions told since the summary before (candidates-additions AC-10). Told once that
    day — its key is
    the day — so a cycle run by hand after the day's last queues none of its own (N4).

    ``fresh``: the views are this cycle's reading. When they are not — the broker was not read, and
    they are as the last reading left them — the summary delivers nothing; nor when it delivers no
    Flag from a reading that listed holdings. Either way it does not count as something told, and
    the first good cycle still says that notifications start (the review of PR #133). A reading
    that listed no holdings at all — an empty account — delivers its empty list, and is told.
    """
    standing: dict[str, Flag | None] = {
        v.symbol: v.flag for v in views if v.flag != "NEW" and v.symbol in told.flags
    }
    carries = standing if fresh and (standing or not views) else None
    summary = DaySummary(
        day=day,
        cycles_ok=cycles_ok,
        cycles_scheduled=cycles_scheduled,
        stop=_with(views, "STOP TRIGGERED"),
        watch=_with(views, "WATCH"),
        unpriced=_with(views, "NEW"),
        collection=collection,
        failed=tuple(failed),
        watched=tuple(watched),
        reported=tuple(reported),
    )
    key = f"SUMMARY {day.isoformat()}"
    return _outgoing(day_summary_message(summary, written), carries, written, once_key=key)


# ---- the watches after a sale (post-sale watch; ADR 0024) ---------------------------------------


def of_watches(
    plan: Plan,
    refused_since: Mapping[str, datetime],
    written: Written,
) -> list[Outgoing]:
    """What a cycle tells of its watches, each once (AC-01 - AC-08, AC-13): a watch begun, by its
    sale; a value refused or waiting, by when it was first told, as `Mine`'s refusals are; a split,
    by its ratio; a stock unpriced, by since when; a signal, by the low it was made at."""
    out: list[Outgoing] = []
    for b in plan.begun:
        note = WatchNote(
            symbol=b.symbol,
            what="begun",
            sale_price=b.sale_price,
            avg_cost=b.avg_cost,
            low=b.low,
            level=b.level,
        )
        key = f"WATCH BEGUN {b.symbol} {_sold_on(plan, b.symbol)}"
        out.append(_outgoing(watch_note_message(note, written), None, written, once_key=key))
    for w in plan.waiting:
        since = refused_since.get(w.symbol)
        if since is None:
            continue  # its record is the store's: told by the cycle that finds it
        note = WatchNote(symbol=w.symbol, what="waiting", sale_price=w.typed.sale_price)
        key = f"SOLD {w.symbol} {utc_text(since)}"
        out.append(_outgoing(watch_note_message(note, written), None, written, once_key=key))
    for r in plan.refused:
        since = refused_since.get(r.symbol)
        if since is None:
            continue
        refusal = SoldRefusal(
            symbol=r.symbol,
            value=r.refusal.value,
            why=r.refusal.message,
            used=r.refusal.instead,
            sale=r.refusal.broker_sale,
        )
        key = f"SOLD {r.symbol} {utc_text(since)}"
        out.append(_outgoing(sold_refused_message(refusal, written), None, written, once_key=key))
    for s in plan.splits:
        note = WatchNote(symbol=s.symbol, what="split", ratio=s.ratio)
        key = f"WATCH SPLIT {s.symbol} {_sold_on(plan, s.symbol)} {s.ratio:g}"
        out.append(_outgoing(watch_note_message(note, written), None, written, once_key=key))
    for u in plan.unpriced:
        note = WatchNote(symbol=u.symbol, what="unpriced", since=u.since)
        key = f"WATCH UNPRICED {u.symbol} {utc_text(u.since)}"
        out.append(_outgoing(watch_note_message(note, written), None, written, once_key=key))
    for g in plan.signals:
        s_ = g.suggestion
        signal = ReentrySignal(
            symbol=g.symbol,
            low=g.low,
            level=g.level,
            price=g.price,
            price_at=g.price_at,
            profit=g.profit,
            sale_price=g.sale_price,
            avg_cost=g.avg_cost,
            kind=s_.kind,
            pct=s_.pct,
            stop=s_.stop,
            risk=s_.risk,
            own=s_.own,
            before_watch=g.before_watch,
        )
        key = f"REENTRY {g.symbol} {g.sold_on.isoformat()} {g.low:.4f}"
        out.append(
            _outgoing(reentry_message(signal, written), None, written, at=g.price_at, once_key=key)
        )
    return out


def watched_symbols(plan: Plan | None) -> frozenset[str]:
    """Every symbol with a sale price or `no` on `Mine`, or a watch open, as the plan saw them."""
    if plan is None:
        return frozenset()
    return frozenset(
        [w.symbol for w in plan.open]
        + [w.symbol for w in plan.waiting]
        + [r.symbol for r in plan.refused]
        + list(plan.switched_off)
    )


def watched_stocks(
    watches: Sequence[WatchState], rebound_pct: float
) -> tuple[WatchedStock, ...]:
    """The open watches as the day summary lists them, the nearest their level first."""
    listed = []
    for w in watches:
        at = level(w.low, rebound_pct)
        to = None if w.last_price is None else distance_pct(w.last_price, at) / 100
        listed.append(WatchedStock(symbol=w.symbol, level=at, to_level=to))
    return tuple(sorted(listed, key=lambda s: (s.to_level is None, s.to_level or 0.0, s.symbol)))


def _sold_on(plan: Plan, symbol: str) -> str:
    return next((w.sold_on.isoformat() for w in plan.open if w.symbol == symbol), "")


# ---- what changed besides the Flags -------------------------------------------------------------


def of_refused_prices(refusals: Sequence[PriceRefusal], written: Written) -> list[Outgoing]:
    """One message for each price the gates refused this cycle, by symbol (AC-10): its stop and
    Flag were not recomputed. No once-only key: a refusal lasts a reading — the next one confirms
    the move, which is then told as a Flag change, or brings a price within the band — and a price
    refused again after one was accepted is a refusal of its own."""
    ordered = sorted(refusals, key=lambda r: r.symbol)
    return [_outgoing(price_refused_message(r, written), None, written) for r in ordered]


def of_mine(
    outcome: Outcome,
    refused_since: Mapping[str, datetime],
    written: Written,
    *,
    empty_reading: bool,
) -> list[Outgoing]:
    """Each value on `Mine` refused this cycle, by symbol, told once while it stays refused (AC-11).

    ``outcome`` is the cycle's resolution of `Mine` (``trailing.resolve``); ``refused_since`` the
    state store's ``refused_since``, read once the percents are stored: when each refusal began,
    which its once-only key carries. It changes only when the cell does, so a value refused, put
    right and refused again is told again (data-model.md § Told once). ``empty_reading``: the
    reading listed no positions, kept or confirmed (ADR 0023) — every other row on `Mine` then
    reads "not held", which the holdings message already says, so none of those is told.

    When `Mine` could not be read nothing is known of its refusals, and none is told. A refusal with
    no record of when it began cannot be keyed: it is left out with a warning, never failing the run
    (sad §4), and the next cycle that finds its record tells it.
    """
    if not outcome.mine_read:
        return []
    refused: list[MineRefusal] = [
        MineRefusal(refusal=r.refusal, in_force=r.in_force.pct)
        for r in outcome.held
        if r.refusal is not None
    ]
    refused += [MineRefusal(refusal=r, in_force=None) for r in outcome.unheld_refusals]
    out: list[Outgoing] = []
    for note in sorted(refused, key=lambda n: normalize_symbol(n.refusal.symbol)):
        if empty_reading and note.refusal.reason == "not_held":
            continue
        symbol = normalize_symbol(note.refusal.symbol)
        since = refused_since.get(symbol)
        if since is None:
            log.warning(
                "notification_skipped",
                kind="MINE_REFUSED",
                symbol=symbol,
                reason="no record of when the refusal began",
            )
            continue
        key = f"MINE {symbol} {utc_text(since)}"
        out.append(_outgoing(mine_refused_message(note, written), None, written, once_key=key))
    return out


def trail_key(change: TrailChangeRecord) -> str:
    """A percent change's once-only key: the holding, and when the change was recorded."""
    return f"TRAIL {normalize_symbol(change.symbol)} {utc_text(change.at)}"


def of_trail_changes(
    changes: Sequence[TrailChangeRecord], queued: AbstractSet[str], written: Written
) -> list[Outgoing]:
    """Each percent of the user's applied that moved a stop and was not told yet, oldest first,
    with the time it was recorded (AC-11, AC-03).

    ``changes`` are the state store's ``trail_changes_since(account, written.now -
    TRAIL_LOOK_BACK)``: read back from where they were recorded, not from the cycle's own outcome,
    so a cycle that stored a change and died before telling it leaves it to the next. ``queued`` is
    the outbox's ``queued_keys`` for their :func:`trail_key`\\ s; a key queued before would be
    refused by the outbox anyway.

    Told: the user's own percent on either side of the change, and a stop that moved — no peak, no
    stop, no message. A cell cleared back to the default names the new percent as the default's. The
    default changed in the settings is the owner's, on the host, and is not told; a change of where
    the percent comes from alone moves no stop.
    """
    return [
        _outgoing(
            trail_changed_message(_trail_change(c), written),
            None,
            written,
            at=c.at,
            once_key=trail_key(c),
        )
        for c in _untold(changes, queued, written)
    ]


def shifts(
    changes: Sequence[TrailChangeRecord], queued: AbstractSet[str], written: Written
) -> dict[str, TrailShift]:
    """The changes :func:`of_trail_changes` tells, by symbol — what :func:`of_holdings` names as a
    Flag's cause when it alone turned it (AC-11). Two for one holding read as one, from the first's
    old percent to the last's new one."""
    first: dict[str, TrailChangeRecord] = {}
    last: dict[str, TrailChangeRecord] = {}
    for c in _untold(changes, queued, written):
        first.setdefault(c.symbol, c)
        last[c.symbol] = c
    return {
        symbol: TrailShift(
            old_pct=first[symbol].old.pct,
            new_pct=c.new.pct,
            to_default=c.new.source == "DEFAULT",
        )
        for symbol, c in last.items()
    }


def notice_day(report_date: date) -> date:
    """The second trading day (NYSE, by rule) before ``report_date`` — Monday to Friday, the
    exchange's holidays not counted: the day its message is due (AC-13; owner, 2026-10-26), so the
    user has two trading days to act before the report. A report on Friday 27 November 2026, after
    Thanksgiving, is told on Tuesday the 24th. The cycle's timer still runs on a holiday (t07); only
    this count skips one."""
    day, counted = report_date, 0
    while counted < NOTICE_TRADING_DAYS:
        day -= timedelta(days=1)
        if is_trading_day(day):
            counted += 1
    return day


def of_earnings(reports: Mapping[str, EarningsDate | None], written: Written) -> list[Outgoing]:
    """Each held company whose expected report is due to be told, by symbol (AC-13): from its
    :func:`notice_day`, New York's day, once per company and date — the key carries both, so a date
    that moves is told again, and a cycle that missed the notice day, or a date that moved closer,
    is told at the next. On the date itself only a report after the close, and only before the
    close: one before the open, or at a time not given, may be behind already — the Calendar tab
    shows it.

    ``reports`` is ``publish.earnings_for``'s mapping, the one Positions' Earnings column is written
    from: each holding's next expected report by the broker's spelling, or None.
    """
    out: list[Outgoing] = []
    for symbol in sorted(reports):
        report = reports[symbol]
        if report is None or not _ahead(report, written.now):
            continue
        ahead = EarningsAhead(
            symbol=symbol, report_date=report.report_date, time_of_day=report.time_of_day
        )
        key = f"EARNINGS {normalize_symbol(symbol)} {report.report_date.isoformat()}"
        out.append(_outgoing(earnings_message(ahead, written), None, written, once_key=key))
    return out


def failed(failure: RunFailure, written: Written) -> Callable[[Standing], Outgoing]:
    """A failed run, as the store's ``record_failure`` builds it (AC-07, AC-08): the function that
    writes its ``RUN_FAILED`` from the process's standing, read under the store's write lock — the
    first failure since the process was well, or, within a row, one of a class not told yet, which
    says since when the process fails (the owner, 2026-10-26). Whether there is one to queue is the
    store's. A cycle that succeeds only in part fails here too. Its time is the failed run's start,
    where the failing standing begins. The month's selection failing is not one:
    :func:`selection_failed` tells each of its tries; the selection's standing is left to a crash
    outside a selection."""

    def build(standing: Standing) -> Outgoing:
        told = failure
        if standing.failing:
            told = failure.model_copy(update={"still_since": standing.failing_since})
        message = run_failed_message(told, written)
        return _outgoing(message, None, written, process=failure.process, at=failure.at)

    return build


def back(standing: Standing, at: datetime, written: Written) -> Outgoing | None:
    """The first good run after failures, for the store's ``record_return``, from the process's
    standing — when the failures began and how many there were (AC-07, AC-08); None while the
    process is well. ``at`` is the good run's start."""
    if standing.failing_since is None:
        return None
    since = standing.failing_since
    returned = RunReturn(
        process=standing.process, at=at, failing_since=since, failed_runs=standing.failed_runs
    )
    message = run_back_message(returned, written)
    return _outgoing(message, None, written, process=standing.process, at=at)


def selection_made(
    ready: SelectionReady, at: datetime, written: Written, *, selection_id: int
) -> Outgoing:
    """The month's selection made, to queue (AC-14); ``at`` is its start, ``selection_id`` its row in
    `candidates.db`. After failed tries it says so in this one message — ``ready.failed_tries``, the
    month's selections the candidate store keeps as failed before it — and no ``RUN_BACK`` follows
    them (AC-08). Its key is the row's — ``SELECTION 2026-11 READY 42`` — so whichever run reads the
    row first tells it, once (t13)."""
    if not isinstance(ready, SelectionReady):
        raise TypeError(f"a selection made is a SelectionReady, not {type(ready).__name__}")
    key = f"SELECTION {ready.month:%Y-%m} READY {selection_id}"
    message = selection_ready_message(ready, written)
    return _outgoing(message, None, written, process="selection", at=at, once_key=key)


def selection_failed(
    failed: SelectionFailed, at: datetime, written: Written, *, selection_id: int
) -> Outgoing:
    """One failed try of the month's selection, to queue — never through the store's standing: the
    tries are a day apart and each has its own next try, or says the month's retries are spent, so
    each is news (AC-14, AC-08). ``at`` is the try's start, ``selection_id`` its row in
    `candidates.db`. Its key is the row's — ``SELECTION 2026-11 FAILED 41`` — so whichever run reads
    the row first tells it, once: the run that made it, or the next when that one could not (t13);
    a new month's failure is a key of its own."""
    if not isinstance(failed, SelectionFailed):
        raise TypeError(f"a selection failed is a SelectionFailed, not {type(failed).__name__}")
    key = f"SELECTION {failed.month:%Y-%m} FAILED {selection_id}"
    message = selection_failed_message(failed, written)
    return _outgoing(message, None, written, process="selection", at=at, once_key=key)


# ---- the parts ----------------------------------------------------------------------------------


def _tells(flag: Flag, told: ToldFlag, today: date) -> bool:
    """Whether a holding's Flag this cycle is told, against what the user was told (AC-01, AC-02,
    AC-12, AC-18)."""
    if flag == told.flag or flag == "NEW":
        # No change; or a holding the user was told of reads `NEW` again — a peak not yet set —
        # which is not a Flag to tell: the next priced reading is judged against what was told.
        return False
    if "STOP TRIGGERED" in (flag, told.flag):
        return True  # to or from a stop: always
    if flag == "WATCH":
        return told.watch_told_on != today  # the day's first entry only
    return False  # to `OK` from `WATCH` or `NEW`: the summary shows it


def _turned_by(view: PositionView, shift: TrailShift | None) -> TrailShift | None:
    """``shift`` when it is what turned the Flag: under the old percent, the same peak and price
    would have given another Flag (AC-11). A price that crossed both stops turned it, not the user."""
    if shift is None or view.peak is None or view.last is None:
        return None
    before = recommend(view.peak, shift.old_pct, view.last, new=False).flag
    return shift if before != view.flag else None


def _holdings(
    change: HoldingsChange | HoldingsStart | EmptyReading | ListedAgain,
    carries: Mapping[str, Flag | None],
    written: Written,
) -> Outgoing:
    return _outgoing(holdings_message(change, written), carries, written)


def _flag(change: FlagChange, written: Written) -> Outgoing:
    return _outgoing(flag_message(change, written), {change.view.symbol: change.view.flag}, written)


def _outgoing(
    message: Message,
    carries: Mapping[str, Flag | None] | None,
    written: Written,
    *,
    process: NotifyProcess = "cycle",
    at: datetime | None = None,
    once_key: str | None = None,
) -> Outgoing:
    """``message`` to queue: by the cycle unless said, its time the moment it is written unless the
    change it reports has its own, and the Flags it delivers — None for a kind that delivers none."""
    return Outgoing(
        process=process,
        kind=message.kind,
        happened_at=at if at is not None else written.now,
        text=message.text,
        carries=None if carries is None else tuple(sorted(carries.items())),
        once_key=once_key,
    )


def _untold(
    changes: Sequence[TrailChangeRecord], queued: AbstractSet[str], written: Written
) -> list[TrailChangeRecord]:
    """The percent changes to tell: the user's, a stop moved, within the look-back, not queued."""
    since = written.now - TRAIL_LOOK_BACK
    return [
        c
        for c in changes
        if c.at >= since
        and trail_key(c) not in queued
        and _the_users(c.old, c.new)
        and c.old_stop is not None
        and c.new_stop is not None
        and c.old_stop != c.new_stop
    ]


def _the_users(old: InForce, new: InForce) -> bool:
    """Whether a change of the percent in force is the user's, and moved it (AC-11)."""
    return old.pct != new.pct and "MINE" in (old.source, new.source)


def _trail_change(c: TrailChangeRecord) -> TrailChange:
    return TrailChange(
        symbol=c.symbol,
        old_pct=c.old.pct,
        new_pct=c.new.pct,
        old_stop=c.old_stop,
        new_stop=c.new_stop,
        to_default=c.new.source == "DEFAULT",
    )


def _ahead(report: EarningsDate, now: datetime) -> bool:
    """Whether an expected report is to be told at ``now`` (AC-13): from its notice day; on its date
    only one after the close, before that day's close — 13:00 New York on an early-close day."""
    local = now.astimezone(_NEW_YORK)
    today = local.date()
    if notice_day(report.report_date) <= today < report.report_date:
        return True
    close = close_time(today)
    return (
        today == report.report_date
        and report.time_of_day == "post-market"
        and close is not None
        and local.time() < close
    )


def _with(views: Sequence[PositionView], flag: Flag) -> tuple[str, ...]:
    return tuple(sorted(v.symbol for v in views if v.flag == flag))


def _new_york_day(moment: datetime) -> date:
    return moment.astimezone(_NEW_YORK).date()
