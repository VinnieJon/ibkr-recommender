"""What the cycle publishes (Iter 6 t09): each holding's stop from its percent in force, and the
tabs' content, read from the stores and built by ``dashboard``. The Congress tab was retired with
congressional trades (ADR 0019): nothing writes or reads it.

From Iter 5 (candidates t13, t14) also the Candidates and Findings tabs, from ``candidates.db``
read read-only, and the user's two portfolio rules from `Rules`, checked and recorded as `Mine`'s
percents are. ``candidates.db`` missing, not migrated or held busy leaves those two tabs as they
were and the run says why (candidates sad §6), as ``disclosures.db`` busy leaves its tabs; a tab
whose id the settings do not give is passed over and said once in the run's record.

From Iter 7 (t12) what the cycle's notifications need of the same reading: the prices refused, with
the last one accepted; the holdings as the last reading left them, for a day summary after a cycle
that could not read the broker; and the outbox as the Log tab shows it, read read-only, as
``disclosures.db`` is.

No network and no spreadsheet: ``main`` hands in what it read and writes what comes back, so this
is tested on the stores alone. The rules themselves are ``trailing``'s and ``dashboard``'s; here they
are fed. ``disclosures.db`` is read through its read-only view (sad.md §8). A file missing or not
yet migrated is no error — the tabs that need it say "disclosures not available yet". A file that
cannot be read this cycle — held busy by the collection past the wait, a damaged page, a row that
will not parse — leaves the tabs that read it as they were, and fails neither the cycle nor the
stops (AC-10).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from trading_agent import scorecard
from trading_agent.candidates.portfolio import Held, column, portfolio, rules_line
from trading_agent.candidates.rules import RuleDecision, RulesRead, decide, to_record
from trading_agent.config import CandidatesConfig, ProgressConfig, SheetsConfig, SourceSwitch
from trading_agent.dashboard.calendar import calendar_tab, next_reports
from trading_agent.dashboard.candidates import RowContext, SelectionRead, candidates_tab
from trading_agent.dashboard.cells import KYIV, aware
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.findings import findings_tab
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.lines import SOURCE_NAMES, check_line, collection_line
from trading_agent.dashboard.log import Notices, log_tab
from trading_agent.dashboard.positions import positions_tab
from trading_agent.dashboard.progress import ProgressRead, progress_tab
from trading_agent.dashboard.scorecard_tab import scorecard_tab
from trading_agent.dashboard.sold import sold_tab
from trading_agent.dashboard.view import PositionView
from trading_agent.dashboard.words import NO_PRICE_TIME, PRICE_NOTES
from trading_agent.earnings.models import EarningsDate
from trading_agent.notify.messages import PriceRefusal
from trading_agent.reentry.state import WatchState
from trading_agent.state import candidate_store
from trading_agent.state.candidate_store import Attempt, CandidateStore
from trading_agent.state.disclosure_store import (
    CollectionRecord,
    DisclosureStore,
    InsiderBuying,
    Source,
    SourceState,
    unreadable_reason,
)
from trading_agent.state.notification_store import NotificationStore
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import (
    Holding,
    PeakRecord,
    PriceDecision,
    RuleChange,
    RuleEvent,
    StateStore,
    StopChange,
    Tab,
)
from trading_agent.trailing import Outcome, Refusal, Stop, recommend, resolve, stop_price
from trading_agent.trailing.gate import is_refused

NO_PRICE_SENT: Final = "the broker sent none"
NO_PRICE_YET: Final = "no price yet"
# A peak kept from Iter 1, before the last accepted price was: nothing to judge the flag by until
# the next accepted price sets one.
NO_LAST_PRICE: Final = "no accepted price kept with this peak: the next one sets it"
# A reading that listed no positions, not yet confirmed by the next (ADR 0023): the positions and
# their peaks are kept; each row says so beside its own reason for having no new price, and the Log
# tab says it once (`dashboard.words.KEPT_DETAIL`). A row never priced has no peak, so the words
# claim none.
KEPT_WORDS: Final = "the broker listed no positions; kept until the next reading"
# The Log tab holds 500 rows: as many of each kind are read, the newest, and the tab keeps the 500
# newest of them all.
_LOG_READ: Final = LAYOUTS["log"].max_rows
# The insiders' purchases a candidate's row counts, as context (candidates PRD AC-06).
INSIDER_DAYS: Final = 90
NO_COLLECTION_YET: Final = "no collection yet"
INSIDERS_NOT_READ: Final = "not read this cycle"
# The tabs of Iter 5 a cycle passes over while the settings name no id for them (candidates t12):
# the owner's spreadsheet has none until they are added. Iter 6's tabs are still recorded as not
# written without one.
OptionalTab = Literal["candidates", "findings", "rules", "sold", "progress"]
# The tabs added after Iter 6: passed over while their id is not set (candidates t12; ADR 0024;
# portfolio progress AC-19, ADR 0027).
OPTIONAL: Final[tuple[OptionalTab, ...]] = ("candidates", "findings", "rules", "sold", "progress")


class Disclosures(BaseModel):
    """What the cycle reads of ``disclosures.db``: everything, or why nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The file is missing or older than the cycle reads: the tabs say so (AC-10).
    unreadable: str | None = None
    # The file could not be read this cycle: the tabs that read it are left as they were.
    not_read: str | None = None
    collections: tuple[CollectionRecord, ...] = ()  # the newest first
    earnings: SourceState | None = None
    calendar: tuple[EarningsDate, ...] = ()
    read_on: date | None = None
    scorecard: str = ""
    # Each company's insider purchases over the candidates' window, by CIK; read only when asked.
    insiders: dict[str, InsiderBuying] = {}

    @property
    def latest(self) -> CollectionRecord | None:
        return self.collections[0] if self.collections else None


def read_disclosures(
    path: Path, *, log_only: bool = False, insiders: tuple[date, date] | None = None
) -> Disclosures:
    """``disclosures.db`` as the tabs need it, from one state of the file, the scorecard aside;
    with ``log_only``, only the collections the Log tab shows; with ``insiders``, also the insider
    purchases transacted within those two dates, for the Candidates tab."""
    try:
        why = unreadable_reason(path)
        if why is not None:
            return Disclosures(unreadable=why)
        with DisclosureStore(path, read_only=True) as store:
            collections = tuple(store.recent_collections(_LOG_READ))
            if log_only:
                return Disclosures(collections=collections)
            card = scorecard.read(store)
            with store.reading():
                return Disclosures(
                    collections=collections,
                    earnings=store.source_state("earnings"),
                    calendar=tuple(store.earnings_calendar()),
                    read_on=store.earnings_read_on(),
                    scorecard=scorecard.render(card),
                    insiders=store.insider_buying(*insiders) if insiders else {},
                )
    # Busy past the wait, a damaged page, a row the models refuse: this cycle's, not the file's.
    except (sqlite3.DatabaseError, ValueError) as exc:
        return Disclosures(not_read=f"{path.name} could not be read this cycle: {exc}")


# Before the first selection there is no `candidates.db`: the two tabs show no selection yet.
NO_SELECTION_YET: Final = SelectionRead(
    selection=None, latest_attempt=None, previous=None, companies=()
)


class Candidates(BaseModel):
    """What the cycle reads of ``candidates.db``: the selection shown and what goes with it, or why
    the two tabs are left as they were this cycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read: SelectionRead | None = None
    not_read: str | None = None
    # The latest selections attempted, the newest first, for the Log tab (candidates AC-10, t11).
    attempts: tuple[Attempt, ...] = ()
    # Why the attempts could not be read this cycle: the Log tab is then left as it was, as when
    # disclosures.db is busy, rather than written without its selections' rows.
    log_not_read: str | None = None


def read_candidates(path: Path, *, log_only: bool = False) -> Candidates:
    """``candidates.db`` as the Candidates, Findings and Log tabs need it, from one state of the
    file, never created or migrated here: only the selection writes it (candidates sad §4). With
    ``log_only``, only the selections attempted, which the Log tab words (t11). A file missing or
    not migrated has nothing for the Log tab, which is written without them.

    No file at all is no selection yet, and the two tabs say so, as the tabs that read
    ``disclosures.db`` say there is no collection yet: a tab whose source has never been made is
    written, not left as it was, so it does not make every cycle ``PARTIAL`` until the first
    selection (iter7 t12, the review of PR #133). A file not migrated, or one that cannot be read,
    still leaves them as they were."""
    if not path.exists():
        return Candidates(read=NO_SELECTION_YET)
    try:
        why = candidate_store.unreadable_reason(path)
        if why is not None:
            return Candidates(not_read=why)
        with CandidateStore(path, read_only=True) as store, store.reading():
            attempts = tuple(store.recent_attempts(_LOG_READ))
            if log_only:
                return Candidates(attempts=attempts)
            selection = store.latest_selection()
            shown = [c.cik for c in selection.candidates] if selection is not None else []
            return Candidates(
                read=SelectionRead(
                    selection=selection,
                    latest_attempt=store.latest_attempt(),
                    previous=store.previous_candidate_ciks(),
                    companies=tuple(store.latest_companies()),
                    conclusions=store.latest_conclusions(shown, lax=True),
                ),
                attempts=attempts,
            )
    # Busy past the wait, a damaged page, a row the models refuse: this cycle's, not the file's.
    except (sqlite3.DatabaseError, ValueError) as exc:
        why = f"{path.name} could not be read this cycle: {exc}"
        return Candidates(not_read=why, log_not_read=why)


def read_notices(path: Path, switch: SourceSwitch) -> Notices:
    """What the Log tab says of the notifications (iter7 AC-03, AC-19), as the Log tab is built —
    before this cycle's own send: off and why, the outbox then left unopened, as the run's last
    step leaves it; or how many messages wait in ``notifications.db`` and the oldest, read
    read-only as one snapshot. A file not made yet holds none. Whatever goes wrong reading it is
    said on the tab and costs only these rows: never the tab, never the cycle."""
    if not switch.enabled:
        return Notices(off=switch.reason)
    if not path.exists():
        return Notices()
    try:
        with NotificationStore(path, read_only=True) as store, store.read_transaction():
            return Notices(waiting=store.waiting_count(), head=store.oldest_waiting())
    # The notice rows are the Log tab's least: an error reading them — busy past the wait, a damaged
    # page, a row its model refuses, anything else — costs those rows, never the tab (sad §4).
    except Exception as exc:  # noqa: BLE001
        return Notices(unread=f"{path.name} could not be read this cycle: {exc}")


def read_progress(store: StateStore, account_id: str, limits: ProgressConfig) -> ProgressRead:
    """What the Progress tab shows of ``state.db``: every session's point, the holdings of the last,
    every sale and the full sales' verdicts, and the day of the first trade stored (AC-11 -
    AC-16), at the settings' verdict sessions and stop-sale margin."""
    progress = ProgressStore(store)
    points = progress.points(account_id)
    within = limits.stop_sale_within_pct
    return ProgressRead(
        points=tuple(points),
        last_held=tuple(progress.point_holdings(account_id, points[-1].session)) if points else (),
        sales=tuple(progress.sales(account_id, stop_within_pct=within)),
        verdicts=tuple(progress.full_sales(account_id, stop_within_pct=within)),
        first_trade=progress.first_trade_session(account_id),
        verdict_sessions=limits.verdict_sessions,
    )


def insider_window(now: datetime) -> tuple[date, date]:
    """The last :data:`INSIDER_DAYS` days to today, the user's day, both included."""
    today = aware(now).astimezone(KYIV).date()
    return today - timedelta(days=INSIDER_DAYS), today


def skipped(sheets: SheetsConfig) -> tuple[OptionalTab, ...]:
    """The tabs added after Iter 6 the settings name no id for: passed over this cycle."""
    return tuple(name for name in OPTIONAL if getattr(sheets, f"{name}_tab_id") is None)


def skipped_detail(names: Sequence[OptionalTab]) -> str:
    """The run's record of the tabs passed over (candidates t12), as the Log tab says it."""
    keys = ", ".join(f"sheets.{name}_tab_id" for name in names)
    return f"passed over, no tab id in the settings: {keys}"


class RulesRecorded(BaseModel):
    """What one cycle recorded of `Rules`: the changes, the refusals new this cycle, the cells not
    read — each for the log."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changes: tuple[RuleChange, ...] = ()
    refused: tuple[RuleDecision, ...] = ()
    unread: tuple[RuleDecision, ...] = ()


def record_rules(store: StateStore, run_id: int, read: RulesRead) -> RulesRecorded:
    """Each rule as `Rules` gave it this cycle, through the store's rules (candidates t02): a value
    that can be right is put in force at once, and a cleared cell unsets its rule, each change
    recorded with the old and new percent; a refusal is recorded once while it stays, and a cell
    not read every cycle it lasts, as `Mine`'s are (AC-19). The rule in force stays for both."""
    changes: list[RuleChange] = []
    refused: list[RuleDecision] = []
    unread: list[RuleDecision] = []
    for d in to_record(decide(read), store.latest_rule_events()):
        if d.kind == "SET":
            change = store.set_rule(run_id, d.rule, d.pct)
            if change is not None:
                changes.append(change)
            continue
        assert d.reason is not None
        if d.kind == "REFUSED":
            event = RuleEvent(rule=d.rule, kind="REFUSED", value=d.value, reason=d.reason)
            refused.append(d)
        else:
            event = RuleEvent(rule=d.rule, kind="UNREAD", reason=d.reason)
            unread.append(d)
        store.record_rule_event(run_id, event)
    return RulesRecorded(changes=tuple(changes), refused=tuple(refused), unread=tuple(unread))


def held_at_market(views: Sequence[PositionView]) -> list[Held]:
    """Each holding at market value: its quantity × its last accepted price, as Positions shows
    it — None while it has none (candidates AC-08, AC-12)."""
    return [
        Held(symbol=v.symbol, value=v.qty * v.last if v.last is not None else None) for v in views
    ]


def price_decisions(
    holdings: Sequence[Holding], decisions: Sequence[PriceDecision]
) -> dict[str, PriceDecision]:
    """The gate's decision per symbol: ``apply_reading`` returns one per holding with a price."""
    priced = [h.symbol for h in holdings if h.price is not None]
    return dict(zip(priced, decisions, strict=True))


def refused_prices(
    holdings: Sequence[Holding],
    decisions: Mapping[str, PriceDecision],
    peaks: Mapping[str, PeakRecord],
) -> list[PriceRefusal]:
    """Each price the gate refused this cycle, with the price offered and the last one accepted:
    the Log tab's words (AC-07, :func:`refused_detail`) and the message's three facts (iter7
    AC-10), from one pass. ``decisions`` are :func:`price_decisions`', one per holding with a price;
    ``peaks`` the ones after the reading, where a refused price left the last accepted one as it
    was."""
    offered = {h.symbol: h.price for h in holdings if h.price is not None}
    refused = []
    for symbol, d in decisions.items():
        if is_refused(d.reason):
            peak = _open(peaks.get(symbol))
            refused.append(
                PriceRefusal(
                    symbol=symbol,
                    refused=offered[symbol],
                    last_accepted=peak.last_price if peak is not None else None,
                    reason=d.reason,
                )
            )
    return refused


def refused_detail(refused: PriceRefusal) -> str:
    """A refused price as the Log tab says it (AC-07)."""
    return f"{refused.symbol}: no new price — {PRICE_NOTES[refused.reason]}"


def refusal_detail(refusal: Refusal) -> str:
    """A value on `Mine` refused, as the Log tab says it (AC-05): the symbol, the value, why."""
    return f'{refusal.symbol}: "{refusal.value}" — {refusal.message}'


def overrides_detail(symbols: Sequence[str]) -> str:
    """The settings' per-stock percents, unused since `Mine` holds them (t09)."""
    return (
        f"trailing.per_ticker_overrides in the settings holds {', '.join(symbols)}: unused since "
        "Iter 6 — a stock's own percent is typed on Mine"
    )


def earnings_for(
    disclosures: Disclosures, held: Sequence[str], now: datetime
) -> dict[str, EarningsDate | None]:
    """Each holding's next expected report, for Positions and Calendar alike: none while the
    file cannot be read, every one None until a calendar is kept."""
    if disclosures.unreadable is not None or disclosures.not_read is not None:
        return dict.fromkeys(held)
    return next_reports(held, disclosures.calendar, now)


def stops_for_changes(
    outcome: Outcome,
    before: Mapping[str, PeakRecord],
    after: Mapping[str, PeakRecord],
) -> dict[str, StopChange]:
    """The stop before and after each changed percent, as the change is recorded (ADR 0017): the
    stop the user last saw — the peak before this reading at the old percent — and the one this
    cycle shows; None while the position had, or has, no peak."""
    stops: dict[str, StopChange] = {}
    for r in outcome.held:
        if r.change is None:
            continue
        old, new = _open(before.get(r.symbol)), _open(after.get(r.symbol))
        stops[r.symbol] = StopChange(
            old_stop=stop_price(old.peak, r.change.old.pct) if old else None,
            new_stop=stop_price(new.peak, r.change.new.pct) if new else None,
        )
    return stops


def position_views(
    holdings: Sequence[Holding],
    decisions: Mapping[str, PriceDecision],
    peaks: Mapping[str, PeakRecord],
    outcome: Outcome,
    reports: Mapping[str, EarningsDate | None],
    *,
    kept: bool = False,
) -> list[PositionView]:
    """Each holding with its stop, `Dist%` and flag from its peak and the last accepted price —
    this cycle's, or an earlier one with the reason this cycle's was not taken (AC-07). ``kept``:
    the holdings are the ones an empty reading kept (ADR 0023), and each row says so."""
    pcts = {r.symbol: r.in_force.pct for r in outcome.held}
    views = []
    for h in holdings:
        peak = _open(peaks.get(h.symbol))
        decision = decisions.get(h.symbol)
        pct = pcts[h.symbol]
        if peak is not None and peak.last_price is None:
            stop = Stop(stop=stop_price(peak.peak, pct), dist=None, flag="NEW")
            note: str | None = f"{NO_LAST_PRICE} — {KEPT_WORDS}" if kept else NO_LAST_PRICE
        else:
            # NEW while no peak existed before this reading: a first price, or a re-bought one's.
            new = decision is not None and decision.reason == "first_price"
            stop = recommend(
                peak.peak if peak else None, pct, peak.last_price if peak else None, new=new
            )
            if kept:
                note = f"{'no new price' if peak is not None else NO_PRICE_YET}: {KEPT_WORDS}"
            else:
                note = _price_note(h, decision, peak)
        report = reports.get(h.symbol)
        views.append(
            PositionView(
                symbol=h.symbol,
                flag=stop.flag,
                dist=stop.dist,
                last=peak.last_price if peak else None,
                last_as_of=peak.last_as_of if peak else None,
                stop=stop.stop,
                peak=peak.peak if peak else None,
                pct=pct,
                qty=h.quantity,
                earnings=report.report_date if report else None,
                price_note=note,
                avg_cost=h.average_cost,
            )
        )
    return views


def last_known_views(store: StateStore, account_id: str, default_pct: float) -> list[PositionView]:
    """The holdings as the last reading left them, each at its last accepted price and the percent
    in force: what Positions shows when a cycle could not read the broker, and so what the day
    summary of such a cycle names (iter7 AC-09). `Mine` is not read for it: the percents stored
    stand, as they do when it cannot be read."""
    holdings = store.kept_holdings(account_id)
    outcome = resolve(
        [h.symbol for h in holdings], None, store.percents_in_force(account_id), default_pct
    )
    return position_views(holdings, {}, store.peaks(account_id), outcome, {})


def _price_note(h: Holding, decision: PriceDecision | None, peak: PeakRecord | None) -> str | None:
    why = (
        PRICE_NOTES[decision.reason]
        if decision is not None and is_refused(decision.reason)
        else None
    )
    if peak is None:  # never priced; a first price refused still says why (AC-07)
        return NO_PRICE_YET if why is None else f"{NO_PRICE_YET}: {why}"
    if h.price is None:
        return f"no new price: {NO_PRICE_SENT}"
    if why is not None:
        return f"no new price: {why}"
    return NO_PRICE_TIME if peak.last_as_of is None else None


def _open(peak: PeakRecord | None) -> PeakRecord | None:
    return peak if peak is not None and not peak.closed else None


def candidate_context(
    read: SelectionRead,
    now: datetime,
    *,
    store: StateStore,
    views: Sequence[PositionView],
    disclosures: Disclosures,
) -> RowContext:
    """What this cycle adds to the stored rows: the portfolio column from its holdings and the
    rules in force (AC-08, AC-12), the next earnings and the insiders' purchases."""
    d = disclosures
    rules = {rule: r.pct for rule, r in store.rules_in_force().items()}
    holdings = portfolio(held_at_market(views), read.companies)
    selection = read.selection
    candidates = selection.candidates if selection is not None else ()
    sic = {c.cik: c.sic for c in read.companies}
    unreadable = d.unreadable is not None or d.not_read is not None
    tickers = [c.ticker for c in candidates]
    return RowContext(
        portfolio={c.cik: column(c.ticker, sic.get(c.cik), holdings, rules) for c in candidates},
        portfolio_line=rules_line(holdings, rules),
        earnings=dict.fromkeys(tickers) if unreadable else next_reports(tickers, d.calendar, now),
        calendar_known=d.read_on is not None,
        calendar_note=None if d.not_read is None else NOT_READ_THIS_CYCLE,
        insiders=d.insiders,
        insiders_note=(
            INSIDERS_NOT_READ
            if d.not_read is not None
            else NO_COLLECTION_YET
            if d.unreadable is not None
            else None
        ),
    )


def tab_builders(
    store: StateStore,
    now: datetime,
    *,
    views: list[PositionView],
    reports: Mapping[str, EarningsDate | None],
    disclosures: Disclosures,
    candidates: Candidates | None = None,
    schedule: CandidatesConfig | None = None,
    notices: Callable[[], Notices] | None = None,
    watches: Sequence[WatchState] | None = None,
    sold_limits: tuple[float, float] = (8.0, 4.0),
    progress: Callable[[], ProgressRead] | None = None,
) -> dict[Tab, Callable[[], TabContent | str]]:
    """Each tab's content, built when it is about to be written — so the Log tab, written last,
    shows the events this cycle recorded before it — or why the tab is left as it was: every tab
    but Positions reads ``disclosures.db``, the Log tab for its collections; Candidates and Findings
    read ``candidates.db`` (``candidates``, None when neither is written this cycle); the Log tab
    also the notifications, read inside its builder (``notices``, :func:`read_notices`); the Sold
    tab the watches this cycle decided (``watches``, None when they could not be, which leaves it
    as it was) at ``sold_limits``, the rebound and the profit floor (ADR 0024); the Progress tab
    the points and sales stored, read inside its builder (``progress``, :func:`read_progress`)."""
    d = disclosures
    collection = collection_line(d.latest, now, d.unreadable)
    c = candidates or Candidates(not_read="candidates.db not read this cycle")

    def positions() -> TabContent:
        return positions_tab(
            views,
            now,
            calendar_known=d.read_on is not None,
            calendar_note=None if d.not_read is None else NOT_READ_THIS_CYCLE,
        )

    def calendar() -> TabContent | str:
        return d.not_read or calendar_tab(
            dict(reports),
            now,
            read_on=d.read_on,
            collection=collection,
            check=_check(d.earnings, "earnings"),
        )

    def scorecard_() -> TabContent | str:
        return d.not_read or scorecard_tab(d.scorecard, now, collection=collection)

    def candidates_() -> TabContent | str:
        if c.read is None:
            return c.not_read or "candidates.db not read this cycle"
        context = candidate_context(c.read, now, store=store, views=views, disclosures=d)
        return candidates_tab(
            c.read, now, schedule=schedule or CandidatesConfig(), context=context
        )

    def findings() -> TabContent | str:
        if c.read is None:
            return c.not_read or "candidates.db not read this cycle"
        return findings_tab(c.read, now)

    def sold() -> TabContent | str:
        if watches is None:
            return "the watches were not decided this cycle"
        rebound, floor = sold_limits
        return sold_tab(watches, now, rebound_pct=rebound, floor_pct=floor)

    def progress_() -> TabContent | str:
        if progress is None:
            return "the progress rows were not read this cycle"
        return progress_tab(progress(), now)

    def log() -> TabContent | str:
        return d.not_read or c.log_not_read or log_tab(
            now,
            runs=store.recent_runs(_LOG_READ),
            events=store.recent_events(_LOG_READ),
            trail_changes=store.recent_trail_changes(_LOG_READ),
            repairs=store.recent_repairs(_LOG_READ),
            collections=d.collections,
            rule_events=store.recent_rule_log(_LOG_READ),
            selections=c.attempts,
            notices=notices() if notices is not None else None,
        )

    return {
        "positions": positions,
        "calendar": calendar,
        "scorecard": scorecard_,
        "candidates": candidates_,
        "findings": findings,
        "sold": sold,
        "progress": progress_,
        "log": log,
    }


# The Earnings column while the calendar could not be read this cycle: neither "no date" nor "no
# calendar yet", which would both say something untrue of the calendar kept.
NOT_READ_THIS_CYCLE: Final = "calendar not read this cycle"


def _check(state: SourceState | None, source: Source) -> str:
    """A source's check line; while the file cannot be read nothing is known of its checks."""
    return check_line(state) if state is not None else f"{SOURCE_NAMES[source]}: never checked"
