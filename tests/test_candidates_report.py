"""The report conclusion's rules (candidates-additions t09; PRD AC-06, AC-08, AC-09). Figures made
here, synthetic identifiers only.

The PRD's worked example runs through it: EPS 1.12 against an estimate of 1.05, revenue 1,061
against 1,000, margin 18.1% against 18.3% — "2 of 3 improved".
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from tests.test_candidates_checks import UNKNOWN, a_filing, synthetic_submissions
from trading_agent.candidates import report
from trading_agent.candidates.figures import FiscalQuarter, Known, ReportQuarters, Source
from trading_agent.candidates.report import (
    Eps,
    Fact,
    Margins,
    Pending,
    Settled,
    conclusion,
    eps_surprise,
    eps_waiting,
    is_news,
    latest_filed,
    line,
    refresh,
    summary_words,
    revisit,
    waiting,
    long_quarter,
    margin_points,
    match_estimate,
    read_report,
    revenue_change,
    unread_report,
)
from trading_agent.config import CandidatesConfig
from trading_agent.sec.bulk_facts import Filing, Submissions
from trading_agent.state.candidate_store import ConclusionRecord, EstimateRecord, OutsideFigure

END = date(2026, 9, 26)  # a 52/53-week year's quarter, ending on a Saturday
FILED = date(2026, 11, 4)
REPORT = "0000000001-26-000042"
NINE_MONTHS = "0000000001-26-000031"
READ = datetime(2026, 11, 5, 14, 0, tzinfo=timezone.utc)
MARGINS = Margins.of(CandidatesConfig())


def _value(value: float, start: date, end: date, *accessions: str) -> Known:
    sources = tuple(
        Source(
            concept="us-gaap:Synthetic",
            value=value,
            accession=accession,
            form="10-Q",
            filed=FILED,
            start=start,
            end=end,
        )
        for accession in accessions or (REPORT,)
    )
    return Known(value=value, start=start, end=end, sources=sources)


def _quarter(
    revenue: float | None,
    income: float | None,
    end: date = END,
    *,
    days: int = 91,
    number: int = 3,
    accessions: tuple[str, ...] = (),
) -> FiscalQuarter:
    start = end - timedelta(days=days - 1)
    return FiscalQuarter(
        number=number,
        start=start,
        end=end,
        revenue=UNKNOWN if revenue is None else _value(revenue, start, end, *accessions),
        operating_income=UNKNOWN if income is None else _value(income, start, end, *accessions),
        dividends=UNKNOWN,
    )


# 18.1% of 1,061 and 18.3% of 1,000.
EXAMPLE_NOW = _quarter(1061.0, 192.041)
EXAMPLE_BEFORE = _quarter(1000.0, 183.0, END - timedelta(days=364))


def _report(
    now: FiscalQuarter = EXAMPLE_NOW,
    before: FiscalQuarter | None = EXAMPLE_BEFORE,
    **change: Any,
) -> ReportQuarters:
    row: dict[str, Any] = {
        "accession": REPORT,
        "form": "10-Q",
        "filed": FILED,
        "fiscal_year": 2026,
        "quarter": now,
        "year_before": before,
    }
    return ReportQuarters(**{**row, **change})


def _estimate(
    reported: float | None = 1.12,
    estimate: float | None = 1.05,
    fiscal_end: date = date(2026, 9, 30),  # the source rounds to the month's end
    reported_on: date | None = date(2026, 11, 3),
) -> EstimateRecord:
    return EstimateRecord(
        fiscal_end=fiscal_end,
        reported_on=reported_on,
        reported_eps=reported,
        estimated_eps=estimate,
        ticker="ONE",
        read_at=READ,
    )


RESULTS = a_filing("8-K", date(2026, 11, 3), ("2.02", "9.01"))
TEN_Q = Filing(
    accession=REPORT,
    form="10-Q",
    filed=FILED,
    report_date=END,
    items=(),
    primary_document="one-20260926.htm",
)


def _submissions(*filings: Filing) -> Submissions:
    return synthetic_submissions(*(filings or (TEN_Q, RESULTS)))


def _read(**change: Any) -> report.ReportReading:
    args: dict[str, Any] = {
        "report": _report(),
        "submissions": _submissions(),
        "estimates": [_estimate()],
        "margins": MARGINS,
    }
    return read_report(**{**args, **change})


# ---------------------------------------------------------------------------- the example
def test_the_prds_example_is_2_of_3_improved() -> None:
    got = _read()
    assert (got.eps.state, got.revenue_fact.state, got.margin_fact.state) == (
        "IMPROVED",
        "IMPROVED",
        "UNCHANGED",
    )
    assert got.improved == 2
    assert got.eps.surprise == pytest.approx(0.0667, abs=5e-5)
    assert got.revenue_fact.change == pytest.approx(0.061)
    assert got.margin_fact.change == pytest.approx(-0.2, abs=1e-9)
    # The quarter, the report and the day the results were announced (AC-06).
    assert (got.quarter, got.form, got.filed) == ("Q3 FY2026", "10-Q", FILED)
    assert (got.announced, got.announced_from) == (date(2026, 11, 3), "8-K")
    assert got.report_url.endswith(f"/{REPORT.replace('-', '')}/one-20260926.htm")
    assert (got.days, got.days_before, got.long_quarter) == (91, 91, False)


def test_the_example_becomes_the_conclusion_the_store_keeps() -> None:
    got = conclusion(
        _read(), ticker="ONE", facts=Settled(misses=0), eps=Settled(misses=0), news=True
    )
    assert (got.revenue_state, got.margin_state, got.eps_state, got.improved) == (
        "IMPROVED",
        "UNCHANGED",
        "IMPROVED",
        2,
    )
    assert (got.eps_reported, got.eps_estimate, got.eps_read_at) == (1.12, 1.05, READ)
    # Every figure traceable: the filings' with their reports, the source's with its name (AC-14).
    assert [(f.name, f.accession) for f in got.figures if not isinstance(f, OutsideFigure)] == [
        ("revenue", REPORT),
        ("operating_income", REPORT),
        ("revenue_before", REPORT),
        ("operating_income_before", REPORT),
    ]
    assert [(f.name, f.value) for f in got.figures if isinstance(f, OutsideFigure)] == [
        ("eps_reported", 1.12),
        ("eps_estimate", 1.05),
    ]


# ----------------------------------------------------------------------- the margins' edges
@pytest.mark.parametrize(
    ("revenue", "state"),
    [
        (1010.0, "UNCHANGED"),  # +1.0%: on the edge, within it
        (1010.2, "IMPROVED"),
        (990.0, "UNCHANGED"),  # −1.0%
        (989.8, "WORSE"),
    ],
)
def test_revenue_moves_beyond_one_percent(revenue: float, state: str) -> None:
    now = _quarter(revenue, revenue * 0.183)
    assert _read(report=_report(now)).revenue_fact.state == state


@pytest.mark.parametrize(
    ("margin", "state"),
    [(0.188, "UNCHANGED"), (0.1881, "IMPROVED"), (0.178, "UNCHANGED"), (0.1779, "WORSE")],
)
def test_the_margin_moves_beyond_half_a_point(margin: float, state: str) -> None:
    now = _quarter(1061.0, 1061.0 * margin)
    assert _read(report=_report(now)).margin_fact.state == state


@pytest.mark.parametrize(
    ("reported", "estimate", "state", "surprise"),
    [
        (1.071, 1.05, "UNCHANGED", 0.02),  # +2.0%: within
        (1.0711, 1.05, "IMPROVED", 0.020095),
        (1.029, 1.05, "UNCHANGED", -0.02),
        (1.0289, 1.05, "WORSE", -0.020095),
        # An estimate below zero is compared by its size: a smaller loss beats it.
        (-0.05, -0.10, "IMPROVED", 0.5),
        (-0.15, -0.10, "WORSE", -0.5),
    ],
)
def test_eps_moves_beyond_two_percent_of_the_estimates_size(
    reported: float, estimate: float, state: str, surprise: float
) -> None:
    got = _read(estimates=[_estimate(reported, estimate)]).eps
    assert got.state == state
    assert got.surprise == pytest.approx(surprise, abs=1e-6)


@pytest.mark.parametrize(
    ("reported", "state"), [(0.01, "IMPROVED"), (0.0, "UNCHANGED"), (-0.01, "WORSE")]
)
def test_an_estimate_of_zero_has_no_size_and_is_compared_by_side(
    reported: float, state: str
) -> None:
    got = _read(estimates=[_estimate(reported, 0.0)]).eps
    assert (got.state, got.surprise) == (state, None)


def test_the_margins_are_the_settings() -> None:
    settings = CandidatesConfig(
        eps_unchanged_within=0.1, revenue_unchanged_within=0.1, margin_unchanged_within_points=1
    )
    got = _read(margins=Margins.of(settings))
    assert (got.eps.state, got.revenue_fact.state, got.margin_fact.state) == (
        "UNCHANGED",
        "UNCHANGED",
        "UNCHANGED",
    )
    assert got.improved == 0


# --------------------------------------------------------- what cannot be compared (AC-08)
def test_a_figure_not_there_is_missing_and_one_not_above_zero_compares_nothing() -> None:
    no_income = _read(report=_report(_quarter(1061.0, None)))
    assert (no_income.revenue_fact.state, no_income.margin_fact.state) == ("IMPROVED", "MISSING")
    no_year_before = _read(report=_report(before=None))
    assert (no_year_before.revenue_fact.state, no_year_before.margin_fact.state) == (
        "MISSING",
        "MISSING",
    )
    assert no_year_before.days_before is None and not no_year_before.long_quarter
    nothing_before = _read(report=_report(before=_quarter(0.0, -5.0, END - timedelta(days=364))))
    assert (nothing_before.revenue_fact, nothing_before.margin_fact) == (
        Fact(state="UNKNOWN"),
        Fact(state="UNKNOWN"),
    )
    assert nothing_before.improved == 1  # EPS alone, and still "of 3"


@pytest.mark.parametrize(
    ("estimates", "state"),
    [
        ([], "MISSING"),  # the source lists no such quarter yet
        ([_estimate(fiscal_end=date(2026, 10, 7))], "MISSING"),  # 11 days off: another quarter's
        ([_estimate(reported=None)], "MISSING"),  # the estimate known, the results not yet in
        ([_estimate(estimate=None)], "NO_ESTIMATE"),  # results listed without an estimate
    ],
)
def test_eps_without_both_figures_is_not_compared(
    estimates: list[EstimateRecord], state: str
) -> None:
    got = _read(estimates=estimates).eps
    assert (got.state, got.surprise) == (state, None)


def test_an_estimate_is_the_nearest_quarter_within_ten_days() -> None:
    quarters = [
        _estimate(fiscal_end=date(2026, 6, 30)),
        _estimate(fiscal_end=date(2026, 10, 6)),  # 10 days: within
        _estimate(fiscal_end=date(2026, 9, 30)),  # 4 days: nearer
    ]
    found = match_estimate(quarters, END)
    assert found is not None and found.fiscal_end == date(2026, 9, 30)
    assert match_estimate(quarters[:2], END) == quarters[1]
    assert match_estimate([quarters[0]], END) is None


# ------------------------------------------------------------------ the fourth quarter (AC-09)
def test_a_10ks_quarter_is_the_fourth_and_names_the_filings_it_is_the_year_less() -> None:
    year_end = date(2026, 1, 31)
    q4 = _quarter(1300.0, 260.0, year_end, number=4, days=98, accessions=(REPORT, NINE_MONTHS))
    before = _quarter(1200.0, 228.0, date(2025, 2, 1), number=4)
    got = _read(
        report=_report(q4, before, form="10-K", fiscal_year=2025),
        estimates=[_estimate(fiscal_end=date(2026, 1, 31))],
        submissions=_submissions(),
    )
    assert got.quarter == "Q4 FY2025"
    # 14 weeks against 13: marked beside the revenue.
    assert (got.days, got.days_before, got.long_quarter) == (98, 91, True)
    assert [(f.name, f.accession) for f in got.figures][:2] == [
        ("revenue", REPORT),
        ("revenue", NINE_MONTHS),
    ]


def test_a_quarter_named_without_a_fiscal_year_takes_the_year_its_fiscal_year_ends() -> None:
    # The company's December year end (synthetic_submissions): the quarter ending in September.
    assert _read(report=_report(fiscal_year=None)).quarter == "Q3 FY2026"


def test_a_report_of_another_form_is_refused() -> None:
    with pytest.raises(ValueError, match="of a 10-Q or 10-K, not a 8-K"):
        _read(report=_report(form="8-K"))


# ------------------------------------------------------------------- the announced day
def test_the_announced_day_is_the_first_results_8k_after_the_quarter_by_the_report() -> None:
    filings = (
        TEN_Q,
        a_filing("8-K", date(2026, 9, 20), ("2.02",)),  # the quarter before's, before this one ends
        a_filing("8-K", date(2026, 10, 20), ("2.02",)),
        a_filing("8-K", date(2026, 10, 28), ("5.02",)),  # not results
        a_filing("8-K/A", date(2026, 10, 29), ("2.02",)),  # its correction, later
        a_filing("8-K", date(2026, 11, 5), ("2.02",)),  # after the report
    )
    got = _read(submissions=_submissions(*filings))
    assert (got.announced, got.announced_from) == (date(2026, 10, 20), "8-K")


def test_an_amendment_keeps_its_originals_announced_day() -> None:
    # The 10-Q/A of February: the next quarter's results 8-K of 1 February is not this quarter's.
    # The original is found in the filings list by the period it reports.
    amendment = "0000000001-27-000011"
    filings = (TEN_Q, RESULTS, a_filing("8-K", date(2027, 2, 1), ("2.02",)))
    got = _read(
        report=_report(accession=amendment, form="10-Q/A", filed=date(2027, 2, 10)),
        submissions=_submissions(*filings),
    )
    assert got.announced == date(2026, 11, 3)
    # With its original out of the list, the amendment's own day bounds the window.
    alone = _read(
        report=_report(accession=amendment, form="10-Q/A", filed=date(2027, 2, 10)),
        submissions=_submissions(RESULTS),
    )
    assert alone.announced == date(2026, 11, 3)


def test_a_later_8k_under_the_results_item_is_not_the_results() -> None:
    # The release on 20 October; a conference deck furnished under 2.02 on 30 October.
    filings = (
        TEN_Q,
        a_filing("8-K", date(2026, 10, 20), ("2.02", "9.01")),
        a_filing("8-K", date(2026, 10, 30), ("2.02", "7.01")),
    )
    assert _read(submissions=_submissions(*filings)).announced == date(2026, 10, 20)


def test_without_a_results_8k_the_sources_reported_day_is_named() -> None:
    got = _read(submissions=_submissions(TEN_Q))
    assert (got.announced, got.announced_from) == (date(2026, 11, 3), "ALPHA_VANTAGE")
    neither = _read(submissions=_submissions(TEN_Q), estimates=[])
    assert (neither.announced, neither.announced_from) == (None, None)
    # The source's day held to the same window: a day it schedules after the report, or a stale
    # one before the quarter ends, is no announcement of these results.
    for day in (date(2026, 11, 20), date(2026, 7, 30)):
        stale = _read(submissions=_submissions(TEN_Q), estimates=[_estimate(reported_on=day)])
        assert (stale.announced, stale.announced_from) == (None, None)
    # The report's own folder where its filing is not in the list.
    assert _read(submissions=_submissions(RESULTS)).report_url.endswith(REPORT.replace("-", ""))


# ------------------------------------------------------------ pending or settled (AC-11, AC-12)
def test_missing_figures_wait_as_the_caller_says_and_settle_when_it_says() -> None:
    reading = _read(report=_report(_quarter(None, None)), estimates=[_estimate(reported=None)])
    waiting = conclusion(
        reading,
        ticker="ONE",
        facts=Pending(since=READ, misses=2),
        eps=Pending(since=READ, misses=1),
        news=True,
    )
    assert (waiting.revenue_state, waiting.margin_state, waiting.eps_state) == (
        "PENDING",
        "PENDING",
        "PENDING",
    )
    assert (waiting.facts_pending_since, waiting.facts_misses) == (READ, 2)
    assert (waiting.eps_pending_since, waiting.eps_misses) == (READ, 1)
    # The estimate is known before the results are: shown beside "estimate pending".
    assert (waiting.eps_reported, waiting.eps_estimate, waiting.eps_read_at) == (None, 1.05, READ)
    assert waiting.improved == 0
    settled = conclusion(
        reading, ticker="ONE", facts=Settled(misses=5), eps=Settled(misses=5), news=True
    )
    assert (settled.revenue_state, settled.margin_state, settled.eps_state) == (
        "UNKNOWN",
        "UNKNOWN",
        "NO_ESTIMATE",
    )
    assert (settled.facts_pending_since, settled.eps_pending_since) == (None, None)
    # "No estimate" beside the estimate the source did give: the results never came (the tab
    # says which is missing).
    assert (settled.eps_reported, settled.eps_estimate, settled.eps_read_at) == (None, 1.05, READ)
    assert [f.name for f in settled.figures] == [
        "revenue_before",
        "operating_income_before",
        "eps_estimate",
    ]


def test_a_fact_that_compares_waits_for_nothing() -> None:
    got = conclusion(
        _read(),
        ticker="ONE",
        facts=Pending(since=READ, misses=0),
        eps=Pending(since=READ, misses=3),
        news=False,
    )
    assert (got.facts_pending_since, got.eps_pending_since, got.eps_misses) == (None, None, 3)
    assert got.eps_state == "IMPROVED"


def test_no_estimate_shows_the_reported_figure_alone() -> None:
    got = conclusion(
        _read(estimates=[_estimate(estimate=None)]),
        ticker="ONE",
        facts=Settled(misses=0),
        eps=Pending(since=READ, misses=0),
        news=False,
    )
    assert (got.eps_state, got.eps_reported, got.eps_estimate) == ("NO_ESTIMATE", 1.12, None)
    assert [f.name for f in got.figures if isinstance(f, OutsideFigure)] == ["eps_reported"]


@pytest.mark.parametrize(
    ("make", "says"),
    [
        (lambda: Fact(state="IMPROVED"), "has its size"),
        (lambda: Fact(state="MISSING", change=0.1), "has its size"),
        (lambda: Eps(state="IMPROVED", quarter=_estimate(estimate=None)), "does not stand"),
        (lambda: Eps(state="IMPROVED", quarter=_estimate()), "a difference for EPS compared"),
        (
            lambda: Eps(state="IMPROVED", quarter=_estimate(estimate=0.0), surprise=0.5),
            "a difference for EPS compared",
        ),
        (lambda: Eps(state="NO_ESTIMATE", quarter=_estimate(reported=None)), "does not stand"),
        (lambda: Eps(state="NO_ESTIMATE"), "does not stand"),
        (lambda: Eps(state="MISSING", quarter=_estimate()), "does not stand"),
        (lambda: Eps(state="MISSING", surprise=0.1), "a difference for EPS compared"),
        (lambda: Pending(since=datetime(2026, 11, 5), misses=0), "carries its time zone"),
    ],
)
def test_a_reading_that_does_not_stand_is_refused(make: Any, says: str) -> None:
    with pytest.raises(ValidationError, match=says):
        make()


# --------------------------------------------------------------- a revenue that never compares
def test_a_revenue_not_above_zero_makes_both_facts_unknown_whatever_is_still_to_come() -> None:
    # Revenue −3 is final: no operating income still to come makes the margin compare, so neither
    # fact waits as "pending" (the review of PR #167).
    now = _quarter(-3.0, 1.0)
    before = _quarter(1000.0, None, END - timedelta(days=364))
    got = _read(report=_report(now, before))
    assert (got.revenue_fact.state, got.margin_fact.state) == ("UNKNOWN", "UNKNOWN")


# --------------------------------------------------------------------------- the sizes, shared
def test_the_sizes_the_tab_shows_are_worked_out_once() -> None:
    assert eps_surprise(-0.05, -0.10) == pytest.approx(0.5)
    assert (eps_surprise(1.0, 0.0), eps_surprise(None, 1.0), eps_surprise(1.0, None)) == (
        None,
        None,
        None,
    )
    assert revenue_change(1061.0, 1000.0) == pytest.approx(0.061)
    assert (revenue_change(1.0, 0.0), revenue_change(None, 1.0)) == (None, None)
    assert margin_points(1061.0, 1000.0, 192.041, 183.0) == pytest.approx(-0.2, abs=1e-9)
    assert margin_points(1061.0, 1000.0, None, 183.0) is None
    assert (long_quarter(98, 91), long_quarter(95, 91), long_quarter(None, 91)) == (
        True,
        False,
        False,
    )


# ------------------------------------------------------- a report not readable yet (AC-12)
def _filing(form: str, report_date: date | None, filed: date = FILED) -> Filing:
    return Filing(
        accession=REPORT,
        form=form,
        filed=filed,
        report_date=report_date,
        items=(),
        primary_document="one-q.htm",
    )


def test_a_report_the_sec_gives_no_figures_for_yet_waits_from_its_filing() -> None:
    filing = _filing("10-Q", date(2026, 9, 30))
    got = unread_report(filing, _submissions(filing, RESULTS), [_estimate()], MARGINS)
    assert got is not None
    assert (got.quarter, got.period_end, got.filed, got.days) == (
        "Q3 FY2026",
        date(2026, 9, 30),
        FILED,
        None,
    )
    assert (got.revenue_fact.state, got.margin_fact.state, got.eps.state) == (
        "MISSING",
        "MISSING",
        "IMPROVED",
    )
    assert (got.announced, got.announced_from) == (date(2026, 11, 3), "8-K")
    waiting = conclusion(
        got,
        ticker="ONE",
        facts=Pending(since=READ, misses=0),
        eps=Settled(misses=0),
        news=True,
    )
    assert (waiting.revenue_state, waiting.margin_state, waiting.improved) == (
        "PENDING",
        "PENDING",
        1,
    )
    assert (waiting.days, waiting.facts_pending_since) == (None, READ)
    assert unread_report(_filing("10-Q", None), _submissions(), [], MARGINS) is None


@pytest.mark.parametrize(
    ("form", "report_date", "year_end", "quarter"),
    [
        ("10-Q", date(2026, 3, 31), "1231", "Q1 FY2026"),
        ("10-Q", date(2026, 6, 30), None, "Q2 FY2026"),  # December's when none is given
        ("10-K", date(2026, 12, 31), "1231", "Q4 FY2026"),
        # A retailer's year to the end of January: named by the year it ends in, as a fallback —
        # its facts' own fiscal year names it once they are readable.
        ("10-Q", date(2026, 10, 31), "0131", "Q3 FY2027"),
        # A 52/53-week year ending in January's first days is named by its start.
        ("10-Q", date(2027, 10, 2), "0101", "Q3 FY2027"),
        ("10-K", date(2028, 1, 1), "0101", "Q4 FY2027"),
        ("10-K", date(2026, 12, 26), "1231", "Q4 FY2026"),  # a week short of the 31st
        ("10-Q", date(2027, 11, 27), "0228", "Q3 FY2028"),
        ("10-Q", date(2026, 11, 28), "0229", "Q3 FY2027"),  # 29 February in a year without one
    ],
)
def test_a_quarter_is_named_from_the_period_and_the_fiscal_year_end(
    form: str, report_date: date, year_end: str | None, quarter: str
) -> None:
    filing = _filing(form, report_date, report_date + timedelta(days=40))
    submissions = synthetic_submissions(filing).model_copy(update={"fiscal_year_end": year_end})
    got = unread_report(filing, submissions, [], MARGINS)
    assert got is not None and got.quarter == quarter


# --------------------------------------------------- how a missing figure waits (AC-11, AC-12)
def test_a_missing_figure_is_tried_on_five_more_days_then_settles() -> None:
    # Missed on the first read and on each of the five retries after it: settled on the sixth miss.
    assert waiting(False, 3, READ, 5) == Settled(misses=0)
    assert waiting(True, 1, READ, 5) == Pending(since=READ, misses=1)
    assert waiting(True, 5, READ, 5) == Pending(since=READ, misses=5)
    assert waiting(True, 6, READ, 5) == Settled(misses=6)


@pytest.mark.parametrize(
    ("asked", "missing", "misses", "expected"),
    [
        ("ANSWERED", False, 2, Settled(misses=0)),
        ("ANSWERED", True, 0, Pending(since=READ, misses=1)),  # answered without: a day missed
        ("ANSWERED", True, 5, Settled(misses=6)),
        ("NO_QUARTERS", True, 0, Settled(misses=0)),  # no estimates for the stock: at once
        # The limit note, a refusal, no answer, or not asked: never a day missed, never settled.
        ("LIMIT", True, 5, Pending(since=READ, misses=5)),
        ("REFUSED", True, 0, Pending(since=READ, misses=0)),
        ("FAILED", True, 2, Pending(since=READ, misses=2)),
        (None, True, 0, Pending(since=READ, misses=0)),
        (None, False, 0, Settled(misses=0)),
    ],
)
def test_eps_waits_by_what_the_source_answered(
    asked: Any, missing: bool, misses: int, expected: Any
) -> None:
    assert eps_waiting(asked, missing, misses, READ, 5) == expected


def test_the_latest_report_filed_is_by_its_period_and_leaves_amendments_out() -> None:
    june = Filing(
        accession="0000000001-26-000050",
        form="10-Q",
        filed=date(2026, 8, 6),
        report_date=date(2026, 6, 30),
        items=(),
        primary_document="q2.htm",
    )
    amended = june.model_copy(update={"accession": "0000000001-26-000060", "form": "10-Q/A",
                                      "filed": date(2026, 9, 1)})
    annual = june.model_copy(update={"accession": "0000000001-26-000010", "form": "10-K",
                                     "report_date": date(2025, 12, 31), "filed": date(2026, 2, 20)})
    found = latest_filed(_submissions(annual, amended, june, RESULTS))
    assert found == june
    assert latest_filed(_submissions(RESULTS)) is None


# ------------------------------------------------------------------------ the daily watch (t11)
def _stored(**change: Any) -> ConclusionRecord:
    """The PRD's example as stored, changed as given, shown on selection day."""
    base = conclusion(_read(), ticker="ONE", facts=Settled(misses=0), eps=Settled(misses=0),
                      news=False)
    return ConclusionRecord(**{**base.model_dump(), "change": "NEW", "shown_at": READ, **change})


def test_the_watch_reads_a_later_report_an_amendment_or_what_is_pending() -> None:
    q3_amended = TEN_Q.model_copy(
        update={"accession": "0000000001-26-000099", "form": "10-Q/A", "filed": date(2026, 12, 1)}
    )
    q4 = TEN_Q.model_copy(
        update={"accession": "0000000001-27-000005", "form": "10-K",
                "report_date": date(2026, 12, 26), "filed": date(2027, 2, 20)}
    )
    today = date(2026, 12, 3)
    # A later report: new, read and asked.
    todo = refresh(_stored(), _submissions(TEN_Q, q4), date(2027, 2, 21), 5)
    assert todo is not None and (todo.filing, todo.stored, todo.reads_facts, todo.asks) == (
        q4, None, True, True,
    )  # fmt: skip
    # An amendment of the stored quarter: to read in its place if the facts hold it, nothing else
    # waiting — and let go once its days are past, as a Part III 10-K/A whose figures never come.
    todo = refresh(_stored(), _submissions(TEN_Q, q3_amended), today, 5)
    assert todo is not None
    assert (todo.amendment, todo.filing, todo.pending) == (q3_amended, TEN_Q, False)
    assert refresh(_stored(), _submissions(TEN_Q, q3_amended), date(2026, 12, 7), 5) is None
    # Read once: an amendment is no longer later than itself, nor its twin of the same day.
    read = _stored(accession=q3_amended.accession, form="10-Q/A", filed=q3_amended.filed)
    twin = q3_amended.model_copy(update={"accession": "0000000001-26-000098"})
    assert refresh(read, _submissions(TEN_Q, q3_amended, twin), today, 5) is None
    # Nothing pending, nothing new: nothing to do; and nothing at all before any report.
    assert refresh(_stored(), _submissions(TEN_Q), today, 5) is None
    assert refresh(None, _submissions(RESULTS), today, 5) is None


def test_a_pending_quarter_out_of_the_recent_list_is_read_by_what_is_kept_of_it() -> None:
    stored = _stored(eps_state="PENDING", eps_pending_since=READ, eps_reported=None,
                     eps_estimate=None, eps_read_at=None, improved=1,
                     figures=tuple(f for f in _stored().figures if not isinstance(f, OutsideFigure)))
    todo = refresh(stored, _submissions(RESULTS), date(2026, 12, 3), 5)
    assert todo is not None and (todo.reads_facts, todo.asks) == (False, True)
    assert (todo.filing.accession, todo.filing.report_date, todo.period_end) == (REPORT, END, END)


def test_settled_stays_settled_when_only_the_other_part_is_read_again() -> None:
    # Revenue settled as unknown, the estimate pending: only the estimate is asked; the settled fact
    # is not read again. And an estimate settled as none is not asked when the figures are re-read.
    base = _stored()
    no_revenue = _stored(
        revenue=None, revenue_state="UNKNOWN", margin_state="UNKNOWN", facts_misses=6,
        eps_state="PENDING", eps_pending_since=READ, eps_reported=None, eps_estimate=None,
        eps_read_at=None, improved=0, figures=(),
    )
    todo = refresh(no_revenue, _submissions(TEN_Q), date(2026, 12, 3), 5)
    assert todo is not None and (todo.reads_facts, todo.asks) == (False, True)
    got = revisit(todo, ticker="ONE", read=None, facts_read=False, submissions=_submissions(TEN_Q),
                  estimates=[_estimate()], asked="ANSWERED", margins=MARGINS, now=READ,
                  retry_days=5, news=False)
    assert got is not None
    assert (got.revenue_state, got.facts_misses, got.eps_state, got.improved) == (
        "UNKNOWN", 6, "IMPROVED", 1,
    )  # fmt: skip
    no_estimate = _stored(
        revenue=None, revenue_state="PENDING", margin_state="PENDING", facts_pending_since=READ,
        eps_state="NO_ESTIMATE", eps_reported=None, eps_estimate=None, eps_read_at=None,
        eps_misses=6, improved=0, figures=(),
    )
    todo = refresh(no_estimate, _submissions(TEN_Q), date(2026, 12, 3), 5)
    assert todo is not None and (todo.reads_facts, todo.asks) == (True, False)
    got = revisit(todo, ticker="ONE", read=_report(), facts_read=True,
                  submissions=_submissions(TEN_Q), estimates=[], asked=None, margins=MARGINS,
                  now=READ, retry_days=5, news=False)
    assert got is not None and (got.eps_state, got.eps_misses) == ("NO_ESTIMATE", 6)
    assert base.revenue_state == "IMPROVED"


def test_an_amendment_or_a_filing_naming_no_period_waits_while_the_facts_lack_it() -> None:
    amended = TEN_Q.model_copy(update={"accession": "0000000001-26-000099", "form": "10-Q/A"})
    found = refresh(_stored(), _submissions(TEN_Q, amended), date(2026, 11, 6), 5)
    assert found is not None and found.amendment == amended
    todo = found.model_copy(update={"filing": amended, "reads_facts": True, "amendment": None})
    args: dict[str, Any] = {
        "ticker": "ONE", "read": None, "facts_read": True, "submissions": _submissions(TEN_Q),
        "estimates": [], "asked": None, "margins": MARGINS, "now": READ, "retry_days": 5,
        "news": False,
    }
    assert revisit(todo, **args) is None
    undated = TEN_Q.model_copy(update={"report_date": None})
    pending = _stored(revenue_state="PENDING", margin_state="PENDING", facts_pending_since=READ,
                      revenue=None, improved=1)
    todo = refresh(pending, _submissions(undated), date(2026, 11, 6), 5)
    assert todo is not None and todo.filing == undated
    assert revisit(todo, **args) is None


def test_a_line_tells_only_news_that_moved_for_a_reason_worth_telling() -> None:
    news = conclusion(_read(), ticker="ONE", facts=Settled(misses=0), eps=Settled(misses=0),
                      news=True)
    first = {"told_before": False}
    assert line(news, "NEW", **first) == "Q3 FY2026: 2 of 3 improved · not a recommendation"
    assert line(news, "ESTIMATE_CAME", told_before=True) == (
        "Q3 FY2026: 2 of 3 improved (estimate came) · not a recommendation"
    )
    assert line(news, None, **first) is None
    assert line(news.model_copy(update={"news": False}), "NEW", **first) is None
    # A settling tells only a conclusion never told: its first line (AC-15).
    assert line(news, "SETTLED", told_before=True) is None
    assert line(news, "SETTLED", **first) == "Q3 FY2026: 2 of 3 improved · not a recommendation"
    pending = conclusion(_read(report=_report(_quarter(None, None))), ticker="ONE",
                         facts=Pending(since=READ, misses=1), eps=Settled(misses=0), news=True)
    assert line(pending, "NEW", **first) is None



def test_a_report_filed_the_day_before_the_selection_is_news() -> None:
    selection = date(2026, 12, 5)
    assert is_news(date(2026, 12, 4), selection, date(2026, 12, 7), 7)
    assert not is_news(date(2026, 12, 3), selection, date(2026, 12, 7), 7)
    assert not is_news(date(2026, 12, 4), selection, date(2026, 12, 12), 7)


def test_an_estimate_coming_alone_brings_the_sources_announced_day() -> None:
    # No results 8-K: the conclusion waited with no announced day; the estimate comes with the
    # source's reported day, which a fresh read would name (the review of PR #170).
    stored = _stored(
        announced=None, announced_from=None, eps_state="PENDING", eps_pending_since=READ,
        eps_reported=None, eps_estimate=None, eps_read_at=None, improved=1,
        figures=tuple(f for f in _stored().figures if not isinstance(f, OutsideFigure)),
    )
    todo = refresh(stored, _submissions(TEN_Q), date(2026, 11, 6), 5)
    assert todo is not None
    got = revisit(todo, ticker="ONE", read=None, facts_read=False,
                  submissions=_submissions(TEN_Q), estimates=[_estimate()], asked="ANSWERED",
                  margins=MARGINS, now=READ, retry_days=5, news=False)
    assert got is not None and (got.announced, got.announced_from) == (
        date(2026, 11, 3), "ALPHA_VANTAGE",
    )  # fmt: skip



def test_a_findings_line_reads_in_the_day_summary_without_its_quarter_and_its_last_words() -> None:
    assert summary_words("Q2 FY2026: 2 of 3 improved (estimate came) · not a recommendation") == (
        "2 of 3 improved (estimate came)"
    )
    assert summary_words("something else") == "something else"
