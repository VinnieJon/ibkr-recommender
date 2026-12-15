"""The daily collection command (Iter 4 t20; ADR 0011; sad.md §4, §6, §8).

    make collect

What the timer on the host runs once a day, as the module itself (``python -m
trading_agent.collect``: make would turn exit 1 and 3 into its own 2): one collection, recorded as a row of ``collections``
with one check per source — ``sec``, ``broker``, ``prices``, ``earnings``. Orchestration
only, as ``main`` is to the hourly cycle: each source's module fetches and stores, ``scoring``
labels, excludes and scores, ``verdicts`` forms the day's snapshot. In order:

1. The broker's positions, for the "held in the account" mark on new purchases (PRD AC-08).
2. The SEC: quarterly history not loaded yet, the daily index since the last successful check,
   the ticker map, a bounded batch of acceptance times, then — once the facts decide which
   companies matter — their shares outstanding.
3. Facts the method decides without prices: each insider's label, each purchase's exclusion.
4. The broker's daily history: both index funds, and every living company with a purchase still
   to check or a signal still to score.
5. The free source, within its plan's symbols a month (500 on the free plan, t25): vanished
   companies — for three months after the first collection (PRD N5) — and living companies whose
   purchase the broker's split-restated bars cannot settle (data-model.md R-2), served in turn, one
   of each (tracker O14).
6. The earnings calendar (Iter 6): one request to Alpha Vantage, off until its key is set.
7. Scoring: the day-range check, signals, first prices, outcomes; then the snapshot.

Congressional trades are not collected since 24 October 2026 (ADR 0019): the House and the Senate
are no sources any more, and what earlier collections stored of them stays in the file, unread.

A source that fails records its check as failed and the rest go on (sad.md §6 *A source does not
answer*); every step can be repeated without duplicating. The command exits non-zero when a source
that is on failed, so the timer's unit shows it. It never opens ``state.db``: a collection cannot
fail the hourly cycle (PRD N7).

**The last step** (Iter 7 t13; iter7-notifications sad §6 flow 5, PRD AC-08): :func:`tell`, in the
frame every run ends with (``notify.ending``), reads back the collection this run began and queues
its failure or its return in ``notifications.db`` — the first failure in a row told with its failed
checks, a crash after them, and the next try; a later one told only when it brings a class not told
in the row, a source's check or a crash (:func:`failure_kinds`; the owner, 2026-10-26), else only
counted; the first good collection after them told with their count — then sends what waits and
reports the run to its check. One
stopped — ``systemctl stop``, its time limit — is not told: the watcher's deadline catches it. A
notification never changes the collection's outcome or its exit code (sad §4).
"""

from __future__ import annotations

from calendar import monthrange
import sqlite3
import sys
from collections.abc import Callable, Iterable, Sequence
from contextlib import ExitStack
from functools import partial
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Final, Literal, Protocol, cast, get_args

import structlog

from .config import Settings, load_settings, log_retired_keys
from .dashboard.lines import SOURCE_NAMES
from .earnings import calendar as earnings_calendar
from .fetch import Fetcher, FetchError
from .ibkr import (
    BrokerError,
    DailyHistory,
    HistoryFailed,
    HistoryRefused,
    HistoryTimedOut,
    IbkrConnector,
    Position,
)
from .logging_setup import setup_logging
from .notify import changes, ending, kinds
from .notify.messages import RunFailure, Written
from .prices import FreePrices, NotPriced, PricingPaused
from .prices.listings import ListingsUnreadable
from .scoring.as_traded import in_turn, latest_fetch, promoted, settled_by_broker
from .scoring.exclusions import first_exclusion
from .scoring.labels import Label, insider_label
from .scoring.method import LARGE_INDEX, NEW_YORK, SIGNALS_VERSION, SMALL_INDEX, WINDOW_DAYS
from .scoring.sessions import SessionCalendar
from .shutdown import stop_on_sigterm
from .scoring.signals import (
    Candidate,
    DayRange,
    benchmark,
    day_range,
    decide,
    first_price,
    form_signals,
    signal_size_class,
)
from .sec import acceptance, bulk, daily, shares, tickers
from .sec.filing import why
from .state.disclosure_store import (
    Check,
    DailyBar,
    DisclosureStore,
    InsiderLabel,
    Issuer,
    OpenPurchase,
    Purchase,
    PurchaseExclusion,
    PurchaseKey,
    Signal,
    SignalRecord,
    SignalScore,
    Source,
)
from .state.migrations import apply_disclosures_migrations
from .state.notification_store import NotificationStore
from .verdicts import form_and_store

log = structlog.get_logger(__name__)

EXIT_OK: Final = 0
EXIT_SOURCE_FAILED: Final = 1  # a source that is on failed: the others ran, the day is recorded
EXIT_FATAL: Final = 3  # an unexpected error: the collection is recorded as failed, if it began

# Purchases are scored from 2016 (PRD N2).
SCORED_FROM: Final = acceptance.SCORED_FROM
# The index funds' history starts before the first scored session, so that a purchase on the
# first session of 2016 has a previous one for its size class (t16).
INDEX_HISTORY_FROM: Final = date(2015, 12, 1)
# Bars are asked from this far before a purchase: its previous session's close sizes it (t16).
LOOKBACK: Final = timedelta(days=10)
# Acceptance times asked per collection, at the SEC's 5 a second: about 67 minutes. The first
# backfill of about 120,000 filings from 2016 spreads over six or seven collections (t08).
ACCEPTANCE_PER_COLLECTION: Final = 20_000
# The free source prices vanished companies for this many months after the first collection; what
# is still unpriced then is reported as missing, never waited for (PRD N5).
VANISHED_PRICING_MONTHS: Final = 3
# The SEC's ticker map names a company's exchange in its own words; the broker matches a listing by
# its own (t13, ADR 0012). Only these are asked: a company listed elsewhere — over the counter,
# say — is priced by the free source, as one the broker's bars cannot settle (data-model.md R-2).
BROKER_EXCHANGES: Final = {"Nasdaq": "NASDAQ", "NYSE": "NYSE"}
# What a source step raises when its source failed or answered something unreadable: the check
# fails and the collection goes on. Anything else — a database error, a refused model or store
# invariant (ValueError) — is a fault, not an outage, and stops the collection.
SOURCE_ERRORS: Final[tuple[type[Exception], ...]] = (
    FetchError,
    bulk.DataSetUnreadable,
    daily.ListingUnreadable,
    daily.DayUnreadable,
    tickers.MapUnreadable,
    shares.SharesUnreadable,
    ListingsUnreadable,
    earnings_calendar.CalendarUnreadable,
)
# How often the collection marks itself alive at most (Iter 6 t13): the dashboard calls one silent
# for fifteen minutes dead (sad.md §8).
ALIVE_EVERY: Final = timedelta(minutes=1)
# No permission for one stock's market data refuses that stock (MODD, t23). This many stocks in a
# row refused so, with no stock read between them, means the account has lost its permissions: the
# broker fails for the day, so that it shows as a failed check (the owner's decision, 2026-10-18).
NO_PERMISSION_IN_A_ROW: Final = 5
# An empty answer for one stock's history is the client library's time-out, never "no history"
# (Iter 4 t01): it is asked again once, and still empty, that stock waits for the next collection
# while the others go on (ACFN, 17 November 2026). This many stocks in a row empty, with no answer
# from the broker between them, is the gateway's trouble, not theirs: the broker fails for the day.
TIMED_OUT_IN_A_ROW: Final = 3
# "Unknown contract" for one stock's history is that stock's (OPNW, 6 Dec 2026): refused, the free
# source may price it. Stock after stock so is the history service's trouble — and would send the
# whole night to the free source, whose month of symbols is counted: the broker fails for the day.
UNKNOWN_CONTRACT_IN_A_ROW: Final = 3
# Held while a collection reads them, for every purchase and signal: the index funds' bars. A
# company's are held only while its own purchases are worked on — the work goes company by company
# (open_purchases) — since every company's decade of bars at once would be gigabytes (t23).
_INDEX_FUNDS: Final = frozenset({LARGE_INDEX, SMALL_INDEX})


class Broker(Protocol):
    """The broker's reads the collection uses (ADR 0012): a context manager, one per phase."""

    def __enter__(self) -> Broker: ...
    def __exit__(self, *args: object) -> None: ...
    def health_check(self) -> None: ...
    def get_positions(self) -> list[Position]: ...
    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory: ...


@dataclass(frozen=True)
class Steps:
    """The source steps, each one module's (t08-t10, Iter 6 t13); replaced in tests by recorded
    ones."""

    load_history: Callable[[Fetcher, DisclosureStore], bulk.Loaded] = bulk.load
    collect_daily: Callable[..., daily.Collected] = daily.collect
    fill_acceptance: Callable[..., acceptance.Filled] = acceptance.fill
    refresh_tickers: Callable[[Fetcher, DisclosureStore, date], tickers.Applied] = tickers.refresh
    collect_shares: Callable[[Fetcher, DisclosureStore, Iterable[str]], shares.Collected] = (
        shares.collect
    )
    read_earnings: Callable[[Fetcher], earnings_calendar.Calendar] = (
        earnings_calendar.read_calendar
    )



class PermissionsLost(Exception):
    """Stock after stock refused for want of market data permissions: the account's trouble, not
    theirs (NO_PERMISSION_IN_A_ROW)."""


@dataclass(frozen=True, slots=True)
class _Kept:
    """A purchase the facts did not exclude, with its insider's label for its year."""

    open: OpenPurchase
    label: Label

    @property
    def cik(self) -> str:
        return self.open.issuer.cik

    @property
    def key(self) -> PurchaseKey:
        p = self.open.purchase
        return PurchaseKey(accession=p.accession, line_no=p.line_no)


@dataclass
class _Held:
    """One instrument's bars from one source, as read, and by session once a session is asked."""

    bars: list[DailyBar]
    by_session: dict[date, DailyBar] | None = None

    def day(self, session: date) -> DailyBar | None:
        if self.by_session is None:
            self.by_session = {b.session: b for b in self.bars}
        return self.by_session.get(session)


@dataclass
class _Run:
    settings: Settings
    store: DisclosureStore
    fetcher: Fetcher
    steps: Steps
    broker: Callable[[], Broker]
    now: Callable[[], datetime]
    collection_id: int
    failed: list[Source] = field(default_factory=list)
    # Whether the shares step ran this collection: only then is "no shares" a decision.
    shares_asked: bool = False
    # Companies the broker had no history for today: the free source may price them (R-2).
    refused_by_broker: set[str] = field(default_factory=set)
    # Companies whose history came back empty twice today: asked of the broker again by the next
    # collection, never sent to the free source meanwhile, whose symbols are counted.
    timed_out_by_broker: set[str] = field(default_factory=set)
    # The SEC step's new purchases and cursor, recorded with its check once shares are in.
    sec_counts: tuple[int, date] | None = None
    # Set once the facts are in, which is when the ticker map has judged every company.
    issuers: dict[str, Issuer] = field(default_factory=dict)
    # Whether vanished companies are still priced: three months from the first collection (N5).
    vanished_open: bool = True
    # Bars read while scoring, which writes none, as read and by session: the index funds' by fund
    # and source, and one company's by source — the company worked on now.
    funds: dict[tuple[str, str], _Held] = field(default_factory=dict)
    company: tuple[str, dict[str, _Held]] | None = None
    # When the collection last marked itself alive (alive()); its start set alive_at too.
    last_alive: datetime | None = None

    @property
    def today(self) -> date:
        return self.now().astimezone(NEW_YORK).date()

    # -------------------------------------------------------------------- sign of life
    def alive(self) -> None:
        """Mark the collection alive, at most once a minute (Iter 6 t13; sad.md §8).

        Called from the points that show progress — every request that leaves, every company the
        broker is asked for, every step's end, every company scored — on the collection's own
        connection, so a hung step stops the beats and a dead process leaves them stale. A beat that
        cannot be written is let go and logged: no reason to stop a collection.
        """
        moment = self.now()
        if self.last_alive is not None and moment - self.last_alive < ALIVE_EVERY:
            return
        self.last_alive = moment
        try:
            self.store.touch_collection(self.collection_id)
        except sqlite3.OperationalError as exc:
            log.warning("collection_alive_missed", collection_id=self.collection_id, error=str(exc))

    # ------------------------------------------------------------------------- checks
    def _record(self, check: Check) -> None:
        self.store.record_check(self.collection_id, check)
        if check.outcome == "FAILED":
            self.failed.append(check.source)
            log.error("source_failed", source=check.source, reason=check.reason)
        elif check.outcome == "OFF":
            log.info("source_off", source=check.source, reason=check.reason)

    def _failed(self, source: Source, exc: BaseException) -> None:
        self._record(Check(source=source, outcome="FAILED", reason=why(exc)))

    def _off(self, source: Source) -> bool:
        switch = getattr(self.settings.sources, source)
        if switch.enabled:
            return False
        self._record(Check(source=source, outcome="OFF", reason=switch.reason))
        return True

    # ---------------------------------------------------------------------- the day
    def run(self) -> bool:
        off = [s for s in get_args(Source) if not getattr(self.settings.sources, s).enabled]
        log.info("collection_started", collection_id=self.collection_id, off=off)
        held, broker_failure = self._positions()
        sec_ok = self._sec(held)
        self.alive()
        kept = self._facts()
        self.alive()
        self.issuers = {i.cik: i for i in self.store.issuers()}
        started = self.store.first_collection_started() or self.now()
        self.vanished_open = self.now() < _months_after(started, VANISHED_PRICING_MONTHS)
        open_signals = self._open_signals()
        needs = _needs(kept, open_signals)
        if sec_ok:
            self._shares(needs)
        self._broker_prices(needs, broker_failure)
        self.alive()
        calendar = self._calendar()
        self._free_prices(kept, needs, open_signals, calendar)
        self.alive()
        self._earnings()
        if calendar is None:
            log.warning("scoring_skipped", reason="no session calendar: the index funds' history "
                        "has never been read")
        else:
            self._score(kept, calendar)
        # The collection's largest holdings, let go before the verdict is formed.
        del kept, open_signals, needs
        self._let_go_bars()
        self.store.refresh_signal_living(SIGNALS_VERSION)
        form_and_store(self.store)
        return not self.failed

    # ---------------------------------------------------------------------- sources
    def _earnings(self) -> None:
        """The earnings calendar (Iter 6 t13): one request, replacing the calendar kept only when
        the answer is a whole calendar (PRD AC-20). Off, with its reason, until its key is set."""
        if self._off("earnings"):
            return
        try:
            calendar = self.steps.read_earnings(self.fetcher)
        except SOURCE_ERRORS as exc:
            self._failed("earnings", exc)
            return
        read_on = self.today
        with self.store.transaction():
            stored = self.store.replace_earnings_calendar(calendar.rows, read_on)
            self._record(
                Check(
                    source="earnings",
                    outcome="OK",
                    new_items=stored,
                    covered_through=read_on.isoformat(),
                )
            )
        log.info(
            "earnings_calendar_read",
            rows=len(calendar.rows),
            new=stored,
            duplicates=calendar.duplicates,
            unknown_times=calendar.unknown_times,
            unreadable=calendar.unreadable,
        )

    def _positions(self) -> tuple[frozenset[str] | None, BaseException | None]:
        """The symbols held in the account, or None when the broker is off or failed."""
        if not self.settings.sources.broker.enabled:
            return None, None
        try:
            with self.broker() as broker:
                broker.health_check()
                held = frozenset(p.symbol.upper() for p in broker.get_positions())
        except BrokerError as exc:
            return None, exc
        return held, None

    def _sec(self, held: frozenset[str] | None) -> bool:
        if self._off("sec"):
            return False
        try:
            loaded = self.steps.load_history(self.fetcher, self.store)
            cursor = self.store.last_success("sec")
            if cursor is not None and cursor.covered_through is not None:
                after = date.fromisoformat(cursor.covered_through)
            elif loaded.latest is not None:
                after = bulk.Quarter(name=loaded.latest, url="").end
            else:
                raise bulk.DataSetUnreadable("no quarter is loaded, so the daily index has no start")
            got = self.steps.collect_daily(
                self.fetcher, self.store, after=after, today=self.today, held=held
            )
            # After the day's filings, so the companies they add are judged the same day (t10).
            self.steps.refresh_tickers(self.fetcher, self.store, self.today)
            self.steps.fill_acceptance(self.fetcher, self.store, limit=ACCEPTANCE_PER_COLLECTION)
        except SOURCE_ERRORS as exc:
            self._failed("sec", exc)
            return False
        self.sec_counts = (loaded.new_purchases + got.new_purchases, got.covered_through)
        return True

    def _shares(self, needs: dict[str, date]) -> None:
        """Shares outstanding for every company whose purchase or signal may still be sized; then
        the SEC's check, which this step is part of."""
        ciks = sorted(needs)
        assert self.sec_counts is not None
        new, covered = self.sec_counts
        try:
            self.steps.collect_shares(self.fetcher, self.store, ciks)
        except SOURCE_ERRORS as exc:
            self._failed("sec", exc)
            return
        self.shares_asked = True
        self._record(Check(source="sec", outcome="OK", new_items=new,
                           covered_through=covered.isoformat()))

    # ------------------------------------------------------------------------- facts
    def _facts(self) -> list[_Kept]:
        """Label every open purchase's insider for its year and exclude what the facts exclude
        (sad.md §8); the rest, kept, still face the day-range check."""
        # Each insider's label for every year a purchase may be scored in — from SCORED_FROM, and
        # none after today's: a purchase dated after its filing is excluded first — worked out once
        # from their trade months, which are then let go: a first collection meets 30,000 insiders.
        years = range(SCORED_FROM.year, self.today.year + 1)
        by_owner: dict[str, dict[int, Label]] = {}
        labelled: set[tuple[str, int]] = set()
        exclusions: list[PurchaseExclusion] = []
        kept: list[_Kept] = []
        for op in self.store.open_purchases(SIGNALS_VERSION, SCORED_FROM):
            reason = first_exclusion(op.purchase, op.filing, op.issuer)
            key = PurchaseKey(accession=op.purchase.accession, line_no=op.purchase.line_no)
            if reason is not None:
                exclusions.append(PurchaseExclusion(purchase=key, reason=reason))
                continue
            owner, year = op.purchase.owner_cik, op.purchase.transaction_date.year
            if owner not in by_owner:
                months = self.store.trade_months_of(owner)
                by_owner[owner] = {y: insider_label(y, months) for y in years}
            labelled.add((owner, year))
            kept.append(_Kept(open=op, label=by_owner[owner][year]))
        self.store.store_labels(
            SIGNALS_VERSION,
            [InsiderLabel(owner_cik=o, year=y, label=by_owner[o][y]) for o, y in sorted(labelled)],
        )
        # Company by company, whatever order the store gave them in: the bars of only the company
        # worked on are held (_bars_of), so a company met twice would be read twice. Already so.
        kept.sort(key=lambda k: k.cik)
        self.store.store_purchase_exclusions(SIGNALS_VERSION, exclusions)
        return kept

    # ------------------------------------------------------------------------ prices
    def _open_signals(self) -> list[_Open]:
        """The version's open signals with their purchases, read once per collection."""
        found: list[_Open] = []
        for record in self.store.signals(SIGNALS_VERSION, open_only=True):
            keys = self.store.signal_purchases(record.id)
            found.append(_Open(record=record, keys=keys, purchases=self.store.purchases_of(keys)))
        return found

    def _broker_prices(self, needs: dict[str, date], failure: BaseException | None) -> None:
        if self._off("broker"):
            return
        if failure is not None:
            self._failed("broker", failure)
            return
        issuers = self.issuers
        new = read = skipped = 0
        refused: dict[str, int] = {}
        timed_out = 0
        finished = False
        try:
            with self.broker() as broker:
                broker.health_check()
                for fund in (LARGE_INDEX, SMALL_INDEX):
                    try:
                        history = broker.get_daily_history(fund, "ARCA", INDEX_HISTORY_FROM)
                    except HistoryRefused as exc:
                        # The index funds are the calendar and the benchmark: no day without them.
                        self._failed("broker", exc)
                        return
                    new += self.store.store_bars(_bars(history, fund))
                denied = 0  # stocks refused for want of permissions since the last one read
                unknown = 0  # stocks refused as unknown contracts since the last one read
                empty = 0  # stocks whose history came back empty since the broker last answered
                for cik, since in sorted(needs.items()):
                    self.alive()
                    issuer = issuers.get(cik)
                    if issuer is None or issuer.ticker is None:
                        continue  # vanished: the free source's
                    exchange = BROKER_EXCHANGES.get(issuer.exchange or "")
                    if exchange is None:
                        skipped += 1
                        self.refused_by_broker.add(cik)
                        log.warning("broker_history_skipped", issuer_cik=cik,
                                    ticker=issuer.ticker, exchange=issuer.exchange)
                        continue
                    try:
                        history = _asked_twice(broker, issuer.ticker, exchange, since - LOOKBACK)
                    except HistoryTimedOut:
                        empty += 1
                        timed_out += 1
                        self.timed_out_by_broker.add(cik)
                        log.warning("broker_history_timed_out", issuer_cik=cik,
                                    ticker=issuer.ticker, attempts=2)
                        if empty >= TIMED_OUT_IN_A_ROW:
                            self._failed("broker", HistoryTimedOut(
                                f"{empty} stocks in a row came back empty, twice each, the last "
                                f"{issuer.ticker}: the gateway's trouble, not theirs"
                            ))
                            return
                        continue
                    except HistoryRefused as exc:
                        empty = 0  # the broker answered
                        self.refused_by_broker.add(cik)
                        refused[exc.reason] = refused.get(exc.reason, 0) + 1
                        log.warning("broker_history_refused", issuer_cik=cik,
                                    ticker=issuer.ticker, reason=exc.reason)
                        if exc.reason == "unknown_contract":
                            unknown += 1
                            if unknown >= UNKNOWN_CONTRACT_IN_A_ROW:
                                self._failed("broker", HistoryFailed(
                                    f"{unknown} stocks in a row refused as unknown contracts, the "
                                    f"last {issuer.ticker}: the history service's trouble"
                                ))
                                return
                        if exc.reason == "no_permission":
                            denied += 1
                            if denied >= NO_PERMISSION_IN_A_ROW:
                                self._failed("broker", PermissionsLost(
                                    f"{denied} stocks in a row refused for want of market data "
                                    f"permissions, the last {issuer.ticker}"
                                ))
                                return
                        continue
                    denied = empty = unknown = 0
                    read += 1
                    new += self.store.store_bars(_bars(history, cik))
            finished = True
        except BrokerError as exc:
            self._failed("broker", exc)
            return
        finally:
            # A refusal per stock is a warning of its own; the count of each kind is here.
            log.info("broker_prices_collected", finished=finished, read=read, refused=refused,
                     skipped=skipped, timed_out=timed_out)
        self._record(Check(source="broker", outcome="OK", new_items=new))

    def _calendar(self) -> SessionCalendar | None:
        """The large-company index fund's own history: the sessions (CONTEXT.md)."""
        bars = latest_fetch(self.store.bars_of(LARGE_INDEX, "BROKER"))
        return SessionCalendar.from_bars(bars) if bars else None

    def _free_prices(
        self,
        kept: Sequence[_Kept],
        needs: dict[str, date],
        open_signals: Sequence[_Open],
        calendar: SessionCalendar | None,
    ) -> None:
        if self._off("prices"):
            return
        plan = self.settings.prices
        # What the source is asked under, logged before anything can fail: a limit the file sets
        # stays beside a paid plan, so the plan's name alone does not say it (t25).
        log.info("prices_plan", plan=plan.plan, per_hour=plan.max_requests_per_hour,
                 per_day=plan.max_requests_per_day, symbols_per_month=plan.max_symbols_per_month)
        issuers = self.issuers
        vanished_open = self.vanished_open
        broker_failed = "broker" in self.failed
        unsettled = self._unsettled(kept, calendar)
        still_open = [o.record for o in open_signals]
        vanished: list[str] = []
        living: list[str] = []
        for cik, since in sorted(needs.items(), key=lambda item: (item[1], item[0])):
            issuer = issuers.get(cik)
            if issuer is None:
                continue
            free = self.store.bars_of(cik, "TIINGO")
            covered = bool(free) and min(b.session for b in free) <= since
            if issuer.ticker is None:
                if vanished_open and (not covered or _stale(cik, free, still_open)):
                    vanished.append(cik)
            elif cik in self.refused_by_broker or cik in unsettled:
                sessions = {b.session for b in free}
                # A company the broker gives nothing for is scored from the free source alone, so
                # it is asked again until its open signals' windows have passed, as a vanished one.
                alone = not self.store.has_bars(cik, "BROKER")
                waits = broker_failed or cik in self.timed_out_by_broker
                if alone and waits and cik not in self.refused_by_broker:
                    # The broker failed before it reached this company: nothing says its bars
                    # cannot settle the purchase, and the next collection asks the broker again.
                    # On 17 October 1,640 companies queued so, the broker stopped at one stock (t23).
                    continue
                if (
                    not covered
                    or any(d not in sessions for d in unsettled.get(cik, ()))
                    or (alone and _stale(cik, free, still_open))
                ):
                    living.append(cik)
        prices = FreePrices(self.settings, self.fetcher, self.store, now=self.now)
        new = priced = refused = 0
        paused: str | None = None
        try:
            for cik in in_turn(vanished, living):
                issuer = issuers[cik]
                ticker = issuer.ticker or next(iter(self.store.filed_tickers(cik)), None)
                if ticker is None:
                    refused += 1
                    log.warning("free_prices_skipped", issuer_cik=cik, reason="no ticker was filed")
                    continue
                try:
                    got = prices.price(cik, ticker, needs[cik] - LOOKBACK, self.today)
                except NotPriced:
                    refused += 1
                    continue
                new += got.new
                priced += 1
        except PricingPaused as exc:
            paused = exc.reason
        except SOURCE_ERRORS as exc:
            self._failed("prices", exc)
            return
        log.info("prices_collected", vanished=len(vanished), living=len(living), priced=priced,
                 refused=refused, paused=paused, vanished_open=vanished_open)
        self._record(Check(source="prices", outcome="OK", new_items=new))

    def _unsettled(
        self, kept: Sequence[_Kept], calendar: SessionCalendar | None
    ) -> dict[str, set[date]]:
        """Living companies' purchase days the broker's bars cannot settle (R-2): a wide day, a
        price outside the split-restated range, or no broker bar for the day."""
        out: dict[str, set[date]] = {}
        if calendar is None:
            return out
        for k in kept:
            p = k.open.purchase
            if k.label == "UNCLASSIFIED" or k.open.issuer.ticker is None or p.price is None:
                continue
            try:
                if calendar.is_session(p.transaction_date) is not True:
                    continue
            except ValueError:
                continue
            bar = self._day(k.cik, "BROKER", p.transaction_date)
            if bar is None or not settled_by_broker(p.price, bar):
                out.setdefault(k.cik, set()).add(p.transaction_date)
        return out

    # ----------------------------------------------------------------------- scoring
    def _read(self, instrument: str, source: Literal["BROKER", "TIINGO"]) -> list[DailyBar]:
        return self._bars_of(instrument, source).bars

    def _day(self, instrument: str, source: Literal["BROKER", "TIINGO"], day: date) -> DailyBar | None:
        return self._bars_of(instrument, source).day(day)

    def _let_go_bars(self) -> None:
        self.funds.clear()
        self.company = None

    def _bars_of(self, instrument: str, source: Literal["BROKER", "TIINGO"]) -> _Held:
        if instrument in _INDEX_FUNDS:
            held = self.funds.get((instrument, source))
            if held is None:
                held = self.funds[instrument, source] = self._load(instrument, source)
            return held
        if self.company is None or self.company[0] != instrument:
            self.company = (instrument, {})  # the last company's bars are let go
        sources = self.company[1]
        if source not in sources:
            sources[source] = self._load(instrument, source)
        return sources[source]

    def _load(self, instrument: str, source: Literal["BROKER", "TIINGO"]) -> _Held:
        return _Held(self.store.bars_of(instrument, source))

    def _as_traded(self, cik: str, since: date, calendar: SessionCalendar) -> list[DailyBar]:
        """A company's prices as traded: the free source's when it has any, otherwise the broker's
        split-restated bars from ``since``'s previous session on — ``since`` being a day the caller
        has shown no split has followed (R-2; a split between the two days is the accepted limit
        of method 1, tracker O8)."""
        free = self._read(cik, "TIINGO")
        if free:
            return free
        previous = calendar.previous_session(since) or since
        return promoted(latest_fetch(self._read(cik, "BROKER")), previous)

    def _score(self, kept: Sequence[_Kept], calendar: SessionCalendar) -> None:
        self._let_go_bars()  # the free source's step may have stored bars since they were read
        exclusions: list[PurchaseExclusion] = []
        candidates: list[Candidate] = []
        unpriced: list[Candidate] = []
        vanished_open = self.vanished_open
        for k in kept:  # company by company, as open_purchases gives them
            self.alive()
            p = k.open.purchase
            try:
                decided = self._day_range(k, calendar)
            except ValueError as exc:
                log.warning("purchase_unscorable", accession=p.accession, line_no=p.line_no,
                            reason=str(exc))
                continue
            if decided == "NOT_A_SESSION":
                exclusions.append(PurchaseExclusion(purchase=k.key, reason="NOT_A_SESSION"))
            elif decided == "OUTSIDE":
                exclusions.append(PurchaseExclusion(purchase=k.key, reason="OUTSIDE_DAY_RANGE"))
            elif k.label == "UNCLASSIFIED":
                continue  # counted from its label, never priced (sad.md §4)
            elif decided == "INSIDE":
                candidates.append(self._candidate(k))
            elif (not vanished_open and k.open.issuer.ticker is None
                  and not self._read(k.cik, "TIINGO")):
                # Past the free source's three months, a vanished company still unpriced is
                # reported as missing, never waited for (PRD N5).
                unpriced.append(self._candidate(k))
        self.store.store_purchase_exclusions(SIGNALS_VERSION, exclusions)
        formed = self._form(candidates, calendar)
        missing = self._form(unpriced, calendar)
        still_open = {s.id for s in self.store.signals(SIGNALS_VERSION, open_only=True)}
        for signal_id in missing:
            # Only one still open: a purchase that joined a signal already decided — scored before
            # its company vanished, say — leaves that decision standing (store_signal).
            if signal_id in still_open:
                self.store.exclude_signal(signal_id, "NO_PRICE")
        scored = excluded = 0
        # Company by company, as above, so each one's bars are read once; each signal is decided
        # on its own, so the order changes nothing else.
        opened = self.store.signals(SIGNALS_VERSION, open_only=True)
        for record in sorted(opened, key=lambda r: r.issuer_cik):
            try:
                outcome = self._decide(record, self.issuers[record.issuer_cik], calendar)
            except ValueError as exc:
                log.warning("signal_unscorable", signal_id=record.id, reason=str(exc))
                continue
            if isinstance(outcome, SignalScore):
                self.store.score_signal(record.id, outcome)
                scored += 1
            elif outcome is not None:
                self.store.exclude_signal(record.id, outcome)
                excluded += 1
        log.info("signals_scored", exclusions=len(exclusions), formed=len(formed),
                 unpriced=len(unpriced), scored=scored, excluded=excluded)

    def _day_range(self, k: _Kept, calendar: SessionCalendar) -> DayRange:
        """``INSIDE``, ``OUTSIDE`` or ``NOT_A_SESSION`` when decided; ``NOT_YET`` otherwise. Only
        prices as traded decide ``OUTSIDE``: the broker's bars can settle a purchase inside its
        range, never outside it (R-2)."""
        p = k.open.purchase
        if calendar.is_session(p.transaction_date) is False:
            return "NOT_A_SESSION"
        if self._day(k.cik, "TIINGO", p.transaction_date) is not None:
            return day_range(k.cik, p, self._read(k.cik, "TIINGO"), calendar)
        bar = self._day(k.cik, "BROKER", p.transaction_date)
        if bar is not None and p.price is not None and settled_by_broker(p.price, bar):
            return "INSIDE"
        return "NOT_YET"

    def _candidate(self, k: _Kept) -> Candidate:
        return Candidate(purchase=k.open.purchase, filing=k.open.filing, issuer=k.open.issuer,
                         label=k.label)

    def _form(self, candidates: Sequence[Candidate], calendar: SessionCalendar) -> list[int]:
        usable: list[Candidate] = []
        for c in candidates:
            try:
                if c.filing.accepted_at is not None:
                    calendar.entry_session(c.filing.accepted_at)
            except ValueError as exc:
                # One misdated filing must not stop the others (t18): it waits, logged.
                log.warning("purchase_unscorable", accession=c.purchase.accession,
                            line_no=c.purchase.line_no, reason=str(exc))
                continue
            usable.append(c)
        grouping = form_signals(usable, calendar)
        return [self.store.store_signal(SIGNALS_VERSION, s) for s in grouping.signals]

    def _decide(
        self, record: SignalRecord, issuer: Issuer, calendar: SessionCalendar
    ) -> SignalScore | Literal["NO_SIZE_CLASS", "NO_PRICE"] | None:
        keys = self.store.signal_purchases(record.id)
        purchases = self.store.purchases_of(keys)
        signal = Signal(
            issuer_cik=record.issuer_cik,
            label=record.label,
            entry_session=record.entry_session,
            living=record.living,
            purchases=tuple(keys),
        )
        earliest = min(p.transaction_date for p in purchases)
        traded = self._as_traded(record.issuer_cik, earliest, calendar)
        if record.first_price is None:
            price = first_price(signal, traded)
            if price is not None:
                self.store.record_first_price(record.id, price, self.now())
        if not self.shares_asked:
            return None  # "no shares" is a decision only once they were asked for
        size = signal_size_class(
            signal, purchases, self.store.shares_of(record.issuer_cik), traded, calendar
        )
        vanished = issuer.ticker is None
        source: Literal["BROKER", "TIINGO"] = "TIINGO" if vanished else "BROKER"
        stock = latest_fetch(self._read(record.issuer_cik, source))
        if not stock and not vanished:
            stock = latest_fetch(self._read(record.issuer_cik, "TIINGO"))
        if size is not None and (not stock or min(b.session for b in stock) > record.entry_session):
            return None  # no fetch reaches the entry yet
        exit_session = calendar.exit_session(record.entry_session)
        if (
            size is not None
            and not vanished
            and exit_session is not None
            and max(b.session for b in stock) < exit_session
        ):
            # A living company's fetch made before its exit — an older one, or the free source's
            # from an earlier day — would read as no price at all: it waits for a later fetch.
            return None
        index =[] if size is None else latest_fetch(self._read(benchmark(size), "BROKER"))
        return decide(signal, calendar, size, stock, index, vanished=vanished)


@dataclass(frozen=True)
class _Open:
    """An open signal with its purchases."""

    record: SignalRecord
    keys: list[PurchaseKey]
    purchases: list[Purchase]


def _needs(kept: Sequence[_Kept], open_signals: Sequence[_Open]) -> dict[str, date]:
    """Every company with a purchase still to check or a signal still to score, and the earliest
    transaction date its prices must reach: never an unclassified purchase's (sad.md §4)."""
    needs: dict[str, date] = {}
    for k in kept:
        if k.label != "UNCLASSIFIED":
            day = k.open.purchase.transaction_date
            needs[k.cik] = min(day, needs.get(k.cik, day))
    for o in open_signals:
        day = min(p.transaction_date for p in o.purchases)
        needs[o.record.issuer_cik] = min(day, needs.get(o.record.issuer_cik, day))
    return needs


def _stale(cik: str, free: Sequence[DailyBar], still_open: Sequence[SignalRecord]) -> bool:
    """Whether a company's stored free-source fetch is too recent to score an open signal — its
    exit, or for a vanished one whether it stopped trading: it is asked again until it was made two
    days past the window's end (t18, O12)."""
    fetched = max(b.fetched_at for b in free).astimezone(NEW_YORK).date()
    settled = timedelta(days=WINDOW_DAYS + 2)
    return any(s.issuer_cik == cik and fetched < s.entry_session + settled for s in still_open)


def _asked_twice(broker: Broker, ticker: str, exchange: str, since: date) -> DailyHistory:
    """One stock's history, asked again once when the answer came back empty — the client
    library's time-out; a second empty answer is raised (TIMED_OUT_IN_A_ROW)."""
    try:
        return broker.get_daily_history(ticker, exchange, since)
    except HistoryTimedOut:
        return broker.get_daily_history(ticker, exchange, since)


def _bars(history: DailyHistory, instrument: str) -> list[DailyBar]:
    """A broker history as bars: adjusted and split-restated prices, none as traded (t13)."""
    return [
        DailyBar(
            instrument=instrument,
            session=b.session,
            raw_open=None,
            raw_high=None,
            raw_low=None,
            raw_close=None,
            split_open=b.split_open,
            split_high=b.split_high,
            split_low=b.split_low,
            split_close=b.split_close,
            adj_open=b.adj_open,
            adj_close=b.adj_close,
            source="BROKER",
            fetched_at=history.fetched_at,
        )
        for b in history.bars
    ]


def _months_after(moment: datetime, months: int) -> datetime:
    """The same day and time ``months`` calendar months later, or the month's last day."""
    index = moment.month - 1 + months
    year, month = moment.year + index // 12, index % 12 + 1
    last_day = monthrange(year, month)[1]
    return moment.replace(year=year, month=month, day=min(moment.day, last_day))


def collect(
    settings: Settings,
    store: DisclosureStore,
    *,
    fetcher: Fetcher,
    steps: Steps | None = None,
    broker: Callable[[], Broker] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> bool:
    """One collection; True when every source that is on succeeded."""
    make_broker = broker or (lambda: IbkrConnector(settings, client="collection"))
    collection_id = store.start_collection()
    run = _Run(settings, store, fetcher, steps or Steps(), make_broker, now, collection_id)
    fetcher.on_send(run.alive)
    try:
        ok = run.run()
    except BaseException as exc:
        store.finish_collection(collection_id, "FAILED")
        if isinstance(exc, (SystemExit, KeyboardInterrupt)):
            # A stop — systemctl stop, the unit's time limit, Ctrl-C — is no crash: main() logs
            # those as fatal, and Python prints nothing for a SystemExit.
            log.warning(
                "collection_stopped", collection_id=collection_id, signal=type(exc).__name__
            )
        raise
    store.finish_collection(collection_id, "OK" if ok else "FAILED")
    log.info("collection_finished", collection_id=collection_id, ok=ok, failed=run.failed)
    return ok


# ---------------------------------------------------------------------------- the last step


def failure_of(failed: Sequence[tuple[str, str]], crash: str | None) -> str | None:
    """Why a collection failed, as its message says it (PRD AC-08): each failed check in plain
    words — the source by the name the tabs give it, then its reason without the exception's class or
    the address — and, when it crashed, the crash after them. None for one that did neither."""
    words = [_check_words(source, reason) for source, reason in failed]
    if crash is not None:
        words.append(crash)
    return "; ".join(words) or None


def failure_kinds(failed: Sequence[tuple[str, str]], crash: str | None) -> frozenset[str]:
    """The classes of a failed collection, never its words, so a row of failures tells each once
    (AC-08, the owner, 2026-10-26): one per source whose check failed — ``check:sec`` — and
    ``crash`` when it crashed. A night that adds a source to those told is told again; one that
    fails on fewer is not."""
    classes = {kinds.check_failed(source) for source, _ in failed}
    if crash is not None:
        classes.add(kinds.CRASH)
    return frozenset(classes)


def _check_words(source: str, reason: str) -> str:
    name = SOURCE_NAMES.get(cast(Source, source), source)
    words = ending.in_words(reason)
    own = f"{source}: "
    if words.startswith(own):  # a fetch failure names its source first: "sec: refused with …"
        return f"{name} {words.removeprefix(own)}"
    return f"{name}: {words}"


def this_runs_failed_checks(
    store: DisclosureStore, started: datetime
) -> tuple[tuple[str, str], ...]:
    """The failed checks of the collection this run began — the latest, begun at or after
    ``started``; none when the run ended before it began one."""
    latest = next(iter(store.recent_collections(1)), None)
    if latest is None or latest.started_at < started:
        return ()
    return latest.failed


def queue_outcome(
    outbox: NotificationStore,
    written: Written,
    *,
    store: DisclosureStore | None,
    started: datetime,
    crash: str | None,
) -> None:
    """The collection's own step in :func:`notify.ending.finish` (sad §6 flow 5; PRD AC-08): what
    ``disclosures.db`` holds of the collection this run began — its failed checks — and ``crash``,
    through the process's standing. The first failure since the collection was well is queued, with
    its next try; a later one is queued only when it brings a class the row has not told — a
    source's check, a crash — and is otherwise only counted; the first good collection after them is
    queued with how many failed and since when. ``store`` is None when the run ended before opening
    it."""
    failed = this_runs_failed_checks(store, started) if store is not None else ()
    failure = failure_of(failed, crash)
    if failure is None:
        returned = changes.back(outbox.standing("collection"), started, written)
        if returned is not None:
            outbox.record_return(returned)
        return
    told = RunFailure(process="collection", at=started, reason=failure)
    outbox.record_failure("collection", changes.failed(told, written), failure_kinds(failed, crash))


def tell(
    settings: Settings,
    store: DisclosureStore | None,
    *,
    started: datetime,
    crash: str | None = None,
    fetcher: Fetcher | None = None,
    now: Callable[[], datetime] = ending.utc_now,
) -> None:
    """The collection's last step: :func:`queue_outcome` in the frame every run ends with
    (:func:`notify.ending.finish`) — then what waits is sent, whichever process queued it, and the
    run reported to its check. Never ``state.db`` (PRD N7). It never changes the collection's
    outcome or exit code (sad §4)."""
    step = partial(queue_outcome, store=store, started=started, crash=crash)
    ending.finish("collection", settings, step, fetcher=fetcher, now=now)


def main() -> int:
    started = datetime.now(timezone.utc)
    settings: Settings | None = None
    crash: str | None = None
    code = EXIT_FATAL
    with ExitStack() as stack:
        store: DisclosureStore | None = None
        try:
            # Inside the guard: settings that do not load, or a logs directory that cannot be
            # written, must exit 3 like any crash — uncaught, Python exits 1, which reads as a
            # source failing.
            settings = load_settings()
            setup_logging(settings.paths.logs_dir, settings.secrets.log_level, "collect")
            log_retired_keys(settings)
            path = settings.paths.disclosures_db
            apply_disclosures_migrations(path)
            store = stack.enter_context(DisclosureStore(path))
            ok = collect(settings, store, fetcher=Fetcher(settings))
            code = EXIT_OK if ok else EXIT_SOURCE_FAILED
        except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
            log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
            crash = ending.crashed(exc)
        # The exit code is the work's, decided above; the last step reads back with the store
        # still open, inside its own guard (sad §4).
        if settings is not None:
            tell(settings, store, started=started, crash=crash)
    return code


if __name__ == "__main__":
    stop_on_sigterm()
    sys.exit(main())
