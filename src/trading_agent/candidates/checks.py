"""The healthy checks and the warning signs: stage 1 of the selection, from filings alone (candidates
t07; PRD AC-03, AC-05, §8 T1–T7; sad.md §8).

Pure functions over a company's typed figures (:mod:`.figures`) and its submissions
(:mod:`trading_agent.sec.bulk_facts`), with the thresholds of :class:`CandidatesConfig`. Each gives an
:class:`Outcome` — passed, failed or unknown, with the values it compared and every figure it read
— under the name the selection stores it by (``CandidateStore``'s ``selection_failures``).

**The checks, at the latest fiscal year:**

- ``size`` (T1, its stage-1 floor): revenue at least ``min_revenue_usd``.
- ``roc`` (T2): operating income × (1 − ``tax_rate``) ÷ (equity + debt), at least
  ``min_return_on_capital``. Equity and debt at the year's end. Equity + debt at or below zero fails
  on the known figures: a return on no capital, or on less than none, says nothing.
- ``margin`` (T3): the latest operating margin — operating income ÷ revenue — no more than
  ``max_margin_drop_points`` below its average over the last five fiscal years, the latest among
  them, each year's margin weighing the same. A year with revenue at or below zero has no margin,
  and fails.
- ``debt`` (T4): (debt − cash) ÷ (operating income + depreciation and amortisation) at most
  ``max_net_debt_to_ebitda``. Net cash — debt at most cash — passes whatever the earnings, which it
  then does not need; net debt against earnings at or below zero fails. Debt *no debt reported*
  (:class:`~.figures.NoDebtReported`, the owner's rule of 2026-10-24) is nothing, here and in T2,
  and the outcome says so.
- ``fcf`` (T5): free cash flow — cash from operations less capital spending — above zero in at
  least ``min_fcf_positive_years`` of the last ``fcf_years`` fiscal years.
- ``revenue`` (T6): the latest fiscal year's revenue above that of ``revenue_years`` before: the
  fiscal year ending within :data:`YEAR_SLACK` of the same date that many years earlier. A company
  that moved its year end has none, and is unknown.

**The warning signs** (AC-05), each found with the filings that show it, newest first:

- ``warning:restatement`` and ``warning:auditor_change``: an 8-K or 8-K/A with item 4.02, or 4.01,
  filed within 12 months of the selection day — from the day a year before to the day itself;
- ``warning:late_filing``: an NT 10-K or NT 10-Q, or an amendment of one, filed within the same;
- ``warning:dilution`` (T7): shares up more than ``max_share_growth`` in a year — the latest fiscal
  year's weighted average count against the year before's (:data:`YEAR_SLACK`), both as one filing
  gives them. The weighted average, not the cover page's count: each 10-K restates its earlier
  years' averages for a split, where a cover count doubles at a two-for-one split; and two years of
  one filing share any slip of scale it makes (t06's findings). Two years the filings give only
  from different filings are unknown;
- ``warning:going_concern``: t08's reading of the latest 10-K (:mod:`.going_concern`). It needs the
  document from the SEC, so it runs last, only for a company that passed every other check
  (sad.md §8): :func:`stage_one` leaves it out, :func:`going_concern_due` says whether it is due,
  and :func:`with_going_concern` adds its outcome.

**Unknown.** A check that needs a figure the filings do not give is unknown, and an unknown check
fails (AC-03): the outcome names what is missing. A check whose answer does not turn on the missing
figure is not unknown: net cash passes T4 whatever the earnings, and T5 passes on enough known years
above zero, or fails when even the unknown years could not bring it to enough.

**Healthy** is every check passed, going concern included (:attr:`Health.healthy`). :func:`failures`
counts the companies failing each check, on known figures and on unknown apart, every check named:
a company failing three checks is counted under each of the three.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta
from typing import Annotated, Final, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_agent.candidates import going_concern as gc
from trading_agent.candidates.figures import (
    NO_DEBT_REPORTED,
    Figures,
    FiscalYear,
    Known,
    NoDebtReported,
    Unknown,
    free_cash_flow,
)
from trading_agent.candidates.universe import Member
from trading_agent.config import CandidatesConfig
from trading_agent.sec.bulk_facts import ACCESSION, Filing, Submissions, document_url
from trading_agent.sec.edgar import folder
from trading_agent.state.candidate_store import CheckFailures

CheckName = Literal[
    "size",
    "roc",
    "margin",
    "debt",
    "fcf",
    "revenue",
    "warning:going_concern",
    "warning:restatement",
    "warning:auditor_change",
    "warning:late_filing",
    "warning:dilution",
]
# Every stage-1 check, in the order they run and the tab lists them.
STAGE_ONE: Final[tuple[CheckName, ...]] = get_args(CheckName)
GOING_CONCERN: Final = "warning:going_concern"
Status = Literal["PASSED", "FAILED", "UNKNOWN"]

# T3's average is over this many fiscal years, the latest among them.
MARGIN_YEARS: Final = 5
# A fiscal year "n years before" another ends within this of the same date n years earlier: a 52-
# or 53-week year moves its end by up to a week.
YEAR_SLACK: Final = timedelta(days=20)
# A measure at its threshold is within it: the settings' own example, 12% against 14% at 2.0
# points, passes, where floating point makes it 2.0000000000000018; 110 shares against 100 is up
# 10%, not more. Far below any difference a filing can show.
_SLACK: Final = 1e-9
_RESTATEMENT: Final = "4.02"
_AUDITOR_CHANGE: Final = "4.01"
_EIGHT_K: Final = frozenset({"8-K", "8-K/A"})
_LATE: Final = frozenset({"NT 10-K", "NT 10-Q", "NT 10-K/A", "NT 10-Q/A"})
_URL: Final = r"^https://\S+$"


class Used(BaseModel):
    """A figure a check read, by the figures module's name, with the filings it came from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str  # 'revenue', 'operating_income', 'debt', 'free_cash_flow', 'weighted_shares', ...
    year_end: date
    figure: Annotated[Known | NoDebtReported, Field(discriminator="kind")]


class Evidence(BaseModel):
    """The filing that shows a warning sign (AC-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    accession: str = Field(pattern=ACCESSION)
    form: str
    filed: date
    url: str = Field(pattern=_URL)
    # Going concern: the sentence that states the doubt.
    quote: str | None = None


class Outcome(BaseModel):
    """One check on one company: its status, what it compared, and what it read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: CheckName
    status: Status
    # The measure compared with the threshold — a return, a ratio, points, years, a growth — where
    # it can be formed.
    value: float | None = None
    threshold: float | None = None
    # What the measure is made of, by name: {'operating_income': ..., 'capital': ...}.
    parts: dict[str, float] = Field(default_factory=dict)
    used: tuple[Used, ...] = ()
    # Unknown: what the filings do not give, as 'debt at 2025-12-31'.
    missing: tuple[str, ...] = ()
    # In words, where the values alone do not say it: 'net cash', 'no debt reported', ...
    note: str | None = None
    # A warning sign found: the filings that show it, newest first.
    found: tuple[Evidence, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.status == "UNKNOWN") != bool(self.missing):
            raise ValueError(
                f"{self.check}: an unknown outcome, and only one, names what is missing"
            )
        is_sign = self.check.startswith("warning:")
        if self.found and not (is_sign and self.status == "FAILED"):
            raise ValueError(f"{self.check}: only a warning sign found has filings")
        if is_sign and self.status == "FAILED" and not self.found:
            raise ValueError(f"{self.check}: a warning sign is found with its filing (AC-05)")
        return self


class Health(BaseModel):
    """A company's stage 1: each check's outcome, in :data:`STAGE_ONE` order. Going concern is
    there once it was run (:func:`with_going_concern`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cik: str = Field(pattern=r"^\d{10}$")
    # The latest 10-K: the going-concern search reads it, and the row links it (AC-05, AC-06).
    annual_report: Filing
    outcomes: tuple[Outcome, ...]

    @model_validator(mode="after")
    def _each_check_once_in_order(self) -> Self:
        names = [o.check for o in self.outcomes]
        expected = [c for c in STAGE_ONE if c in names]
        if names != expected:
            raise ValueError(f"each check once, in order: {names}")
        missing = set(STAGE_ONE) - set(names) - {GOING_CONCERN}
        if missing:
            raise ValueError(f"stage 1 without {sorted(missing)}")
        return self

    def outcome(self, check: CheckName) -> Outcome | None:
        return next((o for o in self.outcomes if o.check == check), None)

    @property
    def healthy(self) -> bool:
        """Every check passed, going concern included: one not yet run is not passed."""
        return len(self.outcomes) == len(STAGE_ONE) and all(
            o.status == "PASSED" for o in self.outcomes
        )

    @property
    def warnings(self) -> tuple[Outcome, ...]:
        """The warning signs found, each with its filings."""
        return tuple(o for o in self.outcomes if o.found)

    @property
    def tenk_url(self) -> str:
        """The latest 10-K's main document."""
        return _document(self.cik, self.annual_report)


# --- stage 1 --------------------------------------------------------------------------------------


def stage_one(
    member: Member, figures: Figures, found: Submissions, config: CandidatesConfig, day: date
) -> Health:
    """Every stage-1 check but going concern, on the company's figures and submissions as of the
    selection ``day``."""
    if not member.cik == figures.cik == found.cik:
        raise ValueError(
            f"figures of {figures.cik} and submissions of {found.cik} for {member.cik}"
        )
    years = figures.years
    outcomes = (
        size(years, config),
        return_on_capital(years, config),
        margin(years, config),
        net_debt(years, config),
        free_cash_flow_years(years, config),
        revenue_growth(years, config),
        restatement(found, day),
        auditor_change(found, day),
        late_filing(found, day),
        dilution(years, found, config),
    )
    return Health(cik=member.cik, annual_report=member.annual_report, outcomes=outcomes)


def going_concern_due(health: Health) -> bool:
    """Whether the latest 10-K is to be read for going concern: every other check passed, and it
    was not read yet (sad.md §8)."""
    return health.outcome(GOING_CONCERN) is None and all(
        o.status == "PASSED" for o in health.outcomes
    )


def with_going_concern(health: Health, reading: gc.Reading) -> Health:
    """The company's stage 1 with t08's reading of its latest 10-K: found is the warning sign, with
    the 10-K and the sentence; unreadable is unknown, and fails."""
    if not going_concern_due(health):
        raise ValueError(f"{health.cik}: going concern is read only after every other check passed")
    if reading.url != health.tenk_url:
        raise ValueError(f"{health.cik}: a reading of {reading.url}, not of {health.tenk_url}")
    report = health.annual_report
    if isinstance(reading, gc.Found):
        evidence = Evidence(
            accession=report.accession,
            form=report.form,
            filed=report.filed,
            url=reading.url,
            quote=reading.sentence,
        )
        outcome = Outcome(check=GOING_CONCERN, status="FAILED", found=(evidence,))
    elif isinstance(reading, gc.NotFound):
        outcome = Outcome(
            check=GOING_CONCERN,
            status="PASSED",
            note="the doubt was alleviated" if reading.alleviated else None,
        )
    else:
        outcome = Outcome(
            check=GOING_CONCERN,
            status="UNKNOWN",
            missing=(
                f"the text of the 10-K {report.accession} ({reading.kind}: {reading.reason})",
            ),
        )
    outcomes = sorted([*health.outcomes, outcome], key=lambda o: STAGE_ONE.index(o.check))
    return Health(cik=health.cik, annual_report=report, outcomes=tuple(outcomes))


def failures(results: Iterable[Health]) -> tuple[CheckFailures, ...]:
    """The companies failing each check, on known figures and on unknown apart (AC-03), as the
    selection stores them: every check, in :data:`STAGE_ONE` order, none left out for a count of
    zero. Going concern counts only the companies it was run for."""
    failed = dict.fromkeys(STAGE_ONE, 0)
    unknown = dict.fromkeys(STAGE_ONE, 0)
    for health in results:
        for outcome in health.outcomes:
            if outcome.status == "FAILED":
                failed[outcome.check] += 1
            elif outcome.status == "UNKNOWN":
                unknown[outcome.check] += 1
    return tuple(
        CheckFailures(check_name=name, failed=failed[name], unknown=unknown[name])
        for name in STAGE_ONE
    )


# --- the checks -----------------------------------------------------------------------------------


def size(years: Sequence[FiscalYear], config: CandidatesConfig) -> Outcome:
    """T1 at stage 1: the latest fiscal year's revenue at least ``min_revenue_usd``."""
    threshold = float(config.min_revenue_usd)
    if not years:
        return _no_years("size", threshold)
    last = years[-1]
    reading = _Reading()
    revenue = reading.figure("revenue", last)
    if revenue is None:
        return reading.unknown("size", threshold)
    return reading.outcome("size", revenue >= threshold, value=revenue, threshold=threshold)


def return_on_capital(years: Sequence[FiscalYear], config: CandidatesConfig) -> Outcome:
    """T2: operating income after ``tax_rate`` ÷ (equity + debt) at the latest fiscal year, at least
    ``min_return_on_capital``. Capital at or below zero fails."""
    threshold = config.min_return_on_capital
    if not years:
        return _no_years("roc", threshold)
    last = years[-1]
    reading = _Reading()
    operating = reading.figure("operating_income", last)
    equity = reading.figure("equity", last)
    debt = reading.debt(last)
    if operating is None or equity is None or debt is None:
        return reading.unknown("roc", threshold)
    after_tax = operating * (1 - config.tax_rate)
    capital = equity + debt
    parts = {
        "operating_income": operating,
        "after_tax": after_tax,
        "equity": equity,
        "debt": debt,
        "capital": capital,
    }
    if capital <= 0:
        return reading.outcome(
            "roc", False, threshold=threshold, parts=parts, note="equity and debt at or below zero"
        )
    roc = after_tax / capital
    return reading.outcome(
        "roc", roc >= threshold - _SLACK, value=roc, threshold=threshold, parts=parts
    )


def margin(years: Sequence[FiscalYear], config: CandidatesConfig) -> Outcome:
    """T3: the latest operating margin no more than ``max_margin_drop_points`` below its average
    over the last :data:`MARGIN_YEARS` fiscal years. The value is the drop, in points."""
    threshold = config.max_margin_drop_points
    if len(years) < MARGIN_YEARS:
        return Outcome(
            check="margin",
            status="UNKNOWN",
            threshold=threshold,
            missing=(f"{MARGIN_YEARS} fiscal years, of {len(years)}",),
        )
    reading = _Reading()
    margins: list[float] = []
    for year in years[-MARGIN_YEARS:]:
        revenue = reading.figure("revenue", year)
        operating = reading.figure("operating_income", year)
        if revenue is not None and operating is not None and revenue > 0:
            margins.append(operating / revenue)
        elif revenue is not None and revenue <= 0:
            reading.notes.append(f"revenue at or below zero in the year to {year.end}")
    if reading.missing:
        return reading.unknown("margin", threshold)
    if reading.notes:
        return reading.outcome("margin", False, threshold=threshold, note=reading.notes[0])
    latest, average = margins[-1], sum(margins) / len(margins)
    drop = (average - latest) * 100
    return reading.outcome(
        "margin",
        drop <= threshold + _SLACK,
        value=drop,
        threshold=threshold,
        parts={"margin": latest, "average": average},
    )


def net_debt(years: Sequence[FiscalYear], config: CandidatesConfig) -> Outcome:
    """T4: (debt − cash) ÷ (operating income + depreciation and amortisation) at the latest fiscal
    year, at most ``max_net_debt_to_ebitda``. Net cash passes; net debt against earnings at or below
    zero fails."""
    threshold = config.max_net_debt_to_ebitda
    if not years:
        return _no_years("debt", threshold)
    last = years[-1]
    reading = _Reading()
    debt = reading.debt(last)
    cash = reading.figure("cash", last)
    if debt is None or cash is None:
        return reading.unknown("debt", threshold)
    owed = debt - cash
    none_reported = NO_DEBT_REPORTED if isinstance(last.debt, NoDebtReported) else None
    parts = {"debt": debt, "cash": cash, "net_debt": owed}
    operating = reading.figure("operating_income", last)
    depreciation = reading.figure("depreciation", last)
    earnings: float | None = None
    if operating is not None and depreciation is not None:
        earnings = operating + depreciation
        parts |= {"operating_income": operating, "depreciation": depreciation, "ebitda": earnings}
    ratio = owed / earnings if earnings is not None and earnings > 0 else None
    if owed <= 0:
        # Net cash passes whatever the earnings, so earnings the filings do not give are no unknown.
        reading.missing.clear()
        note = ", ".join(n for n in (none_reported, "net cash" if owed < 0 else "no net debt") if n)
        return reading.outcome(
            "debt", True, value=ratio, threshold=threshold, parts=parts, note=note
        )
    if earnings is None:
        return reading.unknown("debt", threshold)
    if ratio is None:
        return reading.outcome(
            "debt",
            False,
            threshold=threshold,
            parts=parts,
            note="net debt, and earnings before depreciation at or below zero",
        )
    return reading.outcome(
        "debt",
        ratio <= threshold + _SLACK,
        value=ratio,
        threshold=threshold,
        parts=parts,
        note=none_reported,
    )


def free_cash_flow_years(years: Sequence[FiscalYear], config: CandidatesConfig) -> Outcome:
    """T5: free cash flow above zero in at least ``min_fcf_positive_years`` of the last
    ``fcf_years`` fiscal years. The value is the number of such years. A year whose free cash flow
    is unknown makes the check unknown only when it could change the answer."""
    needed, of = config.min_fcf_positive_years, config.fcf_years
    reading = _Reading()
    window = list(years[-of:])
    positive = 0
    # Years that could still be above zero: those the filings do not give, and those not there.
    open_years = of - len(window)
    for year in window:
        flow = free_cash_flow(year)
        if isinstance(flow, Known):
            reading.used.append(Used(name="free_cash_flow", year_end=year.end, figure=flow))
            positive += flow.value > 0
        else:
            open_years += 1
            reading.missing.append(f"free cash flow for the year to {year.end}")
    if len(window) < of:
        reading.missing.append(f"{of - len(window)} more fiscal years, of {of}")
    parts = {"positive_years": float(positive), "years": float(of)}
    if positive < needed <= positive + open_years:
        return reading.unknown("fcf", needed)
    reading.missing.clear()
    return reading.outcome("fcf", positive >= needed, value=positive, threshold=needed, parts=parts)


def revenue_growth(years: Sequence[FiscalYear], config: CandidatesConfig) -> Outcome:
    """T6: the latest fiscal year's revenue above that of ``revenue_years`` before. The value is the
    growth over those years, a fraction, where the earlier revenue is above zero."""
    back = config.revenue_years
    if not years:
        return _no_years("revenue", None)
    last = years[-1]
    then = years_before(years, back)
    reading = _Reading()
    latest = reading.figure("revenue", last)
    if then is None:
        reading.missing.append(f"a fiscal year ending about {_shift(last.end, back)}")
        return reading.unknown("revenue", None)
    earlier = reading.figure("revenue", then)
    if latest is None or earlier is None:
        return reading.unknown("revenue", None)
    growth = latest / earlier - 1 if earlier > 0 else None
    return reading.outcome(
        "revenue", latest > earlier, value=growth, parts={"revenue": latest, "earlier": earlier}
    )


def dilution(years: Sequence[FiscalYear], found: Submissions, config: CandidatesConfig) -> Outcome:
    """T7: the latest fiscal year's weighted average share count more than ``max_share_growth``
    above the year before's, both from one filing. Found, the sign links that filing."""
    threshold = config.max_share_growth
    check: CheckName = "warning:dilution"
    if not years:
        return _no_years(check, threshold)
    last = years[-1]
    before = years_before(years, 1)
    reading = _Reading()
    now = reading.figure("weighted_shares", last)
    if before is None:
        reading.missing.append(f"a fiscal year ending about {_shift(last.end, 1)}")
        return reading.unknown(check, threshold)
    then = reading.figure("weighted_shares", before)
    if now is None or then is None:
        return reading.unknown(check, threshold)
    assert isinstance(last.weighted_shares, Known) and isinstance(before.weighted_shares, Known)
    filing = last.weighted_shares.sources[-1]
    if before.weighted_shares.sources[-1].accession != filing.accession:
        reading.missing.append(
            f"the year to {before.end}'s weighted average shares in the filing "
            f"{filing.accession}, which gives the year to {last.end}'s"
        )
        return reading.unknown(check, threshold)
    if then <= 0:
        reading.missing.append(f"a weighted average share count above zero for {before.end}")
        return reading.unknown(check, threshold)
    growth = now / then - 1
    parts = {"shares": now, "shares_before": then}
    if growth <= threshold + _SLACK:
        return reading.outcome(check, True, value=growth, threshold=threshold, parts=parts)
    evidence = Evidence(
        accession=filing.accession,
        form=filing.form,
        filed=filing.filed,
        url=url_of(found, filing.accession),
    )
    return Outcome(
        check=check,
        status="FAILED",
        value=growth,
        threshold=threshold,
        parts=parts,
        used=tuple(reading.used),
        found=(evidence,),
    )


def restatement(found: Submissions, day: date) -> Outcome:
    """An 8-K with item 4.02, non-reliance on financial statements filed before, within 12 months
    of ``day``."""
    return _filed("warning:restatement", found, day, eight_k(_RESTATEMENT))


def auditor_change(found: Submissions, day: date) -> Outcome:
    """An 8-K with item 4.01, a change of the company's auditor, within 12 months of ``day``."""
    return _filed("warning:auditor_change", found, day, eight_k(_AUDITOR_CHANGE))


def late_filing(found: Submissions, day: date) -> Outcome:
    """A notice of late filing, NT 10-K or NT 10-Q, within 12 months of ``day``."""
    return _filed("warning:late_filing", found, day, lambda f: f.form in _LATE)


# --- helpers --------------------------------------------------------------------------------------


def years_before(years: Sequence[FiscalYear], back: int) -> FiscalYear | None:
    """The fiscal year ending within :data:`YEAR_SLACK` of the latest's end ``back`` years
    earlier — the nearest, if two do."""
    if not years:
        return None
    target = _shift(years[-1].end, back)
    near = [y for y in years[:-1] if abs(y.end - target) <= YEAR_SLACK]
    return min(near, key=lambda y: abs(y.end - target), default=None)


def _shift(day: date, years: int) -> date:
    """The same date ``years`` earlier; 28 February for a 29th with no leap year."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


class _Reading:
    """What one check read: the figures it used and those the filings do not give."""

    def __init__(self) -> None:
        self.used: list[Used] = []
        self.missing: list[str] = []
        self.notes: list[str] = []

    def figure(self, name: str, year: FiscalYear) -> float | None:
        figure = getattr(year, name)
        assert isinstance(figure, Known | Unknown)
        if isinstance(figure, Unknown):
            self.missing.append(f"{name.replace('_', ' ')} for the year to {year.end}")
            return None
        self.used.append(Used(name=name, year_end=year.end, figure=figure))
        return figure.value

    def debt(self, year: FiscalYear) -> float | None:
        debt = year.debt
        if isinstance(debt, Unknown):
            self.missing.append(f"debt at {year.end}")
            return None
        if not any(u.name == "debt" and u.year_end == year.end for u in self.used):
            self.used.append(Used(name="debt", year_end=year.end, figure=debt))
        return debt.value

    def unknown(self, check: CheckName, threshold: float | None) -> Outcome:
        return Outcome(
            check=check,
            status="UNKNOWN",
            threshold=threshold,
            used=tuple(self.used),
            missing=tuple(self.missing),
        )

    def outcome(
        self,
        check: CheckName,
        passed: bool,
        *,
        value: float | None = None,
        threshold: float | None = None,
        parts: dict[str, float] | None = None,
        note: str | None = None,
    ) -> Outcome:
        return Outcome(
            check=check,
            status="PASSED" if passed else "FAILED",
            value=value,
            threshold=threshold,
            parts=parts or {},
            used=tuple(self.used),
            note=note or None,
        )


def _no_years(check: CheckName, threshold: float | None) -> Outcome:
    return Outcome(check=check, status="UNKNOWN", threshold=threshold, missing=("a fiscal year",))


def eight_k(item: str) -> Callable[[Filing], bool]:
    """An 8-K, or its amendment, carrying ``item``."""
    return lambda f: f.form in _EIGHT_K and item in f.items


def _filed(
    check: CheckName, found: Submissions, day: date, match: Callable[[Filing], bool]
) -> Outcome:
    """The filings ``match`` finds from a year before ``day`` to ``day``: the sign, if any."""
    since = _shift(day, 1)
    hits = sorted(
        (f for f in found.filings if since <= f.filed <= day and match(f)),
        key=lambda f: (f.filed, f.accession),
        reverse=True,
    )
    if not hits:
        return Outcome(check=check, status="PASSED")
    evidence = tuple(
        Evidence(accession=f.accession, form=f.form, filed=f.filed, url=_document(found.cik, f))
        for f in hits
    )
    return Outcome(check=check, status="FAILED", value=len(hits), found=evidence)


def _document(cik: str, filing: Filing) -> str:
    """A filing's main document, or its folder where the SEC names none."""
    if filing.primary_document:
        return document_url(cik, filing.accession, filing.primary_document)
    return folder(cik, filing.accession)


def url_of(found: Submissions, accession: str) -> str:
    """The main document of the filing ``accession`` among ``found``'s, or its folder."""
    filing = next((f for f in found.filings if f.accession == accession), None)
    return _document(found.cik, filing) if filing is not None else folder(found.cik, accession)
