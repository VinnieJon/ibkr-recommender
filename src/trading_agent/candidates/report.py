"""The report conclusion's rules (candidates-additions t09; PRD AC-06, AC-08, AC-09, AC-12; sad.md
§6, §8; ADR 0025).

Pure: from the quarter a 10-Q or 10-K reports and the same quarter a year before
(``figures.ReportQuarters``), the company's filings list and what the estimate's source answered,
three facts, each with its size and state, and how many of the three improved:

- **earnings per share** against the analysts' estimate for the quarter — the difference as a
  fraction of the estimate's size, *improved* beyond the settings' ``eps_unchanged_within`` (2%)
  over it, *worse* beyond it under, *unchanged* between. An estimate of zero has no size: the
  figure above it is improved, below it worse, with no difference given. Both figures are Alpha
  Vantage's, on one basis;
- **revenue** against the same quarter a year before, in percent, beyond ``revenue_unchanged_within``
  (1%);
- **the operating margin** against the same quarter a year before, in points, beyond
  ``margin_unchanged_within_points`` (half a point).

Example (AC-06): EPS 1.12 against an estimate of 1.05, +6.7%, *improved*; revenue 1,061 against
1,000, +6.1%, *improved*; margin 18.1% against 18.3%, −0.2 points, *unchanged* — 2 of 3 improved.
The sizes are worked out by :func:`revenue_change`, :func:`margin_points` and :func:`eps_surprise`,
which the tab uses too, so a size is never worked out two ways.

A fact that cannot be compared says why, and counts as not improved (AC-08): ``UNKNOWN`` when its
figures can never compare — a revenue known and not above zero; ``MISSING`` when a figure is not
there — the report's not readable yet, the source's figure not come — which the caller turns into
"pending" or, once its days are up, "unknown" / "no estimate" (:func:`conclusion`);
``NO_ESTIMATE`` when the source lists the quarter's reported figure without an estimate.

The fourth quarter's figures are the 10-K's year less its nine months (``figures``, AC-09); earnings
per share is not subtracted, and comes from the source. A quarter five days or more longer or shorter
than the one a year before — 14 weeks against 13 — is marked (:attr:`ReportReading.long_quarter`).
A report whose figures the SEC does not give yet is read from its filing alone
(:func:`unread_report`), so it can wait as "figures not readable yet" (AC-12).

An estimate belongs to the quarter when the source's fiscal period end is within :data:`MATCH` of
the filing's: a 52/53-week year ends near the month's end, which the source rounds. The day the
results were announced is the **first** 8-K with item 2.02 filed after the quarter's end and no later
than the quarter's first report — an amendment keeps its original's; a later 8-K under 2.02 in that
window, a presentation say, is not the results — else the source's reported day when it falls in the
same window.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Final, Literal, Self, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_agent.candidates.checks import eight_k, url_of
from trading_agent.candidates.figures import FiscalQuarter, Known, ReportQuarters
from trading_agent.candidates.schedule import KYIV
from trading_agent.config import CandidatesConfig
from trading_agent.sec.bulk_facts import Filing, Submissions
from trading_agent.state.candidate_store import (
    AnnouncedFrom,
    Conclusion,
    ConclusionChange,
    ConclusionRecord,
    Days,
    EpsState,
    EstimateOutcome,
    EstimateRecord,
    FactState,
    Figure,
    OutsideFigure,
    OutsideName,
    ReportFigure,
    ReportForm,
)

# An estimate's fiscal period end and the filing's, at most this far apart (sad.md §6, R4).
MATCH: Final = timedelta(days=10)
# Quarters this many days apart or more are not alike: 98 days against 91 is marked (AC-09).
LONG_QUARTER_DAYS: Final = 5
# The 8-K item under which results of operations are announced.
RESULTS_ITEM: Final = "2.02"
# A report and the filing it amends report the same period, as the SEC dates it, within this; a
# 52/53-week year ends within it of its month-and-day.
SAME_PERIOD: Final = timedelta(days=7)
# A value on a margin's edge is within it: 1.0% computed as 1.0000000000000009% is unchanged.
_SLACK: Final = 1e-9
_FORMS: Final = frozenset(get_args(ReportForm))
_ANNUAL: Final = frozenset({"10-K", "10-K/A"})

Compared = Literal["IMPROVED", "UNCHANGED", "WORSE"]
FactReading = Literal["IMPROVED", "UNCHANGED", "WORSE", "MISSING", "UNKNOWN"]
EpsReading = Literal["IMPROVED", "UNCHANGED", "WORSE", "MISSING", "NO_ESTIMATE"]
_COMPARED: Final = frozenset(get_args(Compared))


class Margins(BaseModel):
    """How far a fact may move and still read *unchanged* (AC-06): the settings'."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    eps: float = Field(ge=0)  # a fraction of the estimate's size
    revenue: float = Field(ge=0)  # a fraction of the year before's
    margin_points: float = Field(ge=0)  # percentage points

    @classmethod
    def of(cls, settings: CandidatesConfig) -> Self:
        return cls(
            eps=settings.eps_unchanged_within,
            revenue=settings.revenue_unchanged_within,
            margin_points=settings.margin_unchanged_within_points,
        )


class Fact(BaseModel):
    """Revenue or the margin as read: its state, and its size — a fraction for revenue, points for
    the margin — where it compares."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: FactReading
    change: float | None = None

    @model_validator(mode="after")
    def _a_size_with_a_comparison(self) -> Self:
        if (self.change is not None) != (self.state in _COMPARED):
            raise ValueError(f"a fact compared has its size, and only then: {self}")
        return self


class Eps(BaseModel):
    """Earnings per share as read: its state, the quarter the source gave for it, and the
    difference as a fraction of the estimate's size — none for an estimate of zero."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EpsReading
    quarter: EstimateRecord | None = None
    surprise: float | None = None

    @model_validator(mode="after")
    def _stands_on_its_quarter(self) -> Self:
        q = self.quarter
        reported = q.reported_eps if q else None
        estimate = q.estimated_eps if q else None
        if self.state == "MISSING":
            # No quarter, or its results not in yet — its estimate perhaps known.
            stands = reported is None
        elif self.state == "NO_ESTIMATE":
            stands = reported is not None and estimate is None
        else:
            stands = reported is not None and estimate is not None
        if not stands:
            raise ValueError(f"EPS {self.state} does not stand on its quarter: {q}")
        sized = self.state in _COMPARED and estimate != 0
        if (self.surprise is not None) != sized:
            raise ValueError("a difference for EPS compared with an estimate not zero, and only")
        return self


class ReportReading(BaseModel):
    """What one report says against the year before and the estimate (AC-06), before the caller
    says which missing figures are pending (:func:`conclusion`). Its fields are the conclusion's
    where they share a name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cik: str
    period_end: date
    quarter: str  # 'Q3 FY2026'
    form: ReportForm
    accession: str
    report_url: str
    filed: date
    announced: date | None
    announced_from: AnnouncedFrom | None
    days: Days | None  # None: the report not readable yet
    days_before: Days | None
    revenue: float | None
    revenue_before: float | None
    operating_income: float | None
    operating_income_before: float | None
    revenue_fact: Fact
    margin_fact: Fact
    eps: Eps
    figures: tuple[ReportFigure, ...]  # the filings'; the source's are the conclusion's

    @property
    def improved(self) -> int:
        """How many of the three improved: always of 3 (AC-08)."""
        states = (self.revenue_fact.state, self.margin_fact.state, self.eps.state)
        return sum(state == "IMPROVED" for state in states)

    @property
    def long_quarter(self) -> bool:
        """The quarter and the year before's differ by five days or more: 14 weeks against 13."""
        return long_quarter(self.days, self.days_before)


# ------------------------------------------------------------------- the sizes, shared


def revenue_change(revenue: float | None, before: float | None) -> float | None:
    """Revenue against the same quarter a year before, a fraction; None when either is not known
    and above zero."""
    if revenue is None or before is None or revenue <= 0 or before <= 0:
        return None
    return revenue / before - 1


def margins(
    revenue: float | None,
    revenue_before: float | None,
    income: float | None,
    income_before: float | None,
) -> tuple[float, float] | None:
    """The operating margins of the quarter and of the same quarter a year before, fractions; None
    when a figure is not known or a revenue not above zero."""
    if revenue_change(revenue, revenue_before) is None or income is None or income_before is None:
        return None
    assert revenue is not None and revenue_before is not None
    return income / revenue, income_before / revenue_before


def margin_points(
    revenue: float | None,
    revenue_before: float | None,
    income: float | None,
    income_before: float | None,
) -> float | None:
    """The operating margin against the same quarter a year before, in percentage points; None
    when a figure is not known or a revenue not above zero."""
    both = margins(revenue, revenue_before, income, income_before)
    return None if both is None else (both[0] - both[1]) * 100


def eps_surprise(reported: float | None, estimate: float | None) -> float | None:
    """Earnings per share against the estimate, a fraction of the estimate's size — a smaller loss
    than the one estimated is above it; None without both, or for an estimate of zero."""
    if reported is None or estimate is None or estimate == 0:
        return None
    return (reported - estimate) / abs(estimate)


def long_quarter(days: int | None, days_before: int | None) -> bool:
    """A quarter five days or more longer or shorter than the one it is compared with (AC-09)."""
    if days is None or days_before is None:
        return False
    return abs(days - days_before) >= LONG_QUARTER_DAYS


# --------------------------------------------------------------------- reading a report


def read_report(
    report: ReportQuarters,
    submissions: Submissions,
    estimates: Sequence[EstimateRecord],
    margins: Margins,
) -> ReportReading:
    """The three facts of ``report``, a 10-Q or 10-K of the company ``submissions`` lists, with the
    source's ``estimates`` for its ticker."""
    now, before = report.quarter, report.year_before
    form = _form(report.form)
    revenue = _value(now.revenue)
    revenue_before = _value(before.revenue) if before else None
    income = _value(now.operating_income)
    income_before = _value(before.operating_income) if before else None
    matched = match_estimate(estimates, now.end)
    announced, announced_from = _announced(submissions, now.end, report.filed, form, matched)
    return ReportReading(
        cik=submissions.cik,
        period_end=now.end,
        quarter=_name(now.number, _fiscal_year(report, submissions, form)),
        form=form,
        accession=report.accession,
        report_url=url_of(submissions, report.accession),
        filed=report.filed,
        announced=announced,
        announced_from=announced_from,
        days=now.days,
        days_before=before.days if before else None,
        revenue=revenue,
        revenue_before=revenue_before,
        operating_income=income,
        operating_income_before=income_before,
        revenue_fact=_revenue(revenue, revenue_before, margins.revenue),
        margin_fact=_margin(revenue, revenue_before, income, income_before, margins.margin_points),
        eps=_eps(matched, margins.eps),
        figures=_filed(now, before),
    )


def unread_report(
    filing: Filing,
    submissions: Submissions,
    estimates: Sequence[EstimateRecord],
    margins: Margins,
) -> ReportReading | None:
    """A 10-Q or 10-K whose figures the SEC does not give yet, read from its place in the filings
    list alone: its quarter by the period it reports and the company's fiscal year end, revenue and
    the margin missing — "report filed, figures not readable yet" (AC-12) — and earnings per share as
    the source gives it. None when the filing names no period."""
    if filing.report_date is None:
        return None
    form = _form(filing.form)
    period_end = filing.report_date
    number, fiscal_year = _quarter_of(period_end, submissions.fiscal_year_end, form)
    matched = match_estimate(estimates, period_end)
    announced, announced_from = _announced(submissions, period_end, filing.filed, form, matched)
    return ReportReading(
        cik=submissions.cik,
        period_end=period_end,
        quarter=_name(number, fiscal_year),
        form=form,
        accession=filing.accession,
        report_url=url_of(submissions, filing.accession),
        filed=filing.filed,
        announced=announced,
        announced_from=announced_from,
        days=None,
        days_before=None,
        revenue=None,
        revenue_before=None,
        operating_income=None,
        operating_income_before=None,
        revenue_fact=Fact(state="MISSING"),
        margin_fact=Fact(state="MISSING"),
        eps=_eps(matched, margins.eps),
        figures=(),
    )


def latest_filed(submissions: Submissions) -> Filing | None:
    """The company's latest 10-Q or 10-K in its filings list — by the period it reports, then the
    day filed — leaving amendments out: an amendment is its original's quarter (AC-13). None when
    the list holds none that names its period."""
    reports = [
        f
        for f in submissions.filings
        if f.form in ("10-Q", "10-K") and f.report_date is not None
    ]
    return max(reports, key=lambda f: (f.report_date, f.filed), default=None)


def same_period(one: date, other: date) -> bool:
    """Two dates of one quarter's end, as a filing and the facts may give them (:data:`SAME_PERIOD`)."""
    return abs(one - other) <= SAME_PERIOD


def later(filing: Filing, period_end: date) -> bool:
    """``filing`` reports a quarter later than the one ending ``period_end``."""
    return filing.report_date is not None and filing.report_date > period_end + SAME_PERIOD


def match_estimate(estimates: Sequence[EstimateRecord], period_end: date) -> EstimateRecord | None:
    """The source's quarter whose fiscal period end is within :data:`MATCH` of ``period_end``, the
    nearest; None when none is — never another quarter's (sad.md R4)."""
    near = [e for e in estimates if abs(e.fiscal_end - period_end) <= MATCH]
    return min(near, key=lambda e: (abs(e.fiscal_end - period_end), e.fiscal_end), default=None)


def _name(number: int, fiscal_year: int) -> str:
    return f"Q{number} FY{fiscal_year}"


def _fiscal_year(report: ReportQuarters, submissions: Submissions, form: ReportForm) -> int:
    """The fiscal year as the report names it; where it names none, as :func:`_quarter_of` does."""
    if report.fiscal_year is not None:
        return report.fiscal_year
    return _quarter_of(report.quarter.end, submissions.fiscal_year_end, form)[1]


def _quarter_of(period_end: date, fiscal_year_end: str | None, form: ReportForm) -> tuple[int, int]:
    """The quarter's number and its fiscal year's, from the period it ends and the company's fiscal
    year end ('MMDD', December's when none is given): a 10-K's is the fourth; a 10-Q's counts the
    quarters left to the year's end. The year is the calendar year the fiscal year ends in — the
    year before for one ending in January's first week, a 52/53-week year named by its start, as the
    SEC's fiscal-year focus is. A fallback: a report's own fiscal year, where its facts give one,
    is the name (``ReportQuarters.fiscal_year``)."""
    month, day = (12, 31)
    if fiscal_year_end:
        month, day = int(fiscal_year_end[:2]), int(fiscal_year_end[2:])
    # The year's end on or after the period's end, give or take a 52/53-week year's week.
    year_end = next(
        end
        for end in (_on(year, month, day) for year in range(period_end.year, period_end.year + 2))
        if end >= period_end - SAME_PERIOD
    )
    number = 4
    if form not in _ANNUAL:
        left = round((year_end - period_end).days / 91.3)
        number = min(3, max(1, 4 - left))
    named = year_end.year - 1 if (year_end.month, year_end.day) <= (1, 7) else year_end.year
    return number, named


def _on(year: int, month: int, day: int) -> date:
    """``month``/``day`` of ``year``; the 28th for a 29 February the year lacks."""
    try:
        return date(year, month, day)
    except ValueError:
        return date(year, month, 28)


def _form(form: str) -> ReportForm:
    if form not in _FORMS:
        raise ValueError(f"a conclusion is of a 10-Q or 10-K, not a {form}")
    return cast(ReportForm, form)


def _value(figure: object) -> float | None:
    return figure.value if isinstance(figure, Known) else None


def _state(change: float, within: float) -> Compared:
    if change > within + _SLACK:
        return "IMPROVED"
    if change < -within - _SLACK:
        return "WORSE"
    return "UNCHANGED"


def _never_compares(*revenues: float | None) -> bool:
    """A revenue known and not above zero: no figure still to come makes a fact compare."""
    return any(r is not None and r <= 0 for r in revenues)


def _revenue(revenue: float | None, before: float | None, within: float) -> Fact:
    if _never_compares(revenue, before):
        return Fact(state="UNKNOWN")
    change = revenue_change(revenue, before)
    if change is None:
        return Fact(state="MISSING")
    return Fact(state=_state(change, within), change=change)


def _margin(
    revenue: float | None,
    revenue_before: float | None,
    income: float | None,
    income_before: float | None,
    within_points: float,
) -> Fact:
    if _never_compares(revenue, revenue_before):
        return Fact(state="UNKNOWN")
    points = margin_points(revenue, revenue_before, income, income_before)
    if points is None:
        return Fact(state="MISSING")
    return Fact(state=_state(points, within_points), change=points)


def _eps(quarter: EstimateRecord | None, within: float) -> Eps:
    if quarter is None or quarter.reported_eps is None:
        return Eps(state="MISSING", quarter=quarter)
    if quarter.estimated_eps is None:
        return Eps(state="NO_ESTIMATE", quarter=quarter)
    surprise = eps_surprise(quarter.reported_eps, quarter.estimated_eps)
    if surprise is None:
        # An estimate of zero: no size to take a fraction of, so the side it falls on.
        return Eps(state=_state(quarter.reported_eps, 0.0), quarter=quarter)
    return Eps(state=_state(surprise, within), quarter=quarter, surprise=surprise)


def _first_filed(submissions: Submissions, period_end: date, filed: date, form: ReportForm) -> date:
    """When the quarter was first reported: for an amendment, the earliest 10-Q or 10-K for the
    same period in the filings list, else its own day."""
    if not form.endswith("/A"):
        return filed
    originals = [
        f.filed
        for f in submissions.filings
        if f.form in _FORMS
        and f.report_date is not None
        and same_period(f.report_date, period_end)
        and f.filed <= filed
    ]
    return min(originals, default=filed)


def _announced(
    submissions: Submissions,
    period_end: date,
    filed: date,
    form: ReportForm,
    matched: EstimateRecord | None,
) -> tuple[date | None, AnnouncedFrom | None]:
    by = _first_filed(submissions, period_end, filed, form)
    results = eight_k(RESULTS_ITEM)
    days = [f.filed for f in submissions.filings if results(f) and period_end < f.filed <= by]
    if days:
        return min(days), "8-K"
    reported_on = matched.reported_on if matched is not None else None
    if reported_on is not None and period_end < reported_on <= by:
        return reported_on, "ALPHA_VANTAGE"
    return None, None


def cited(name: str, figure: Known) -> tuple[Figure, ...]:
    """A figure as a row cites it: once for each filing its value came from — a fourth quarter
    names the 10-K and the 10-Q it is the year less; twelve months, both their reports (AC-14)."""
    seen: dict[str, Figure] = {}
    for s in figure.sources:
        seen.setdefault(
            s.accession,
            Figure(
                name=name,
                value=figure.value,
                period_end=figure.end,
                accession=s.accession,
                form=s.form,
                filed=s.filed,
            ),
        )
    return tuple(seen.values())


def _filed(now: FiscalQuarter, before: FiscalQuarter | None) -> tuple[Figure, ...]:
    """The quarters' revenue and operating income, each named as the conclusion's field it stands
    behind."""
    named = [("revenue", now.revenue), ("operating_income", now.operating_income)]
    if before is not None:
        named += [
            ("revenue_before", before.revenue),
            ("operating_income_before", before.operating_income),
        ]
    return tuple(f for name, value in named if isinstance(value, Known) for f in cited(name, value))


# ----------------------------------------------------------------- the conclusion it becomes


class Pending(BaseModel):
    """A missing figure still waited for: since when, and how many days it has been missed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    since: datetime
    misses: int = Field(ge=0)

    @model_validator(mode="after")
    def _since_a_known_time(self) -> Self:
        if self.since.tzinfo is None:
            raise ValueError(f"a moment carries its time zone: {self.since!r}")
        return self


class Settled(BaseModel):
    """A missing figure waited for no longer: its days are up, or the source has no estimates for
    the stock — it reads "unknown" or "no estimate"."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    misses: int = Field(ge=0)


Waiting = Pending | Settled


def waiting(missing: bool, misses: int, since: datetime, retry_days: int) -> Waiting:
    """How a figure waits (AC-11, AC-12): not missing, it waits for nothing; missing, it is tried
    again on each of the next ``retry_days`` days it is missed on, and settles once it has been
    missed on more days than that — the first read and five more, by default."""
    if not missing:
        return Settled(misses=0)
    if misses <= retry_days:
        return Pending(since=since, misses=misses)
    return Settled(misses=misses)


def eps_waiting(
    asked: EstimateOutcome | None,
    missing: bool,
    misses: int,
    since: datetime,
    retry_days: int,
) -> Waiting:
    """How earnings per share waits once the source was ``asked`` — or not, None: kept already, or
    no request left (AC-11). ``missing``: the reading has no result for the quarter; ``misses``: the
    days missed before this ask. Only an answer counts a day missed; a stock the source knows no
    quarters for reads "no estimate" at once; the limit note, a refusal or no answer never counts,
    nor reads "no estimate"."""
    if asked == "NO_QUARTERS":
        return Settled(misses=misses)
    if asked == "ANSWERED":
        return waiting(missing, misses + missing, since, retry_days)
    # Not asked, or no answer: waited for still, no day missed.
    return Pending(since=since, misses=misses) if missing else Settled(misses=0)

# The fields a conclusion takes from its reading as they are; its figures gain the source's.
_SHARED: Final = tuple(
    sorted(set(ReportReading.model_fields) & set(Conclusion.model_fields) - {"figures"})
)


def conclusion(
    reading: ReportReading,
    *,
    ticker: str,
    facts: Waiting,
    eps: Waiting,
    news: bool,
) -> Conclusion:
    """The conclusion ``reading`` comes to, its missing figures pending or settled as the caller
    decides — ``facts`` for revenue and the margin, ``eps`` for the estimate: the selection and the
    watch keep the days (AC-11, AC-12). The waiting's misses are kept whatever the states.

    The source's figures are shown as far as it gave them: an estimate known before the results
    beside "estimate pending", and still beside "no estimate" when the results never came — the
    tab says which is missing."""
    revenue = _fact_state(reading.revenue_fact.state, facts)
    margin = _fact_state(reading.margin_fact.state, facts)
    eps_state = _eps_state(reading.eps.state, eps)
    quarter = reading.eps.quarter
    reported = quarter.reported_eps if quarter else None
    estimate = quarter.estimated_eps if quarter else None
    given: tuple[tuple[OutsideName, float | None], ...] = (
        ("eps_reported", reported),
        ("eps_estimate", estimate),
    )
    outside = tuple(
        OutsideFigure(
            name=name,
            value=value,
            period_end=quarter.fiscal_end,
            source="ALPHA_VANTAGE",
            read_at=quarter.read_at,
        )
        for name, value in given
        if quarter is not None and value is not None
    )
    return Conclusion(
        **{field: getattr(reading, field) for field in _SHARED},
        ticker=ticker,
        revenue_state=revenue,
        margin_state=margin,
        facts_pending_since=_since(facts) if "PENDING" in (revenue, margin) else None,
        facts_misses=facts.misses,
        eps_reported=reported,
        eps_estimate=estimate,
        eps_state=eps_state,
        eps_read_at=quarter.read_at if quarter is not None and outside else None,
        eps_pending_since=_since(eps) if eps_state == "PENDING" else None,
        eps_misses=eps.misses,
        improved=reading.improved,
        figures=reading.figures + outside,
        news=news,
    )


def _fact_state(read: FactReading, waiting: Waiting) -> FactState:
    if read == "MISSING":
        return "PENDING" if isinstance(waiting, Pending) else "UNKNOWN"
    return cast(FactState, read)


def _eps_state(read: EpsReading, waiting: Waiting) -> EpsState:
    if read == "MISSING":
        return "PENDING" if isinstance(waiting, Pending) else "NO_ESTIMATE"
    return cast(EpsState, read)


def _since(waiting: Waiting) -> datetime | None:
    return waiting.since if isinstance(waiting, Pending) else None


# ------------------------------------------------------------------------ the daily watch (t11)


class Refresh(BaseModel):
    """What the daily watch does for one candidate (sad.md §6): read ``filing``'s quarter — a new
    report, or the stored quarter's own while its figures are pending — or, with ``reads_facts``
    False, only ask for the estimate pending; and whether to ask at all. ``amendment``: an
    amendment of the stored quarter to read in its place, if the facts hold its figures."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filing: Filing
    stored: ConclusionRecord | None  # the quarter's conclusion as stored; None for a new report
    reads_facts: bool
    asks: bool
    amendment: Filing | None = None

    @property
    def period_end(self) -> date:
        if self.stored is not None:
            return self.stored.period_end
        assert self.filing.report_date is not None  # latest_filed takes only those that name one
        return self.filing.report_date

    @property
    def pending(self) -> bool:
        """The stored quarter still waits for a figure or its estimate."""
        return self.reads_facts or self.asks


def refresh(
    stored: ConclusionRecord | None, found: Submissions, today: date, amendment_days: int
) -> Refresh | None:
    """The watch's rule, "the latest report has no finished conclusion" (sad.md §6): a 10-Q or
    10-K later than the stored quarter is read as new; else a stored quarter with its figures
    pending is read again, and one with its estimate pending asked again (AC-11, AC-12); and an
    amendment of the stored quarter, filed after its report and in the last ``amendment_days``, is
    read in its place if the facts hold its figures (AC-13) — one whose figures never come, a Part
    III 10-K/A say, is let go after those days. None: nothing to do."""
    newest = latest_filed(found)
    if newest is not None and (stored is None or later(newest, stored.period_end)):
        return Refresh(filing=newest, stored=None, reads_facts=True, asks=True)
    if stored is None:
        return None
    amendments = [
        f
        for f in found.filings
        if f.form in ("10-Q/A", "10-K/A")
        and f.report_date is not None
        and same_period(f.report_date, stored.period_end)
        # Strictly after the report read last: two filed on one day are read once each.
        and (f.filed, f.accession) > (stored.filed, stored.accession)
        and (today - f.filed).days <= amendment_days
    ]
    amendment = max(amendments, key=lambda f: (f.filed, f.accession), default=None)
    facts_pending = "PENDING" in (stored.revenue_state, stored.margin_state)
    eps_pending = stored.eps_state == "PENDING"
    if not (facts_pending or eps_pending or amendment):
        return None
    own = next((f for f in found.filings if f.accession == stored.accession), None)
    if own is None:
        # Out of the recent list: read by its accession, from what the conclusion keeps of it.
        own = Filing(
            accession=stored.accession,
            form=stored.form,
            filed=stored.filed,
            report_date=stored.period_end,
            items=(),
            primary_document="",
        )
    return Refresh(
        filing=own,
        stored=stored,
        reads_facts=facts_pending,
        asks=eps_pending,
        amendment=amendment,
    )


def is_news(filed: date, selection_day: date, today: date, news_days: int) -> bool:
    """A report is news when filed after the selection began and at most ``news_days`` days before
    ``today``, when its conclusion is first shown (sad.md §6): a catch-up is not. The day before the
    selection counts as after it: the bulk files it read are rebuilt nightly, and lack that day's
    last filings, as the warning signs' watch allows."""
    return filed >= selection_day - timedelta(days=1) and (today - filed).days <= news_days


def revisit(
    todo: Refresh,
    *,
    ticker: str,
    read: ReportQuarters | None,
    facts_read: bool,
    submissions: Submissions,
    estimates: Sequence[EstimateRecord],
    asked: EstimateOutcome | None,
    margins: Margins,
    now: datetime,
    retry_days: int,
    news: bool,
) -> Conclusion | None:
    """The conclusion ``todo`` comes to, from ``read`` — the quarter of ``todo.filing`` as the
    company's facts give it, None when they hold none of it, or were not read (``facts_read``
    False: a failed read counts no day missed). The stored quarter's days missed and since when are
    carried on: a day is missed only on a read or an answer without the figure (AC-11, AC-12), and
    at most once a day, however often the watch runs. A fact settled stays so unless its report is
    read again. None when there is nothing to store: an amendment whose figures the facts lack."""
    stored = todo.stored
    if todo.reads_facts:
        if read is not None:
            reading = read_report(read, submissions, estimates, margins)
        elif todo.filing.form.endswith("/A"):
            return None
        else:
            unread = unread_report(todo.filing, submissions, estimates, margins)
            if unread is None:
                return None
            reading = unread
    else:
        assert stored is not None  # only a stored quarter asks for its estimate alone
        reading = _stored_reading(stored, submissions, estimates, margins)
    prior = stored if stored is not None and same_period(stored.period_end, reading.period_end) else None

    facts: Waiting
    if todo.reads_facts:
        missing = "MISSING" in (reading.revenue_fact.state, reading.margin_fact.state)
        since = (prior.facts_pending_since if prior else None) or now
        misses = _within_days(prior.facts_misses if prior else 0, since, now)
        facts = waiting(missing, misses + (facts_read and missing), since, retry_days)
    else:
        facts = Settled(misses=prior.facts_misses if prior else 0)

    eps_missing = reading.eps.state == "MISSING"
    eps_misses = prior.eps_misses if prior else 0
    eps: Waiting
    if prior is not None and prior.eps_state == "NO_ESTIMATE" and eps_missing and asked is None:
        eps = Settled(misses=eps_misses)  # settled, and not asked again
    elif not eps_missing:
        eps = Settled(misses=eps_misses)
    else:
        since = (prior.eps_pending_since if prior else None) or now
        eps = eps_waiting(asked, True, _within_days(eps_misses, since, now), since, retry_days)
    return conclusion(reading, ticker=ticker, facts=facts, eps=eps, news=news)


def _within_days(misses: int, since: datetime, now: datetime) -> int:
    """Days missed so far, no more than the days since the wait began before today: one more today
    makes at most one a day, however often the watch runs — a run by hand beside the timer's."""
    days = (now.astimezone(KYIV).date() - since.astimezone(KYIV).date()).days
    return min(misses, max(0, days))


def _stored_reading(
    stored: ConclusionRecord,
    submissions: Submissions,
    estimates: Sequence[EstimateRecord],
    margins: Margins,
) -> ReportReading:
    """A stored conclusion's report as a reading — its two facts from the filings as stored, and
    earnings per share read afresh from ``estimates``, with the announced day it may now bring:
    what the watch has when only the estimate was pending."""
    matched = match_estimate(estimates, stored.period_end)
    announced, announced_from = _announced(
        submissions, stored.period_end, stored.filed, stored.form, matched
    )
    shared = {field: getattr(stored, field) for field in _SHARED}
    shared.update(announced=announced, announced_from=announced_from)
    return ReportReading(
        **shared,
        revenue_fact=_stored_fact(
            stored.revenue_state, revenue_change(stored.revenue, stored.revenue_before)
        ),
        margin_fact=_stored_fact(
            stored.margin_state,
            margin_points(
                stored.revenue,
                stored.revenue_before,
                stored.operating_income,
                stored.operating_income_before,
            ),
        ),
        eps=_eps(matched, margins.eps),
        figures=tuple(f for f in stored.figures if not isinstance(f, OutsideFigure)),
    )


def _stored_fact(state: FactState, change: float | None) -> Fact:
    if state in _COMPARED:
        return Fact(state=cast(FactReading, state), change=change)
    # Settled as unknown: no figure still to come is read for it.
    return Fact(state="UNKNOWN")


# How a moved conclusion's line says why it moved (AC-10, AC-11, AC-13).
_SAID: Final[dict[ConclusionChange, str]] = {
    "NEW": "",
    "FIGURES_CAME": " (figures came)",
    "ESTIMATE_CAME": " (estimate came)",
    "AMENDED": " (amended)",
    "SETTLED": "",
}


def line(
    conclusion: Conclusion, change: ConclusionChange | None, *, told_before: bool
) -> str | None:
    """The words a moved conclusion is told in on Findings, in AC-06's terms: "Q3 FY2026: 2 of 3
    improved (estimate came) · not a recommendation". None when it is not told: not news, not
    moved, new with its figures not readable yet (sad.md §6), or a pending fact settled once the
    conclusion was told — settled before it ever was, it is told then, its first line (AC-15)."""
    if change is None or not conclusion.news:
        return None
    if "PENDING" in (conclusion.revenue_state, conclusion.margin_state) and not told_before:
        return None
    if change == "SETTLED" and told_before:
        return None
    return f"{conclusion.quarter}: {conclusion.improved} of 3 improved{_SAID[change]}{NOT_ADVICE}"


# What every told conclusion ends with, on Findings and in the day summary (AC-08, AC-10).
NOT_ADVICE: Final = " · not a recommendation"


def summary_words(what: str) -> str:
    """A Findings line as the day summary names it, after its ticker (AC-10): "Q2 FY2026: 2 of 3
    improved (estimate came) · not a recommendation" reads "2 of 3 improved (estimate came)" — the
    summary says "not a recommendation" once, at its end."""
    _, _, told = what.partition(": ")
    return (told or what).removesuffix(NOT_ADVICE)


def was_told(stored: ConclusionRecord | None) -> bool:
    """Whether a stored conclusion has had its line: a conclusion that is news is told at the first
    move that leaves its figures known (:func:`line`), and its states have not moved since."""
    return (
        stored is not None
        and stored.news
        and "PENDING" not in (stored.revenue_state, stored.margin_state)
    )
