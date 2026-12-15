"""The session's last cycle closes it (portfolio progress PRD AC-11, AC-12, AC-14 - AC-16, N5, N6;
sad.md §4, §6).

A weekday's last cycle — 16:15 New York, or one started by hand later that evening, as the day
summary's (``notify.schedule.ends_the_day``) — closes the session, once, on a day the exchange
opens. In the broker phase, inside the one connection and after everything else it reads, it asks
for one daily history of the S&P 500's fund, SPY, and a quote of it, and one daily history of each
stock with a sale waiting for its verdict — only then, never in another cycle (N5), and within a
time of its own. Nothing the broker does there fails the reading.

Once the reading is stored, before anything is asked of Google, it fixes the verdicts due — the 20th
session's close, or a re-buy within them — and writes the others' last close (AC-14, AC-15); fills
in, once, the points of the sessions since 7 December 2026 that no last cycle made, from the
readings stored at their close (marked as filled); then makes the session's point: the realized
profit of every sale to the close and each holding at this cycle's price, the close through the
15-minute delay, against the broker's average cost, with the session's flows, its period's factor
and SPY's close (AC-11, AC-16). A point is made once and never rewritten (AC-12).

No point is made — a gap on the tab, never a zero — when a holding has no price this cycle the gate
accepted; when the reading listed no positions and the next has not confirmed it (ADR 0023); or when
a stock is held in fewer shares than at the last point with no sale of it stored since — its
realized profit is not known yet, and a point never changes once made, so the fall would show for
good. Until the broker's fills are read (t05), such a sale is stored by importing a fresh statement;
the sessions until then are gaps. The Log tab says why. Nothing here fails the cycle or touches a
peak, stop or percent (N6): each step's error is recorded on the Log tab, as far as the store lets
it, and the next step and the cycle go on.

Orchestration: the rules are ``progress``'s, the rows ``state.progress_store``'s; ``main`` calls it.
"""

from __future__ import annotations

import sqlite3
import time as clock_time
from functools import partial
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Final

import structlog
from pydantic import BaseModel, ConfigDict

from trading_agent.config import Settings
from trading_agent.dashboard.cells import day_in_words, in_words, two_places
from trading_agent.ibkr import BrokerError, DailyHistory, HistoryFailed, HistoryRefused
from trading_agent.notify.holidays import is_trading_day
from trading_agent.notify.schedule import NEW_YORK, ends_the_day, trading_day
from trading_agent.progress.points import (
    HeldAtClose,
    MadeBy,
    SessionPoint,
    make_point,
    unexplained_falls,
)
from trading_agent.progress.returns import period_factor
from trading_agent.progress.sessions import previous_session, sessions_from
from trading_agent.progress.verdicts import SaleVerdict, Verdict, judge
from trading_agent.reentry import known_split, split_ratio
from trading_agent.sold import WatchBroker, exchanges_for, history_symbol
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import CycleEvent, Holding, Level, PriceDecision, StateStore

log = structlog.get_logger(__name__)

KEPT_WHY = "the broker listed no positions, and the next reading has not confirmed it"
# The first session the agent read the live account through (ADR 0026): the points from it on that
# no last cycle made are filled in once from the readings stored at their close.
FILLED_FROM: Final = date(2026, 12, 7)
# The broker phase's time for the session's histories: SPY's and one per sale waiting for its
# verdict, asked after everything else, so a slow one costs only the verdicts left.
CLOSE_BUDGET_S: Final = 90.0
# How far back a point stored without SPY's close gets it from a later evening's history. Past it
# the close is given up on — a session SPY had no bar for would be asked about for ever — and its
# period stays left out of both return lines.
BENCHMARK_FILL_DAYS: Final = 30

Closes = tuple[tuple[date, float | None], ...]


class Closing(BaseModel):
    """What a session's last cycle asks the broker for: SPY from the first session a point is
    still to be made for — or, earlier, the first point stored without SPY's close within
    :data:`BENCHMARK_FILL_DAYS` — and each stock with a sale waiting for its verdict, from that
    sale's day, on its exchange — None when ``disclosures.db`` names none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session: date
    benchmark_since: date
    pending: dict[str, tuple[date, str | None]] = {}


class ClosePrices(BaseModel):
    """What the broker gave the session's close: SPY's split-restated closes and its price now,
    each waiting stock's closes, and what it could not give, in words."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    benchmark: Closes = ()
    benchmark_now: float | None = None
    histories: dict[str, Closes] = {}
    errors: tuple[str, ...] = ()


def session_closing(now: datetime) -> date | None:
    """The session ``now``'s cycle closes: a weekday's last cycle, on a day the exchange opens."""
    session = trading_day(now)
    return session if ends_the_day(now) and is_trading_day(session) else None


def closing(store: StateStore, settings: Settings, now: datetime) -> Closing | None:
    """What this cycle asks the broker for at the session's close, or None: not its last cycle, its
    point made already, or the store not readable — which costs the close, never the reading."""
    session = session_closing(now)
    if session is None:
        return None
    account = settings.secrets.ibkr_account_id
    try:
        progress = ProgressStore(store)
        if progress.has_point(account, session):
            return None
        waiting: dict[str, date] = {}
        for sv in progress.full_sales(account, stop_within_pct=0.0):
            if sv.sale.kind == "FULL" and (sv.verdict is None or not sv.verdict.fixed):
                day = waiting.get(sv.sale.symbol, sv.sale.sold_on)
                waiting[sv.sale.symbol] = min(day, sv.sale.sold_on)
        filled = progress.first_cycle_point(account) is not None
        unbenchmarked = progress.points_without_benchmark(account, _fill_since(session))
        exchanges = exchanges_for(settings.paths.disclosures_db, waiting)
    # The store or disclosures.db not readable, a row a model refuses: the close is not asked for
    # this cycle, and the reading goes on (N6).
    except (sqlite3.Error, ValueError, OSError) as exc:
        log.error("progress_close_unread", error=f"{type(exc).__name__}: {exc}")
        return None
    since = session if filled or FILLED_FROM >= session else FILLED_FROM
    # A point stored without SPY's close gets it from this history (_fill_benchmarks).
    if unbenchmarked:
        since = min(since, unbenchmarked[0])
    return Closing(
        session=session,
        benchmark_since=since,
        pending={s: (day, exchanges.get(s)) for s, day in waiting.items()},
    )


def _closes(history: DailyHistory) -> Closes:
    return tuple((b.session, b.split_close) for b in history.bars)


def price_close(
    broker: WatchBroker,
    wanted: Closing,
    *,
    benchmark: tuple[str, str],
    fund_now: float | None = None,
    budget_s: float = CLOSE_BUDGET_S,
    clock: Callable[[], float] = clock_time.monotonic,
) -> ClosePrices:
    """SPY's history and price, then each waiting stock's history, in symbol order, within
    ``budget_s`` seconds; never raises for the broker's sake (N6)."""
    deadline = clock() + budget_s
    errors: list[str] = []
    bench: Closes = ()
    bench_now: float | None = None
    histories: dict[str, Closes] = {}
    symbol, exchange = benchmark
    try:
        spy: DailyHistory | None = None
        try:
            spy = broker.get_daily_history(symbol, exchange, wanted.benchmark_since)
            bench = _closes(spy)
        except (HistoryRefused, HistoryFailed) as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
        if spy is not None and wanted.session not in dict(bench):
            # The history has no bar for today yet: the price now, the close through the delay —
            # the cycle's own quote of the fund when it has one, so the fund is not asked twice
            # (market-or-stock t04).
            try:
                bench_now = (
                    fund_now if fund_now is not None else broker.get_quote(spy.instrument_id).price
                )
            except BrokerError as exc:  # its own: the stocks' histories are still asked
                errors.append(f"{symbol}'s price: {type(exc).__name__}: {exc}")
        for stock, (since, on) in sorted(wanted.pending.items()):
            if clock() > deadline:
                errors.append(f"{stock}: the time for the close's histories ran out")
                continue
            if on is None:
                errors.append(f"{stock}: no exchange known to ask its history on")
                continue
            try:
                histories[stock] = _closes(
                    broker.get_daily_history(history_symbol(stock), on, since)
                )
            except (HistoryRefused, HistoryFailed) as exc:
                errors.append(f"{stock}: {type(exc).__name__}: {exc}")
    except BrokerError as exc:  # the connection lost or refused: the rest is not asked
        errors.append(f"the broker stopped answering — {type(exc).__name__}: {exc}")
    if errors:
        log.warning("progress_close_unpriced", errors=errors)
    return ClosePrices(
        benchmark=bench, benchmark_now=bench_now, histories=histories, errors=tuple(errors)
    )


def held_at_close(
    holdings: Sequence[Holding], decisions: Mapping[str, PriceDecision], *, kept: bool
) -> list[HeldAtClose] | str:
    """Each holding at this cycle's accepted price, or why the session has no point: a price
    missing or refused, or holdings an empty reading kept."""
    if kept:
        return KEPT_WHY
    unpriced: list[str] = []
    odd: list[str] = []
    held: list[HeldAtClose] = []
    for h in holdings:
        decision = decisions.get(h.symbol)
        if h.price is None or decision is None or not decision.accepted:
            unpriced.append(h.symbol)
        elif h.quantity <= 0 or h.average_cost <= 0:
            odd.append(h.symbol)
        else:
            held.append(
                HeldAtClose(
                    symbol=h.symbol, quantity=h.quantity, avg_cost=h.average_cost, close=h.price
                )
            )
    if unpriced:
        return f"no price accepted this cycle for {', '.join(sorted(unpriced))}"
    if odd:
        return f"no shares or no cost from the broker for {', '.join(sorted(odd))}"
    return held


def _unrecorded_sales(
    progress: ProgressStore, account_id: str, session: date, held: Sequence[HeldAtClose]
) -> str | None:
    """Why the point would show a sale's profit as lost, or None: the stocks held in fewer shares
    than at the last point — or, before the first, than the last reading before this session —
    with no sale of them stored since."""
    previous = progress.last_point_before(account_id, session)
    if previous is not None:
        before = {h.symbol: h.quantity for h in progress.point_holdings(account_id, previous.session)}
        since, last = previous.session + timedelta(days=1), day_in_words(previous.session)
    else:
        opening = datetime.combine(session, time(0), tzinfo=NEW_YORK)
        reading = progress.held_before(account_id, opening)
        if reading is None:
            return None
        since, before = reading
        last = f"the reading of {day_in_words(since)}"
    gone = unexplained_falls(before, held, progress.sold_since(account_id, since, session))
    if not gone:
        return None
    return (
        f"{', '.join(gone)} held in fewer shares than at {last}, with no sale recorded: its "
        "profit is not known until the sale is (import a fresh statement)"
    )


def _record(store: StateStore, run_id: int, event: CycleEvent, level: Level, detail: str) -> None:
    """The Log tab's row, unless the store refuses it too: the log line stands (N6)."""
    try:
        store.record_event(run_id, event, level, detail)
    except sqlite3.Error as exc:
        log.error("progress_event_unrecorded", about=event, error=f"{type(exc).__name__}: {exc}")


def point_detail(point: SessionPoint) -> str:
    """The point as the Log tab says it."""
    filled = " (filled in from the reading stored at it)" if point.made_by == "FILLED" else ""
    return (
        f"the close of {day_in_words(point.session)}{filled}: profit {two_places(point.total)} $ "
        f"— realized {two_places(point.realized_total)} $, held {two_places(point.held_profit)} $"
    )


def verdict_detail(sale_verdict: SaleVerdict, verdict: Verdict) -> str:
    """A verdict fixed, as the Log tab says it."""
    sale = sale_verdict.sale
    assert verdict.value is not None and verdict.on is not None and verdict.price is not None
    what = "saved" if verdict.value >= 0 else "cost"
    against = "the re-buy" if verdict.compared_with == "REBUY" else "the close"
    return (
        f"{sale.symbol} sold {in_words(sale.sold_on)} at {two_places(sale.net_price)}: {what} "
        f"{two_places(abs(verdict.value))} $ against {against}, {two_places(verdict.price)} on "
        f"{in_words(verdict.on)}"
    )


def _make(
    progress: ProgressStore,
    account_id: str,
    session: date,
    held: Sequence[HeldAtClose],
    *,
    benchmark: float | None,
    made_by: MadeBy,
) -> SessionPoint:
    """The session's point, its flows and its period's factor against the point before it."""
    previous = progress.last_point_before(account_id, session)
    before = progress.point_holdings(account_id, previous.session) if previous else []
    flows = progress.session_flows(account_id, session)
    factor = period_factor(
        previous,
        before,
        held,
        flows=flows,
        net_bought=progress.net_bought(account_id, session),
        follows_previous=previous is not None and previous.session == previous_session(session),
    )
    return make_point(
        session,
        held,
        realized_total=progress.realized_through(account_id, session),
        flows=flows,
        period_factor=factor,
        benchmark_close=benchmark,
        made_by=made_by,
    )


def _verdicts(
    store: StateStore,
    run_id: int,
    progress: ProgressStore,
    settings: Settings,
    session: date,
    prices: ClosePrices,
) -> None:
    """Each full sale's verdict brought to this close: fixed when due, else its last close. One
    sale that cannot be judged is recorded and the others are judged all the same."""
    account = settings.secrets.ibkr_account_id
    sessions = settings.progress.verdict_sessions
    for sv in progress.full_sales(account, stop_within_pct=settings.progress.stop_sale_within_pct):
        if sv.verdict is not None and sv.verdict.fixed:
            continue
        sale = sv.sale
        _step(
            store,
            run_id,
            session,
            f"the verdict on {sale.symbol} sold {in_words(sale.sold_on)}",
            partial(_judge_one, store, run_id, progress, settings, sv, prices, sessions),
        )


def _judge_one(
    store: StateStore,
    run_id: int,
    progress: ProgressStore,
    settings: Settings,
    sv: SaleVerdict,
    prices: ClosePrices,
    sessions: int,
) -> None:
    account = settings.secrets.ibkr_account_id
    sale = sv.sale
    closes = prices.histories.get(sale.symbol, ())
    ratio = sv.split_ratio
    on_the_day = dict(closes).get(sale.sold_on)
    if on_the_day:
        traded = sale.net_price + sale.commission / sale.quantity
        found = split_ratio(traded, on_the_day, settings.sold.split_tolerance_pct)
        # Only a ratio splits are made in: a day the stock fell from the sale to the close is no
        # split, and a verdict fixed on it would stay wrong (AC-15).
        ratio = found if found == 1.0 or known_split(found) else sv.split_ratio
    rebuy = (
        progress.rebuy_after(account, sale.symbol, sale.sold_on) if sale.kind == "FULL" else None
    )
    verdict = judge(sale, closes, sessions=sessions, split_ratio=ratio, rebuy=rebuy)
    if verdict is None or not progress.record_verdict(account, sale, verdict, split_ratio=ratio):
        return
    if verdict.fixed:
        detail = verdict_detail(sv, verdict)
        log.info("progress_verdict_fixed", symbol=sale.symbol, detail=detail)
        _record(store, run_id, "progress_verdict_fixed", "info", detail)


def _fill_in(
    store: StateStore,
    run_id: int,
    progress: ProgressStore,
    account_id: str,
    session: date,
    prices: ClosePrices,
) -> None:
    """The points of the sessions from :data:`FILLED_FROM` to the one before ``session`` that no
    last cycle made, each from the reading stored at its close, once: never after the first point
    a last cycle made."""
    if progress.first_cycle_point(account_id) is not None or FILLED_FROM >= session:
        return
    benchmark = dict(prices.benchmark)
    for day in sessions_from(FILLED_FROM, previous_session(session)):
        _step(
            store,
            run_id,
            day,
            "the point filled in",
            partial(_fill_one, store, run_id, progress, account_id, day, benchmark),
        )


def _fill_one(
    store: StateStore,
    run_id: int,
    progress: ProgressStore,
    account_id: str,
    day: date,
    benchmark: Mapping[date, float | None],
) -> None:
    """One session's point, filled in from the reading stored at its close, or why not."""
    if progress.has_point(account_id, day):
        return
    held = progress.closing_reading(account_id, day)
    why = held if isinstance(held, str) else _unrecorded_sales(progress, account_id, day, held)
    if why is not None:
        log.warning("progress_point_not_made", session=day.isoformat(), reason=why)
        _record(
            store,
            run_id,
            "progress_point_not_made",
            "warning",
            f"no point filled in for {day_in_words(day)}: {why}",
        )
        return
    assert not isinstance(held, str)
    point = _make(
        progress, account_id, day, held, benchmark=benchmark.get(day), made_by="FILLED"
    )
    if progress.write_point(account_id, point, held):
        log.info("progress_point_made", session=day.isoformat(), made_by="FILLED")
        _record(store, run_id, "progress_point_made", "info", point_detail(point))


def _fill_since(session: date) -> date:
    """The oldest session a point's missing SPY close is still filled in for."""
    return session - timedelta(days=BENCHMARK_FILL_DAYS)


def _fill_benchmarks(
    store: StateStore,
    run_id: int,
    progress: ProgressStore,
    account_id: str,
    session: date,
    prices: ClosePrices,
) -> None:
    """SPY's close, from this evening's history, on each earlier point stored without one within
    :data:`BENCHMARK_FILL_DAYS` — that evening's history failed — so the two return lines take
    its session again (AC-16). Nothing written when every point has its close."""
    missing = progress.points_without_benchmark(account_id, _fill_since(session))
    if not missing:
        return
    closes = dict(prices.benchmark)
    for day in progress.fill_benchmarks(account_id, missing, closes):
        log.info("progress_benchmark_filled", session=day.isoformat(), close=closes[day])
        _record(
            store,
            run_id,
            "progress_benchmark_filled",
            "info",
            f"the S&P 500's close of {day_in_words(day)} filled in from its history: "
            f"{closes[day]:.2f}",
        )


def _step(
    store: StateStore, run_id: int, session: date, what: str, run: Callable[[], None]
) -> None:
    """One step of the close, its error recorded and the next step taken all the same (N6)."""
    try:
        run()
    # The store busy or damaged, a value a model refuses: this step's, never the cycle's.
    except (sqlite3.Error, ValueError) as exc:
        why = f"{type(exc).__name__}: {exc}"
        log.error("progress_step_failed", step=what, session=session.isoformat(), error=why)
        _record(
            store,
            run_id,
            "progress_step_failed",
            "error",
            f"{what} for {day_in_words(session)} not done: {why}",
        )


def close_session(
    store: StateStore,
    run_id: int,
    settings: Settings,
    *,
    holdings: Sequence[Holding],
    decisions: Mapping[str, PriceDecision],
    kept: bool,
    now: datetime,
    prices: ClosePrices | None = None,
) -> SessionPoint | None:
    """The session closed if this is its last cycle and it has no point yet: verdicts, the points
    filled in, the session's own. The point made, or None. Never raises for its own sake (N6)."""
    session = session_closing(now)
    if session is None:
        return None
    account = settings.secrets.ibkr_account_id
    progress = ProgressStore(store)
    got = prices or ClosePrices()
    day = day_in_words(session)
    try:
        if progress.has_point(account, session):
            return None  # a later cycle by hand the same evening: the session stands (AC-12)
    except sqlite3.Error as exc:
        log.error("progress_step_failed", step="the point", error=f"{type(exc).__name__}: {exc}")
        return None
    if got.errors:
        _record(
            store,
            run_id,
            "progress_close_unpriced",
            "warning",
            f"the close of {day} asked the broker in vain: {'; '.join(got.errors)}",
        )
    _step(
        store,
        run_id,
        session,
        "the verdicts",
        lambda: _verdicts(store, run_id, progress, settings, session, got),
    )
    _step(
        store,
        run_id,
        session,
        "the points filled in",
        lambda: _fill_in(store, run_id, progress, account, session, got),
    )
    _step(
        store,
        run_id,
        session,
        "the S&P 500's closes filled in",
        lambda: _fill_benchmarks(store, run_id, progress, account, session, got),
    )
    made: list[SessionPoint] = []

    def point() -> None:
        held = held_at_close(holdings, decisions, kept=kept)
        why = held if isinstance(held, str) else _unrecorded_sales(progress, account, session, held)
        if why is not None:
            log.warning("progress_point_not_made", session=session.isoformat(), reason=why)
            _record(store, run_id, "progress_point_not_made", "warning", f"no point for {day}: {why}")
            return
        assert not isinstance(held, str)
        # The history's own close first; the price now only while the history has no bar for it.
        benchmark = dict(got.benchmark).get(session) or got.benchmark_now
        made_now = _make(progress, account, session, held, benchmark=benchmark, made_by="CYCLE")
        if progress.write_point(account, made_now, held):
            log.info(
                "progress_point_made",
                session=session.isoformat(),
                realized=made_now.realized_total,
                held=made_now.held_profit,
                holdings=len(held),
            )
            _record(store, run_id, "progress_point_made", "info", point_detail(made_now))
            made.append(made_now)

    _step(store, run_id, session, "the point", point)
    return made[0] if made else None
