"""The Candidates tab (candidates PRD AC-06, AC-07, AC-09 - AC-11, AC-14;
contracts/sheets-template.md § Candidates): the latest successful selection, one row per candidate,
cheapest first.

Above the table, in AC-07's order: when the selection was made and when the next is due, the
funnel, the companies failing each check, and the line saying what the list is and is not; then
what the portfolio column is measured from. A row holds the figures the selection stored, dated by
their filings — the 10-K's link, the newest filing date, and every figure's filing by accession —
and, recomputed each cycle, the portfolio column (AC-12), the insiders' purchases and the next
earnings date. "new" marks a company not in the selection before; "⚠ new warning sign" one with a
warning sign found after its selection (AC-11), listed on Findings.

Since candidates-additions drop 1 (t04; PRD AC-01 - AC-05; Candidates ``template v2``), each row's
revenue growth — last year and the compound three-year average a year — its label, and its dividend
with the yield, in place of ``Revenue 5y``: a figure, or why it is not given ("too few years",
"unknown"), never a missing one shown as zero. A row of a selection made before drop 1 has none of
them, and says "from the next selection".

Since drop 2 (t12; PRD AC-06 – AC-14; ``template v3``), each row's latest report conclusion, kept
up to date by the daily watch while the rest of the row stays the selection's (ADR 0025): the
quarter and its days, earnings per share against the analysts' estimate, revenue and the margin
against the same quarter a year before — each with its size and state, or why it has none —
"N of 3 improved · not a recommendation", and every figure's source. The sizes are the conclusion
rules' own (``candidates.report``), so a size is never worked out two ways.

Pure: the cycle reads ``candidates.db`` and hands in what it read (publish.py).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict

from trading_agent.candidates import report
from trading_agent.candidates.schedule import SELECTION_HOUR_KYIV, month_of, next_due
from trading_agent.candidates.sic import industry_of
from trading_agent.config import CandidatesConfig
from trading_agent.dashboard.cells import (
    KYIV,
    NO_CALENDAR,
    NO_DATE,
    Cell,
    aware,
    dated_in_kyiv,
    in_kyiv,
    in_words,
    serial_date,
)
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.earnings.models import EarningsDate
from trading_agent.state.candidate_store import (
    Attempt,
    Candidate,
    CheckFailures,
    CompanyIndustry,
    ConclusionRecord,
    Dividend,
    DividendMark,
    Figure,
    Funnel,
    GrowthLabel,
    GrowthWhy,
    Selection,
)
from trading_agent.state.disclosure_store import InsiderBuying

NOT_ADVICE: Final = (
    "Companies that passed established checks, cheapest first. Not advice, and not measured "
    "against the market."
)
NO_SELECTION: Final = "No selection yet"
NOTHING_PASSED: Final = "No company passed this month's checks"
NEW: Final = "new"
NEW_WARNING: Final = "⚠ new warning sign"
NO_INSIDER_BUYING: Final = "none"
INDUSTRY_UNKNOWN: Final = "industry unknown"
# A candidate passes T4 on net cash whatever its earnings, so with earnings before depreciation not
# given, or at or below zero, it has no ratio to show (t07, t11). No net debt at all is stored as 0.
NET_CASH: Final = "net cash"
# A row of a selection made before candidates-additions drop 1: no dividend or growth worked out.
FROM_NEXT_SELECTION: Final = "from the next selection"
# Why a growth figure is not given (AC-05), as candidates.db stores it, in words.
GROWTH_WHY_WORDS: Final[dict[GrowthWhy, str]] = {
    "TOO_FEW_YEARS": "too few years",
    "UNKNOWN": "unknown",
}
GROWTH_WORDS: Final[dict[GrowthLabel, str]] = {
    "GROWING": "growing",
    "STEADY": "steady",
    "SHRINKING": "shrinking",
}
DIVIDEND_WORDS: Final[dict[Dividend, str]] = {"YES": "yes", "NO": "no", "UNKNOWN": "unknown"}
# A mark beside the yield, so a special payment or a cut does not pass as the regular yield (AC-03).
MARK_WORDS: Final[dict[DividendMark, str]] = {
    "ONE_OFF": "may include a one-off payment",
    "CUT": "may have been cut",
}
# The names the selection gives its figures, in the words "Figures from" uses where the name alone
# does not say it; any other is shown with its underscores as spaces ("operating_income").
FIGURE_WORDS: Final[dict[str, str]] = {
    "dividends_paid": "dividends paid",
    "dividends_paid_before": "dividends paid the twelve months before",
    "dividends_quarter": "latest quarter's dividends",
    "dividends_quarter_year_before": "same quarter's dividends a year before",
    "no_dividend_reported": "no dividend reported",
    # A report conclusion's (drop 2).
    "revenue_before": "revenue a year before",
    "operating_income_before": "operating income a year before",
}

# A report conclusion's words (candidates-additions AC-06, AC-08, AC-12).
NO_REPORT_YET: Final = "no report read yet"
STATE_WORDS: Final[dict[str, str]] = {
    "IMPROVED": "improved",
    "UNCHANGED": "unchanged",
    "WORSE": "worse",
    "PENDING": "pending",
    "UNKNOWN": "unknown",
}

# The checks' names as the selection stores them (t07, and the floors of stage 2, t11), in words,
# in the order the checks run; a name not listed here is shown as it is stored.
CHECK_WORDS: Final[dict[str, str]] = {
    "size": "size",
    "roc": "return on capital",
    "margin": "margin",
    "debt": "debt",
    "fcf": "free cash flow",
    "revenue": "revenue growth",
    "warning:going_concern": "going concern",
    "warning:restatement": "restatement",
    "warning:auditor_change": "auditor change",
    "warning:late_filing": "late filing",
    "warning:dilution": "dilution",
    "market_value": "market value",
    "trading": "trading",
    # Companies whose figures a check's own rule refused, so not checked at all (t11).
    "unchecked": "could not be checked",
}


class SelectionRead(BaseModel):
    """What the cycle read of ``candidates.db``, from one state of the file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    selection: Selection | None  # the latest successful one
    latest_attempt: Attempt | None  # whatever became of it
    previous: frozenset[str] | None  # the candidates before, by CIK; None before a second list
    companies: tuple[CompanyIndustry, ...]  # the latest successful one's universe
    # Each candidate's latest report conclusion, by CIK (candidates-additions drop 2); one with none
    # yet is left out.
    conclusions: Mapping[str, ConclusionRecord] = {}


class RowContext(BaseModel):
    """What a cycle adds to the stored rows: recomputed each time, never part of the selection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    portfolio: Mapping[str, str]  # each candidate's column, by CIK
    portfolio_line: str
    # The next expected report, by ticker; ``calendar_note`` stands in every cell when the calendar
    # could not be read this cycle, as on Positions.
    earnings: Mapping[str, EarningsDate | None]
    calendar_known: bool
    calendar_note: str | None = None
    # The insiders' purchases of the last 90 days, by CIK; ``insiders_note`` in every cell when the
    # collection could not be read.
    insiders: Mapping[str, InsiderBuying]
    insiders_note: str | None = None


def _check_words(name: str) -> str:
    words = CHECK_WORDS.get(name)
    if words is not None:
        return words
    return name.removeprefix("warning:").replace("_", " ")


def _order(failure: CheckFailures) -> tuple[int, str]:
    names = list(CHECK_WORDS)
    known = failure.check_name in CHECK_WORDS
    return (names.index(failure.check_name) if known else len(names), failure.check_name)


def funnel_line(funnel: Funnel) -> str:
    """`Universe 3,012 → healthy 214 → priced 208 → reasonably priced 96 → shown 20`, with both
    medians (AC-04, AC-07)."""
    stages = (
        ("Universe", funnel.universe),
        ("healthy", funnel.healthy),
        ("priced", funnel.priced),
        ("reasonably priced", funnel.reasonable),
        ("shown", funnel.shown),
    )
    line = " → ".join(f"{name} {count:,}" for name, count in stages if count is not None)
    if funnel.median_pe is not None:
        line += f" · median P/E {funnel.median_pe:.1f}"
    if funnel.median_pfcf is not None:
        line += f" · median P/FCF {funnel.median_pfcf:.1f}"
    return line


def failures_line(failures: tuple[CheckFailures, ...]) -> str:
    """The companies failing each check, and those failing it for want of a figure, apart
    (AC-03)."""
    if not failures:
        return "Failing each check: none"
    parts = (
        f"{_check_words(f.check_name)} {f.failed:,} / {f.unknown:,}"
        for f in sorted(failures, key=_order)
    )
    return "Failing each check (failed / unknown): " + " · ".join(parts)


def month_words(month: str) -> str:
    """`November 2026`: a selection's month in words, as the tabs say it."""
    year, number = month.split("-")
    names = ("January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December")  # fmt: skip
    return f"{names[int(number) - 1]} {year}"


def selection_line(read: SelectionRead, now: datetime, schedule: CandidatesConfig) -> str:
    """When the selection shown was made and when the next is due, with a failed attempt newer than
    it named (AC-07, AC-10) — or "No selection yet"."""
    selection = read.selection
    parts: list[str] = []
    if selection is None:
        parts.append(NO_SELECTION)
    else:
        if not selection.candidates:
            parts.append(NOTHING_PASSED)  # AC-09: never blank, never "nothing to buy"
        parts.append(f"Selection made {dated_in_kyiv(selection.finished_at)}")
        if read.previous is None and selection.candidates:
            parts.append("the first, so no row is marked new")
    attempt = read.latest_attempt
    if (
        attempt is not None
        and attempt.status == "FAILED"
        and (selection is None or attempt.id > selection.id)
    ):
        current = month_of(aware(now).astimezone(KYIV).date())
        which = "this month's" if attempt.month == current else f"the {month_words(attempt.month)}"
        parts.append(f"{which} selection failed: {attempt.reason}")
    due = next_due(
        now,
        weekday=schedule.selection_weekday,
        hour=SELECTION_HOUR_KYIV,
        succeeded_month=None if selection is None else selection.month,
    )
    parts.append(f"next due {in_kyiv(due)}")
    return " · ".join(parts)


def _figures_from(candidate: Candidate) -> str:
    """Each filing the row's figures came from, the newest first, with the figures it gave:
    `10-Q filed 1 Aug 2026, 0000320193-26-000012: net income, free cash flow` (PRD N5)."""
    return _by_filing(candidate.figures)


def _by_filing(figures: tuple[Figure, ...]) -> str:
    by_filing: dict[tuple[str, str], list[str]] = {}
    filed: dict[tuple[str, str], tuple[str, str]] = {}
    for f in figures:
        key = (f.accession, f.form)
        names = by_filing.setdefault(key, [])
        name = FIGURE_WORDS.get(f.name, f.name.replace("_", " "))
        if name not in names:
            names.append(name)
        filed[key] = (f.filed.isoformat(), in_words(f.filed))
    ordered = sorted(by_filing, key=lambda k: (filed[k][0], k[0]), reverse=True)
    return " · ".join(
        f"{form} filed {filed[(accession, form)][1]}, {accession}: "
        f"{', '.join(by_filing[(accession, form)])}"
        for accession, form in ordered
    )


def _growth_and_dividend(candidate: Candidate) -> tuple[Cell, ...]:
    """Revenue 1y, Revenue 3y/yr, Growth, Dividend and Div yield (PRD AC-01 - AC-05)."""
    if candidate.dividend is None:
        # A selection made before drop 1: nothing was worked out, and nothing is guessed.
        return (None, None, FROM_NEXT_SELECTION, FROM_NEXT_SELECTION, None)
    dividend = DIVIDEND_WORDS[candidate.dividend]
    if candidate.dividend_mark is not None:
        dividend = f"{dividend} · {MARK_WORDS[candidate.dividend_mark]}"
    return (
        _growth_figure(candidate.revenue_growth1, candidate.revenue_growth1_why),
        _growth_figure(candidate.revenue_cagr3, candidate.revenue_cagr3_why),
        None if candidate.growth_label is None else GROWTH_WORDS[candidate.growth_label],
        dividend,
        candidate.dividend_yield,
    )


def _growth_figure(figure: float | None, why: GrowthWhy | None) -> Cell:
    """A growth figure, or why it is not given: the model holds one or the other on a row of drop
    1, so a figure missing is never an empty cell, and never a reason made up here."""
    if figure is not None:
        return figure
    if why is None:
        raise ValueError("a growth figure of drop 1 with no reason: the row's invariant is broken")
    return GROWTH_WHY_WORDS[why]


def _report_columns(conclusion: ConclusionRecord | None) -> tuple[Cell, ...]:
    """Report, EPS vs estimate, Revenue vs year ago, Margin vs year ago, Improved, Report figures
    from and Report link (candidates-additions AC-06 – AC-14): text, each fact with its size and
    state or why it has none."""
    if conclusion is None:
        return (NO_REPORT_YET, None, None, None, None, None, None)
    c = conclusion
    return (
        _report_words(c),
        _eps_words(c),
        _revenue_words(c),
        _margin_words(c),
        f"{c.improved} of 3 improved{report.NOT_ADVICE}",
        _report_sources(c),
        c.report_url,
    )


def _report_words(c: ConclusionRecord) -> str:
    """The quarter, the report and its day, and the day its results were announced (AC-06)."""
    filed = in_words(c.filed)
    if c.days is None:
        # Read from its filing alone: the facts hold none of it yet (AC-12) — or, its days up,
        # will not, and the agent no longer tries.
        if "PENDING" in (c.revenue_state, c.margin_state):
            return f"{c.quarter} · report filed {filed}, figures not readable yet"
        return f"{c.quarter} · report filed {filed}, its figures not given"
    if c.announced is None:
        announced = "announcement not found"
    else:
        source = " (Alpha Vantage)" if c.announced_from == "ALPHA_VANTAGE" else ""
        announced = f"results announced {in_words(c.announced)}{source}"
    return f"{c.quarter} · {c.form} filed {filed} · {announced}"


def _eps_words(c: ConclusionRecord) -> str:
    """Earnings per share against the estimate, with the difference in percent of its size, or
    why there is no comparison: pending, no estimate, or the source's results never given."""
    if c.eps_state in ("IMPROVED", "UNCHANGED", "WORSE"):
        assert c.eps_reported is not None and c.eps_estimate is not None
        surprise = report.eps_surprise(c.eps_reported, c.eps_estimate)
        size = "" if surprise is None else f", {surprise:+.1%}"
        return (
            f"{c.eps_reported:.2f} against an estimate of {c.eps_estimate:.2f}{size} · "
            f"{STATE_WORDS[c.eps_state]}"
        )
    if c.eps_state == "PENDING":
        if c.eps_estimate is not None:
            # The estimate known before the results: what waits is the result (AC-11).
            return f"result pending · estimate {c.eps_estimate:.2f}"
        return "estimate pending"
    if c.eps_reported is not None:
        return f"{c.eps_reported:.2f} · no estimate"
    if c.eps_estimate is not None:
        # The estimate was given; the results never came from the source (t09's review).
        return f"no result from the source · estimate {c.eps_estimate:.2f}"
    return "no estimate"


def _revenue_words(c: ConclusionRecord) -> str:
    change = report.revenue_change(c.revenue, c.revenue_before)
    if change is None or c.revenue_state not in ("IMPROVED", "UNCHANGED", "WORSE"):
        return STATE_WORDS[c.revenue_state]
    words = f"{change:+.1%} · {STATE_WORDS[c.revenue_state]}"
    if report.long_quarter(c.days, c.days_before):
        assert c.days is not None and c.days_before is not None
        # Quarters of unlike length, in weeks: 14 against 13 in a 53-week year (AC-09), 13 against
        # 12 or 17 against 16 for a calendar of four-week periods.
        words += f" · {round(c.days / 7)} weeks against {round(c.days_before / 7)}"
    return words


def _margin_words(c: ConclusionRecord) -> str:
    figures = (c.revenue, c.revenue_before, c.operating_income, c.operating_income_before)
    both, points = report.margins(*figures), report.margin_points(*figures)
    if both is None or points is None or c.margin_state not in ("IMPROVED", "UNCHANGED", "WORSE"):
        return STATE_WORDS[c.margin_state]
    now, before = both
    return f"{now:.1%} against {before:.1%}, {points:+.1f} points · {STATE_WORDS[c.margin_state]}"


def _report_sources(c: ConclusionRecord) -> str | None:
    """Every figure's source (AC-14): each filing with the figures it gave, the newest first, as
    "Figures from" says it; and the two figures from the estimate's source, by its name and the day
    they were read."""
    filed = tuple(f for f in c.figures if isinstance(f, Figure))
    parts = [_by_filing(filed)] if filed else []
    # Only what the source gave is named after it (AC-14).
    named = {
        (True, True): "EPS and its estimate",
        (True, False): "EPS",
        (False, True): "the estimate",
    }.get((c.eps_reported is not None, c.eps_estimate is not None))
    if named is not None and c.eps_read_at is not None:
        read = dated_in_kyiv(c.eps_read_at, with_time=False)
        parts.append(f"{named}: Alpha Vantage, read {read}")
    return " · ".join(parts) or None


def _insiders(buying: InsiderBuying | None) -> str:
    if buying is None:
        return NO_INSIDER_BUYING
    purchases = "1 purchase" if buying.purchases == 1 else f"{buying.purchases} purchases"
    insiders = "1 insider" if buying.insiders == 1 else f"{buying.insiders} insiders"
    return f"{purchases} by {insiders}"


def _earnings(candidate: Candidate, context: RowContext) -> Cell:
    if context.calendar_note is not None:
        return context.calendar_note
    if not context.calendar_known:
        return NO_CALENDAR
    report = context.earnings.get(candidate.ticker)
    return serial_date(report.report_date) if report is not None else NO_DATE


def _row(
    candidate: Candidate,
    selection: Selection,
    read: SelectionRead,
    names: Mapping[str, CompanyIndustry],
    context: RowContext,
) -> tuple[Cell, ...]:
    company = names.get(candidate.cik)
    industry = industry_of(company.sic) if company is not None else None
    warned = any(f.cik == candidate.cik and f.kind == "WARNING" for f in selection.findings)
    checked = in_words(aware(selection.finished_at).astimezone(KYIV).date())
    of = selection.method.get("fcf_years")
    insiders = (
        context.insiders_note
        if context.insiders_note is not None
        else _insiders(context.insiders.get(candidate.cik))
    )
    return (
        candidate.ticker,
        company.name if company is not None else None,
        industry.label if industry is not None else INDUSTRY_UNKNOWN,
        candidate.market_value,
        candidate.pe,
        candidate.pfcf,
        candidate.roc,
        candidate.margin,
        candidate.margin_avg5,
        NET_CASH if candidate.net_debt_to_ebitda is None else candidate.net_debt_to_ebitda,
        f"{candidate.fcf_years} of {of:g}" if of is not None else candidate.fcf_years,
        *_growth_and_dividend(candidate),
        NEW_WARNING if warned else f"no warning sign, checked {checked}",
        insiders,
        _earnings(candidate, context),
        context.portfolio.get(candidate.cik),
        NEW if read.previous is not None and candidate.cik not in read.previous else None,
        candidate.tenk_url,
        serial_date(candidate.newest_filed),
        _figures_from(candidate),
        None,  # Summary: Claude's note, from step 2 (AC-15)
        *_report_columns(read.conclusions.get(candidate.cik)),
    )


def candidates_tab(
    read: SelectionRead,
    now: datetime,
    *,
    schedule: CandidatesConfig,
    context: RowContext,
) -> TabContent:
    """The tab from the latest successful selection, by rank — the cheapest by P/E first."""
    selection = read.selection
    top = selection_line(read, now, schedule)
    if selection is None:
        return TabContent(
            tab="candidates",
            lines=(freshness_line(now), top, "", "", NOT_ADVICE, ""),
            rows=(),
        )
    names = {c.cik: c for c in read.companies}
    limit = LAYOUTS["candidates"].max_rows
    rows = tuple(
        _row(c, selection, read, names, context)
        for c in sorted(selection.candidates, key=lambda c: c.rank)[:limit]
    )
    return TabContent(
        tab="candidates",
        lines=(
            freshness_line(now),
            top,
            funnel_line(selection.funnel),
            failures_line(selection.failures),
            NOT_ADVICE,
            context.portfolio_line if selection.candidates else "",
        ),
        rows=rows,
    )
