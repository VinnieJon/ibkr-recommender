"""The monthly selection command (candidates t11; PRD AC-01, AC-09 - AC-11, N1 - N4; sad.md §4, §6
*The monthly selection*, §7, §8).

    make select

What ``trading-select.timer`` runs every day at 10:00 Kyiv, as the module itself (``python -m
trading_agent.selection``: make would turn exit 1 and 3 into its own 2). It decides what is due, by
:func:`trading_agent.candidates.schedule.due`:

- **the month's selection**, on its first Saturday — the settings' weekday — and again on each of
  the six days after it while none of the month's has succeeded (AC-10);
- otherwise **the watch** (AC-11): each candidate of the latest successful selection, its current
  filings read from the SEC's per-company submissions, and a new warning sign — an 8-K with item
  4.01 or 4.02, a notice of late filing — filed since the selection recorded once as a finding.
  Then its report conclusion (candidates-additions t11; PRD AC-06, AC-11 – AC-13): a 10-Q or 10-K
  later than the one concluded, an amendment of it, or figures or an estimate still pending — the
  company's facts read, the estimate asked within the day's count — stored with why it moved, and
  a ``REPORT`` line on Findings when it is news, in one transaction a company. With no successful
  selection yet, the watch does nothing.

``--now`` (``make select NOW=1``) forms the month's selection whatever the day, for a run by hand
(t16, t17); the timer never passes it.

Orchestration only, as ``collect`` is to the daily collection: ``sec`` reads, ``candidates`` judges,
``state.candidate_store`` stores. The selection, in order:

1. its row begun, with the thresholds in force (``start_selection``);
2. ``companyfacts.zip`` and ``submissions.zip`` streamed to ``data/tmp/`` (t03);
3. the SEC's ticker map, and from it the companies listed (t05);
4. company by company, in the map's order, one zip entry at a time (t04's reader): its submissions
   and the universe's verdict (t05), its figures (t06), stage 1 (t07). Only the figures of the
   companies whose 10-K is still to be read are kept; the rest leave a count;
5. going concern, from the latest 10-K, for those that passed everything else (t08);
6. stage 2 with the broker and the free source (t10);
7. each candidate's dividend and growth (candidates-additions drop 1, t04; PRD AC-01 - AC-05): from
   the figures stage 1 read, and — for a dividend paid, which a cut may mark — its latest report's
   quarters, read again from ``companyfacts.zip``. An addition that fails is that candidate's
   "unknown"; quarters that cannot be read leave the dividend with no mark; either with a warning,
   and the selection goes on (N5);
8. each candidate's report conclusion (candidates-additions drop 2, t10; PRD AC-07): its latest
   10-Q or 10-K's quarter, read again from ``companyfacts.zip``, against the same quarter a year
   before and the analysts' estimate. The estimate's source is asked for a ticker only when the
   quarter's figures are not kept, at most the settings' ``max_estimate_requests`` in 24 hours, each
   request recorded; a quarter already concluded is the watch's to keep. Not news: no day summary
   names a selection's conclusions (AC-10). One that fails is that candidate's alone (N5);
9. the selection finished in one transaction: its funnel, the companies failing each check, every
   company of the universe, the candidates with every figure's filing, and their conclusions;
10. ``data/tmp/``'s files deleted, whatever happened — and at the start of every run, for those a
    killed run left.

**A source failing.** A read of the SEC that fails — a download, the ticker map, a bulk entry not
as the SEC publishes it, a 10-K the SEC does not give — fails the selection with its reason, and so
does stage 2 when fewer than half the healthy companies were priced; the broker or the free source
failing for one company is that company's "not priced" (t10). A failed selection keeps its funnel
as far as it got and its failures, and no candidate: the tab goes on showing the one before, saying
why this month's failed, and the next day's run tries again (AC-10).

**Exit codes**, as the collection's: 0 for a selection made, the watch or nothing due; 1 for a
failed selection; 3 for an unexpected error, recorded as a failed selection when one had begun. A
stop — ``systemctl stop``, the unit's two hours — is recorded as failed and exits 143. It never opens
``state.db``; ``disclosures.db`` only for the free source's month, which it shares with the
collection (t10).

**The last step** (Iter 7 t13; iter7-notifications PRD AC-08, AC-14; data-model.md § Failing and
back): :func:`tell`, in the frame every run ends with (``notify.ending``). Every run, the daily
watch's included, tells what ``candidates.db`` holds of this month's selection, each attempt by its
own key, whichever run reads it first: each failed try with why and when it is tried again, the
selection made with the tries that failed before it. A run that failed otherwise — the watch, a
crash before a selection began — goes through the selection's standing, and the first good run
after it is told. Then what waits is sent and the run reported to its check. A stopped run says
nothing itself: its try, recorded as stopped, is told by the next run, and the watcher's deadline
catches the silence. A notification never changes the run's outcome or its exit code (sad §4).
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from functools import partial
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Final, Protocol

import structlog

from .candidates import checks, going_concern, rank, report
from .candidates import dividends as div
from .candidates import figures as fig
from .candidates import growth as grow
from .candidates import universe as uni
from .candidates.checks import Health
from .candidates.schedule import KYIV, RETRY_DAYS, due, first_weekday, month_of
from .config import CandidatesConfig, Settings, load_settings, log_retired_keys
from .earnings import history as eps_history
from .fetch import Fetcher, FetchError
from .ibkr import BrokerError, DailyHistory, IbkrConnector
from .logging_setup import setup_logging
from .notify import changes, ending, kinds, messages
from .prices import FreePrices, PricingPaused, Traded
from .sec import bulk_facts, tickers
from .sec.bulk_facts import BulkArchive, BulkUnreadable, Submissions
from .sec.company_facts import company_facts
from .sec.filing import why
from .shutdown import stop_on_sigterm
from .state import disclosure_store
from .state.candidate_store import (
    STOPPED,
    Attempt,
    Candidate,
    CandidateStore,
    CheckFailures,
    Company,
    Conclusion,
    ConclusionChange,
    ConclusionRecord,
    Estimate,
    EstimateOutcome,
    EstimateRecord,
    Figure,
    Finding,
    Funnel,
    Saved,
)
from .state.disclosure_store import DisclosureStore
from .state.migrations import apply_candidates_migrations
from .state.notification_store import NotificationStore, Outgoing

log = structlog.get_logger(__name__)

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1  # the selection failed; the one before stays shown, and the reason is kept
EXIT_FATAL: Final = 3  # an unexpected error: recorded as a failed selection, if one had begun

FACTS_FILE: Final = "companyfacts.zip"
SUBMISSIONS_FILE: Final = "submissions.zip"
# Each bulk file's limit: 1.41 and 1.57 GB on 2026-10-24, so room to grow, while a runaway body is
# stopped before it fills the host's disk (t03's findings).
MAX_BULK_BYTES: Final = 4 * 1024**3
# One company's current filings, the shape of a submissions.zip entry (t04's reader reads both).
SUBMISSIONS_API: Final = "https://data.sec.gov/submissions/CIK{cik}.json"
# The floors of stage 2 as the selection's failures name them, beside stage 1's checks (t10).
FLOOR_NAMES: Final[dict[rank.Floor, str]] = {"MARKET_VALUE": "market_value", "TRADING": "trading"}
# The companies whose figures the checks refused, as the failures name them: not checked at all.
UNCHECKED: Final = "unchecked"
# The warning signs the watch reads from a candidate's current filings (AC-11), by t07's checks:
# the check, its words, and for an 8-K its item.
WATCHED: Final = (
    (checks.restatement, "a restatement", "4.02"),
    (checks.auditor_change, "an auditor change", "4.01"),
    (checks.late_filing, "a notice of late filing", None),
)


class Broker(Protocol):
    """The broker's reads the selection uses: daily history (ADR 0012), on a connection of its own
    client id, once a selection."""

    def __enter__(self) -> Broker: ...
    def __exit__(self, *args: object) -> None: ...
    def health_check(self) -> None: ...
    def get_daily_history(
        self, symbol: str, primary_exchange: str, since: date
    ) -> DailyHistory: ...


# The free source as stage 2 asks it, or why it is not asked this selection.
FreeSource = rank.TradedSource | str


@dataclass(frozen=True)
class Sources:
    """The two price sources, each opened when stage 2 begins; replaced in tests by fakes."""

    broker: Callable[[], Broker]
    free: Callable[[], AbstractContextManager[FreeSource]]


class SelectionFailed(Exception):
    """The selection cannot be formed this time; its text is the reason the tab shows (AC-10)."""


# What fails the selection with its reason (AC-10): a read of the SEC that failed or answered
# something unreadable, or stage 2 with fewer than half priced. Anything else — a refused model or
# store invariant, a database or a disk error — is a fault, not an outage: recorded as failed too,
# and exit 3.
_FAILS: Final[tuple[type[Exception], ...]] = (
    SelectionFailed,
    FetchError,
    BulkUnreadable,
    tickers.MapUnreadable,
)


# --------------------------------------------------------------------------------- what is due


def run(
    settings: Settings,
    store: CandidateStore,
    *,
    fetcher: Fetcher,
    sources: Sources,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    at_once: bool = False,
    began: list[int] | None = None,
) -> bool:
    """One day's run: the month's selection when it is due, otherwise the watch. False when a
    selection was due and failed. ``at_once`` forms the month's selection whatever the day — a
    hand run's ``--now`` (t16, t17); the timer never passes it. ``began``, when given, gets the id
    of the selection the run begins, as it begins (:func:`select`)."""
    today = now().astimezone(KYIV).date()
    month = month_of(today)
    weekday = settings.candidates.selection_weekday
    state = store.month_selections(month)
    verdict = "DUE" if at_once else due(today, weekday=weekday, succeeded=state.succeeded)
    day = first_weekday(today.year, today.month, weekday)
    cleared = clear(tmp_dir(settings))
    if verdict != "DUE":
        log.info(
            "selection_not_due", month=month, why=verdict, day=day.isoformat(), cleared=cleared
        )
        watch(store, fetcher=fetcher, config=settings.candidates, now=now)
        return True
    log.info(
        "selection_due",
        month=month,
        day=day.isoformat(),
        last_day=(day + timedelta(days=RETRY_DAYS)).isoformat(),
        attempt=state.attempts + 1,
        at_once=at_once,
        cleared=cleared,
    )
    return select(settings, store, fetcher=fetcher, sources=sources, now=now, began=began)


def tmp_dir(settings: Settings) -> Path:
    """Where the bulk files go while a selection runs: ``tmp/`` beside ``candidates.db``, in the
    data directory, the only one the unit may write (sad §7)."""
    return settings.paths.candidates_db.parent / "tmp"


def clear(tmp: Path) -> int:
    """Delete the files in ``tmp`` — the bulk files, a part a killed download left — and say how
    many. Only the selection writes there; a directory inside it is left alone."""
    if not tmp.is_dir():
        return 0
    removed = 0
    for path in tmp.iterdir():
        if path.is_file() or path.is_symlink():
            path.unlink(missing_ok=True)
            removed += 1
    return removed


# ----------------------------------------------------------------------------- the selection


def select(
    settings: Settings,
    store: CandidateStore,
    *,
    fetcher: Fetcher,
    sources: Sources,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    began: list[int] | None = None,
) -> bool:
    """The month's selection, recorded whatever becomes of it; True when it succeeded. ``began``,
    when given, gets its id once its row exists: a crash after that is recorded as its failure, and
    the last step tells it as a failed try, not as the run's (t13)."""
    started = now()
    day = started.astimezone(KYIV).date()
    month = month_of(day)
    selection_id = store.start_selection(month, settings.candidates)
    if began is not None:
        began.append(selection_id)
    log.info("selection_started", selection_id=selection_id, month=month, day=day.isoformat())
    work = _Selection(settings, fetcher, sources, day, tmp_dir(settings), store, now)
    try:
        candidates, companies = work.form()
        # Inside the guard: a finish the store refuses, writing nothing, leaves it failed, never
        # RUNNING for ever.
        refused = store.finish_selection(
            selection_id,
            work.funnel,
            work.failures,
            companies,
            candidates,
            work.conclusions,
            at=now(),
        )
        for left_out in refused:
            log.warning(
                "conclusion_refused",
                issuer_cik=left_out.cik,
                ticker=left_out.ticker,
                reason=left_out.why,
            )
    except _FAILS as exc:
        reason = _reason(exc)
        store.fail_selection(selection_id, reason, work.funnel, work.failures)
        log.error(
            "selection_failed",
            selection_id=selection_id,
            month=month,
            reason=reason,
            funnel=work.funnel.model_dump(exclude_none=True),
        )
        return False
    except BaseException as exc:
        stopped = isinstance(exc, (SystemExit, KeyboardInterrupt))
        reason = (
            f"{STOPPED} ({type(exc).__name__})" if stopped else f"an unexpected error: {why(exc)}"
        )
        store.fail_selection(selection_id, reason, work.funnel, work.failures)
        if stopped:
            # A stop — systemctl stop, the unit's time limit, Ctrl-C — is no crash: main() logs
            # crashes as fatal, and Python prints nothing for a SystemExit.
            log.warning("selection_stopped", selection_id=selection_id, signal=type(exc).__name__)
        else:
            log.error(
                "selection_failed",
                selection_id=selection_id,
                month=month,
                reason=reason,
                funnel=work.funnel.model_dump(exclude_none=True),
            )
        raise
    finally:
        clear(work.tmp)
    log.info(
        "selection_finished",
        selection_id=selection_id,
        month=month,
        funnel=work.funnel.model_dump(exclude_none=True),
        took_s=round((now() - started).total_seconds()),
    )
    return True


def _reason(exc: BaseException) -> str:
    """A failure in the words the tab shows after "this month's selection failed:"."""
    if isinstance(exc, FetchError):
        return f"the SEC: {exc.reason} ({exc.url})"
    if isinstance(exc, BulkUnreadable):
        return f"the SEC's bulk files: {exc}"
    if isinstance(exc, tickers.MapUnreadable):
        return f"the SEC's ticker map: {exc}"
    return str(exc)


@dataclass(frozen=True, slots=True)
class _Due:
    """A company that passed every stage-1 check but going concern, with what stage 2 needs."""

    member: uni.Member
    figures: fig.Figures
    health: Health


Named = tuple[str, fig.Known | fig.NoDividend]


class _Reread:
    """``companyfacts.zip`` and ``submissions.zip`` read again for the candidates: their latest
    report's quarters — the cut mark's, and the conclusion's — and their filings, the conclusion's.
    Stage 1 keeps no company's facts once checked — the selection runs within its unit's 768 MB, and
    holding every company's would not fit — so the twenty or so candidates' entries are read again
    here, which is cheap. Each file is opened at the first candidate that needs it; one that will not
    open again is said so for each candidate that needed it."""

    def __init__(self, facts: Path, filers: Path, stack: ExitStack) -> None:
        self._paths = {"facts": facts, "filers": filers}
        self._stack = stack
        self._archives: dict[str, BulkArchive] = {}
        self._unopened: dict[str, str] = {}
        # Framed once a candidate: the cut mark and the conclusion read the same quarters.
        self._quarters: dict[str, fig.ReportQuarters | None] = {}

    def _archive(self, which: str) -> BulkArchive:
        if which in self._unopened:
            raise BulkUnreadable(self._unopened[which])
        if which not in self._archives:
            path = self._paths[which]
            try:
                self._archives[which] = self._stack.enter_context(BulkArchive(path))
            except (BulkUnreadable, OSError) as exc:
                self._unopened[which] = f"{path.name} could not be opened again: {why(exc)}"
                raise BulkUnreadable(self._unopened[which]) from exc
        return self._archives[which]

    def latest_quarters(self, cik: str) -> fig.ReportQuarters | None:
        """The quarters of the report that ends the company's twelve months; None when the filings
        frame none. Raises ``BulkUnreadable`` or ``ValueError`` when they cannot be read."""
        if cik not in self._quarters:
            self._quarters[cik] = fig.latest_report_quarters(self._facts(cik))
        return self._quarters[cik]

    def report_quarters(self, cik: str, accession: str) -> fig.ReportQuarters | None:
        """The quarters of one report, ``accession``; None while the facts hold none of its values.
        Raises as :meth:`latest_quarters`."""
        return fig.report_quarters(self._facts(cik), accession)

    def _facts(self, cik: str) -> bulk_facts.CompanyFacts:
        entry = bulk_facts.facts(self._archive("facts"), cik, fig.CONCEPTS)
        if entry is None:
            # Read at stage 1, so gone only if the file changed under the run.
            raise BulkUnreadable(f"no facts for CIK {cik} when read again")
        return entry

    def submissions(self, cik: str) -> Submissions:
        """The company's filings list, as stage 1 read it. Raises as :meth:`latest_quarters`."""
        found = bulk_facts.submissions(self._archive("filers"), cik)
        if found is None:
            raise BulkUnreadable(f"no submissions for CIK {cik} when read again")
        return found


@dataclass(frozen=True, slots=True)
class _Additions:
    """Drop 1 of the candidates additions for one candidate (PRD AC-01 - AC-05): its dividend and
    its growth, and the figures each stands on, by the names the row's figures give them (N7)."""

    dividend: div.Dividend
    growth: grow.Growth
    figures: tuple[Named, ...]


class _Tally:
    """The companies failing each stage-1 check, counted as each company is checked, so that no
    company's checks are held once counted (:func:`checks.failures`); and the companies whose
    figures the checks refused, which were not checked at all."""

    def __init__(self) -> None:
        self.failed: Counter[str] = Counter()
        self.unknown: Counter[str] = Counter()
        self.unchecked = 0

    def add(self, health: Health) -> None:
        for counted in checks.failures((health,)):
            self.failed[counted.check_name] += counted.failed
            self.unknown[counted.check_name] += counted.unknown

    def failures(self, *, going_concern_read: bool) -> tuple[CheckFailures, ...]:
        """Every check, in order — going concern only once every 10-K due was read — and
        ``unchecked``, as unknown, when a company could not be checked."""
        counted = tuple(
            CheckFailures(check_name=name, failed=self.failed[name], unknown=self.unknown[name])
            for name in checks.STAGE_ONE
            if going_concern_read or name != checks.GOING_CONCERN
        )
        if not self.unchecked:
            return counted
        return (*counted, CheckFailures(check_name=UNCHECKED, failed=0, unknown=self.unchecked))


@dataclass
class _Selection:
    """One selection's stages; what it forms, the caller stores."""

    settings: Settings
    fetcher: Fetcher
    sources: Sources
    day: date
    tmp: Path
    # Read for the estimates kept and the requests made, which the conclusions record as they ask.
    store: CandidateStore
    now: Callable[[], datetime]
    # How far it got, for a failure's record: the funnel's stages reached, and the failures once
    # every company's stage 1 is counted.
    funnel: Funnel = field(default_factory=Funnel)
    failures: tuple[CheckFailures, ...] = ()
    # The candidates' report conclusions, stored with the selection (candidates-additions t10).
    conclusions: tuple[Conclusion, ...] = ()

    def form(self) -> tuple[list[Candidate], list[Company]]:
        """Every stage, in order: the candidates and the universe's companies, to be stored."""
        facts_zip, submissions_zip = self._download()
        listed = self._listed()
        tally = _Tally()
        with BulkArchive(submissions_zip) as filers, BulkArchive(facts_zip) as facts:
            members, waiting = self._stage_one(listed, filers, facts, tally)
        self.funnel = Funnel(universe=len(members))
        self.failures = tally.failures(going_concern_read=False)
        healthy = self._going_concern(waiting, tally)
        self.funnel = Funnel(universe=len(members), healthy=len(healthy))
        self.failures = tally.failures(going_concern_read=True)
        stage = self._stage_two([company for company, _ in healthy])
        self.funnel = Funnel(universe=len(members), healthy=len(healthy), priced=stage.priced)
        if stage.ranked is None:
            raise SelectionFailed(stage.failure or "stage 2 failed")
        ranked = stage.ranked
        health = {company.member.cik: h for company, h in healthy}
        figures = {company.member.cik: company.figures for company, _ in healthy}
        with ExitStack() as stack:
            reread = _Reread(facts_zip, submissions_zip, stack)
            additions = self._additions(ranked.candidates, figures, reread)
            self.conclusions = self._conclusions(ranked.candidates, reread)
        candidates = [_candidate(c, health[c.cik], additions[c.cik]) for c in ranked.candidates]
        self.funnel = Funnel(
            universe=len(members),
            healthy=len(healthy),
            priced=stage.priced,
            reasonable=ranked.reasonable,
            shown=len(candidates),
            median_pe=ranked.median_pe,
            median_pfcf=ranked.median_pfcf,
        )
        self.failures += tuple(
            CheckFailures(check_name=FLOOR_NAMES[floor], failed=count, unknown=0)
            for floor, count in ranked.below_floor.items()
        )
        companies = [
            Company(cik=m.cik, ticker=m.ticker, name=m.name, exchange=m.exchange, sic=m.sic)
            for m in members
        ]
        return candidates, companies

    # ------------------------------------------------------------------------ the SEC's files
    def _download(self) -> tuple[Path, Path]:
        self.tmp.mkdir(parents=True, exist_ok=True)
        facts = self.fetcher.download(
            bulk_facts.FACTS_URL, self.tmp / FACTS_FILE, max_bytes=MAX_BULK_BYTES
        )
        filers = self.fetcher.download(
            bulk_facts.SUBMISSIONS_URL, self.tmp / SUBMISSIONS_FILE, max_bytes=MAX_BULK_BYTES
        )
        log.info(
            "selection_stage",
            stage="downloaded",
            facts_bytes=facts.size,
            submissions_bytes=filers.size,
        )
        return facts.path, filers.path

    def _listed(self) -> uni.Listed:
        rows = tickers.read_listings(self.fetcher.get(tickers.MAP_URL).body)
        return uni.listed(rows.rows)

    # ------------------------------------------------------------------------------ stage 1
    def _stage_one(
        self, listed: uni.Listed, filers: BulkArchive, facts: BulkArchive, tally: _Tally
    ) -> tuple[list[uni.Member], list[_Due]]:
        """The universe and stage 1, company by company: one entry of each zip at a time."""
        config = self.settings.candidates
        outcomes: list[uni.Member | uni.Exclusion] = []
        waiting: list[_Due] = []
        for company in listed.companies:
            # An entry not as the SEC publishes it fails the whole selection (sad §11 R3).
            found = bulk_facts.submissions(filers, company.cik)
            outcome = uni.admit(company, found)
            if isinstance(outcome, uni.Member) and found is not None:
                member = outcome
                entry = bulk_facts.facts(facts, company.cik, fig.CONCEPTS)
                try:
                    figures = fig.figures(entry) if entry is not None else None
                    short = uni.enough_years(figures)
                    if short is not None or figures is None:
                        outcome = short or "FEW_YEARS"
                    else:
                        health = checks.stage_one(member, figures, found, config, self.day)
                        if checks.going_concern_due(health):
                            waiting.append(_Due(member=member, figures=figures, health=health))
                        else:
                            tally.add(health)
                except ValueError as exc:
                    # Read, but refused by a figure's or a check's own rule — two spans that do
                    # not meet, say: that company stays in the universe unchecked, and the others
                    # go on, as a purchase the scoring refuses does in the collection.
                    self._unchecked(tally, member, "stage_one", exc)
            outcomes.append(outcome)
        universe = uni.count(listed, outcomes)
        log.info(
            "selection_stage",
            stage="universe",
            listed=universe.listed,
            elsewhere=listed.elsewhere,
            members=len(universe.members),
            excluded=universe.excluded,
        )
        log.info(
            "selection_stage",
            stage="stage_one",
            members=len(universe.members),
            going_concern_due=len(waiting),
            unchecked=tally.unchecked,
        )
        return list(universe.members), waiting

    @staticmethod
    def _unchecked(tally: _Tally, member: uni.Member, stage: str, exc: ValueError) -> None:
        tally.unchecked += 1
        log.warning(
            "company_unchecked",
            issuer_cik=member.cik,
            ticker=member.ticker,
            stage=stage,
            reason=why(exc),
        )

    def _going_concern(
        self, waiting: Sequence[_Due], tally: _Tally
    ) -> list[tuple[rank.Healthy, Health]]:
        """The latest 10-K of each company that passed every other check (t08). The SEC failing to
        give one fails the selection; one the SEC says is not there, one too large or with no
        text is the company's unknown, and fails it alone."""
        healthy: list[tuple[rank.Healthy, Health]] = []
        found = unreadable = 0
        for company in waiting:
            url = company.health.tenk_url
            try:
                reading = going_concern.check(self.fetcher, url)
            except ValueError as exc:
                # A 10-K whose submissions name no main document: its folder is no document.
                reading = going_concern.Unreadable(url=url, kind="content", reason=str(exc))
            if isinstance(reading, going_concern.Unreadable) and reading.kind == "fetch":
                raise SelectionFailed(
                    f"the SEC: the latest 10-K of {company.member.ticker} could not be read: "
                    f"{reading.reason} ({url})"
                )
            found += isinstance(reading, going_concern.Found)
            unreadable += isinstance(reading, going_concern.Unreadable)
            try:
                health = checks.with_going_concern(company.health, reading)
                kept = rank.Healthy(member=company.member, figures=company.figures)
            except ValueError as exc:
                # A reading of another address than the one asked — a redirect: not checked.
                self._unchecked(tally, company.member, "going_concern", exc)
                continue
            tally.add(health)
            if health.healthy:
                healthy.append((kept, health))
        log.info(
            "selection_stage",
            stage="going_concern",
            read=len(waiting),
            found=found,
            unreadable=unreadable,
            healthy=len(healthy),
        )
        return healthy

    # ------------------------------------------------------------------------------ stage 2
    def _stage_two(self, healthy: Sequence[rank.Healthy]) -> rank.StageTwo:
        """Stage 2 on one connection to the broker, of the selection's own client id, and the free
        source; either one that cannot be had is not asked, and its companies count so (t10)."""
        switch = self.settings.sources.broker
        with ExitStack() as stack:
            free = stack.enter_context(self.sources.free())
            broker: Broker | None = None
            broker_off: str | None = None
            if not switch.enabled:
                broker_off = f"switched off: {switch.reason}"
            elif healthy:
                try:
                    broker = stack.enter_context(self.sources.broker())
                    broker.health_check()
                except BrokerError as exc:
                    broker, broker_off = None, why(exc)
            stage = rank.stage_two(
                healthy,
                self.day,
                broker=broker,
                free=None if isinstance(free, str) else free,
                config=self.settings.candidates,
            )
        log.info(
            "selection_stage",
            stage="stage_two",
            healthy=stage.healthy,
            priced=stage.priced,
            reasonable=None if stage.ranked is None else stage.ranked.reasonable,
            shown=stage.shown,
            broker_off=broker_off,
            free_off=free if isinstance(free, str) else None,
            failure=stage.failure,
        )
        return stage

    # ----------------------------------------------------------------- the additions (drop 1)
    def _additions(
        self,
        found: Sequence[rank.Candidate],
        figures: Mapping[str, fig.Figures],
        reread: _Reread,
    ) -> dict[str, _Additions]:
        """Each candidate's dividend and growth, by CIK (candidates-additions t04). Each is isolated
        (N5): a rule that refuses its figures leaves that addition "unknown" — a dividend never "no"
        — and latest quarters that cannot be read leave the dividend and its yield standing with no
        cut mark, as the rule has it without them; each with a warning, and nothing else is
        touched."""
        config = self.settings.candidates
        additions: dict[str, _Additions] = {}
        failed = 0
        for candidate in found:
            company = figures[candidate.cik]
            latest: fig.ReportQuarters | None = None
            if div.reads_quarters(company.dividends):
                try:
                    latest = reread.latest_quarters(candidate.cik)
                except (ValueError, BulkUnreadable, OSError) as exc:
                    failed += 1
                    _failed(candidate, "dividend_mark", exc)
            try:
                dividend = div.dividend(
                    company.dividends,
                    company.dividends_before,
                    latest,
                    candidate.market_value,
                    jump_ratio=config.dividend_jump_ratio,
                    cut_ratio=config.dividend_cut_ratio,
                )
            except ValueError as exc:
                failed += 1
                reason = _failed(candidate, "dividend", exc)
                dividend = div.Dividend(state="UNKNOWN", why=reason)
            try:
                growth = grow.growth(company.years, config.growing_min_cagr)
            except ValueError as exc:
                failed += 1
                _failed(candidate, "growth", exc)
                growth = UNKNOWN_GROWTH
            additions[candidate.cik] = _Additions(
                dividend=dividend,
                growth=growth,
                figures=(
                    *((used.name, used.figure) for used in dividend.used),
                    *(("revenue", revenue) for revenue in growth.revenues),
                ),
            )
        dividends = Counter(a.dividend.state for a in additions.values())
        labels = Counter(a.growth.label for a in additions.values())
        log.info(
            "selection_stage",
            stage="additions",
            candidates=len(additions),
            dividend_yes=dividends["YES"],
            dividend_no=dividends["NO"],
            dividend_unknown=dividends["UNKNOWN"],
            unknown_why={
                c.ticker: additions[c.cik].dividend.why
                for c in found
                if additions[c.cik].dividend.state == "UNKNOWN"
            },
            growing=labels["GROWING"],
            steady=labels["STEADY"],
            shrinking=labels["SHRINKING"],
            no_label=labels[None],
            failed=failed,
        )
        return additions


    # ------------------------------------------------------------- the conclusions (drop 2)
    def _conclusions(
        self, found: Sequence[rank.Candidate], reread: _Reread
    ) -> tuple[Conclusion, ...]:
        """Each candidate's latest report conclusion (candidates-additions t10; PRD AC-07): not
        news, its missing figures waiting from now. A quarter already concluded — a candidate kept
        from last month — is left as stored, for the watch to keep. Each is isolated (N5): one
        that cannot be worked out is logged and left for the watch, and the rest go on."""
        config = self.settings.candidates
        margins = report.Margins.of(config)
        now = self.now()
        asking = _Asking(self.store, self.fetcher, config.max_estimate_requests, now)
        worked: list[Conclusion] = []
        kept = unframed = failed = 0
        for candidate in found:
            try:
                filings = reread.submissions(candidate.cik)
                latest = self._latest_report(candidate.cik, reread, filings)
                if latest is None:
                    unframed += 1
                    continue
                period_end = latest.period_end
                if self.store.conclusion(candidate.cik, period_end) is not None:
                    kept += 1
                    continue
                estimates, asked = asking.estimates(candidate.ticker, period_end)
                reading = latest.read(filings, estimates, margins)
                facts_missing = "MISSING" in (reading.revenue_fact.state, reading.margin_fact.state)
                retry = config.report_retry_days
                worked.append(
                    report.conclusion(
                        reading,
                        ticker=candidate.ticker,
                        # The facts were read today: a figure not among them is one day missed.
                        facts=report.waiting(facts_missing, 1, now, retry),
                        eps=report.eps_waiting(
                            asked, reading.eps.state == "MISSING", 0, now, retry
                        ),
                        news=False,
                    )
                )
            except (ValueError, BulkUnreadable, OSError) as exc:
                failed += 1
                _failed(candidate, "conclusion", exc)
        states = Counter(c.eps_state for c in worked)
        log.info(
            "selection_stage",
            stage="conclusions",
            candidates=len(found),
            worked_out=len(worked),
            kept=kept,
            unframed=unframed,
            requests=asking.sent,
            requests_left=asking.left,
            source_stopped=asking.stopped,
            eps_pending=states["PENDING"],
            no_estimate=states["NO_ESTIMATE"],
            failed=failed,
        )
        return tuple(worked)

    @staticmethod
    def _latest_report(cik: str, reread: _Reread, filings: Submissions) -> _Latest | None:
        """The candidate's latest 10-Q or 10-K already filed (AC-07): the one ending its twelve
        months in the facts — unless its filings list a later one, read from the facts if they hold
        it, else from its filing alone, its figures not readable yet (AC-12)."""
        quarters = reread.latest_quarters(cik)
        newest = report.latest_filed(filings)
        if newest is not None and (quarters is None or report.later(newest, quarters.quarter.end)):
            later = reread.report_quarters(cik, newest.accession)
            return _Latest(quarters=later) if later is not None else _Latest(filing=newest)
        return None if quarters is None else _Latest(quarters=quarters)


@dataclass(frozen=True, slots=True)
class _Latest:
    """A candidate's latest report: its quarters from the facts, or its filing alone."""

    quarters: fig.ReportQuarters | None = None
    filing: bulk_facts.Filing | None = None

    @property
    def period_end(self) -> date:
        if self.quarters is not None:
            return self.quarters.quarter.end
        assert self.filing is not None and self.filing.report_date is not None
        return self.filing.report_date

    def read(
        self,
        filings: Submissions,
        estimates: Sequence[EstimateRecord],
        margins: report.Margins,
    ) -> report.ReportReading:
        if self.quarters is not None:
            return report.read_report(self.quarters, filings, estimates, margins)
        assert self.filing is not None
        unread = report.unread_report(self.filing, filings, estimates, margins)
        assert unread is not None  # chosen for the period it names
        return unread


class _Asking:
    """The estimate's source as a run asks it (PRD N3): only for a quarter whose results are not
    kept, within what is left of the day's count — from midnight Kyiv — of the settings' most, each
    request the fetcher sends recorded, its retries included; none that never left the host. At the
    first answer that is not one — the limit note, a refusal, a source that does not answer — it is
    asked no more this run."""

    def __init__(self, store: CandidateStore, fetcher: Fetcher, most: int, now: datetime) -> None:
        self._store = store
        self._fetcher = fetcher
        self._now = now
        midnight = datetime.combine(now.astimezone(KYIV).date(), time(), tzinfo=KYIV)
        today = store.requests_since(midnight - timedelta(microseconds=1))
        self.left = max(0, most - today)
        self.sent = 0
        self.stopped: str | None = None

    def estimates(
        self, ticker: str, period_end: date
    ) -> tuple[list[EstimateRecord], EstimateOutcome | None]:
        """The quarters kept for ``ticker`` — after asking, if it was asked — and what the ask came
        to; None when it was not asked: its quarter's results kept, or nothing left to ask with."""
        kept = self._store.estimates(ticker)
        matched = report.match_estimate(kept, period_end)
        if matched is not None and matched.reported_eps is not None:
            return kept, None
        if self.left <= 0 or self.stopped is not None:
            return kept, None
        before = self._fetcher.sent().get("earnings", 0)
        answer = eps_history.read_history(self._fetcher, ticker)
        sent = self._fetcher.sent().get("earnings", 0) - before
        if sent:
            quarters = [Estimate.model_validate(q.model_dump()) for q in answer.quarters]
            self._store.record_estimate_request(
                ticker, answer.outcome, self._now, quarters, sent=sent
            )
            self.sent += sent
            self.left = max(0, self.left - sent)
        if answer.outcome not in ("ANSWERED", "NO_QUARTERS"):
            self.stopped = f"{answer.outcome}: {answer.reason}"
            return kept, answer.outcome
        return self._store.estimates(ticker), answer.outcome


# Growth an addition failed for: both figures unknown, no label (AC-05).
UNKNOWN_GROWTH: Final = grow.Growth(
    last_year=None, cagr3=None, label=None, last_year_why=grow.UNKNOWN, cagr3_why=grow.UNKNOWN
)


def _failed(found: rank.Candidate, addition: str, exc: Exception) -> str:
    """An addition that failed for one candidate, logged: why, in words."""
    reason = why(exc)
    log.warning(
        "candidate_addition_failed",
        issuer_cik=found.cik,
        ticker=found.ticker,
        addition=addition,
        reason=reason,
    )
    return f"not worked out: {reason}"


def _candidate(found: rank.Candidate, health: Health, additions: _Additions) -> Candidate:
    """A candidate as stored: stage 2's price and ratios, stage 1's measures, drop 1's dividend
    and growth, every figure's filing (PRD N5, N7)."""
    margin = _outcome(health, "margin").parts
    debt = _outcome(health, "debt")
    ratio = debt.value
    if ratio is None and debt.parts.get("net_debt") == 0:
        # Debt equal to cash: no net debt, whatever the earnings it is divided by.
        ratio = 0.0
    figures = _figures(health, found, additions.figures)
    dividend, growth = additions.dividend, additions.growth
    return Candidate(
        rank=found.rank,
        cik=found.cik,
        ticker=found.ticker,
        price=found.price.close,
        price_session=found.price.session,
        price_source=found.price.source,
        market_value=found.market_value,
        pe=found.pe,
        pfcf=found.pfcf,
        roc=_measure(health, "roc"),
        margin=margin["margin"],
        margin_avg5=margin["average"],
        # None: net cash with no earnings before depreciation above zero to divide by (t07).
        net_debt_to_ebitda=ratio,
        fcf_years=int(_measure(health, "fcf")),
        # None: no revenue above zero five years before.
        revenue_growth5=_outcome(health, "revenue").value,
        tenk_url=health.tenk_url,
        newest_filed=max(f.filed for f in figures),
        figures=figures,
        dividend=dividend.state,
        dividend_yield=dividend.dividend_yield,
        dividend_mark=dividend.mark,
        revenue_growth1=growth.last_year,
        revenue_cagr3=growth.cagr3,
        growth_label=growth.label,
        revenue_growth1_why=growth.last_year_why,
        revenue_cagr3_why=growth.cagr3_why,
    )


def _outcome(health: Health, check: checks.CheckName) -> checks.Outcome:
    outcome = health.outcome(check)
    if outcome is None:
        raise ValueError(f"{health.cik}: a candidate without its {check} check")
    return outcome


def _measure(health: Health, check: checks.CheckName) -> float:
    value = _outcome(health, check).value
    if value is None:
        raise ValueError(f"{health.cik}: its {check} check passed with no value")
    return value


def _figures(health: Health, found: rank.Candidate, added: Sequence[Named]) -> tuple[Figure, ...]:
    """Every figure the candidate's checks, its price and drop 1's additions read, once for each
    filing its value came from — a sum of tags or twelve months from two filings names both — in the
    order read. Debt taken as nothing is named "no debt reported" with the 10-K that shows none
    (AC-03); a dividend read from an absence, "no dividend reported" with the report that ends its
    twelve months (candidates-additions AC-02)."""
    kept: dict[tuple[str, date, str], Figure] = {}

    def add(name: str, figure: fig.Known | fig.NoDebtReported | fig.NoDividend) -> None:
        if isinstance(figure, fig.Known):
            cites = report.cited(name, figure)
        else:
            # Debt or a dividend read from an absence: the report that shows none (AC-03, AC-02).
            if isinstance(figure, fig.NoDebtReported):
                name = "no_debt_reported"
            cites = (
                Figure(
                    name=name,
                    value=figure.value,
                    period_end=figure.end,
                    accession=figure.accession,
                    form=figure.form,
                    filed=figure.filed,
                ),
            )
        for cite in cites:
            kept.setdefault((cite.name, cite.period_end, cite.accession), cite)

    for outcome in health.outcomes:
        for used in outcome.used:
            add(used.name, used.figure)
    add("shares", found.shares)
    for name, twelve_months in (
        ("trailing_net_income", found.net_income),
        ("trailing_free_cash_flow", found.free_cash_flow),
    ):
        if isinstance(twelve_months, fig.Known):
            add(name, twelve_months)
    for name, figure in added:
        add(name, figure)
    return tuple(kept.values())


# ------------------------------------------------------------------------------- the watch


def watch(
    store: CandidateStore,
    *,
    fetcher: Fetcher,
    config: CandidatesConfig,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    """The latest successful selection's candidates, each one's current filings read from the SEC
    (AC-11): a warning sign filed since the selection is a finding, recorded once however often it
    is found; and its report conclusion brought up to date (candidates-additions t11). How many
    warning signs were new; none with no selection yet. A company the SEC does not answer for is
    counted and left for the next day's watch."""
    latest = store.latest_selection()
    if latest is None:
        log.info("selection_watch", selection_id=None, candidates=0, read=0, unread=0, new=0)
        return 0
    moment = now()
    today = moment.astimezone(KYIV).date()
    # The bulk files are rebuilt nightly, so the ones the selection read may lack the last filings
    # of the day before it: a sign filed then is new to it, and one it saw kept its company out.
    since = latest.started_at.astimezone(KYIV).date() - timedelta(days=1)
    reports = _Reports(
        store,
        fetcher,
        config,
        moment,
        selection_id=latest.id,
        selection_day=latest.started_at.astimezone(KYIV).date(),
        ciks=[c.cik for c in latest.candidates],
    )
    read = new = 0
    unread: dict[str, str] = {}
    for candidate in latest.candidates:
        url = SUBMISSIONS_API.format(cik=candidate.cik)
        try:
            found = bulk_facts.read_submissions(fetcher.get(url).body, candidate.cik)
        except (FetchError, BulkUnreadable) as exc:
            unread[candidate.ticker] = why(exc)
            continue
        read += 1
        for finding in new_signs(found, since, today):
            if store.add_finding(latest.id, finding):
                new += 1
                log.warning(
                    "candidate_warning_sign",
                    selection_id=latest.id,
                    issuer_cik=candidate.cik,
                    ticker=candidate.ticker,
                    what=finding.what,
                    filing_url=finding.filing_url,
                    filed=finding.filed.isoformat(),
                )
        reports.revisit(candidate.cik, candidate.ticker, found)
    log.info(
        "selection_watch",
        selection_id=latest.id,
        month=latest.month,
        since=since.isoformat(),
        candidates=len(latest.candidates),
        read=read,
        unread=len(unread),
        unread_why=unread,
        new=new,
        reports=reports.counts(),
    )
    return new


class _Reports:
    """The watch's report conclusions (candidates-additions t11; sad.md §6 *The daily watch*): for
    each candidate, what :func:`report.refresh` says to do — the company's facts read, the estimate
    asked — and the conclusion :func:`report.revisit` comes to, stored with a Findings line when it
    is told, one transaction a company. Each is isolated (N5): a read that fails leaves the stored
    conclusion as it was, counting no day missed; a rule or the store refusing is logged, and the
    warning signs and the other companies stand."""

    def __init__(
        self,
        store: CandidateStore,
        fetcher: Fetcher,
        config: CandidatesConfig,
        now: datetime,
        *,
        selection_id: int,
        selection_day: date,
        ciks: Sequence[str],
    ) -> None:
        self._store = store
        self._fetcher = fetcher
        self._config = config
        self._now = now
        self._today = now.astimezone(KYIV).date()
        self._selection_id = selection_id
        self._selection_day = selection_day
        self._margins = report.Margins.of(config)
        self._asking = _Asking(store, fetcher, config.max_estimate_requests, now)
        self._moved: Counter[str] = Counter()
        self._unread: list[str] = []
        self._failed: list[str] = []
        self._told = 0
        self._stored: dict[str, ConclusionRecord] | None
        try:
            self._stored = store.latest_conclusions(ciks)
        except ValueError as exc:  # a stored row its model refuses: no conclusion moves today
            self._stored = None
            log.warning("candidate_report_failed", issuer_cik=None, ticker=None, reason=why(exc))

    def revisit(self, cik: str, ticker: str, found: Submissions) -> None:
        if self._stored is None:
            return
        try:
            saved = self._revisit(cik, ticker, found)
        except (ValueError, BulkUnreadable, OSError) as exc:
            self._failed.append(ticker)
            log.warning("candidate_report_failed", issuer_cik=cik, ticker=ticker, reason=why(exc))
            return
        if saved is None or saved[0].change is None:
            return
        result, conclusion, words = saved
        assert result.change is not None
        self._moved[result.change] += 1
        self._told += result.told
        log.info(
            "candidate_report",
            issuer_cik=cik,
            ticker=ticker,
            quarter=conclusion.quarter,
            change=result.change,
            improved=conclusion.improved,
            news=conclusion.news,
            told=words if result.told else None,
        )

    def _revisit(
        self, cik: str, ticker: str, found: Submissions
    ) -> tuple[Saved, Conclusion, str | None] | None:
        assert self._stored is not None
        config = self._config
        # The company's latest row goes to refresh alone: past it, only ``todo.stored`` — the
        # quarter's own row, None for a new report — is read.
        todo = report.refresh(self._stored.get(cik), found, self._today, config.report_retry_days)
        if todo is None:
            return None
        read: fig.ReportQuarters | None = None
        facts_read = False
        if todo.reads_facts or todo.amendment is not None:
            try:
                entry = company_facts(self._fetcher, cik, fig.CONCEPTS)
            except (FetchError, BulkUnreadable) as exc:
                self._unread.append(ticker)
                log.warning(
                    "candidate_report_unread", issuer_cik=cik, ticker=ticker, reason=why(exc)
                )
                if todo.stored is not None:
                    return None  # as it was: tried again tomorrow, no day missed
            else:
                facts_read = True
                amended = (
                    None
                    if todo.amendment is None
                    else fig.report_quarters(entry, todo.amendment.accession)
                )
                if amended is not None and todo.amendment is not None:
                    # The amendment's figures are in the facts: read in its original's place.
                    todo = todo.model_copy(
                        update={"filing": todo.amendment, "reads_facts": True, "amendment": None}
                    )
                    read = amended
                elif todo.reads_facts:
                    read = fig.report_quarters(entry, todo.filing.accession)
        if not todo.pending and todo.amendment is not None:
            return None  # an amendment the facts lack, and nothing waiting: tomorrow, perhaps
        amending = todo.stored is not None and todo.filing.form.endswith("/A") and todo.reads_facts
        if todo.asks:
            estimates, asked = self._asking.estimates(ticker, todo.period_end)
        else:
            estimates, asked = self._store.estimates(ticker), None
        # News is decided when a report is first shown, or an amendment shown in its place; else
        # the stored one stands, as the store keeps it. A new report's quarter has no row yet: an
        # older quarter's flag — a catch-up's "not news" — is not its own.
        news = (
            report.is_news(
                todo.filing.filed, self._selection_day, self._today, config.report_news_days
            )
            if todo.stored is None or amending
            else todo.stored.news
        )
        conclusion = report.revisit(
            todo,
            ticker=ticker,
            read=read,
            facts_read=facts_read,
            submissions=found,
            estimates=estimates,
            asked=asked,
            margins=self._margins,
            now=self._now,
            retry_days=config.report_retry_days,
            news=news,
        )
        if conclusion is None:
            return None
        told_before = report.was_told(todo.stored) and not amending
        said: list[str] = []

        def words(change: ConclusionChange) -> Finding | None:
            text = report.line(conclusion, change, told_before=told_before)
            if text is None:
                return None
            said.append(text)
            return Finding(
                cik=cik,
                kind="REPORT",
                what=text,
                filing_url=conclusion.report_url,
                filed=conclusion.filed,
            )

        saved = self._store.save_and_tell(conclusion, self._now, self._selection_id, words)
        return saved, conclusion, said[0] if said else None

    def counts(self) -> dict[str, object]:
        """What the watch did of the conclusions, for its log line."""
        return {
            "moved": dict(self._moved),
            "told": self._told,
            "unread": self._unread,
            "failed": self._failed,
            "requests": self._asking.sent,
            "requests_left": self._asking.left,
            "source_stopped": self._asking.stopped,
        }


def new_signs(found: Submissions, since: date, today: date) -> list[Finding]:
    """The warning signs a company's current filings show that were filed from ``since`` to
    ``today``, each a finding with the filing that shows it (t07's checks)."""
    signs: list[Finding] = []
    for check, words, item in WATCHED:
        for evidence in check(found, today).found:
            if evidence.filed < since:
                continue
            what = f"{words}: {evidence.form}" + (f" item {item}" if item else "")
            signs.append(
                Finding(
                    cik=found.cik,
                    kind="WARNING",
                    what=what,
                    filing_url=evidence.url,
                    filed=evidence.filed,
                )
            )
    return signs


# ---------------------------------------------------------------------------- the sources


@dataclass(frozen=True)
class _Patient:
    """The free source as stage 2 asks it: ``disclosures.db`` held busy past the wait — the
    collection writing — pauses it, as a spent month does, rather than ending the selection."""

    prices: FreePrices
    db: str

    def traded(self, instrument: str, ticker: str, first: date, last: date) -> Traded:
        try:
            return self.prices.traded(instrument, ticker, first, last)
        except sqlite3.OperationalError as exc:
            if not disclosure_store.is_busy(exc):
                raise
            raise PricingPaused(f"{self.db} held busy past the wait: {exc}") from exc


@contextmanager
def free_prices(
    settings: Settings, fetcher: Fetcher, now: Callable[[], datetime]
) -> Iterator[FreeSource]:
    """The free source for one selection, counted against the month in ``disclosures.db`` as the
    collection's asks are (t10); or why it is not asked: switched off, no key, or a file the
    collection has not made or migrated — which the selection never does."""
    switch = settings.sources.prices
    path = settings.paths.disclosures_db
    if not switch.enabled:
        yield f"switched off: {switch.reason}"
        return
    if settings.secrets.tiingo_api_key is None:
        yield "no TIINGO_API_KEY in the secrets"
        return
    try:
        # Version 1 has the month's count, which is all the selection writes.
        unreadable = disclosure_store.unreadable_reason(path, needs=1)
    except sqlite3.OperationalError as exc:
        unreadable = f"{path.name} held busy past the wait: {exc}"
    if unreadable is not None:
        yield unreadable
        return
    with DisclosureStore(path) as store:
        yield _Patient(FreePrices(settings, fetcher, store, now=now), path.name)


# ---------------------------------------------------------------------------- the last step


def tries_told(
    attempts: Sequence[Attempt], settings: Settings, written: messages.Written
) -> list[Outgoing]:
    """Each finished attempt at the month's selection as its message, the oldest first, each keyed
    by its row (PRD AC-14, AC-08): a failed try with why — its reason as recorded, in plain words —
    and when it is tried again, or that it is not; a selection made with how many it shows and the
    tries that failed since the month's last success, or since the month began. One still RUNNING is
    another run's at work, or killed: told by the run that ends it, if one does."""
    weekday = settings.candidates.selection_weekday
    out: list[Outgoing] = []
    made = False
    failed_since = 0
    for a in attempts:
        month = date.fromisoformat(f"{a.month}-01")
        if a.status == "OK":
            ready = messages.SelectionReady(
                month=month, shown=a.shown or 0, failed_tries=failed_since
            )
            out.append(changes.selection_made(ready, a.started_at, written, selection_id=a.id))
            made, failed_since = True, 0
        elif a.status == "FAILED":
            failed = messages.SelectionFailed(
                month=month,
                reason=ending.in_words(a.reason or "no reason was recorded"),
                weekday=weekday,
                succeeded=made,
            )
            out.append(changes.selection_failed(failed, a.started_at, written, selection_id=a.id))
            failed_since += 1
    return out


def queue_day(
    outbox: NotificationStore,
    written: messages.Written,
    *,
    store: CandidateStore | None,
    settings: Settings,
    started: datetime,
    began: Sequence[int] = (),
    crash: str | None = None,
) -> None:
    """The selection's own step in :func:`notify.ending.finish` (PRD AC-08, AC-14; data-model.md
    § Failing and back). What ``candidates.db`` holds of this month's selection is told by key,
    whichever run reads it first — every run reads it, the daily watch's included — so a message
    lost to a failed last step, a stop or a crossing of midnight is told by the next run, and a hand
    run's try beside the timer's is told once. Then the run's standing: a crash outside a selection
    — before its row existed, or in the watch — is the selection's failure, of the one class
    ``crash``, so the first in a row is told and the rest counted;
    a run with no crash is a good one, and the first after failures is told. A crash inside one of
    this run's selections (``began``) is that try's, told by its key. ``store`` is None when the run
    ended before opening it; ``started`` is the run's start."""
    attempts: list[Attempt] = []
    if store is not None:
        attempts = store.month_attempts(month_of(written.now.astimezone(KYIV).date()))
        outbox.queue(tries_told(attempts, settings, written))
    if crash is None:
        returned = changes.back(outbox.standing("selection"), started, written)
        if returned is not None:
            outbox.record_return(returned)
    elif not any(a.id in began and a.status == "FAILED" for a in attempts):
        told = messages.RunFailure(process="selection", at=started, reason=crash)
        # Its standing hears only of crashes outside a selection — its tries are told by their keys —
        # so its failures are of one class, and a row of them is told once (AC-07, AC-08).
        outbox.record_failure("selection", changes.failed(told, written), {kinds.CRASH})


def tell(
    settings: Settings,
    store: CandidateStore | None,
    *,
    started: datetime,
    began: Sequence[int] = (),
    crash: str | None = None,
    fetcher: Fetcher | None = None,
    now: Callable[[], datetime] = ending.utc_now,
) -> None:
    """The selection's last step: :func:`queue_day` in the frame every run ends with
    (:func:`notify.ending.finish`) — then what waits is sent, whichever process queued it, and the
    run reported to its check. Never ``state.db`` (PRD N7). It never changes the run's outcome or
    exit code (sad §4)."""
    step = partial(
        queue_day, store=store, settings=settings, started=started, began=began, crash=crash
    )
    ending.finish("selection", settings, step, fetcher=fetcher, now=now)


def real_sources(settings: Settings, fetcher: Fetcher) -> Sources:
    """The real ones: the gateway as the selection's own client, and Tiingo."""
    return Sources(
        broker=lambda: IbkrConnector(settings, client="selection"),
        free=lambda: free_prices(settings, fetcher, lambda: datetime.now(timezone.utc)),
    )


def _arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m trading_agent.selection",
        description="The month's selection when it is due, otherwise the watch (candidates t11).",
    )
    parser.add_argument(
        "--now",
        action="store_true",
        help="form this month's selection now, whatever the day: a hand run (make select NOW=1)",
    )
    # A wrong argument exits 2 with the usage, before anything is opened.
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _arguments(sys.argv[1:] if argv is None else argv)
    started = datetime.now(timezone.utc)
    settings: Settings | None = None
    crash: str | None = None
    began: list[int] = []
    code = EXIT_FATAL
    with ExitStack() as stack:
        store: CandidateStore | None = None
        try:
            # Inside the guard: settings that do not load, or a logs directory that cannot be
            # written, must exit 3 like any crash — uncaught, Python exits 1, which reads as a
            # failed selection.
            settings = load_settings()
            setup_logging(settings.paths.logs_dir, settings.secrets.log_level, "select")
            log_retired_keys(settings)
            path = settings.paths.candidates_db
            apply_candidates_migrations(path)
            store = stack.enter_context(CandidateStore(path))
            fetcher = stack.enter_context(Fetcher(settings))
            ok = run(
                settings,
                store,
                fetcher=fetcher,
                sources=real_sources(settings, fetcher),
                at_once=arguments.now,
                began=began,
            )
            code = EXIT_OK if ok else EXIT_FAILED
        except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
            log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
            crash = ending.crashed(exc)
        # The exit code is the work's, decided above; the last step reads back with the store
        # still open, inside its own guard (sad §4).
        if settings is not None:
            tell(settings, store, started=started, began=began, crash=crash)
    return code


if __name__ == "__main__":
    stop_on_sigterm()
    sys.exit(main())
