"""Synthetic selections for the candidates tests (t13, t14): the models the tabs are built from, and
a real ``candidates.db`` holding them; and synthetic filings for the figures (candidates-additions
t02). No real company: identifiers, names and figures are made up.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from trading_agent.config import CandidatesConfig
from trading_agent.sec.bulk_facts import CompanyFacts, Fact
from trading_agent.state.candidate_store import (
    Attempt,
    Candidate,
    CandidateStore,
    CheckFailures,
    Company,
    CompanyIndustry,
    Figure,
    Finding,
    FindingRecord,
    Funnel,
    Selection,
)
from trading_agent.state.migrations import apply_candidates_migrations

SEC = "https://www.sec.gov/Archives/edgar/data"
NOVEMBER = "2026-11"
# Saturday 7 November 2026, the month's selection day, 10:52 Kyiv (08:52 UTC).
MADE = datetime(2026, 11, 7, 8, 52, tzinfo=UTC)
FAILURES = (
    CheckFailures(check_name="roc", failed=1204, unknown=37),
    CheckFailures(check_name="debt", failed=310, unknown=402),
    CheckFailures(check_name="warning:going_concern", failed=4, unknown=0),
    CheckFailures(check_name="warning:new_kind", failed=2, unknown=1),
)


def cik(n: int) -> str:
    return f"{n:010d}"


def company(n: int, *, ticker: str | None = None, sic: int | None = 3571, name: str = "") -> Company:
    return Company(
        cik=cik(n),
        ticker=ticker or f"T{n}",
        name=name or f"Test Co {n}",
        exchange="NYSE",
        sic=sic,
    )


def figure(name: str, filed: date, accession: str = "0000000001-26-000001", form: str = "10-Q") -> Figure:
    return Figure(
        name=name,
        value=1.0e9,
        period_end=date(2026, 6, 30),
        accession=accession,
        form=form,
        filed=filed,
    )


def candidate(rank: int, n: int, *, ticker: str | None = None, **change: Any) -> Candidate:
    row: dict[str, Any] = {
        "rank": rank,
        "cik": cik(n),
        "ticker": ticker or f"T{n}",
        "price": 50.0,
        "price_session": date(2026, 11, 6),
        "price_source": "BROKER",
        "market_value": 5.0e9,
        "pe": 10.0 + rank,
        "pfcf": 12.0,
        "roc": 0.15,
        "margin": 0.21,
        "margin_avg5": 0.20,
        "net_debt_to_ebitda": -0.4,
        "fcf_years": 5,
        "revenue_growth5": 0.35,
        "tenk_url": f"{SEC}/{n}/000000000226000002/10k.htm",
        "newest_filed": date(2026, 8, 1),
        "figures": (
            figure("revenue", date(2026, 2, 20), "0000000002-26-000002", "10-K"),
            figure("operating_income", date(2026, 2, 20), "0000000002-26-000002", "10-K"),
            figure("net_income", date(2026, 8, 1)),
        ),
    }
    return Candidate(**{**row, **change})


def warning(n: int, *, id: int = 1, what: str = "a notice of late filing: NT 10-Q") -> FindingRecord:
    return FindingRecord(
        id=id,
        selection_id=2,
        cik=cik(n),
        kind="WARNING",
        what=what,
        filing_url=f"{SEC}/{n}/000000000326000009/nt10q.htm",
        filed=date(2026, 11, 13),
        found_at=datetime(2026, 11, 14, 8, 1, tzinfo=UTC),
        quote=None,
    )


def selection(
    candidates: tuple[Candidate, ...] = (),
    *,
    id: int = 2,
    month: str = NOVEMBER,
    findings: tuple[FindingRecord, ...] = (),
    universe: int = 3012,
) -> Selection:
    shown = len(candidates)
    return Selection(
        id=id,
        month=month,
        started_at=MADE.replace(hour=8, minute=0),
        finished_at=MADE,
        funnel=Funnel(
            universe=universe,
            healthy=214,
            priced=208,
            reasonable=max(96, shown),
            shown=shown,
            median_pe=18.4,
            median_pfcf=21.04,
        ),
        method=CandidatesConfig().method(),
        failures=FAILURES,
        candidates=candidates,
        findings=findings,
    )


def companies(*numbers: int, sic: int | None = 3571) -> tuple[CompanyIndustry, ...]:
    return tuple(
        CompanyIndustry(cik=cik(n), ticker=f"T{n}", name=f"Test Co {n}", sic=sic) for n in numbers
    )


def failed_attempt(id: int = 3, month: str = "2026-12", reason: str = "SEC: HTTP 503") -> Attempt:
    return Attempt(
        id=id,
        month=month,
        started_at=datetime(2026, 12, 5, 8, 0, tzinfo=UTC),
        finished_at=datetime(2026, 12, 5, 8, 10, tzinfo=UTC),
        status="FAILED",
        reason=reason,
    )


def write_selection(
    path: Path,
    numbers: tuple[int, ...],
    *,
    month: str = NOVEMBER,
    universe: tuple[Company, ...] | None = None,
    warn: tuple[int, ...] = (),
) -> int:
    """A finished selection in a real ``candidates.db``, its candidates the companies numbered."""
    apply_candidates_migrations(path)
    members = universe or tuple(company(n) for n in sorted({*numbers, 90, 91}))
    with CandidateStore(path) as store:
        selection_id = store.start_selection(month, CandidatesConfig())
        shown = len(numbers)
        store.finish_selection(
            selection_id,
            Funnel(
                universe=len(members),
                healthy=shown,
                priced=shown,
                reasonable=shown,
                shown=shown,
                median_pe=15.0 if shown else None,
                median_pfcf=18.0 if shown else None,
            ),
            FAILURES,
            members,
            [candidate(rank, n) for rank, n in enumerate(numbers, start=1)],
        )
        for n in warn:
            store.add_finding(
                selection_id,
                Finding(
                    cik=cik(n),
                    kind="WARNING",
                    what="an auditor change: 8-K item 4.01",
                    filing_url=f"{SEC}/{n}/000000000426000001/8k.htm",
                    filed=date(2026, 11, 20),
                ),
            )
    return selection_id


# --- synthetic filings: one company's XBRL facts (candidates-additions t02) -----------------------
#
# Each made-up company is written as its reports give it — each 10-Q a quarter's three months and
# the year to date, beside the same a year before; each 10-K its year and the year before — so a
# figure's hand calculation reads off the rows (PRD N2).

Span = tuple[date, date]


@dataclass(frozen=True)
class Report:
    """One 10-K or 10-Q, as each of its values carries it."""

    accn: str
    form: str
    filed: date
    fy: int


# A tag (us-gaap unless named), the report giving it, its period and its value.
Row = tuple[str, Report, Span, float]


def facts_of(rows: Iterable[Row]) -> CompanyFacts:
    """A company's facts entry, as ``sec.bulk_facts.read_facts`` reads one, from its rows; the
    company's CIK is its accessions' prefix, as a company filing for itself numbers them."""
    by: dict[str, list[Fact]] = defaultdict(list)
    filer = ""
    for tag, report, (start, end), value in rows:
        filer = report.accn[:10]
        by[tag if ":" in tag else f"us-gaap:{tag}"].append(
            Fact(
                start=start,
                end=end,
                val=value,
                accn=report.accn,
                fy=report.fy,
                form=report.form,
                filed=report.filed,
            )
        )
    return CompanyFacts(
        cik=filer, name="Test Co", concepts={c: {"USD": tuple(f)} for c, f in by.items()}
    )


def quarter(year: int, n: int) -> Span:
    """A calendar year's quarter n."""
    start = date(year, 3 * n - 2, 1)
    end = date(year + 1, 1, 1) if n == 4 else date(year, 3 * n + 1, 1)
    return start, end - timedelta(days=1)


def to_date(year: int, n: int) -> Span:
    """A calendar year to the end of its quarter n."""
    return date(year, 1, 1), quarter(year, n)[1]


def calendar_year(year: int) -> Span:
    return date(year, 1, 1), date(year, 12, 31)


# Calendar Co: a fiscal year that is the calendar year; three 10-Qs and a 10-K for 2025, two 10-Qs
# for 2026 and an amendment of the first. Revenue in each 10-Q by its three months and the year to
# date; operating income by its three months in 2026, and only the nine months in the third quarter
# of 2025; dividends paid, a cash-flow figure, only to date. Net income dates the twelve months.
Q1_25 = Report("0000000011-25-000002", "10-Q", date(2025, 5, 1), 2025)
Q2_25 = Report("0000000011-25-000003", "10-Q", date(2025, 8, 1), 2025)
Q3_25 = Report("0000000011-25-000004", "10-Q", date(2025, 10, 31), 2025)
K25 = Report("0000000011-26-000001", "10-K", date(2026, 2, 13), 2025)
Q1_26 = Report("0000000011-26-000002", "10-Q", date(2026, 4, 30), 2026)
# The first quarter of 2026 amended: its revenue 1,120, not 1,100.
Q1_26A = Report("0000000011-26-000003", "10-Q/A", date(2026, 6, 15), 2026)
Q2_26 = Report("0000000011-26-000004", "10-Q", date(2026, 7, 31), 2026)
CALENDAR_ROWS: tuple[Row, ...] = (
    ("Revenues", Q1_25, quarter(2025, 1), 1000),
    ("Revenues", Q1_25, quarter(2024, 1), 900),
    ("Revenues", Q2_25, quarter(2025, 2), 1050),
    ("Revenues", Q2_25, to_date(2025, 2), 2050),
    ("Revenues", Q2_25, quarter(2024, 2), 940),
    ("Revenues", Q2_25, to_date(2024, 2), 1840),
    ("Revenues", Q3_25, quarter(2025, 3), 1080),
    ("Revenues", Q3_25, to_date(2025, 3), 3130),
    ("Revenues", Q3_25, quarter(2024, 3), 960),
    ("Revenues", Q3_25, to_date(2024, 3), 2800),
    ("Revenues", K25, calendar_year(2025), 4200),
    ("Revenues", K25, calendar_year(2024), 3800),
    ("Revenues", Q1_26, quarter(2026, 1), 1100),
    ("Revenues", Q1_26, quarter(2025, 1), 1000),
    ("Revenues", Q1_26A, quarter(2026, 1), 1120),
    ("Revenues", Q1_26A, quarter(2025, 1), 1000),
    ("Revenues", Q2_26, quarter(2026, 2), 1150),
    ("Revenues", Q2_26, to_date(2026, 2), 2270),
    # The second quarter of 2025 restated in 2026's comparative column: 1,040, not 1,050.
    ("Revenues", Q2_26, quarter(2025, 2), 1040),
    ("Revenues", Q2_26, to_date(2025, 2), 2040),
    ("OperatingIncomeLoss", Q3_25, to_date(2025, 3), 630),
    ("OperatingIncomeLoss", Q3_25, to_date(2024, 3), 570),
    ("OperatingIncomeLoss", K25, calendar_year(2025), 880),
    ("OperatingIncomeLoss", K25, calendar_year(2024), 800),
    ("OperatingIncomeLoss", Q1_26, quarter(2026, 1), 230),
    ("OperatingIncomeLoss", Q1_26, quarter(2025, 1), 200),
    ("OperatingIncomeLoss", Q2_26, quarter(2026, 2), 240),
    ("OperatingIncomeLoss", Q2_26, to_date(2026, 2), 470),
    ("OperatingIncomeLoss", Q2_26, quarter(2025, 2), 210),
    ("OperatingIncomeLoss", Q2_26, to_date(2025, 2), 410),
    # 100 a quarter in 2024, 110 in 2025, 120 in 2026.
    ("PaymentsOfDividendsCommonStock", Q1_25, to_date(2025, 1), 110),
    ("PaymentsOfDividendsCommonStock", Q1_25, to_date(2024, 1), 100),
    ("PaymentsOfDividendsCommonStock", Q2_25, to_date(2025, 2), 220),
    ("PaymentsOfDividendsCommonStock", Q2_25, to_date(2024, 2), 200),
    ("PaymentsOfDividendsCommonStock", Q3_25, to_date(2025, 3), 330),
    ("PaymentsOfDividendsCommonStock", Q3_25, to_date(2024, 3), 300),
    ("PaymentsOfDividendsCommonStock", K25, calendar_year(2025), 440),
    ("PaymentsOfDividendsCommonStock", K25, calendar_year(2024), 400),
    ("PaymentsOfDividendsCommonStock", Q1_26, to_date(2026, 1), 120),
    ("PaymentsOfDividendsCommonStock", Q1_26, to_date(2025, 1), 110),
    ("PaymentsOfDividendsCommonStock", Q2_26, to_date(2026, 2), 240),
    ("PaymentsOfDividendsCommonStock", Q2_26, to_date(2025, 2), 220),
    ("NetIncomeLoss", K25, calendar_year(2025), 330),
    ("NetIncomeLoss", K25, calendar_year(2024), 300),
    ("NetIncomeLoss", Q2_26, to_date(2026, 2), 170),
    ("NetIncomeLoss", Q2_26, to_date(2025, 2), 160),
)
DIVIDENDS = "PaymentsOfDividendsCommonStock"
# A special dividend of 500 in the fourth quarter of 2025: the year 940, not 440.
SPECIAL: Row = (DIVIDENDS, K25, calendar_year(2025), 940)
# The dividend cut to 40 in the second quarter of 2026: the half year 160, not 240.
CUT: Row = (DIVIDENDS, Q2_26, to_date(2026, 2), 160)


def calendar_co(
    *changed: Row, without: Iterable[Row | tuple[str, Report, Span]] = ()
) -> CompanyFacts:
    """Calendar Co's facts: each row of ``changed`` in place of the row of its tag, report and
    period, and none of ``without``'s."""
    rows = {(tag, report, span): value for tag, report, span, value in CALENDAR_ROWS}
    for gone in without:
        del rows[gone[:3]]
    rows |= {(tag, report, span): value for tag, report, span, value in changed}
    return facts_of((tag, report, span, value) for (tag, report, span), value in rows.items())


# Week Co: a 52- or 53-week year ending on the Saturday nearest 31 December; 2025 has 53 weeks, so
# its fourth quarter 14. A third quarter's 10-Q and the 10-K.
W_FY24: Span = (date(2023, 12, 31), date(2024, 12, 28))
W_FY25: Span = (date(2024, 12, 29), date(2026, 1, 3))
W_Q3_25 = Report("0000000012-25-000004", "10-Q", date(2025, 11, 5), 2025)
W_K25 = Report("0000000012-26-000001", "10-K", date(2026, 2, 25), 2025)
WEEK_ROWS: tuple[Row, ...] = (
    ("Revenues", W_Q3_25, (date(2025, 6, 29), date(2025, 9, 27)), 300),
    ("Revenues", W_Q3_25, (W_FY25[0], date(2025, 9, 27)), 870),
    ("Revenues", W_Q3_25, (date(2024, 6, 30), date(2024, 9, 28)), 260),
    ("Revenues", W_Q3_25, (W_FY24[0], date(2024, 9, 28)), 750),
    ("Revenues", W_K25, W_FY25, 1200),
    ("Revenues", W_K25, W_FY24, 1000),
    ("OperatingIncomeLoss", W_Q3_25, (W_FY25[0], date(2025, 9, 27)), 174),
    ("OperatingIncomeLoss", W_Q3_25, (W_FY24[0], date(2024, 9, 28)), 150),
    ("OperatingIncomeLoss", W_K25, W_FY25, 240),
    ("OperatingIncomeLoss", W_K25, W_FY24, 200),
)


# Tag Co: revenue under the retired SalesRevenueNet through the first quarter of 2025, and from the
# second under the 2018 tag, with no comparative column.
RFC = "RevenueFromContractWithCustomerExcludingAssessedTax"
T_Q2_24 = Report("0000000013-24-000003", "10-Q", date(2024, 8, 1), 2024)
T_K24 = Report("0000000013-25-000001", "10-K", date(2025, 2, 14), 2024)
T_Q1_25 = Report("0000000013-25-000002", "10-Q", date(2025, 5, 1), 2025)
T_Q2_25 = Report("0000000013-25-000003", "10-Q", date(2025, 8, 1), 2025)
TAG_ROWS: tuple[Row, ...] = (
    ("SalesRevenueNet", T_Q2_24, quarter(2024, 2), 500),
    ("SalesRevenueNet", T_Q2_24, to_date(2024, 2), 980),
    ("SalesRevenueNet", T_K24, calendar_year(2024), 2000),
    ("SalesRevenueNet", T_K24, calendar_year(2023), 1800),
    ("SalesRevenueNet", T_Q1_25, quarter(2025, 1), 540),
    (RFC, T_Q2_25, quarter(2025, 2), 560),
    (RFC, T_Q2_25, to_date(2025, 2), 1100),
)
