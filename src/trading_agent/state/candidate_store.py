"""The store for ``candidates.db`` (candidates sad §4): the monthly selections, the companies of
each one's universe, the candidates it shows and the findings about them. Only the selection writes
the file; the hourly cycle reads it read-only, as it reads ``disclosures.db``. Raw SQL lives only in
the ``state`` package.

A selection is stored in two steps: :meth:`CandidateStore.start_selection` when it begins, then one
transaction that finishes it — :meth:`~CandidateStore.finish_selection` with everything it found, or
:meth:`~CandidateStore.fail_selection` with its reason and its funnel as far as it got. Nothing in
between is kept, so a failed selection never leaves half a list (sad §6).

From version 4 (candidates-additions drop 2) it also keeps each candidate's report conclusions, by
company and quarter across selections, what the estimate's source answered and every request made to
it (candidates-additions data-model.md). A conclusion's ``shown_at`` and ``change`` move together,
when it is first stored or one of its three facts changes state, and at no other time; the store
names the change from what moved, and keeps ``news`` as first decided, or as an amendment decides it
again: the day summary names what moved since the previous one (sad.md §6).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Final, Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_agent.config import CandidatesConfig

from .disclosure_store import is_busy
from .handle import Handle
from .migrations import read_version, utc_text, utcnow

Status = Literal["RUNNING", "OK", "FAILED"]
# How a failed selection's reason begins when it was stopped — `systemctl stop`, its unit's time
# limit — rather than failing: the selection writes it, and the Log tab reads it as a stop (t11).
STOPPED: Final = "stopped before it finished"
PriceSource = Literal["BROKER", "TIINGO"]
# REPORT from version 4: a report conclusion that is news, new or changed (additions AC-15).
FindingKind = Literal["WARNING", "NOTE", "REPORT"]
# Drop 1 of the candidates additions (candidates.db versions 2 and 3; PRD AC-01 - AC-05).
Dividend = Literal["YES", "NO", "UNKNOWN"]
DividendMark = Literal["ONE_OFF", "CUT"]  # CUT wins when both hold (sad.md §8)
GrowthLabel = Literal["GROWING", "STEADY", "SHRINKING"]
# Why a growth figure is not given (AC-05; version 3): too few fiscal years, or a revenue unknown or
# not above zero — the growth rule's own codes.
GrowthWhy = Literal["TOO_FEW_YEARS", "UNKNOWN"]
# Drop 2 (version 4; PRD AC-06 - AC-13). A fact compared beyond its margin is IMPROVED or WORSE,
# within it UNCHANGED; PENDING is tried again for the settings' report_retry_days, then reads
# UNKNOWN for a figure no filing gives, NO_ESTIMATE for an estimate the source does not give.
FactState = Literal["IMPROVED", "UNCHANGED", "WORSE", "PENDING", "UNKNOWN"]
EpsState = Literal["IMPROVED", "UNCHANGED", "WORSE", "PENDING", "NO_ESTIMATE"]
ReportForm = Literal["10-Q", "10-K", "10-Q/A", "10-K/A"]
AnnouncedFrom = Literal["8-K", "ALPHA_VANTAGE"]
# Why a conclusion was last shown: first stored, or a fact's state changed — its figures came, its
# estimate came, an amendment changed a fact, or a pending fact settled as unknown or no estimate.
# The store names it from what moved (``_change``).
ConclusionChange = Literal["NEW", "FIGURES_CAME", "ESTIMATE_CAME", "AMENDED", "SETTLED"]
# What a request to the estimate's source came to: earnings.history's outcomes, a test holding the
# two equal (the state package imports nothing of the sources).
EstimateOutcome = Literal["ANSWERED", "NO_QUARTERS", "LIMIT", "REFUSED", "FAILED"]
_KNOWN: Final = frozenset({"IMPROVED", "UNCHANGED", "WORSE"})
# One quarter as two sources date it: the SEC's report date and the facts' quarter end may be days
# apart for a 52/53-week year, which ends on a weekday near its month's end.
SAME_QUARTER: Final = timedelta(days=7)

# The SEC's identifiers, so a malformed one is refused before it keys anything.
_CIK = r"^\d{10}$"
_ACCESSION = r"^\d{10}-\d{2}-\d{6}$"
# A link the dashboard can show as one: a filing's address, never a script or a relative path.
_URL = r"^https://\S+$"
_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_QUARTER = r"^Q[1-4] FY\d{4}$"

# Strict: a value of the wrong type — "N/A" where a ratio belongs — is refused rather than coerced,
# and nothing in SQLite would refuse it later (its tables are not STRICT). Rows read back are
# validated lax, since SQLite gives dates as text.
_ROW = ConfigDict(frozen=True, extra="forbid", strict=True)
_RECORD = ConfigDict(frozen=True, extra="forbid")

Count = Annotated[int, Field(ge=0)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Text = Annotated[str, Field(min_length=1)]
Days = Annotated[int, Field(ge=1, le=120)]  # a quarter's length: 13 weeks, or 14 in a 53-week year


class Funnel(BaseModel):
    """How many companies were left at each stage (AC-07), and the two medians of AC-04.

    A stage a failed selection never reached is None; a stage is reached only after the one before
    it, and never holds more companies than it.
    """

    model_config = _ROW

    universe: Count | None = None
    healthy: Count | None = None
    priced: Count | None = None
    reasonable: Count | None = None
    shown: Count | None = None
    median_pe: Finite | None = None
    median_pfcf: Finite | None = None

    @model_validator(mode="after")
    def _each_stage_from_the_one_before(self) -> Self:
        stages = (self.universe, self.healthy, self.priced, self.reasonable, self.shown)
        for before, after in zip(stages, stages[1:]):
            if after is not None and (before is None or after > before):
                raise ValueError(f"a funnel never widens: {stages}")
        if self.priced is None and (self.median_pe, self.median_pfcf) != (None, None):
            raise ValueError("a median is of priced companies: no median before any is priced")
        return self

    @property
    def complete(self) -> bool:
        return self.shown is not None


class CheckFailures(BaseModel):
    """How many companies left stage 1 at one check: on a known figure, and for want of one, apart
    (AC-03). The check names are the checks' own (t07): 'roc', 'warning:going_concern', ..."""

    model_config = _ROW

    check_name: str = Field(pattern=r"^[a-z][a-z0-9_]*(:[a-z][a-z0-9_]*)?$")
    failed: Count
    unknown: Count


class Company(BaseModel):
    """A company in a selection's universe, with its industry (sad §8): the cycle's SIC for a
    holding."""

    model_config = _ROW

    cik: str = Field(pattern=_CIK)
    ticker: Text
    name: Text
    exchange: Text
    sic: int | None = Field(ge=1, le=9999)  # None: the SEC gives none


class CompanyIndustry(BaseModel):
    """What the cycle needs of a company: its industry for the portfolio column (AC-08), and its
    name for a candidate's row (AC-06)."""

    model_config = _RECORD

    cik: str
    ticker: str
    name: str
    sic: int | None


class Figure(BaseModel):
    """One figure a candidate's checks used, with the filing that reported it (PRD N5)."""

    model_config = _ROW

    name: Text  # as the figures module names it: 'revenue', 'operating_income', ...
    value: Finite
    period_end: date
    accession: str = Field(pattern=_ACCESSION)
    form: Text  # '10-K', '10-Q', '10-K/A', ...
    filed: date


class Candidate(BaseModel):
    """One row shown: rank 1 is the cheapest by P/E (AC-04, AC-06). Every figure with its filing."""

    model_config = _ROW

    rank: int = Field(ge=1)
    cik: str = Field(pattern=_CIK)
    ticker: Text
    price: Positive
    price_session: date
    price_source: PriceSource
    market_value: Positive
    pe: Finite | None
    pfcf: Finite | None
    roc: Finite
    margin: Finite
    margin_avg5: Finite
    # Negative: net cash. None: net cash with no earnings before depreciation above zero to divide
    # by, which passes T4 all the same (t07).
    net_debt_to_ebitda: Finite | None
    fcf_years: Count  # years of free cash flow above zero, of the settings' fcf_years
    # A fraction over the settings' revenue_years. None: no revenue above zero then, which passes T6.
    revenue_growth5: Finite | None
    tenk_url: str = Field(pattern=_URL)
    newest_filed: date
    figures: tuple[Figure, ...] = Field(min_length=1)
    # candidates.db versions 2 and 3 (drop 1), appended in this order. All None on a selection made
    # before drop 1.
    dividend: Dividend | None = None
    dividend_yield: Finite | None = None  # a fraction, with YES only
    dividend_mark: DividendMark | None = None  # with YES only
    revenue_growth1: Finite | None = None  # the last fiscal year, a fraction
    revenue_cagr3: Finite | None = None  # compound, a year, over three fiscal years
    growth_label: GrowthLabel | None = None
    # Version 3.
    revenue_growth1_why: GrowthWhy | None = None  # with no revenue_growth1 only
    revenue_cagr3_why: GrowthWhy | None = None  # with no revenue_cagr3 only

    @model_validator(mode="after")
    def _priced_and_traceable(self) -> Self:
        if self.pe is None and self.pfcf is None:
            raise ValueError(f"{self.ticker}: a candidate has a P/E or a P/FCF (AC-04)")
        if self.dividend != "YES" and (
            self.dividend_yield is not None or self.dividend_mark is not None
        ):
            raise ValueError(f"{self.ticker}: a yield or a mark comes with a dividend paid only")
        if self.dividend == "YES" and not (
            self.dividend_yield is not None and 0 < self.dividend_yield <= 1
        ):
            raise ValueError(f"{self.ticker}: a dividend paid has a yield above 0 and at most 1")
        if self.growth_label is not None and (
            self.revenue_growth1 is None or self.revenue_cagr3 is None
        ):
            raise ValueError(f"{self.ticker}: a growth label stands on both of its figures")
        for figure, why in (
            (self.revenue_growth1, self.revenue_growth1_why),
            (self.revenue_cagr3, self.revenue_cagr3_why),
        ):
            if figure is not None and why is not None:
                raise ValueError(f"{self.ticker}: a growth figure or why it is not, never both")
            # Drop 1 is worked out whole on selection day, or not at all — a selection made before
            # it — so a row never shows a growth cell empty with no reason (AC-05).
            if (self.dividend is None) != (figure is None and why is None):
                raise ValueError(
                    f"{self.ticker}: a dividend and both growth figures, or their whys, are worked "
                    "out together, or none of them"
                )
        newest = max(f.filed for f in self.figures)
        if self.newest_filed != newest:
            raise ValueError(
                f"{self.ticker}: newest_filed is the newest of its figures' filings, {newest}"
            )
        return self


class Finding(BaseModel):
    """A warning sign found on a candidate after its selection (AC-11), or a note of step 2 (AC-15),
    which stands only on its quote (AC-16)."""

    model_config = _ROW

    cik: str = Field(pattern=_CIK)
    kind: FindingKind
    what: Text
    filing_url: str = Field(pattern=_URL)
    filed: date
    quote: Text | None = None

    @model_validator(mode="after")
    def _a_note_has_its_quote(self) -> Self:
        if self.kind == "NOTE" and self.quote is None:
            raise ValueError("a note stands only on its quote (AC-16)")
        if self.kind == "REPORT" and self.quote is not None:
            raise ValueError("a report's line quotes nothing: its figures are the conclusion's")
        return self


class FindingRecord(BaseModel):
    """A finding as stored."""

    model_config = _RECORD

    id: int
    selection_id: int
    cik: str
    kind: FindingKind
    what: str
    filing_url: str
    filed: date
    found_at: datetime
    quote: str | None


OutsideName = Literal["eps_reported", "eps_estimate"]


class OutsideFigure(BaseModel):
    """A figure no filing gives — earnings per share as reported and as estimated — with the source
    that gave it and when it was read, in place of a filing (AC-14; ADR 0025)."""

    model_config = _ROW

    name: OutsideName  # the conclusion's field it stands behind
    value: Finite
    period_end: date  # the source's fiscal period end
    source: Literal["ALPHA_VANTAGE"]
    read_at: datetime

    @model_validator(mode="after")
    def _read_at_a_known_time(self) -> Self:
        if self.read_at.tzinfo is None:
            raise ValueError(f"a moment carries its time zone: {self.read_at!r}")
        return self


# A conclusion's figure: from a filing, or from the estimate's source. Told apart by their fields —
# each model forbids the other's.
ReportFigure = Figure | OutsideFigure


class Conclusion(BaseModel):
    """A report's conclusion as worked out (PRD AC-06 - AC-13): the quarter, the report and the
    three facts, each with its state, and "N of 3 improved". ``news`` is the caller's to decide
    (sad.md §6); why it moved and when it was shown, the store's (``save_conclusion``)."""

    model_config = _ROW

    cik: str = Field(pattern=_CIK)
    period_end: date
    ticker: Text
    quarter: str = Field(pattern=_QUARTER)
    form: ReportForm
    accession: str = Field(pattern=_ACCESSION)
    report_url: str = Field(pattern=_URL)
    filed: date
    announced: date | None
    announced_from: AnnouncedFrom | None
    days: Days | None
    days_before: Days | None
    revenue: Finite | None
    revenue_before: Finite | None
    operating_income: Finite | None
    operating_income_before: Finite | None
    revenue_state: FactState
    margin_state: FactState
    facts_pending_since: datetime | None
    facts_misses: Count
    eps_reported: Finite | None
    eps_estimate: Finite | None
    eps_state: EpsState
    eps_read_at: datetime | None
    eps_pending_since: datetime | None
    eps_misses: Count
    improved: int = Field(ge=0, le=3)
    figures: tuple[ReportFigure, ...]
    news: bool

    @property
    def states(self) -> tuple[str, str, str]:
        return (self.revenue_state, self.margin_state, self.eps_state)

    @model_validator(mode="after")
    def _facts_stand_on_their_figures(self) -> Self:
        name = f"{self.ticker} {self.quarter}"
        counted = sum(state == "IMPROVED" for state in self.states)
        if self.improved != counted:
            raise ValueError(f"{name}: improved counts the facts improved, {counted} of 3")
        annual = self.form in ("10-K", "10-K/A")
        if annual != self.quarter.startswith("Q4"):
            raise ValueError(f"{name}: a 10-K's quarter is the fourth, a 10-Q's one of the first")
        if self.filed < self.period_end:
            raise ValueError(f"{name}: a report is filed after its quarter ends")
        if (self.announced is None) != (self.announced_from is None):
            raise ValueError(f"{name}: an announced day says where it was found")
        if self.announced is not None and not self.period_end < self.announced <= self.filed:
            raise ValueError(f"{name}: results are announced after the quarter and by the report")
        # A fact is compared exactly when its figures allow it: never shown "unknown" or
        # "pending" beside the figures that compare, nor compared without them.
        revenues = _above_zero(self.revenue, self.revenue_before)
        if (self.revenue_state in _KNOWN) != revenues:
            raise ValueError(f"{name}: revenue is compared when both quarters' revenue is known")
        margins = revenues and None not in (self.operating_income, self.operating_income_before)
        if (self.margin_state in _KNOWN) != margins:
            raise ValueError(f"{name}: a margin is compared when both quarters' figures are known")
        # So "no estimate" never stands beside both figures; beside an estimate alone, the source
        # never gave the results to compare it with, which the tab says (t09's review).
        both_eps = None not in (self.eps_reported, self.eps_estimate)
        if (self.eps_state in _KNOWN) != both_eps:
            raise ValueError(f"{name}: EPS is compared when the figure and its estimate are known")
        pending = "PENDING" in (self.revenue_state, self.margin_state)
        if pending != (self.facts_pending_since is not None):
            raise ValueError(f"{name}: figures pending, and since when, go together")
        if (self.eps_state == "PENDING") != (self.eps_pending_since is not None):
            raise ValueError(f"{name}: an estimate pending, and since when, go together")
        for moment in (self.facts_pending_since, self.eps_read_at, self.eps_pending_since):
            if moment is not None and moment.tzinfo is None:
                raise ValueError(f"{name}: a moment carries its time zone: {moment!r}")
        # The source's two figures stand on its figures in ``figures``: the same values, read at
        # the one time the row shows (AC-14).
        given = {"eps_reported": self.eps_reported, "eps_estimate": self.eps_estimate}
        outside = {f.name: f for f in self.figures if isinstance(f, OutsideFigure)}
        if len(outside) != sum(isinstance(f, OutsideFigure) for f in self.figures):
            raise ValueError(f"{name}: each of the source's figures once")
        if set(outside) != {key for key, value in given.items() if value is not None}:
            raise ValueError(f"{name}: each of the source's figures with its source, and no other")
        if (self.eps_read_at is None) != (not outside):
            raise ValueError(f"{name}: a figure from the source says when it was read")
        for key, figure in outside.items():
            if figure.value != given[key] or figure.read_at != self.eps_read_at:
                raise ValueError(f"{name}: {key} is its source's figure, read at eps_read_at")
        return self


class ConclusionRecord(Conclusion):
    """A conclusion as stored: why it was last shown, and when (sad.md §6). Read back laxly (the
    store's ``_conclusion``): SQLite gives dates as text."""

    change: ConclusionChange
    shown_at: datetime


class ReportTold(BaseModel):
    """A report conclusion's line on Findings, with its candidate's ticker."""

    model_config = _RECORD

    ticker: str
    what: str
    found_at: datetime


class Saved(BaseModel):
    """What :meth:`CandidateStore.save_and_tell` did: why the conclusion moved, if it did, and
    whether a finding was recorded for it — not when the same words were recorded already."""

    model_config = _RECORD

    change: ConclusionChange | None
    told: bool


class RefusedConclusion(BaseModel):
    """A conclusion a finishing selection left out, and why (:meth:`CandidateStore.finish_selection`)."""

    model_config = _RECORD

    cik: str
    ticker: str
    why: str


class Estimate(BaseModel):
    """One quarter as the estimate's source gave it — ``earnings.history.QuarterEps``'s fields by
    their names, a test holding the two alike: the figure reported, on the analysts' basis, and
    their estimate, either perhaps missing. Stored as ``estimates.eps_reported`` and
    ``eps_estimate``."""

    model_config = _ROW

    fiscal_end: date
    reported_on: date | None
    reported_eps: Finite | None
    estimated_eps: Finite | None


class EstimateRecord(Estimate):
    """A quarter as kept, with when the source gave it."""

    ticker: str
    read_at: datetime


def _above_zero(*values: float | None) -> bool:
    return all(v is not None and v > 0 for v in values)


class _Moved(NamedTuple):
    """What of a stored conclusion tells whether, and why, a newer one moved."""

    revenue_state: str
    margin_state: str
    eps_state: str
    accession: str


def _change(before: _Moved | None, after: Conclusion) -> ConclusionChange | None:
    """Why ``after`` moves from the conclusion stored ``before``, or None when no fact's state
    changed. A new report — an amendment — may move any fact; otherwise only a fact that was
    pending moves: its figures or its estimate came, the figures first, or it settled as unknown or
    no estimate. Anything else is refused: a state that changed with nothing to change it."""
    if before is None:
        return "NEW"
    was = (before.revenue_state, before.margin_state, before.eps_state)
    if was == after.states:
        return None
    if before.accession != after.accession:
        return "AMENDED"
    moved = [(old, new) for old, new in zip(was, after.states, strict=True) if old != new]
    if any(old != "PENDING" for old, _ in moved):
        raise ValueError(
            f"{after.ticker} {after.quarter}: a fact moved from {was} to {after.states} with no "
            "new report and nothing pending"
        )
    # Revenue and margin are the report's figures, the third the estimate (Conclusion.states).
    came = {i for i, new in enumerate(after.states) if new in _KNOWN and was[i] != new}
    if came & {0, 1}:
        return "FIGURES_CAME"
    if 2 in came:
        return "ESTIMATE_CAME"
    return "SETTLED"


class Selection(BaseModel):
    """The latest successful selection, as the cycle writes the tabs from it."""

    model_config = _RECORD

    id: int
    month: str
    started_at: datetime
    finished_at: datetime
    funnel: Funnel
    # The thresholds it was formed by, T1–T8 by name (CandidatesConfig.method).
    method: dict[str, int | float]
    failures: tuple[CheckFailures, ...]
    candidates: tuple[Candidate, ...]  # by rank
    findings: tuple[FindingRecord, ...]  # oldest first


class Attempt(BaseModel):
    """One attempt at a month's selection."""

    model_config = _RECORD

    id: int
    month: str
    started_at: datetime
    finished_at: datetime | None
    status: Status
    reason: str | None
    # How many candidates it shows, once made: read only by :meth:`CandidateStore.month_attempts`,
    # for the selection's notifications (Iter 7 t13).
    shown: Count | None = None


class MonthSelections(BaseModel):
    """What the selection needs to decide whether a month's selection is due (sad §4)."""

    model_config = _RECORD

    month: str
    succeeded: bool
    attempts: int
    last: Attempt | None


def _require_month(month: str) -> str:
    if _MONTH.fullmatch(month) is None:
        raise ValueError(f"a selection's month looks like '2026-11', not {month!r}")
    return month


_FUNNEL_COLUMNS = ", ".join(Funnel.model_fields)
_COMPANY_COLUMNS = ", ".join(Company.model_fields)
_CANDIDATE_COLUMNS = ", ".join(Candidate.model_fields)
_FINDING_COLUMNS = ", ".join(FindingRecord.model_fields)
_FINDING_INSERTED = ", ".join(f for f in FindingRecord.model_fields if f != "id")
_CONCLUSION_COLUMNS = ", ".join(ConclusionRecord.model_fields)
_CONCLUSION_KEY = ("cik", "period_end")
# EstimateRecord's fields in order, by their columns' names.
_ESTIMATE_COLUMNS = "fiscal_end, reported_on, eps_reported, eps_estimate, ticker, read_at"


def _candidate(row: Sequence[object]) -> Candidate:
    fields = dict(zip(Candidate.model_fields, row, strict=True))
    fields["figures"] = json.loads(str(fields["figures"]))
    return Candidate.model_validate(fields, strict=False)


def _finding(row: Sequence[object]) -> FindingRecord:
    return FindingRecord.model_validate(dict(zip(FindingRecord.model_fields, row, strict=True)))


def _conclusion(row: Sequence[object]) -> ConclusionRecord:
    fields = dict(zip(ConclusionRecord.model_fields, row, strict=True))
    fields["figures"] = json.loads(str(fields["figures"]))
    # Lax all the way down: SQLite and JSON give dates as text, to the figures within as well.
    return ConclusionRecord.model_validate(fields, strict=False)


def _estimate(row: Sequence[object]) -> EstimateRecord:
    fields = dict(zip(EstimateRecord.model_fields, row, strict=True))
    return EstimateRecord.model_validate(fields, strict=False)


def _utc(moment: datetime | None) -> str | None:
    return None if moment is None else utc_text(moment)


# The version the hourly cycle needs: drop 1's columns arrive with version 3. Drop 2's
# conclusions, version 4, it reads when the file has them (CONCLUSIONS_VERSION): a deploy that leaves
# the file at 3 for the next selection to migrate leaves the tabs written, the report columns
# saying "no report read yet" until then (t12's review).
CYCLE_READS_VERSION: Final = 3
CONCLUSIONS_VERSION: Final = 4


def unreadable_reason(path: Path, needs: int = CYCLE_READS_VERSION) -> str | None:
    """Why the hourly cycle cannot read ``candidates.db`` now, or None when it can.

    Not an error to the cycle: it leaves the two tabs as they were and says why (sad §6). A file
    held busy past the wait is not a reason: its ``sqlite3.OperationalError`` goes to the caller.
    A file missing — before the first selection — or not yet migrated is waited for, never created
    or migrated here: the selection migrates it, or a deploy's ``make migrate`` once its backup is
    made (candidates-additions sad.md §7); only the selection writes its rows.
    """
    if not path.exists():
        return f"no {path.name} yet: no selection has run"
    try:
        with CandidateStore(path, read_only=True) as store:
            version = read_version(store.conn)
            marked = store.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'selections'"
            ).fetchone()
    except sqlite3.DatabaseError as exc:  # unreadable, or not a database at all
        if is_busy(exc):
            raise
        return f"{path.name} could not be read: {exc}"
    if version > 0 and marked is None:
        return f"{path} is not a candidates file"
    if version < needs:
        # A deploy migrates it at once (make migrate DB=candidates); the next selection does too.
        return f"{path.name} is not migrated yet: the next selection migrates it"
    return None


class CandidateStore(Handle):
    """Context-managed handle to ``candidates.db``.

    Each write is one transaction. ``read_only`` is the hourly cycle's view, which SQLite itself
    keeps from writing (``mode=ro``), as for ``disclosures.db``.
    """

    @contextmanager
    def reading(self) -> Iterator[None]:
        """Several reads from one state of the file, taking no write lock: the latest selection and
        the companies the cycle reads beside it cannot straddle a selection committed between them."""
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute("BEGIN DEFERRED")
        try:
            yield
        finally:
            # Nothing was written: ending the read releases the file to the next writer.
            self.conn.execute("ROLLBACK")

    # ------------------------------------------------------------------- the selection's writes
    def start_selection(self, month: str, thresholds: CandidatesConfig) -> int:
        """Record a selection begun for ``month`` ('YYYY-MM'), with the thresholds it runs by."""
        _require_month(month)
        with self.write_transaction():
            cur = self.conn.execute(
                "INSERT INTO selections (started_at, status, month, method) "
                "VALUES (?, 'RUNNING', ?, ?)",
                (utcnow(), month, json.dumps(thresholds.method(), sort_keys=True)),
            )
        selection_id = cur.lastrowid
        assert selection_id is not None
        return selection_id

    def finish_selection(
        self,
        selection_id: int,
        funnel: Funnel,
        failures: Sequence[CheckFailures],
        companies: Sequence[Company],
        candidates: Sequence[Candidate],
        conclusions: Sequence[Conclusion] = (),
        at: datetime | None = None,
    ) -> list[RefusedConclusion]:
        """Finish a running selection as OK, with everything it found, in one transaction — with
        its candidates' report conclusions (candidates-additions AC-07), shown at ``at``.

        Refused, with nothing written, unless the parts agree: every count of the funnel, the
        universe its companies and ``shown`` its candidates, ranked 1 to N, each one of the
        companies. An empty list is a selection in which nothing passed (AC-09), still OK. A
        conclusion is of one of its candidates, by CIK and ticker. One the store refuses
        (:meth:`save_conclusion`) is that company's alone: left out and returned with why; the
        selection and the other conclusions stand — a fault in the conclusions never costs the
        month's selection.
        """
        if conclusions:
            if at is None:
                raise ValueError("conclusions are stored with the moment they are shown")
            utc_text(at)  # a naive moment refused once, not as each conclusion's refusal
        shown = {(c.cik, c.ticker) for c in candidates}
        strays = sorted(c.ticker for c in conclusions if (c.cik, c.ticker) not in shown)
        if strays:
            raise ValueError(f"a conclusion is of one of the selection's candidates: {strays}")
        if not funnel.complete:
            raise ValueError(f"an OK selection has every count of its funnel: {funnel}")
        if funnel.universe != len(companies):
            raise ValueError(
                f"the universe is its companies: {funnel.universe} against {len(companies)}"
            )
        if funnel.shown != len(candidates):
            raise ValueError(f"shown is its candidates: {funnel.shown} against {len(candidates)}")
        if sorted(c.rank for c in candidates) != list(range(1, len(candidates) + 1)):
            raise ValueError("candidates are ranked 1 to N, each rank once")
        ciks = {c.cik for c in companies}
        if len(ciks) != len(companies):
            raise ValueError("a company is in a universe once")
        outside = sorted({c.cik for c in candidates} - ciks)
        if outside:
            raise ValueError(f"a candidate is one of the universe's companies: {outside}")
        with self.write_transaction():
            self._finish(selection_id, "OK", None, funnel, failures)
            self.conn.executemany(
                f"INSERT INTO companies (selection_id, {_COMPANY_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                [(selection_id, *c.model_dump().values()) for c in companies],
            )
            self.conn.executemany(
                f"INSERT INTO candidates (selection_id, {_CANDIDATE_COLUMNS}) VALUES "
                f"({', '.join('?' * (len(Candidate.model_fields) + 1))})",
                [(selection_id, *_candidate_row(c)) for c in candidates],
            )
            refused: list[RefusedConclusion] = []
            for conclusion in conclusions:
                assert at is not None
                # Each in a savepoint of its own: one refused is undone alone.
                self.conn.execute("SAVEPOINT conclusion")
                try:
                    self._save_conclusion(conclusion, at)
                except ValueError as exc:
                    self.conn.execute("ROLLBACK TO conclusion")
                    refused.append(
                        RefusedConclusion(cik=conclusion.cik, ticker=conclusion.ticker, why=str(exc))
                    )
                self.conn.execute("RELEASE conclusion")
        return refused

    def fail_selection(
        self,
        selection_id: int,
        reason: str,
        funnel: Funnel | None = None,
        failures: Sequence[CheckFailures] = (),
    ) -> None:
        """Finish a running selection as FAILED: its reason, and its funnel and failures as far as
        it got. No companies and no candidates: partial work is not kept (sad §6), and the tab goes
        on showing the latest successful selection (AC-10)."""
        if not reason.strip():
            raise ValueError("a failed selection says why")
        with self.write_transaction():
            self._finish(selection_id, "FAILED", reason, funnel or Funnel(), failures)

    def _finish(
        self,
        selection_id: int,
        status: Literal["OK", "FAILED"],
        reason: str | None,
        funnel: Funnel,
        failures: Sequence[CheckFailures],
    ) -> None:
        """Inside a write transaction: close the selection and store its funnel and failures."""
        names = [f.check_name for f in failures]
        if len(names) != len(set(names)):
            raise ValueError(f"a check is counted once per selection: {names}")
        assignments = ", ".join(f"{column} = ?" for column in Funnel.model_fields)
        cur = self.conn.execute(
            f"UPDATE selections SET finished_at = ?, status = ?, reason = ?, {assignments} "
            "WHERE id = ? AND status = 'RUNNING'",
            (utcnow(), status, reason, *funnel.model_dump().values(), selection_id),
        )
        if cur.rowcount != 1:
            # A second finish must not turn a failed selection into a good one, or the reverse.
            raise ValueError(f"selection {selection_id} is not running")
        self.conn.executemany(
            "INSERT INTO selection_failures (selection_id, check_name, failed, unknown) "
            "VALUES (?, ?, ?, ?)",
            [(selection_id, f.check_name, f.failed, f.unknown) for f in failures],
        )

    def add_finding(self, selection_id: int, finding: Finding) -> bool:
        """Record a finding about a candidate of a successful selection; True if it is new. The same
        finding again — same company, kind, filing and words — is stored once, whenever it is
        found again, so the watch may run every day (sad §4)."""
        with self.write_transaction():
            return self._add_finding(selection_id, finding)

    def _add_finding(self, selection_id: int, finding: Finding) -> bool:
        """Inside a write transaction: :meth:`add_finding`'s work."""
        known = self.conn.execute(
            "SELECT 1 FROM candidates JOIN selections ON selections.id = candidates.selection_id "
            "WHERE selections.id = ? AND selections.status = 'OK' AND candidates.cik = ?",
            (selection_id, finding.cik),
        ).fetchone()
        if known is None:
            raise ValueError(
                f"a finding is about a candidate of a successful selection: {finding.cik} is "
                f"not one of selection {selection_id}"
            )
        cur = self.conn.execute(
            f"INSERT INTO findings ({_FINDING_INSERTED}) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (selection_id, cik, kind, filing_url, what) DO NOTHING",
            (
                selection_id,
                finding.cik,
                finding.kind,
                finding.what,
                finding.filing_url,
                finding.filed.isoformat(),
                utcnow(),
                finding.quote,
            ),
        )
        return cur.rowcount == 1

    # ------------------------------------------------------------ report conclusions (drop 2)
    def save_conclusion(self, conclusion: Conclusion, at: datetime) -> ConclusionChange | None:
        """Store a report's conclusion, replacing its quarter's, and return why it moved — first
        stored, or one of its three facts in another state (:func:`_change`) — when it is shown at
        ``at``; None when no fact moved: its figures, counts and report are brought up to date and
        it is not shown again — an amendment that changes no fact tells nothing (AC-13).

        Its quarter is the one stored with a period end within :data:`SAME_QUARTER` of its own — the
        SEC's report date and the facts' quarter end may differ by days for a 52/53-week year — and
        takes the newer end as its key. ``news`` is taken as the caller decides it when the
        conclusion is first stored or an amendment moves it, and kept otherwise: a report is news by
        when it was filed against when it was first shown, which a later save cannot see (sad.md
        §6). Refused, with nothing written, for a fact moving with no new report and nothing
        pending."""
        with self.write_transaction():
            return self._save_conclusion(conclusion, at)

    def save_and_tell(
        self,
        conclusion: Conclusion,
        at: datetime,
        selection_id: int,
        words: Callable[[ConclusionChange], Finding | None],
    ) -> Saved:
        """:meth:`save_conclusion`, and the finding ``words`` gives for why it moved recorded as
        :meth:`add_finding` records it, in the same transaction: the watch's one transaction a
        company, the change decided once."""
        with self.write_transaction():
            change = self._save_conclusion(conclusion, at)
            finding = None if change is None else words(change)
            told = finding is not None and self._add_finding(selection_id, finding)
        return Saved(change=change, told=told)

    def _near(self, cik: str, period_end: date, columns: str) -> Sequence[object] | None:
        """The row stored for ``cik``'s quarter ending within :data:`SAME_QUARTER` of
        ``period_end``, the nearest."""
        low, high = period_end - SAME_QUARTER, period_end + SAME_QUARTER
        found: Sequence[object] | None = self.conn.execute(
            f"SELECT {columns} FROM report_conclusions WHERE cik = ? AND period_end BETWEEN ? AND ? "
            "ORDER BY abs(julianday(period_end) - julianday(?)) LIMIT 1",
            (cik, low.isoformat(), high.isoformat(), period_end.isoformat()),
        ).fetchone()
        return found

    def _save_conclusion(self, conclusion: Conclusion, at: datetime) -> ConclusionChange | None:
        """Inside a write transaction: :meth:`save_conclusion`'s work, so a selection can store its
        conclusions in the transaction that finishes it (sad.md §6)."""
        shown_at = utc_text(at)  # a naive ``at`` refused whether or not anything moves
        before = self._near(
            conclusion.cik,
            conclusion.period_end,
            "revenue_state, margin_state, eps_state, accession, news, change, shown_at, period_end",
        )
        change = _change(None if before is None else _Moved(*before[:4]), conclusion)  # type: ignore[arg-type]
        if before is not None and before[7] != conclusion.period_end.isoformat():
            # The quarter keyed by the end its figures give, once they do.
            self.conn.execute(
                "DELETE FROM report_conclusions WHERE cik = ? AND period_end = ?",
                (conclusion.cik, before[7]),
            )
        row = conclusion.model_dump(mode="json")
        row["figures"] = json.dumps(row["figures"])
        for moment in ("facts_pending_since", "eps_read_at", "eps_pending_since"):
            row[moment] = _utc(getattr(conclusion, moment))
        assert before is not None or change == "NEW"
        row["news"] = int(conclusion.news) if change in ("NEW", "AMENDED") else before[4]  # type: ignore[index]
        row["change"], row["shown_at"] = (change, shown_at) if change else before[5:7]  # type: ignore[index]
        columns = list(row)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in _CONCLUSION_KEY)
        self.conn.execute(
            f"INSERT INTO report_conclusions ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))}) "
            f"ON CONFLICT ({', '.join(_CONCLUSION_KEY)}) DO UPDATE SET {updates}",
            tuple(row.values()),
        )
        return change

    def conclusion(self, cik: str, period_end: date) -> ConclusionRecord | None:
        """The conclusion stored for one company's quarter — ending within :data:`SAME_QUARTER` of
        ``period_end`` — or None."""
        row = self._near(cik, period_end, _CONCLUSION_COLUMNS)
        return None if row is None else _conclusion(row)

    def latest_conclusions(
        self, ciks: Collection[str], *, lax: bool = False
    ) -> dict[str, ConclusionRecord]:
        """Each of these companies' latest quarter's conclusion, by CIK: what its row shows (AC-06).
        A company with none is left out. ``lax``, the cycle's: a row its model refuses is left out
        too — that company's row reads "no report read yet" — rather than refused, so one bad row
        never costs the tabs (t12's review); a file before version 4 has none to read."""
        wanted = sorted(set(ciks))
        if not wanted or read_version(self.conn) < CONCLUSIONS_VERSION:
            return {}
        rows = self.conn.execute(
            f"SELECT {_CONCLUSION_COLUMNS} FROM report_conclusions AS r "
            f"WHERE cik IN ({', '.join('?' * len(wanted))}) AND period_end = "
            "(SELECT MAX(period_end) FROM report_conclusions WHERE cik = r.cik)",
            wanted,
        ).fetchall()
        found: dict[str, ConclusionRecord] = {}
        for row in rows:
            try:
                conclusion = _conclusion(row)
            except ValueError:
                if not lax:
                    raise
                continue
            found[conclusion.cik] = conclusion
        return found

    def reports_told_since(self, after: datetime | None) -> list[ReportTold]:
        """The report conclusions told on Findings after ``after`` — every one, with None — the
        earliest first, each with its candidate's ticker: what the day summary names (AC-10). A
        line is written exactly when a conclusion is told (``save_and_tell``), so the day summary
        names what Findings shows, and nothing it does not."""
        rows = self.conn.execute(
            "SELECT c.ticker, f.what, f.found_at FROM findings AS f "
            "JOIN candidates AS c ON c.selection_id = f.selection_id AND c.cik = f.cik "
            "WHERE f.kind = 'REPORT' AND f.found_at > ? ORDER BY f.found_at, f.id",
            ("" if after is None else utc_text(after),),
        ).fetchall()
        return [
            ReportTold(ticker=ticker, what=what, found_at=datetime.fromisoformat(found))
            for ticker, what, found in rows
        ]

    # ------------------------------------------------------------ the estimate's source (drop 2)
    def record_estimate_request(
        self,
        ticker: str,
        outcome: EstimateOutcome,
        at: datetime,
        quarters: Sequence[Estimate] = (),
        sent: int = 1,
    ) -> None:
        """Record an ask of the estimate's source — ``sent`` requests, the fetcher's retries
        included, each counted (N3): the last with ``outcome``, those before it ``FAILED`` — and
        keep the quarters it answered with, in one transaction. A quarter kept takes the newer
        answer's figures, but a figure the newer answer leaves out is kept — an estimate is not lost
        when the source lists the quarter again without it; one not in the answer stays as kept."""
        if not ticker:
            raise ValueError("a request is for a ticker")
        if sent < 1:
            raise ValueError(f"{ticker}: an ask nothing left the host for is not recorded")
        if quarters and outcome != "ANSWERED":
            raise ValueError(f"quarters come with an answer only, not {outcome}")
        ends = [q.fiscal_end for q in quarters]
        if len(ends) != len(set(ends)):
            raise ValueError(f"{ticker}: a quarter is answered once a request")
        read_at = utc_text(at)
        failed: EstimateOutcome = "FAILED"
        outcomes = [failed] * (sent - 1) + [outcome]
        with self.write_transaction():
            self.conn.executemany(
                "INSERT INTO estimate_requests (ticker, asked_at, outcome) VALUES (?, ?, ?)",
                [(ticker, read_at, each) for each in outcomes],
            )
            self.conn.executemany(
                f"INSERT INTO estimates ({_ESTIMATE_COLUMNS}) "
                f"VALUES ({', '.join('?' * len(EstimateRecord.model_fields))}) "
                "ON CONFLICT (ticker, fiscal_end) DO UPDATE SET "
                "reported_on = COALESCE(excluded.reported_on, reported_on), "
                "eps_reported = COALESCE(excluded.eps_reported, eps_reported), "
                "eps_estimate = COALESCE(excluded.eps_estimate, eps_estimate), "
                "read_at = excluded.read_at",
                [(*q.model_dump(mode="json").values(), ticker, read_at) for q in quarters],
            )

    def estimates(self, ticker: str) -> list[EstimateRecord]:
        """Every quarter kept for ``ticker``, the latest fiscal end first."""
        rows = self.conn.execute(
            f"SELECT {_ESTIMATE_COLUMNS} FROM estimates WHERE ticker = ? ORDER BY fiscal_end DESC",
            (ticker,),
        ).fetchall()
        return [_estimate(row) for row in rows]

    def requests_since(self, after: datetime) -> int:
        """How many requests the estimate's source was sent after ``after``: the day's count, from
        midnight Kyiv, against the settings' ``max_estimate_requests`` (N3)."""
        (count,) = self.conn.execute(
            "SELECT COUNT(*) FROM estimate_requests WHERE asked_at > ?", (utc_text(after),)
        ).fetchone()
        return int(count)

    # ------------------------------------------------------------------- reads, the cycle's too
    def _latest_ok_id(self, skip: int = 0) -> int | None:
        # Latest by id, not by time: a clock stepped back must not bring an older selection back.
        row = self.conn.execute(
            "SELECT id FROM selections WHERE status = 'OK' ORDER BY id DESC LIMIT 1 OFFSET ?",
            (skip,),
        ).fetchone()
        return None if row is None else int(row[0])

    def latest_selection(self) -> Selection | None:
        """The latest successful selection with its candidates and findings, or None before the
        first: what the Candidates and Findings tabs show (AC-07, AC-10)."""
        with self.reading():
            selection_id = self._latest_ok_id()
            if selection_id is None:
                return None
            month, started, finished, method, *funnel = self.conn.execute(
                f"SELECT month, started_at, finished_at, method, {_FUNNEL_COLUMNS} "
                "FROM selections WHERE id = ?",
                (selection_id,),
            ).fetchone()
            failures = self.conn.execute(
                "SELECT check_name, failed, unknown FROM selection_failures "
                "WHERE selection_id = ? ORDER BY check_name",
                (selection_id,),
            ).fetchall()
            candidates = self.conn.execute(
                f"SELECT {_CANDIDATE_COLUMNS} FROM candidates WHERE selection_id = ? ORDER BY rank",
                (selection_id,),
            ).fetchall()
            findings = self.conn.execute(
                f"SELECT {_FINDING_COLUMNS} FROM findings WHERE selection_id = ? ORDER BY id",
                (selection_id,),
            ).fetchall()
        return Selection(
            id=selection_id,
            month=month,
            started_at=datetime.fromisoformat(started),
            finished_at=datetime.fromisoformat(finished),
            funnel=Funnel(**dict(zip(Funnel.model_fields, funnel, strict=True))),
            method=json.loads(method),
            failures=tuple(
                CheckFailures(check_name=name, failed=failed, unknown=unknown)
                for name, failed, unknown in failures
            ),
            candidates=tuple(_candidate(row) for row in candidates),
            findings=tuple(_finding(row) for row in findings),
        )

    def previous_candidate_ciks(self) -> frozenset[str] | None:
        """The candidates of the successful selection before the latest, by CIK: a row is "new"
        when it was not among them (AC-06). None when there is no such selection yet."""
        with self.reading():
            selection_id = self._latest_ok_id(skip=1)
            if selection_id is None:
                return None
            rows = self.conn.execute(
                "SELECT cik FROM candidates WHERE selection_id = ?", (selection_id,)
            ).fetchall()
        return frozenset(cik for (cik,) in rows)

    def latest_companies(self) -> list[CompanyIndustry]:
        """Every company in the latest successful selection's universe, with its SIC: the
        industries of the holdings the cycle reads (AC-08). Empty before the first selection."""
        with self.reading():
            selection_id = self._latest_ok_id()
            if selection_id is None:
                return []
            rows = self.conn.execute(
                "SELECT cik, ticker, name, sic FROM companies WHERE selection_id = ? ORDER BY cik",
                (selection_id,),
            ).fetchall()
        return [
            CompanyIndustry(cik=cik, ticker=ticker, name=name, sic=sic)
            for cik, ticker, name, sic in rows
        ]

    def latest_attempt(self) -> Attempt | None:
        """The latest selection attempted, whatever became of it, or None before the first: a
        failed one newer than the latest successful one is named on the tab (AC-10)."""
        row = self.conn.execute(
            "SELECT id, month, started_at, finished_at, status, reason FROM selections "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return None if row is None else _attempt(row)

    def recent_attempts(self, limit: int) -> list[Attempt]:
        """The latest ``limit`` selections attempted, the newest first, whatever became of them:
        what the Log tab words (PRD AC-10), as it does the collections."""
        rows = self.conn.execute(
            "SELECT id, month, started_at, finished_at, status, reason FROM selections "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [_attempt(row) for row in rows]

    def month_attempts(self, month: str) -> list[Attempt]:
        """Every attempt at ``month``'s selection, the oldest first, each made one with how many
        candidates it shows: what the selection's notifications tell, each by its own key (Iter 7
        t13; PRD AC-14)."""
        _require_month(month)
        rows = self.conn.execute(
            "SELECT id, month, started_at, finished_at, status, reason, shown FROM selections "
            "WHERE month = ? ORDER BY id",
            (month,),
        ).fetchall()
        return [_attempt(row) for row in rows]

    def month_selections(self, month: str) -> MonthSelections:
        """Whether a selection for ``month`` succeeded, and its last attempt: what decides whether
        that month's selection is due again (sad §4)."""
        _require_month(month)
        with self.reading():
            rows = self.conn.execute(
                "SELECT id, month, started_at, finished_at, status, reason FROM selections "
                "WHERE month = ? ORDER BY id",
                (month,),
            ).fetchall()
        attempts = [_attempt(row) for row in rows]
        return MonthSelections(
            month=month,
            succeeded=any(a.status == "OK" for a in attempts),
            attempts=len(attempts),
            last=attempts[-1] if attempts else None,
        )


def _attempt(row: Sequence[object]) -> Attempt:
    """An attempt's row; with how many it shows as a seventh column when the query asks it."""
    selection_id, month, started, finished, status, reason, *shown = row
    return Attempt.model_validate(
        {
            "id": selection_id,
            "month": month,
            "started_at": datetime.fromisoformat(str(started)),
            "finished_at": datetime.fromisoformat(str(finished)) if finished else None,
            "status": status,
            "reason": reason,
            "shown": shown[0] if shown else None,
        }
    )


def _candidate_row(candidate: Candidate) -> tuple[object, ...]:
    """A candidate in its table's column order, dates as ISO text and its figures as JSON."""
    row = candidate.model_dump(mode="json")
    row["figures"] = json.dumps(row["figures"])
    return tuple(row.values())
