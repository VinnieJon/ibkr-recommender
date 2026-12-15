"""The store for ``disclosures.db`` (ADR 0013): typed access to its three layers — the facts the
daily collection records, the rows derived from them under a method version, and the decisions.
``state.db`` has its own, :mod:`.store`. Raw SQL lives only in the ``state`` package.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Final, Literal, Self, TypeVar, get_args

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

# The method's own lists, which grow with its version: validated here, never by a CHECK. Those
# modules import this one for annotations only, so there is no cycle.
from trading_agent.scoring.exclusions import ExclusionReason, SignalExclusion
from trading_agent.scoring.labels import Label
from trading_agent.scoring.method import WINDOW_DAYS

from trading_agent.earnings.models import EarningsDate
from trading_agent.trailing.percent import normalize_symbol

from .handle import Handle
from .migrations import read_version, utcnow

# The facts layer of the second file (ADR 0013, data-model.md § Three layers): what the sources said
# and when the agent saw it, independent of the method. Every source row is written by the source's
# own key, so repeating a step stores nothing twice (sad.md §8). The derived rows and the decisions
# follow the facts, below.

# One per switch in the settings' `sources` section; validated here because the list may grow, and
# a CHECK cannot (data-model.md § Conventions). `house` and `senate` left it when congressional
# trades were retired (ADR 0019): their old checks stay in the file, read by no source's name —
# only as a collection's failed sources, by the Log tab, as text.
Source = Literal["sec", "broker", "prices", "earnings"]
Outcome = Literal["OK", "FAILED", "OFF"]
# Where a share count was read: the report's cover page, or — for a company that reports none
# there, most often one with several share classes — its balance sheet (tracker O16).
ShareBasis = Literal["COVER", "BALANCE_SHEET"]

# The same identifiers the SEC uses, so a malformed one is refused before it can key anything.
_CIK = r"^\d{10}$"
_ACCESSION = r"^\d{10}-\d{2}-\d{6}$"

# Strict: a value of the wrong type — "N/A" where shares belong — is refused rather than coerced,
# and nothing in SQLite would refuse it later (its tables are not STRICT).
_FACT = ConfigDict(frozen=True, extra="forbid", strict=True)

# The years a trade month or a label can name. A date outside them in a filing is a filer's typo —
# 2013Q2 has a sale on '08-MAY-0013' — and the facts builder reads it as no date (sec/filing.py).
FIRST_TRADE_YEAR: Final = 1990
LAST_TRADE_YEAR: Final = 2100

PositivePrice = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Check(BaseModel):
    """One attempt at one source, as the collection reports it (CONTEXT.md: check).

    Mirrors the table's two CHECKs, so a malformed one fails here, with its reason, and not as an
    IntegrityError: a success always says how many new items it brought, even 0 (PRD AC-13); a
    failure or a switched-off source always says why, and never how many (AC-06: a failed check is
    never shown as an empty one).
    """

    model_config = _FACT

    source: Source
    outcome: Outcome
    reason: str | None = None
    new_items: int | None = Field(default=None, ge=0)
    # The source's own cursor — the last daily index read, the last report date — so the next
    # collection asks for everything after it.
    covered_through: str | None = None

    @model_validator(mode="after")
    def _says_why_or_how_many(self) -> Self:
        if self.outcome == "OK":
            if self.reason is not None or self.new_items is None:
                raise ValueError("a successful check has a count of new items and no reason")
        elif not self.reason or self.new_items is not None:
            raise ValueError(f"a check that is {self.outcome} has a reason and no count")
        return self


class CollectionRecord(BaseModel):
    """A collection as stored, with the checks that did not succeed (Iter 6: the Log tab)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    started_at: datetime
    finished_at: datetime | None
    status: Literal["RUNNING", "OK", "FAILED"]
    alive_at: datetime | None
    failed: tuple[tuple[str, str], ...]  # (source, reason)


class CheckRecord(BaseModel):
    """A check as stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    collection_id: int
    source: Source
    checked_at: datetime
    outcome: Outcome
    reason: str | None
    new_items: int | None
    covered_through: str | None


class OffSince(BaseModel):
    """A source switched off: since the first collection that found it so, and why (sad.md §8)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    since: datetime
    # As the latest check gave it: the owner may have reworded it since.
    reason: str


class SourceState(BaseModel):
    """What is known of one source's checks, from one state of the file (PRD AC-06, AC-13): what
    the scorecard and the tabs say of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: Source
    latest: CheckRecord | None
    last_success: CheckRecord | None
    previous_success: CheckRecord | None
    off: OffSince | None


class Issuer(BaseModel):
    """A company by the SEC's identifier, as one ticker map lists it (sad.md §4)."""

    model_config = _FACT

    cik: str = Field(pattern=_CIK)
    name: str
    # None: the map no longer lists it — vanished (CONTEXT.md: living / vanished company).
    ticker: str | None
    exchange: str | None
    map_date: date


class Insider(BaseModel):
    """A director or officer (CONTEXT.md: insider purchase). A 10% owner who is neither never is."""

    model_config = _FACT

    cik: str = Field(pattern=_CIK)
    name: str


class Filing(BaseModel):
    """A Form 4 or 4/A."""

    model_config = _FACT

    accession: str = Field(pattern=_ACCESSION)
    issuer_cik: str = Field(pattern=_CIK)
    form_type: Literal["4", "4/A"]
    filed_date: date
    # When it became public (PRD AC-03); None for history from the quarterly sets until it is fetched
    # per filing. Stored as UTC.
    accepted_at: AwareDatetime | None


class Unaccepted(BaseModel):
    """A stored filing still lacking its acceptance time: what to ask the SEC for, and where."""

    model_config = ConfigDict(frozen=True)

    accession: str
    issuer_cik: str


class Purchase(BaseModel):
    """One open-market purchase line, as filed — kept even when it will be excluded (PRD US-07)."""

    model_config = _FACT

    accession: str = Field(pattern=_ACCESSION)
    line_no: int = Field(ge=1)
    owner_cik: str = Field(pattern=_CIK)
    role: Literal["DIRECTOR", "OFFICER", "BOTH"]
    # Within the years a label can name: an insider's label is formed from this date's year.
    transaction_date: date = Field(
        ge=date(FIRST_TRADE_YEAR, 1, 1), le=date(LAST_TRADE_YEAR, 12, 31)
    )
    # Positive: a line of no shares, or a sign the parser lost, is not a purchase.
    shares: float = Field(gt=0, allow_inf_nan=False)
    # Missing or zero are judged later, by the method, and counted (NOT_A_PRICE).
    price: float | None = Field(allow_inf_nan=False)
    ticker_as_filed: str | None
    footnotes: str | None
    # The "held in the account" mark at first record (PRD AC-08) — the paper account's until ADR 0026,
    # which kept the column's name; None when the broker could not be read that day.
    held_in_paper: bool | None


class TradeMonth(BaseModel):
    """A month in which an insider made any open-market trade, purchase or sale."""

    model_config = _FACT

    owner_cik: str = Field(pattern=_CIK)
    year: int = Field(ge=FIRST_TRADE_YEAR, le=LAST_TRADE_YEAR)
    month: int = Field(ge=1, le=12)


class DailyBar(BaseModel):
    """One session's prices for a company (by CIK) or an index fund (by ticker).

    All bars of one fetch share ``fetched_at``: it is their adjustment basis, and an outcome is only
    ever computed from bars that share one (data-model.md rule R-1).
    """

    model_config = _FACT

    # A company's CIK, zero-padded as everywhere, or an index fund's ticker: an unpadded CIK would
    # start a second price series for the same company.
    instrument: str = Field(pattern=r"^(\d{10}|[A-Z]{1,5})$")
    session: date
    # As traded; None when the source does not give them — the broker never does (rule R-2).
    raw_open: PositivePrice | None
    raw_high: PositivePrice | None
    raw_low: PositivePrice | None
    raw_close: PositivePrice | None
    # Restated for splits only, as of fetched_at: the broker's TRADES bars (t01). They equal prices
    # as traded only for a session no split has followed, which is the caller's to establish (R-2).
    split_open: PositivePrice | None = None
    split_high: PositivePrice | None = None
    split_low: PositivePrice | None = None
    split_close: PositivePrice | None = None
    # Positive: an outcome divides by the entry, so a zero here would be an infinite result.
    adj_open: PositivePrice
    adj_close: PositivePrice
    source: Literal["BROKER", "TIINGO"]
    fetched_at: AwareDatetime


class SharesOutstanding(BaseModel):
    """Shares outstanding as a company reported them to the SEC, for the size class."""

    model_config = _FACT

    issuer_cik: str = Field(pattern=_CIK)
    # The count's own date: on the report's cover, or the period's end for a balance-sheet count.
    as_of: date
    shares: float = Field(gt=0, allow_inf_nan=False)
    # The 10-K or 10-Q it came from.
    accession: str | None = Field(pattern=_ACCESSION)
    # When that report reached the SEC, days after as_of: the count is public from this date.
    filed_date: date
    basis: ShareBasis

    @model_validator(mode="after")
    def _filed_after_its_cover_date(self) -> Self:
        # A count filed before its own date means the two were swapped, and swapped they would
        # bring back the look-ahead the filing date exists to prevent.
        if self.filed_date < self.as_of:
            raise ValueError(f"filed {self.filed_date}, before its cover date {self.as_of}")
        return self


# ---------------------------------------------------------------- derived, per method version
# Computed from the facts under one method version and keyed by it (data-model.md § Three layers):
# writing a version's row replaces that version's row with the same key and nothing else, so
# version 2 is stored beside version 1, never over it (rule R-4).

# The values the schema's CHECKs fix, which no method version changes.
ScoredLabel = Literal["OPPORTUNISTIC", "ROUTINE"]
SizeClass = Literal["LARGE", "SMALL"]
Scope = Literal["LIVING", "ALL"]
VerdictKind = Literal["WORKS", "DOES_NOT_WORK", "CANNOT_TELL", "MEASUREMENT_SUSPECT"]

MethodVersion = Annotated[int, Field(ge=1)]


class InsiderLabel(BaseModel):
    """An insider's label for one calendar year, set from the three before it (CONTEXT.md)."""

    model_config = _FACT

    owner_cik: str = Field(pattern=_CIK)
    year: int = Field(ge=FIRST_TRADE_YEAR, le=LAST_TRADE_YEAR)
    label: Label


class PurchaseKey(BaseModel):
    """A purchase line by the source's own key; the store finds its row."""

    model_config = _FACT

    accession: str = Field(pattern=_ACCESSION)
    line_no: int = Field(ge=1)


class PurchaseExclusion(BaseModel):
    """Why a purchase is left out under a method version: the first reason that applies (US-07)."""

    model_config = _FACT

    purchase: PurchaseKey
    reason: ExclusionReason


class Signal(BaseModel):
    """The unit that is scored: one company, one entry session, one label (sad.md §8).

    Opportunistic or routine only: an unclassified purchase is counted, never priced (sad.md §4).
    """

    model_config = _FACT

    issuer_cik: str = Field(pattern=_CIK)
    label: ScoredLabel
    entry_session: date
    # Whether the company still trades, by the latest ticker map (CONTEXT.md: living / vanished).
    living: bool
    purchases: tuple[PurchaseKey, ...] = Field(min_length=1)


class SignalScore(BaseModel):
    """A signal's outcome with all it was computed from, stored in one statement (rule R-1).

    The stock's two adjusted prices come from one fetch, and the index's two from one, so each pair
    shares one basis; storing them with the outcome lets anyone recompute it.

    ``early_exit``: the stock had no bar on its exit session, so ``exit_session`` is its last
    session before it and the index is measured to the same one (owner's decision, tracker O12).
    """

    model_config = _FACT

    size_class: SizeClass
    exit_session: date
    early_exit: bool = False
    entry_adj: PositivePrice
    exit_adj: PositivePrice
    index_entry_adj: PositivePrice
    index_exit_adj: PositivePrice
    # The stock's change minus the index's, as a fraction.
    outcome: float = Field(allow_inf_nan=False)


class SignalRecord(BaseModel):
    """A signal as stored. Open while it has neither an outcome nor a reason to have none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    method_version: int
    issuer_cik: str
    label: ScoredLabel
    entry_session: date
    living: bool
    first_price: float | None
    first_price_at: datetime | None
    size_class: SizeClass | None
    exit_session: date | None
    early_exit: bool | None
    entry_adj: float | None
    exit_adj: float | None
    index_entry_adj: float | None
    index_exit_adj: float | None
    outcome: float | None
    excluded_reason: SignalExclusion | None
    scored_at: datetime | None

    @property
    def is_open(self) -> bool:
        return self.outcome is None and self.excluded_reason is None


# ----------------------------------------------------------------------- lines and verdicts
# Only ever added (ADR 0014, rule R-4): the store has no statement that changes or removes one.


class LineRecord(BaseModel):
    """The owner's pass/fail line as recorded (CONTEXT.md). 0.0025 means +0.25% over 30 days."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    threshold: float
    recorded_at: datetime
    recorded_by: str


class VerdictStat(BaseModel):
    """One label and size class within a verdict: overall (``ALL``), large or small (sad.md §8)."""

    model_config = _FACT

    label: ScoredLabel
    size_class: Literal["ALL", "LARGE", "SMALL"]
    signals: int = Field(ge=0)
    # The purchases those signals group: five directors buying before one open are one signal of
    # five purchases (sad.md §8), and the scorecard shows both (PRD AC-01, AC-10).
    purchases: int = Field(ge=0)
    # Of the signals, those scored at an early exit — a company that stopped trading inside the
    # window, at its last close (tracker O12) — so the sample says what it is made of.
    early_exits: int = Field(ge=0)
    # Calendar months with a signal: each is one observation of the margin (sad.md §8).
    months: int = Field(ge=0)
    mean: float | None = Field(allow_inf_nan=False)
    # Half-width of the 95% interval. Unbounded is allowed: too few months give no interval at all.
    margin: float | None = Field(ge=0)

    @model_validator(mode="after")
    def _mean_with_margin(self) -> Self:
        if (self.mean is None) != (self.margin is None):
            raise ValueError("a mean and its margin are stored together, or neither is")
        if self.purchases < self.signals or self.early_exits > self.signals:
            raise ValueError("every signal groups a purchase or more, and early exits are signals")
        return self


class VerdictExclusion(BaseModel):
    """How many purchases one reason left out, as the verdict counted them (PRD US-07)."""

    model_config = _FACT

    reason: ExclusionReason | SignalExclusion
    purchases: int = Field(ge=0)


class VerdictLead(BaseModel):
    """How far opportunistic signals lay above routine ones of the same month and size class, in one
    size class or both: what a verdict of method version 2 is judged on (ADR 0018)."""

    model_config = _FACT

    size_class: Literal["ALL", "LARGE", "SMALL"]
    # The signals compared — in months and sizes with both labels — which the verdict rests on.
    signals: int = Field(ge=0)
    control_signals: int = Field(ge=0)
    # Calendar months with a size class of both labels: each is one observation of the margin.
    months: int = Field(ge=0)
    mean: float | None = Field(allow_inf_nan=False)
    # Half-width of the 95% interval. Unbounded is allowed: too few months give no interval at all.
    margin: float | None = Field(ge=0)

    @model_validator(mode="after")
    def _mean_with_margin(self) -> Self:
        if (self.mean is None) != (self.margin is None):
            raise ValueError("a lead and its margin are stored together, or neither is")
        return self


class Verdict(BaseModel):
    """One scope of a snapshot: living stocks only, or all (PRD AC-12).

    No line means no verdict and no averages (PRD AC-02, rule R-3): only the counts.
    """

    model_config = _FACT

    method_version: MethodVersion
    line_id: int | None
    scope: Scope
    verdict: VerdictKind | None
    unclassified: int = Field(ge=0)
    unpriced: int = Field(ge=0)
    stats: tuple[VerdictStat, ...]
    exclusions: tuple[VerdictExclusion, ...]
    # From method version 2, one per size class (ADR 0018); a version 1 verdict has none.
    leads: tuple[VerdictLead, ...] = ()

    @model_validator(mode="after")
    def _judged_only_against_a_line(self) -> Self:
        if (self.line_id is None) != (self.verdict is None):
            raise ValueError("a verdict is formed against a line, and a line always gives one")
        averaged: list[VerdictStat | VerdictLead] = [*self.stats, *self.leads]
        if self.line_id is None and any(s.mean is not None for s in averaged):
            raise ValueError("no average before a line is recorded (PRD AC-02, rule R-3)")
        groups = Counter((s.label, s.size_class) for s in self.stats)
        reasons = Counter(e.reason for e in self.exclusions)
        if any(n > 1 for n in groups.values()) or any(n > 1 for n in reasons.values()):
            raise ValueError("one row per label and size class, and per exclusion reason")
        _check_leads(self.method_version, self.verdict, self.leads)
        return self


class VerdictRecord(BaseModel):
    """A verdict as stored, with when it was formed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    formed_at: datetime
    method_version: int
    line_id: int | None
    scope: Scope
    verdict: VerdictKind | None
    unclassified: int
    unpriced: int
    stats: tuple[VerdictStat, ...]
    exclusions: tuple[VerdictExclusion, ...]
    leads: tuple[VerdictLead, ...]

    @model_validator(mode="after")
    def _leads_as_formed(self) -> Self:
        # A damaged file is refused by name, not met halfway through the scorecard.
        _check_leads(self.method_version, self.verdict, self.leads)
        return self


# The first method version judged on the lead (ADR 0018): its verdicts and every later one carry a
# lead per size class, and never "measurement suspect"; version 1's carry none.
_LEADS_FROM: Final = 2


def _check_leads(
    method_version: int, verdict: VerdictKind | None, leads: Sequence[VerdictLead]
) -> None:
    if method_version < _LEADS_FROM:
        if leads:
            raise ValueError(f"a verdict of method version {method_version} has no leads")
        return
    if sorted(lead.size_class for lead in leads) != ["ALL", "LARGE", "SMALL"]:
        raise ValueError(
            f"a verdict of method version {method_version} has one lead per size class: overall, "
            "large and small"
        )
    if verdict == "MEASUREMENT_SUSPECT":
        raise ValueError(
            f"a verdict of method version {method_version} subtracts the control, so it is never "
            "measurement suspect (ADR 0018)"
        )


class LeftOut(BaseModel):
    """Purchases a method version counts but does not score, of one reason and one mark of living:
    an exclusion (PRD US-07) or ``UNCLASSIFIED`` (AC-11)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: ExclusionReason | Literal["UNCLASSIFIED"]
    living: bool
    purchases: int = Field(ge=1)


class OpenPurchase(BaseModel):
    """A purchase a method version has not decided about yet — neither excluded nor in a signal —
    with its filing and its company as the latest ticker map judged it: what a collection works on
    (t20)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purchase: Purchase
    filing: Filing
    issuer: Issuer


class InsiderBuying(BaseModel):
    """One company's open-market purchases by its directors and officers over a span, as filed:
    context beside a candidate (candidates PRD AC-06), never a signal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purchases: int = Field(ge=1)
    insiders: int = Field(ge=1)


def _moment(value: datetime | None) -> str | None:
    """A moment as every ``*_at`` column stores it: ISO 8601, UTC."""
    # Always with microseconds, so two moments compare as text in time order.
    return None if value is None else value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _check(row: sqlite3.Row | tuple[object, ...]) -> CheckRecord:
    fields = dict(zip(CheckRecord.model_fields, row, strict=True))
    return CheckRecord.model_validate(fields)


_CHECK_COLUMNS = (
    "id, collection_id, source, checked_at, outcome, reason, new_items, covered_through"
)

# Each record's fields are named as its table's columns, so a query selects them in field order.
_SIGNAL_COLUMNS = ", ".join(SignalRecord.model_fields)
_LINE_COLUMNS = ", ".join(LineRecord.model_fields)
# A verdict's own columns; its stats and exclusions are read from their tables.
_VERDICT_FIELDS = tuple(
    f for f in VerdictRecord.model_fields if f not in ("stats", "exclusions", "leads")
)
_STAT_COLUMNS = ", ".join(VerdictStat.model_fields)
_LEAD_COLUMNS = ", ".join(VerdictLead.model_fields)

_METHOD_VERSION: TypeAdapter[int] = TypeAdapter(MethodVersion, config=ConfigDict(strict=True))


_R = TypeVar("_R", bound=BaseModel)


def _record(model: type[_R], fields: Sequence[str], row: Sequence[object]) -> _R:
    return model.model_validate(dict(zip(fields, row, strict=True)))


def _signal(row: Sequence[object]) -> SignalRecord:
    return _record(SignalRecord, tuple(SignalRecord.model_fields), row)


def _require_month(month: str) -> None:
    """A month of the free source's allowance, as ``price_symbol_months`` keys it."""
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) is None:
        raise ValueError(f"a month looks like '2026-10', not {month!r}")


def _method_version(value: int) -> int:
    try:
        return _METHOD_VERSION.validate_python(value)
    except ValidationError:
        raise ValueError(f"a method version is a whole number from 1, not {value!r}") from None



# The version the hourly cycle reads (Iter 6): the earnings calendar and the collection's sign of
# life arrive with version 2.
CYCLE_READS_VERSION: Final = 2


def is_busy(exc: sqlite3.Error) -> bool:
    """Whether SQLite refused for a lock another connection holds — past the 30-second wait."""
    return exc.sqlite_errorname.startswith(("SQLITE_BUSY", "SQLITE_LOCKED"))


def unreadable_reason(path: Path, needs: int = CYCLE_READS_VERSION) -> str | None:
    """Why the hourly cycle cannot read ``disclosures.db`` now, or None when it can (Iter 6 t05).

    Not an error to the cycle: the tabs that need the file say why. A file held busy past the wait
    is not a reason: its ``sqlite3.OperationalError`` goes to the caller (:func:`is_busy`). A file
    missing — the development machine, a host before its first collection — or not yet migrated —
    the hours between a deploy and the next collection — is waited for, never created or migrated
    here: only the collection writes this file.
    """
    if not path.exists():
        return f"no {path.name} yet: nothing has been collected"
    try:
        with DisclosureStore(path, read_only=True) as store:
            version = store.schema_version()
            # Both files number their versions from 1: the marker table tells this file from
            # state.db, as the migration runner does (a path swapped in the settings, say).
            marked = store.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collections'"
            ).fetchone()
    except sqlite3.DatabaseError as exc:  # unreadable, or not a database at all
        if is_busy(exc):
            # Held by the collection past the wait: a passing state, not a reason to show, so the
            # caller leaves what the tabs show instead of saying the file is not there (t09).
            raise
        return f"{path.name} could not be read: {exc}"
    if version > 0 and marked is None:
        return f"{path} is not a disclosures file"
    if version < needs:
        return f"{path.name} is at version {version}: the next collection migrates it"
    return None

class DisclosureStore(Handle):
    """Context-managed handle to ``disclosures.db`` (ADR 0013): facts, derived rows, decisions.

    Each fact write returns how many **new** rows it stored — keys not seen before; 0 when the same
    source rows are stored again — which is what a check's count of new items is made of. An update
    in place (a filled-in acceptance time, a later ticker map, a later fetch of bars) is not new and
    is not counted. Each write runs in its own transaction, or joins the one :meth:`transaction`
    holds, so a step can store a whole day of filings and its check as one unit.

    Derived rows are replaced only within their own method version; lines and verdicts are only
    ever added (data-model.md rule R-4).
    """

    def __init__(self, db_path: Path, *, read_only: bool = False) -> None:
        # read_only: the hourly cycle's view, which SQLite itself keeps from writing (Iter 6 t05).
        super().__init__(db_path, read_only=read_only)
        self._depth = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One unit of work: everything written inside it is kept, or none of it is.

        ``IMMEDIATE`` takes the write lock at the start, as in ``state.db``. A transaction opened
        inside this one joins it, and the outermost decides. Only this store's own transaction is
        joined: one opened any other way — a stray statement on ``conn`` — makes ``BEGIN`` fail
        loudly rather than have writes join a transaction nobody will commit.
        """
        if self._depth:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self.conn.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield
            # Inside the try: a COMMIT that fails — the file locked by a reader, a full disk — must
            # roll back too, or the connection would stay inside a transaction no one commits.
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        finally:
            self._depth = 0

    def _insert(self, sql: str, rows: Sequence[tuple[object, ...]]) -> int:
        """Run an insert that skips keys already stored; the count is of the new rows only."""
        if not rows:
            return 0
        with self.transaction():
            return self.conn.executemany(sql, rows).rowcount

    def _upsert(
        self,
        insert: str,
        update: str,
        rows: Sequence[tuple[object, ...]],
        updates: Sequence[tuple[object, ...]],
    ) -> int:
        """New rows first, counted; then the in-place updates, not counted. One transaction."""
        if not rows:
            return 0
        with self.transaction():
            new = self.conn.executemany(insert, rows).rowcount
            self.conn.executemany(update, updates)
        return new

    # ------------------------------------------------------------ the earnings calendar (Iter 6)
    def replace_earnings_calendar(self, rows: Sequence[EarningsDate], read_on: date) -> int:
        """The calendar as read today, in place of the one before, in one transaction: a failed
        read never reaches here, so the calendar kept is always a whole one (PRD AC-20). Returns
        how many of its dates are new."""
        with self.transaction():
            before = set(self.conn.execute("SELECT symbol, report_date FROM earnings_calendar"))
            self.conn.execute("DELETE FROM earnings_calendar")
            self.conn.executemany(
                "INSERT INTO earnings_calendar "
                "(symbol, report_date, time_of_day, fiscal_date_ending, read_on) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        r.symbol,
                        r.report_date.isoformat(),
                        r.time_of_day,
                        r.fiscal_date_ending.isoformat() if r.fiscal_date_ending else None,
                        read_on.isoformat(),
                    )
                    for r in rows
                ],
            )
        # New, as every source counts it: a symbol and date not in the calendar kept (AC-13).
        return sum((r.symbol, r.report_date.isoformat()) not in before for r in rows)

    def earnings_calendar(self) -> list[EarningsDate]:
        """Every row of the calendar kept, earliest report first."""
        rows = self.conn.execute(
            "SELECT symbol, report_date, time_of_day, fiscal_date_ending FROM earnings_calendar "
            "ORDER BY report_date, symbol"
        ).fetchall()
        return [
            EarningsDate(
                symbol=symbol,
                report_date=date.fromisoformat(reported),
                time_of_day=time_of_day,
                fiscal_date_ending=date.fromisoformat(fiscal) if fiscal else None,
            )
            for symbol, reported, time_of_day, fiscal in rows
        ]

    def earnings_read_on(self) -> date | None:
        """The New York date the calendar kept was read, or None before the first read."""
        row = self.conn.execute("SELECT MAX(read_on) FROM earnings_calendar").fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    # ------------------------------------------------------------ collections and checks
    def touch_collection(self, collection_id: int) -> None:
        """The collection's sign of life (Iter 6 t13): a collection killed without its handler
        stays RUNNING, and only a stale `alive_at` tells the dashboard it is dead."""
        with self.transaction():
            self.conn.execute(
                "UPDATE collections SET alive_at = ? WHERE id = ? AND status = 'RUNNING'",
                (utcnow(), collection_id),
            )

    def start_collection(self) -> int:
        with self.transaction():
            cur = self.conn.execute(
                # Alive from its first moment, so no window leaves a collection without a sign.
                "INSERT INTO collections (started_at, status, alive_at) VALUES (?, 'RUNNING', ?)",
                (now := utcnow(), now),
            )
        collection_id = cur.lastrowid
        assert collection_id is not None
        return collection_id

    def finish_collection(self, collection_id: int, status: Literal["OK", "FAILED"]) -> None:
        """Finish a collection that is running. Raises for one that is unknown or already
        finished: a second finish must not turn a failed day into a good one."""
        with self.transaction():
            cur = self.conn.execute(
                "UPDATE collections SET finished_at = ?, status = ? "
                "WHERE id = ? AND status = 'RUNNING'",
                (utcnow(), status, collection_id),
            )
            if cur.rowcount != 1:
                raise ValueError(f"collection {collection_id} is not running")

    def record_check(self, collection_id: int, check: Check) -> CheckRecord:
        with self.transaction():
            cur = self.conn.execute(
                "INSERT INTO checks (collection_id, source, checked_at, outcome, reason, "
                "new_items, covered_through) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    collection_id,
                    check.source,
                    utcnow(),
                    check.outcome,
                    check.reason,
                    check.new_items,
                    check.covered_through,
                ),
            )
            row = self.conn.execute(
                f"SELECT {_CHECK_COLUMNS} FROM checks WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        return _check(row)

    def _nth_latest(
        self, source: Source, *, successes_only: bool, skip: int = 0
    ) -> CheckRecord | None:
        # "Latest" is by row id, which only grows, not by checked_at: a clock stepped back would
        # otherwise reorder the checks — the rule previous_price follows in state.db.
        only_ok = "AND outcome = 'OK' " if successes_only else ""
        row = self.conn.execute(
            f"SELECT {_CHECK_COLUMNS} FROM checks WHERE source = ? {only_ok}"
            "ORDER BY id DESC LIMIT 1 OFFSET ?",
            (source, skip),
        ).fetchone()
        return None if row is None else _check(row)

    def recent_collections(self, limit: int) -> list[CollectionRecord]:
        """The newest collections first, each with its failed checks and why (the Log tab)."""
        rows = self.conn.execute(
            "SELECT id, started_at, finished_at, status, alive_at FROM collections "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        failed: dict[int, list[tuple[str, str]]] = {}
        for collection_id, source, reason in self.conn.execute(
            "SELECT collection_id, source, reason FROM checks WHERE outcome = 'FAILED' "
            "AND collection_id IN (SELECT id FROM collections ORDER BY id DESC LIMIT ?) ORDER BY id",
            (limit,),
        ):
            failed.setdefault(collection_id, []).append((source, reason))
        return [
            CollectionRecord(
                id=cid,
                started_at=datetime.fromisoformat(started),
                finished_at=datetime.fromisoformat(finished) if finished else None,
                status=status,
                alive_at=datetime.fromisoformat(alive) if alive else None,
                failed=tuple(failed.get(cid, ())),
            )
            for cid, started, finished, status, alive in rows
        ]

    def latest_check(self, source: Source) -> CheckRecord | None:
        """The source's most recent check, whatever its outcome — the one AC-06 says has failed."""
        return self._nth_latest(source, successes_only=False)

    def last_success(self, source: Source) -> CheckRecord | None:
        """When the source was last checked successfully (PRD AC-06), and its cursor."""
        return self._nth_latest(source, successes_only=True)

    def previous_success(self, source: Source) -> CheckRecord | None:
        """The successful check before the last one: what "N new since [previous check]" counts
        from (PRD AC-13).

        Successful, not merely earlier: the last success asked for everything after the previous
        one's cursor, so a failed or switched-off check between them brought nothing and is not
        where the count starts.
        """
        return self._nth_latest(source, successes_only=True, skip=1)

    def off_since(self, source: Source) -> OffSince | None:
        """For a source whose latest check found it off: the first check of that unbroken run of
        offs, and the latest reason. None for a source that is on, or never checked."""
        # One statement, so the latest check and the start of its run are read from one state of
        # the file, even with another process recording a check between two reads.
        row = self.conn.execute(
            "SELECT outcome, reason, ("
            "  SELECT checked_at FROM checks AS run WHERE run.source = latest.source"
            "  AND run.outcome = 'OFF' AND run.id > (SELECT COALESCE(MAX(id), 0) FROM checks"
            "  WHERE source = latest.source AND outcome != 'OFF') ORDER BY run.id LIMIT 1"
            ") FROM checks AS latest WHERE latest.source = ? ORDER BY latest.id DESC LIMIT 1",
            (source,),
        ).fetchone()
        if row is None or row[0] != "OFF":
            return None
        return OffSince(since=datetime.fromisoformat(row[2]), reason=row[1])

    def source_state(self, source: Source) -> SourceState:
        """Everything known of one source's checks, read from one state of the file: a check
        recorded between the reads cannot pair a latest check with another run's last success."""
        with self.reading():
            return SourceState(
                source=source,
                latest=self.latest_check(source),
                last_success=self.last_success(source),
                previous_success=self.previous_success(source),
                off=self.off_since(source),
            )

    def record_bulk_quarter(self, quarter: str, trade_rows: int) -> int:
        """A quarterly bulk set fully loaded, so a backfill that dies resumes at the next one."""
        if re.fullmatch(r"\d{4}Q[1-4]", quarter) is None:
            raise ValueError(f"a quarter looks like '2013Q1', not {quarter!r}")
        return self._insert(
            "INSERT INTO bulk_quarters (quarter, loaded_at, trade_rows) VALUES (?, ?, ?) "
            "ON CONFLICT (quarter) DO NOTHING",
            [(quarter, utcnow(), trade_rows)],
        )

    def loaded_quarters(self) -> frozenset[str]:
        rows = self.conn.execute("SELECT quarter FROM bulk_quarters").fetchall()
        return frozenset(r[0] for r in rows)

    # -------------------------------------------------- companies, insiders, filings, purchases
    def issuers(self) -> list[Issuer]:
        """Every stored company, by CIK: what a ticker map is applied to."""
        rows = self.conn.execute(
            "SELECT cik, name, ticker, exchange, map_date FROM issuers ORDER BY cik"
        ).fetchall()
        return [
            Issuer(
                cik=r[0], name=r[1], ticker=r[2], exchange=r[3], map_date=date.fromisoformat(r[4])
            )
            for r in rows
        ]

    def exchanges(self, symbols: Collection[str]) -> dict[str, str]:
        """The primary exchange of each symbol asked, from the SEC's map as last applied (ADR 0024):
        a ticker matched as `Mine` matches a symbol, so the map's ``BRK-B`` is ``BRK B``. A symbol
        two living companies share is left out rather than guessed."""
        found: dict[str, set[str]] = {}
        for ticker, exchange in self.conn.execute(
            "SELECT ticker, exchange FROM issuers WHERE ticker IS NOT NULL AND exchange IS NOT NULL"
        ):
            key = normalize_symbol(ticker)
            if key in symbols:
                found.setdefault(key, set()).add(exchange)
        return {key: next(iter(seen)) for key, seen in found.items() if len(seen) == 1}

    def store_issuers(self, issuers: Sequence[Issuer]) -> int:
        """Companies as a ticker map lists them. The one fact updated in place: a later map's
        ticker, name or exchange replaces an earlier one; an older map never replaces a newer."""
        rows = [(i.cik, i.name, i.ticker, i.exchange, i.map_date.isoformat()) for i in issuers]
        return self._upsert(
            "INSERT INTO issuers (cik, name, ticker, exchange, map_date) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (cik) DO NOTHING",
            # ISO dates compare as text in date order.
            "UPDATE issuers SET name = ?, ticker = ?, exchange = ?, map_date = ? "
            "WHERE cik = ? AND map_date <= ?",
            rows,
            [(name, ticker, exchange, day, cik, day) for cik, name, ticker, exchange, day in rows],
        )

    def add_issuers(self, issuers: Sequence[Issuer]) -> int:
        """Companies first met in a filing, before any ticker map has judged them. Insert only: a
        company already stored keeps its row, so a filing never undoes a map's judgement."""
        return self._insert(
            "INSERT INTO issuers (cik, name, ticker, exchange, map_date) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (cik) DO NOTHING",
            [(i.cik, i.name, i.ticker, i.exchange, i.map_date.isoformat()) for i in issuers],
        )

    def store_insiders(self, insiders: Sequence[Insider]) -> int:
        return self._insert(
            "INSERT INTO insiders (cik, name) VALUES (?, ?) ON CONFLICT (cik) DO NOTHING",
            [(i.cik, i.name) for i in insiders],
        )

    def store_filings(self, filings: Sequence[Filing]) -> int:
        """Filings by accession number. When it was first seen never changes (PRD N1 is measured
        from it); an acceptance time missing from history is filled in once it is known — an update,
        so not counted as new."""
        now = utcnow()
        return self._upsert(
            "INSERT INTO filings (accession, issuer_cik, form_type, filed_date, accepted_at, "
            "first_seen_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (accession) DO NOTHING",
            "UPDATE filings SET accepted_at = ? WHERE accession = ? AND accepted_at IS NULL",
            [
                (
                    f.accession,
                    f.issuer_cik,
                    f.form_type,
                    f.filed_date.isoformat(),
                    _moment(f.accepted_at),
                    now,
                )
                for f in filings
            ],
            [(_moment(f.accepted_at), f.accession) for f in filings if f.accepted_at is not None],
        )

    def first_collection_started(self) -> datetime | None:
        """When the first collection began: the free source's three months for vanished companies
        count from it (PRD N5). None before any."""
        row = self.conn.execute("SELECT MIN(started_at) FROM collections").fetchone()
        return None if row is None or row[0] is None else datetime.fromisoformat(row[0])

    def open_purchases(self, method_version: int, transacted_from: date) -> Iterator[OpenPurchase]:
        """Purchases from ``transacted_from`` on that ``method_version`` has neither excluded nor
        put in a signal: what a collection labels, checks and groups (t20). Company by company, and
        oldest first within each: a collection reads one company's prices at a time.

        Filed from that day too: a 2014 filing whose purchase is typed 2024 is out of the period,
        as its real date is, rather than counted as excluded within it (tracker O19). For any
        purchase dated on or before its filing the second test adds nothing.

        A first collection works on every purchase since 2016 — 235,634 for the SEC's history — so
        they are yielded one at a time, for the caller to keep only those it needs, and each filing,
        company, footnote text and repeated value is built once and shared by its purchases, those
        of a company only while it is read (t23). The query stays open while the purchases are
        taken, holding the file's read lock: a writer elsewhere — ``make set-line`` — waits for it,
        up to SQLite's 5 s, for the few seconds this takes."""
        version = _method_version(method_version)
        filings: dict[str, Filing] = {}
        issuers: dict[str, Issuer] = {}
        same: dict[str, str] = {}
        days: dict[str, date] = {}
        cursor = self.conn.execute(
            "SELECT p.accession, p.line_no, p.owner_cik, p.role, p.transaction_date, p.shares, "
            "p.price, p.ticker_as_filed, p.footnotes, p.held_in_paper, f.issuer_cik, f.form_type, "
            "f.filed_date, f.accepted_at, i.name, i.ticker, i.exchange, i.map_date "
            "FROM purchases AS p JOIN filings AS f ON f.accession = p.accession "
            "JOIN issuers AS i ON i.cik = f.issuer_cik WHERE p.transaction_date >= ? "
            "AND f.filed_date >= ? AND NOT EXISTS (SELECT 1 FROM purchase_exclusions AS pe "
            "WHERE pe.purchase_id = p.id AND pe.method_version = ?) "
            "AND NOT EXISTS (SELECT 1 FROM signal_purchases AS sp JOIN signals AS s "
            "ON s.id = sp.signal_id WHERE sp.purchase_id = p.id AND s.method_version = ?) "
            "ORDER BY f.issuer_cik, p.transaction_date, p.accession, p.line_no",
            (transacted_from.isoformat(), transacted_from.isoformat(), version, version),
        )
        company: str | None = None
        for r in cursor:
            if r[10] != company:  # a filing and its notes are one company's: let the last go
                company = r[10]
                filings.clear()
                same.clear()
            filing = filings.get(r[0])
            if filing is None:
                filing = filings[r[0]] = Filing(
                    accession=r[0],
                    issuer_cik=r[10],
                    form_type=r[11],
                    filed_date=date.fromisoformat(r[12]),
                    accepted_at=None if r[13] is None else datetime.fromisoformat(r[13]),
                )
            issuer = issuers.get(r[10])
            if issuer is None:
                issuer = issuers[r[10]] = Issuer(
                    cik=r[10],
                    name=r[14],
                    ticker=r[15],
                    exchange=r[16],
                    map_date=date.fromisoformat(r[17]),
                )
            day = days.get(r[4])
            if day is None:
                day = days[r[4]] = date.fromisoformat(r[4])
            purchase = Purchase(
                accession=filing.accession,
                line_no=r[1],
                owner_cik=same.setdefault(r[2], r[2]),
                role=r[3],
                transaction_date=day,
                shares=float(r[5]),
                price=None if r[6] is None else float(r[6]),
                ticker_as_filed=None if r[7] is None else same.setdefault(r[7], r[7]),
                footnotes=None if r[8] is None else same.setdefault(r[8], r[8]),
                held_in_paper=None if r[9] is None else bool(r[9]),
            )
            yield OpenPurchase(purchase=purchase, filing=filing, issuer=issuer)

    def purchases_of(self, keys: Sequence[PurchaseKey]) -> list[Purchase]:
        """The purchases named, in the order named; an unknown one is refused."""
        found: list[Purchase] = []
        for key in keys:
            r = self.conn.execute(
                "SELECT owner_cik, role, transaction_date, shares, price, ticker_as_filed, "
                "footnotes, held_in_paper FROM purchases WHERE accession = ? AND line_no = ?",
                (key.accession, key.line_no),
            ).fetchone()
            if r is None:
                raise ValueError(f"no purchase {key.accession} line {key.line_no} is stored")
            found.append(
                Purchase(
                    accession=key.accession,
                    line_no=key.line_no,
                    owner_cik=r[0],
                    role=r[1],
                    transaction_date=date.fromisoformat(r[2]),
                    shares=float(r[3]),
                    price=None if r[4] is None else float(r[4]),
                    ticker_as_filed=r[5],
                    footnotes=r[6],
                    held_in_paper=None if r[7] is None else bool(r[7]),
                )
            )
        return found

    def filed_tickers(self, issuer_cik: str) -> list[str]:
        """The tickers a company's purchases were filed under, the latest transaction's first:
        what the free source is asked by for a company the ticker map no longer lists (sad.md §4)."""
        rows = self.conn.execute(
            "SELECT p.ticker_as_filed, MAX(p.transaction_date) FROM purchases AS p "
            "JOIN filings AS f ON f.accession = p.accession "
            "WHERE f.issuer_cik = ? AND p.ticker_as_filed IS NOT NULL "
            "GROUP BY p.ticker_as_filed ORDER BY 2 DESC, 1",
            (issuer_cik,),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def insider_buying(
        self, transacted_from: date, transacted_to: date
    ) -> dict[str, InsiderBuying]:
        """Every company's purchase lines transacted within the two dates, both included, and the
        insiders who made them, by the company's CIK — as filed, exclusions and all: the candidates'
        context (candidates t13). A company with none has no entry. The upper date keeps out a
        line typed in a year to come (tracker O19)."""
        rows = self.conn.execute(
            "SELECT f.issuer_cik, COUNT(*), COUNT(DISTINCT p.owner_cik) FROM purchases AS p "
            "JOIN filings AS f ON f.accession = p.accession "
            "WHERE p.transaction_date BETWEEN ? AND ? GROUP BY f.issuer_cik",
            (transacted_from.isoformat(), transacted_to.isoformat()),
        ).fetchall()
        return {cik: InsiderBuying(purchases=n, insiders=k) for cik, n, k in rows}

    def trade_months_of(self, owner_cik: str) -> list[TradeMonth]:
        """The months an insider traded in the open market, oldest first: what a label is set
        from (CONTEXT.md)."""
        rows = self.conn.execute(
            "SELECT year, month FROM trade_months WHERE owner_cik = ? ORDER BY year, month",
            (owner_cik,),
        ).fetchall()
        return [TradeMonth(owner_cik=owner_cik, year=r[0], month=r[1]) for r in rows]

    def unaccepted_filings(self, filed_from: date, limit: int) -> list[Unaccepted]:
        """Up to ``limit`` filings from ``filed_from`` on still lacking their acceptance time, oldest
        first: what the next per-filing fetch asks for."""
        rows = self.conn.execute(
            "SELECT accession, issuer_cik FROM filings WHERE accepted_at IS NULL "
            "AND filed_date >= ? ORDER BY filed_date, accession LIMIT ?",
            (filed_from.isoformat(), limit),
        ).fetchall()
        return [Unaccepted(accession=r[0], issuer_cik=r[1]) for r in rows]

    def fill_acceptance_time(self, accession: str, accepted_at: datetime) -> bool:
        """Fill in a stored filing's missing acceptance time. True when it was filled; a time
        already stored is never replaced."""
        if accepted_at.tzinfo is None:
            raise ValueError("an acceptance time carries its zone")
        with self.transaction():
            cur = self.conn.execute(
                "UPDATE filings SET accepted_at = ? WHERE accession = ? AND accepted_at IS NULL",
                (_moment(accepted_at), accession),
            )
        return cur.rowcount == 1

    def store_purchases(self, purchases: Sequence[Purchase]) -> int:
        """Purchase lines by filing and line. Written once: the held mark is the one at first
        record (PRD AC-08)."""
        return self._insert(
            "INSERT INTO purchases (accession, line_no, owner_cik, role, transaction_date, "
            "shares, price, ticker_as_filed, footnotes, held_in_paper) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (accession, line_no) DO NOTHING",
            [
                (
                    p.accession,
                    p.line_no,
                    p.owner_cik,
                    p.role,
                    p.transaction_date.isoformat(),
                    p.shares,
                    p.price,
                    p.ticker_as_filed,
                    p.footnotes,
                    _flag(p.held_in_paper),
                )
                for p in purchases
            ],
        )

    def store_trade_months(self, months: Sequence[TradeMonth]) -> int:
        return self._insert(
            "INSERT INTO trade_months (owner_cik, year, month) VALUES (?, ?, ?) "
            "ON CONFLICT (owner_cik, year, month) DO NOTHING",
            [(m.owner_cik, m.year, m.month) for m in months],
        )

    # ------------------------------------------------------------ prices and company size
    def store_bars(self, bars: Sequence[DailyBar]) -> int:
        """Bars by instrument, session and source. A later fetch from one source replaces that
        source's earlier one whole — an update, so not counted as new: its adjustment basis is
        newer, and bars from two bases must never meet in one outcome (R-1). An earlier fetch
        stored late, a retry say, never replaces a later one. The other source's row for the same
        session is never touched (R-2).

        A broker bar with prices as traded is refused: the broker gives none (t01), and its
        split-restated prices stored as raw would pass a later split for no split. So is a
        free-source bar with split-restated prices, which only the broker gives."""
        for b in bars:
            raw = any(v is not None for v in (b.raw_open, b.raw_high, b.raw_low, b.raw_close))
            split = any(
                v is not None for v in (b.split_open, b.split_high, b.split_low, b.split_close)
            )
            if b.source == "BROKER" and raw:
                raise ValueError(
                    f"a broker bar of {b.instrument} for {b.session} with prices as traded: the "
                    "broker gives none, its TRADES prices go in split_* (data-model.md R-2)"
                )
            if b.source == "TIINGO" and split:
                raise ValueError(
                    f"a free-source bar of {b.instrument} for {b.session} with split-restated "
                    "prices: only the broker gives them (data-model.md R-2)"
                )
        rows = [
            (
                b.instrument,
                b.session.isoformat(),
                b.source,
                b.raw_open,
                b.raw_high,
                b.raw_low,
                b.raw_close,
                b.split_open,
                b.split_high,
                b.split_low,
                b.split_close,
                b.adj_open,
                b.adj_close,
                _moment(b.fetched_at),
            )
            for b in bars
        ]
        return self._upsert(
            "INSERT INTO daily_bars (instrument, session, source, raw_open, raw_high, raw_low, "
            "raw_close, split_open, split_high, split_low, split_close, adj_open, adj_close, "
            "fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (instrument, session, source) DO NOTHING",
            # Every fetched_at is UTC in one format (_moment), so the text compares in time order.
            "UPDATE daily_bars SET raw_open = ?, raw_high = ?, raw_low = ?, raw_close = ?, "
            "split_open = ?, split_high = ?, split_low = ?, split_close = ?, "
            "adj_open = ?, adj_close = ?, fetched_at = ? "
            "WHERE instrument = ? AND session = ? AND source = ? AND fetched_at < ?",
            rows,
            [(*row[3:], row[0], row[1], row[2], row[13]) for row in rows],
        )

    def store_shares(self, shares: Sequence[SharesOutstanding]) -> int:
        """Counts by company, cover date and filing date. A correction for the same cover date — a
        10-Q/A — is a row of its own, public from its own filing date, so ``size_class`` can tell
        what was known on any day. Two different counts for one company, cover date and filing date
        are refused, in one write or against the stored one: which to keep would depend on order."""
        rows = [
            (
                s.issuer_cik,
                s.as_of.isoformat(),
                s.filed_date.isoformat(),
                s.shares,
                s.accession,
                s.basis,
            )
            for s in shares
        ]
        if not rows:
            return 0
        counts: dict[tuple[str, str, str], float] = {}
        for cik, as_of, filed, count, _, _ in rows:
            if counts.setdefault((cik, as_of, filed), count) != count:
                raise ValueError(f"two share counts for {cik} as of {as_of}, filed {filed}")
        now = utcnow()
        with self.transaction():
            for (cik, as_of, filed), count in counts.items():
                stored = self.conn.execute(
                    "SELECT shares FROM shares_outstanding "
                    "WHERE issuer_cik = ? AND as_of = ? AND filed_date = ?",
                    (cik, as_of, filed),
                ).fetchone()
                if stored is not None and stored[0] != count:
                    raise ValueError(
                        f"{cik} as of {as_of}, filed {filed}: {count} shares, "
                        f"but {stored[0]} are stored"
                    )
            return self._insert(
                "INSERT INTO shares_outstanding "
                "(issuer_cik, as_of, filed_date, shares, accession, basis, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (issuer_cik, as_of, filed_date) DO NOTHING",
                [(*row, now) for row in rows],
            )

    def shares_of(self, issuer_cik: str) -> list[SharesOutstanding]:
        """A company's stored counts, by cover date and filing date."""
        rows = self.conn.execute(
            "SELECT as_of, shares, accession, filed_date, basis FROM shares_outstanding "
            "WHERE issuer_cik = ? ORDER BY as_of, filed_date",
            (issuer_cik,),
        ).fetchall()
        return [
            SharesOutstanding(
                issuer_cik=issuer_cik,
                as_of=date.fromisoformat(r[0]),
                shares=r[1],
                accession=r[2],
                filed_date=date.fromisoformat(r[3]),
                basis=r[4],
            )
            for r in rows
        ]

    def has_bars(self, instrument: str, source: Literal["BROKER", "TIINGO"]) -> bool:
        """Whether any bar of one instrument from one source is stored, without reading them."""
        row = self.conn.execute(
            "SELECT EXISTS (SELECT 1 FROM daily_bars WHERE instrument = ? AND source = ?)",
            (instrument, source),
        ).fetchone()
        return bool(row[0])

    def bars_of(self, instrument: str, source: Literal["BROKER", "TIINGO"]) -> list[DailyBar]:
        """One instrument's bars from one source, oldest first. By source, because one session may
        hold a row of each (t13), and the scoring code refuses two bars for one session."""
        rows = self.conn.execute(
            "SELECT session, raw_open, raw_high, raw_low, raw_close, split_open, split_high, "
            "split_low, split_close, adj_open, adj_close, fetched_at FROM daily_bars "
            "WHERE instrument = ? AND source = ? ORDER BY session",
            (instrument, source),
        ).fetchall()
        return [
            DailyBar(
                instrument=instrument,
                session=date.fromisoformat(r[0]),
                raw_open=r[1],
                raw_high=r[2],
                raw_low=r[3],
                raw_close=r[4],
                split_open=r[5],
                split_high=r[6],
                split_low=r[7],
                split_close=r[8],
                adj_open=r[9],
                adj_close=r[10],
                source=source,
                fetched_at=datetime.fromisoformat(r[11]),
            )
            for r in rows
        ]

    def count_price_symbol(self, month: str, symbol: str) -> bool:
        """Count a symbol against the free source's monthly allowance (PRD N5) the first time it is
        requested in a month. True when it was not counted yet."""
        _require_month(month)
        return 1 == self._insert(
            "INSERT INTO price_symbol_months (month, symbol, first_requested_at) VALUES (?, ?, ?) "
            "ON CONFLICT (month, symbol) DO NOTHING",
            [(month, symbol, utcnow())],
        )

    def admit_price_symbol(self, months: Sequence[str], symbol: str, allowance: int) -> bool:
        """Whether one more request for ``symbol`` keeps every one of ``months`` within the free
        source's allowance (PRD N5), counting it in each where it is new — checked and counted in
        one transaction, so that two writers cannot both take the last place. In a month where the
        symbol is counted already, asking for it again costs nothing. Two months when it is not
        known which one the source counts in: near a month's turn (``prices``)."""
        if isinstance(months, str):
            # A string is a sequence of its characters, each of which would be read as a month.
            raise TypeError("months is a sequence of months, not one month's string")
        if not months:
            raise ValueError("a symbol is counted in at least one month")
        for month in months:
            _require_month(month)
        if allowance < 1:
            raise ValueError(f"an allowance is at least one symbol, not {allowance}")
        with self.transaction():
            new = [
                month
                for month in months
                if self.conn.execute(
                    "SELECT 1 FROM price_symbol_months WHERE month = ? AND symbol = ?",
                    (month, symbol),
                ).fetchone()
                is None
            ]
            if any(self.price_symbols_in(month) >= allowance for month in new):
                return False
            for month in new:
                self.count_price_symbol(month, symbol)
            return True

    def price_symbols_in(self, month: str) -> int:
        """How many distinct symbols were requested from the free source in a month."""
        row = self.conn.execute(
            "SELECT COUNT(*) FROM price_symbol_months WHERE month = ?", (month,)
        ).fetchone()
        return int(row[0])

    # ------------------------------------------------------------------ derived: labels
    def store_labels(self, method_version: int, labels: Sequence[InsiderLabel]) -> int:
        """Insiders' labels under one method version. A label already stored for the same insider,
        year and version is replaced — a later backfill can fill in the years before — and is not
        counted as new; another version's labels are never touched."""
        version = _method_version(method_version)
        rows = [(lab.owner_cik, lab.year, version, lab.label) for lab in labels]
        if len({row[:2] for row in rows}) != len(rows):
            raise ValueError("two labels for one insider and year in one write")
        with self.transaction():
            for owner_cik in sorted({row[0] for row in rows}):
                if self.conn.execute(
                    "SELECT 1 FROM insiders WHERE cik = ?", (owner_cik,)
                ).fetchone() is None:
                    raise ValueError(f"no insider {owner_cik} is stored")
            return self._upsert(
                "INSERT INTO insider_labels (owner_cik, year, method_version, label) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (owner_cik, year, method_version) DO NOTHING",
                "UPDATE insider_labels SET label = ? "
                "WHERE owner_cik = ? AND year = ? AND method_version = ? AND label != ?",
                rows,
                [(label, cik, year, v, label) for cik, year, v, label in rows],
            )

    def label(self, method_version: int, owner_cik: str, year: int) -> Label | None:
        """The label an insider carries for ``year`` under a method version, if one is stored."""
        row = self.conn.execute(
            "SELECT label FROM insider_labels "
            "WHERE owner_cik = ? AND year = ? AND method_version = ?",
            (owner_cik, year, _method_version(method_version)),
        ).fetchone()
        if row is None:
            return None
        return InsiderLabel(owner_cik=owner_cik, year=year, label=row[0]).label

    # -------------------------------------------------------------- derived: exclusions
    def _purchases(self, keys: Sequence[PurchaseKey]) -> list[tuple[int, str]]:
        """Each purchase's row id and its company, in order. An unknown purchase is refused: a
        derived row about it would point at nothing."""
        found: list[tuple[int, str]] = []
        for key in keys:
            row = self.conn.execute(
                "SELECT p.id, f.issuer_cik FROM purchases AS p "
                "JOIN filings AS f ON f.accession = p.accession "
                "WHERE p.accession = ? AND p.line_no = ?",
                (key.accession, key.line_no),
            ).fetchone()
            if row is None:
                raise ValueError(f"no purchase {key.accession} line {key.line_no} is stored")
            found.append((int(row[0]), str(row[1])))
        if len({purchase_id for purchase_id, _ in found}) != len(found):
            raise ValueError("the same purchase named twice in one write")
        return found

    def store_purchase_exclusions(
        self, method_version: int, exclusions: Sequence[PurchaseExclusion]
    ) -> int:
        """Why purchases are left out under one method version (PRD US-07). A purchase already
        excluded under the same version keeps one row: a different reason replaces the stored one,
        with its new decision time, and is not counted as new."""
        version = _method_version(method_version)
        decided_at = utcnow()
        with self.transaction():
            found = self._purchases([e.purchase for e in exclusions])
            rows = [
                (purchase_id, version, e.reason, decided_at)
                for (purchase_id, _), e in zip(found, exclusions, strict=True)
            ]
            return self._upsert(
                "INSERT INTO purchase_exclusions (purchase_id, method_version, reason, decided_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (purchase_id, method_version) DO NOTHING",
                "UPDATE purchase_exclusions SET reason = ?, decided_at = ? "
                "WHERE purchase_id = ? AND method_version = ? AND reason != ?",
                rows,
                [(reason, at, pid, v, reason) for pid, v, reason, at in rows],
            )

    # ----------------------------------------------------------------- derived: signals
    def store_signal(self, method_version: int, signal: Signal) -> int:
        """A signal and its purchases under one method version; returns its id.

        Storing it again adds the purchases it did not have yet — a second director's filing for
        the same entry session — and updates whether the company still trades; nothing else
        changes. A decision already stored stands: the outcome is the company's from that entry
        session, however many purchases it groups. Refused: a purchase in another company, and a
        purchase already in another signal of the same version, which would then be scored twice.
        """
        version = _method_version(method_version)
        key = (version, signal.issuer_cik, signal.entry_session.isoformat(), signal.label)
        with self.transaction():
            found = self._purchases(signal.purchases)
            if any(issuer != signal.issuer_cik for _, issuer in found):
                raise ValueError(f"a purchase in another company than {signal.issuer_cik}")
            self.conn.execute(
                "INSERT INTO signals (method_version, issuer_cik, entry_session, label, living) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (method_version, issuer_cik, entry_session, label) "
                "DO UPDATE SET living = excluded.living",
                (*key, int(signal.living)),
            )
            row = self.conn.execute(
                "SELECT id FROM signals WHERE method_version = ? AND issuer_cik = ? "
                "AND entry_session = ? AND label = ?",
                key,
            ).fetchone()
            signal_id = int(row[0])
            for purchase_id, _ in found:
                elsewhere = self.conn.execute(
                    "SELECT s.id FROM signal_purchases AS sp "
                    "JOIN signals AS s ON s.id = sp.signal_id "
                    "WHERE sp.purchase_id = ? AND s.method_version = ? AND s.id != ?",
                    (purchase_id, version, signal_id),
                ).fetchone()
                if elsewhere is not None:
                    raise ValueError(
                        f"purchase {purchase_id} already belongs to signal {elsewhere[0]} "
                        f"under method version {version}"
                    )
            self.conn.executemany(
                "INSERT INTO signal_purchases (signal_id, purchase_id) VALUES (?, ?) "
                "ON CONFLICT (signal_id, purchase_id) DO NOTHING",
                [(signal_id, purchase_id) for purchase_id, _ in found],
            )
        return signal_id

    def _require_signal(self, signal_id: int) -> SignalRecord:
        row = self.conn.execute(
            f"SELECT {_SIGNAL_COLUMNS} FROM signals WHERE id = ?", (signal_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"no signal {signal_id} is stored")
        return _signal(row)

    def record_first_price(self, signal_id: int, price: float, at: datetime) -> bool:
        """The entry open as first recorded, live (PRD US-04). Written once and never replaced,
        because only the first recording was live. True when this call recorded it."""
        if isinstance(price, bool) or not isinstance(price, int | float):
            raise ValueError(f"a price is a number, not {price!r}")
        if not (math.isfinite(price) and price > 0):
            raise ValueError(f"a first price is positive and finite, not {price!r}")
        if at.utcoffset() is None:
            raise ValueError("the moment a first price was recorded carries its time zone")
        with self.transaction():
            self._require_signal(signal_id)
            cur = self.conn.execute(
                "UPDATE signals SET first_price = ?, first_price_at = ? "
                "WHERE id = ? AND first_price IS NULL",
                (float(price), _moment(at), signal_id),
            )
        return cur.rowcount == 1

    def score_signal(self, signal_id: int, score: SignalScore) -> None:
        """A signal's outcome, stored in one statement with its size class, exit session and the
        four adjusted prices it was computed from (rule R-1). Any decision stored for it before —
        an outcome or an exclusion — is replaced: it is its own version's to recompute.

        The exit is after the entry and within the window; only an early exit (O12) may be the
        entry session itself — a stock that stopped trading on the day it would be bought."""
        with self.transaction():
            signal = self._require_signal(signal_id)
            if score.exit_session < signal.entry_session or (
                score.exit_session == signal.entry_session and not score.early_exit
            ):
                raise ValueError(
                    f"exit {score.exit_session} is not after entry {signal.entry_session}"
                )
            if (score.exit_session - signal.entry_session).days > WINDOW_DAYS:
                raise ValueError(
                    f"exit {score.exit_session} is more than {WINDOW_DAYS} days after entry "
                    f"{signal.entry_session}"
                )
            self.conn.execute(
                "UPDATE signals SET size_class = ?, exit_session = ?, early_exit = ?, "
                "entry_adj = ?, exit_adj = ?, index_entry_adj = ?, index_exit_adj = ?, "
                "outcome = ?, excluded_reason = NULL, scored_at = ? WHERE id = ?",
                (
                    score.size_class,
                    score.exit_session.isoformat(),
                    int(score.early_exit),
                    score.entry_adj,
                    score.exit_adj,
                    score.index_entry_adj,
                    score.index_exit_adj,
                    score.outcome,
                    utcnow(),
                    signal_id,
                ),
            )

    def exclude_signal(self, signal_id: int, reason: SignalExclusion) -> None:
        """Leave a signal unscored, and why (data-model.md § Derived). A signal is scored or
        excluded, never both: whatever an earlier score stored for it is cleared."""
        if reason not in get_args(SignalExclusion):
            raise ValueError(f"not a reason to leave a signal unscored: {reason!r}")
        with self.transaction():
            self._require_signal(signal_id)
            self.conn.execute(
                "UPDATE signals SET excluded_reason = ?, scored_at = ?, size_class = NULL, "
                "exit_session = NULL, early_exit = NULL, entry_adj = NULL, exit_adj = NULL, "
                "index_entry_adj = NULL, index_exit_adj = NULL, outcome = NULL WHERE id = ?",
                (reason, utcnow(), signal_id),
            )

    def refresh_signal_living(self, method_version: int) -> int:
        """Bring each of a version's signals' "still trades" mark to the latest ticker map, which
        the verdict on living companies reads (PRD AC-12); how many changed. A company delisted
        inside its window was living when its signal was formed (t18)."""
        version = _method_version(method_version)
        living = "(SELECT i.ticker IS NOT NULL FROM issuers AS i WHERE i.cik = signals.issuer_cik)"
        with self.transaction():
            cur = self.conn.execute(
                f"UPDATE signals SET living = {living} "
                f"WHERE method_version = ? AND living != {living}",
                (version,),
            )
        return cur.rowcount

    def signals(self, method_version: int, *, open_only: bool = False) -> list[SignalRecord]:
        """A version's signals in the order they were formed. ``open_only``: those with neither an
        outcome nor an exclusion yet — what a collection tries to score."""
        still_open = " AND outcome IS NULL AND excluded_reason IS NULL" if open_only else ""
        rows = self.conn.execute(
            f"SELECT {_SIGNAL_COLUMNS} FROM signals WHERE method_version = ?{still_open} "
            "ORDER BY id",
            (_method_version(method_version),),
        ).fetchall()
        return [_signal(row) for row in rows]

    def signal_purchases(self, signal_id: int) -> list[PurchaseKey]:
        """The purchases a signal groups, by filing and line."""
        self._require_signal(signal_id)
        rows = self.conn.execute(
            "SELECT p.accession, p.line_no FROM signal_purchases AS sp "
            "JOIN purchases AS p ON p.id = sp.purchase_id WHERE sp.signal_id = ? "
            "ORDER BY p.accession, p.line_no",
            (signal_id,),
        ).fetchall()
        return [PurchaseKey(accession=r[0], line_no=r[1]) for r in rows]

    def signal_purchase_counts(self, method_version: int) -> dict[int, int]:
        """How many purchases each of a version's signals groups, by signal id: what a verdict
        counts for an excluded signal, and reports beside a scored one (t19)."""
        rows = self.conn.execute(
            "SELECT s.id, COUNT(*) FROM signals AS s JOIN signal_purchases AS sp "
            "ON sp.signal_id = s.id WHERE s.method_version = ? GROUP BY s.id",
            (_method_version(method_version),),
        ).fetchall()
        return {int(r[0]): int(r[1]) for r in rows}

    def left_out_purchases(self, method_version: int) -> list[LeftOut]:
        """The purchases a version counts without scoring, by reason and by whether their company
        still trades: each exclusion reason (PRD US-07, AC-04) and the unclassified (AC-11).

        Unclassified: the insider's label for the year of the transaction date is ``UNCLASSIFIED``
        and the purchase has no exclusion of that version, so no purchase is counted twice. One
        whose label is not computed yet is not counted anywhere: nothing is decided about it.
        """
        version = _method_version(method_version)
        # A company still trades while the current ticker map lists it (CONTEXT.md).
        living = "(SELECT i.ticker IS NOT NULL FROM issuers AS i WHERE i.cik = f.issuer_cik)"
        rows = self.conn.execute(
            f"SELECT pe.reason, {living}, COUNT(*) FROM purchase_exclusions AS pe "
            "JOIN purchases AS p ON p.id = pe.purchase_id "
            "JOIN filings AS f ON f.accession = p.accession "
            "WHERE pe.method_version = ? GROUP BY 1, 2 "
            "UNION ALL "
            f"SELECT 'UNCLASSIFIED', {living}, COUNT(*) FROM purchases AS p "
            "JOIN filings AS f ON f.accession = p.accession "
            "JOIN insider_labels AS l ON l.owner_cik = p.owner_cik AND l.method_version = ? "
            "AND l.year = CAST(substr(p.transaction_date, 1, 4) AS INTEGER) "
            "WHERE l.label = 'UNCLASSIFIED' AND NOT EXISTS (SELECT 1 FROM purchase_exclusions "
            "AS pe WHERE pe.purchase_id = p.id AND pe.method_version = ?) GROUP BY 1, 2 "
            "ORDER BY 1, 2",
            (version, version, version),
        ).fetchall()
        return [LeftOut(reason=r[0], living=bool(r[1]), purchases=r[2]) for r in rows]

    def schema_version(self) -> int:
        """The version the file was migrated to, as the migration runner reads it; 0 for a file
        never migrated. For a command that must not migrate: the scorecard writes nothing (t21)."""
        return read_version(self.conn)

    @contextmanager
    def reading(self) -> Iterator[None]:
        """Several reads from one state of the file, taking no write lock: a line and the snapshot
        judged against it, read by two statements, cannot straddle a commit between them. Inside
        :meth:`transaction` the reads already share one."""
        if self._depth or self.conn.in_transaction:
            yield
            return
        self.conn.execute("BEGIN DEFERRED")
        try:
            yield
        finally:
            # Nothing was written: ending the read releases the file to the next writer.
            self.conn.execute("ROLLBACK")

    # ------------------------------------------------------------ decisions: the line
    # Lines, verdicts and their rows are only ever inserted (ADR 0014, rule R-4). Nothing below
    # updates or deletes one, and a test holds this file to that.
    def add_line(self, threshold: float, recorded_by: str) -> LineRecord:
        """Record a new pass/fail line. A line is never changed: a new one is a new row, and every
        verdict keeps the line it was judged against (PRD AC-02)."""
        if isinstance(threshold, bool) or not isinstance(threshold, int | float):
            raise ValueError(f"a line is a number, not {threshold!r}")
        if not math.isfinite(threshold):
            raise ValueError(f"a line is finite, not {threshold!r}")
        if not recorded_by.strip():
            raise ValueError("a line names who recorded it")
        with self.transaction():
            cur = self.conn.execute(
                "INSERT INTO lines (threshold, recorded_at, recorded_by) VALUES (?, ?, ?)",
                (float(threshold), utcnow(), recorded_by),
            )
            row = self.conn.execute(
                f"SELECT {_LINE_COLUMNS} FROM lines WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        return _record(LineRecord, tuple(LineRecord.model_fields), row)

    def lines(self) -> list[LineRecord]:
        """Every line recorded, oldest first: the line's history as a dated list (ADR 0014)."""
        rows = self.conn.execute(f"SELECT {_LINE_COLUMNS} FROM lines ORDER BY id").fetchall()
        return [_record(LineRecord, tuple(LineRecord.model_fields), row) for row in rows]

    def current_line(self) -> LineRecord | None:
        """The line recorded last, the one a new verdict is judged against; None before the first."""
        # Latest by id, not by recorded_at: a clock stepped back must not bring an older line back.
        row = self.conn.execute(
            f"SELECT {_LINE_COLUMNS} FROM lines ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return None if row is None else _record(LineRecord, tuple(LineRecord.model_fields), row)

    # --------------------------------------------------------- decisions: the verdicts
    def store_snapshot(self, verdicts: Sequence[Verdict]) -> list[VerdictRecord]:
        """One snapshot: a verdict on living stocks only and one on all, formed together against the
        current line and one method version (PRD AC-12). Always added beside the earlier ones.

        Judged against a line that is no longer the current one — the owner recorded a new line
        while a collection was forming its verdict — it is refused, so the latest snapshot always
        names the current line; forming it again uses the new one.
        """
        if sorted(v.scope for v in verdicts) != ["ALL", "LIVING"]:
            raise ValueError("a snapshot is one verdict on living stocks and one on all")
        if len({(v.method_version, v.line_id) for v in verdicts}) != 1:
            raise ValueError("both verdicts of a snapshot share a line and a method version")
        for v in verdicts:
            # Again here, for a model built without validation: no average before a line (R-3).
            averaged: list[VerdictStat | VerdictLead] = [*v.stats, *v.leads]
            if v.line_id is None and any(
                s.mean is not None or s.margin is not None for s in averaged
            ):
                raise ValueError("no average before a line is recorded (PRD AC-02, rule R-3)")
        line_id = verdicts[0].line_id
        with self.transaction():
            # Inside the transaction, which holds the write lock: no line can be added in between.
            current = self.current_line()
            if line_id != (None if current is None else current.id):
                raise ValueError(
                    f"judged against line {line_id}, but the current line is "
                    f"{None if current is None else current.id}: form the verdict again"
                )
            formed_at = utcnow()
            ids: list[int] = []
            for v in verdicts:
                cur = self.conn.execute(
                    "INSERT INTO verdicts (formed_at, method_version, line_id, scope, verdict, "
                    "unclassified, unpriced) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        formed_at,
                        v.method_version,
                        v.line_id,
                        v.scope,
                        v.verdict,
                        v.unclassified,
                        v.unpriced,
                    ),
                )
                assert cur.lastrowid is not None
                ids.append(cur.lastrowid)
                self.conn.executemany(
                    f"INSERT INTO verdict_stats (verdict_id, {_STAT_COLUMNS}) "
                    f"VALUES (?, {', '.join('?' for _ in VerdictStat.model_fields)})",
                    [
                        (cur.lastrowid, *(getattr(s, f) for f in VerdictStat.model_fields))
                        for s in v.stats
                    ],
                )
                self.conn.executemany(
                    "INSERT INTO verdict_exclusions (verdict_id, reason, purchases) "
                    "VALUES (?, ?, ?)",
                    [(cur.lastrowid, e.reason, e.purchases) for e in v.exclusions],
                )
                self.conn.executemany(
                    f"INSERT INTO verdict_leads (verdict_id, {_LEAD_COLUMNS}) "
                    f"VALUES (?, {', '.join('?' for _ in VerdictLead.model_fields)})",
                    [
                        (cur.lastrowid, *(getattr(lead, f) for f in VerdictLead.model_fields))
                        for lead in v.leads
                    ],
                )
            return self._verdicts(ids)

    def latest_snapshot(self) -> list[VerdictRecord]:
        """The snapshot formed last, what ``make scorecard`` shows; empty before the first."""
        # By id: every snapshot is two rows written in one transaction, so the newest two are one
        # snapshot whatever the clock said when it was formed.
        rows = self.conn.execute("SELECT id FROM verdicts ORDER BY id DESC LIMIT 2").fetchall()
        snapshot = self._verdicts(sorted(int(r[0]) for r in rows))
        if snapshot and (
            sorted(v.scope for v in snapshot) != ["ALL", "LIVING"]
            or len({v.formed_at for v in snapshot}) != 1
        ):
            raise RuntimeError("the newest verdicts are not one snapshot: disclosures.db is damaged")
        return snapshot

    def _verdicts(self, ids: Sequence[int]) -> list[VerdictRecord]:
        # A reader opens a file at version 2 too, before the next collection migrates it: no leads
        # there, only version 1 verdicts (data-model.md § version 3).
        with_leads = (
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'verdict_leads'"
            ).fetchone()
            is not None
        )
        snapshot: list[VerdictRecord] = []
        for verdict_id in ids:
            row = self.conn.execute(
                f"SELECT {', '.join(_VERDICT_FIELDS)} FROM verdicts WHERE id = ?", (verdict_id,)
            ).fetchone()
            stats = self.conn.execute(
                f"SELECT {_STAT_COLUMNS} FROM verdict_stats "
                "WHERE verdict_id = ? ORDER BY label, size_class",
                (verdict_id,),
            ).fetchall()
            excluded = self.conn.execute(
                "SELECT reason, purchases FROM verdict_exclusions WHERE verdict_id = ? "
                "ORDER BY reason",
                (verdict_id,),
            ).fetchall()
            leads = (
                self.conn.execute(
                    f"SELECT {_LEAD_COLUMNS} FROM verdict_leads WHERE verdict_id = ? "
                    "ORDER BY size_class",
                    (verdict_id,),
                ).fetchall()
                if with_leads
                else []
            )
            fields = dict(zip(_VERDICT_FIELDS, row, strict=True))
            snapshot.append(
                VerdictRecord.model_validate(
                    fields
                    | {
                        "stats": tuple(
                            _record(VerdictStat, tuple(VerdictStat.model_fields), s) for s in stats
                        ),
                        "exclusions": tuple(
                            VerdictExclusion(reason=e[0], purchases=e[1]) for e in excluded
                        ),
                        "leads": tuple(
                            _record(VerdictLead, tuple(VerdictLead.model_fields), lead)
                            for lead in leads
                        ),
                    }
                )
            )
        return snapshot
