"""The healthy checks and the warning signs (candidates t07; PRD AC-03, AC-05, §8 T1–T7).

Two kinds of test. On real companies cut from the SEC's bulk files of 2026-10-24
(tests/fixtures/candidates/README.md): one passing and one failing case per check, each warning sign
with its filing, unknown counted apart. On figures made here, with synthetic identifiers only
(data-model.md § Test fixtures): each check's edges.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import pytest

from trading_agent.candidates import checks
from trading_agent.candidates import figures as fig
from trading_agent.candidates import going_concern as gc
from trading_agent.candidates.checks import STAGE_ONE, Evidence, Health, Outcome
from trading_agent.candidates.figures import (
    Figures,
    FiscalYear,
    Known,
    NoDebtReported,
    Source,
    Unknown,
)
from trading_agent.candidates.universe import Company, Member, admit
from trading_agent.config import CandidatesConfig
from trading_agent.sec.bulk_facts import Filing, Submissions, read_facts, read_submissions
from trading_agent.state.candidate_store import CheckFailures

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "candidates"
DAY = date(2026, 10, 24)  # the bulk files' day
CONFIG = CandidatesConfig()

# The fixture companies, by ticker: the universe's members among them, and Kenvue, which has five
# fiscal years and so is not one, but whose checks still run.
CIKS = {
    "ITW": "0000049826",
    "FAST": "0000815556",
    "MPWR": "0001280452",
    "MANH": "0001056696",
    "DECK": "0000910521",
    "AOS": "0000091142",
    "AVAV": "0001368622",
    "EMBC": "0001872789",
    "MNTS": "0001781162",
    "KVUE": "0001944048",
}
MEMBERS = ("ITW", "FAST", "MPWR", "MANH", "DECK", "AOS", "AVAV", "EMBC", "MNTS")


def submissions(ticker: str) -> Submissions:
    cik = CIKS[ticker]
    return read_submissions((FIXTURES / "submissions" / f"CIK{cik}.json").read_bytes(), cik)


def figures(ticker: str) -> Figures:
    cik = CIKS[ticker]
    body = (FIXTURES / "companyfacts" / f"CIK{cik}.json").read_bytes()
    return fig.figures(read_facts(body, cik, fig.CONCEPTS))


def member(ticker: str) -> Member:
    company = Company(cik=CIKS[ticker], name=ticker, ticker=ticker, exchange="NYSE")
    got = admit(company, submissions(ticker))
    assert isinstance(got, Member), got
    return got


def health(ticker: str, day: date = DAY, config: CandidatesConfig = CONFIG) -> Health:
    return checks.stage_one(member(ticker), figures(ticker), submissions(ticker), config, day)


def outcome(ticker: str, check: checks.CheckName, day: date = DAY) -> Outcome:
    got = health(ticker, day).outcome(check)
    assert got is not None
    return got


# --- one passing and one failing case per check, on recorded companies ----------------------------


def test_size_the_stage_one_floor() -> None:
    # Illinois Tool Works: $16.0 billion of revenue in 2025. Momentus: $1.1 million.
    passed, failed = outcome("ITW", "size"), outcome("MNTS", "size")
    assert (passed.status, passed.value) == ("PASSED", 16_044e6)
    assert (failed.status, failed.value, failed.threshold) == ("FAILED", 1_110e3, 100e6)
    assert [(u.name, u.year_end) for u in failed.used] == [("revenue", date(2025, 12, 31))]


def test_return_on_capital() -> None:
    # ITW: 4,216 million of operating income after 21% tax, over 3,226 of equity and 8,969 of debt.
    passed = outcome("ITW", "roc")
    assert passed.status == "PASSED"
    assert passed.value == pytest.approx(4_216e6 * 0.79 / (3_226e6 + 8_969e6))
    assert passed.parts["capital"] == 12_195e6
    # Kenvue: 9.9%, just under the 10%.
    failed = outcome("KVUE", "roc")
    assert failed.status == "FAILED"
    assert failed.value == pytest.approx(2_414e6 * 0.79 / (10_765e6 + 8_524e6))
    assert failed.value < 0.10
    assert {u.name for u in failed.used} == {"operating_income", "equity", "debt"}


def test_margin_against_its_five_year_average() -> None:
    passed = outcome("ITW", "margin")
    assert passed.status == "PASSED"
    assert passed.parts["margin"] == pytest.approx(4_216e6 / 16_044e6)
    # Embecta: 22.4% in its year to September 2025 against an average of 25.3%, 2.9 points below.
    failed = outcome("EMBC", "margin")
    assert failed.status == "FAILED"
    assert failed.value == pytest.approx(2.92, abs=0.01)
    assert len({u.year_end for u in failed.used}) == checks.MARGIN_YEARS


def test_debt_against_earnings_before_depreciation() -> None:
    # ITW: 8,118 million of net debt against 4,533 of earnings, 1.8 years.
    passed = outcome("ITW", "debt")
    assert passed.status == "PASSED"
    assert passed.value == pytest.approx((8_969e6 - 851e6) / (4_216e6 + 317e6))
    # Embecta: 4.1 years.
    failed = outcome("EMBC", "debt")
    assert failed.status == "FAILED"
    assert failed.value == pytest.approx((1_398.2e6 - 225.5e6) / (242.1e6 + 40.7e6))
    # AeroVironment: net debt, and earnings before depreciation below zero.
    losing = outcome("AVAV", "debt")
    assert (losing.status, losing.value) == ("FAILED", None)
    assert losing.parts["ebitda"] == -310_995e3 + 265_037e3
    # Fastenal holds more cash than it owes: net cash passes.
    net_cash = outcome("FAST", "debt")
    assert (net_cash.status, net_cash.note) == ("PASSED", "net cash")
    assert net_cash.value is not None and net_cash.value < 0


def test_free_cash_flow_years() -> None:
    passed = outcome("ITW", "fcf")
    assert (passed.status, passed.value) == ("PASSED", 5)
    assert [u.year_end.year for u in passed.used] == [2021, 2022, 2023, 2024, 2025]
    # AeroVironment spent more than its operations brought in, each of the five years.
    failed = outcome("AVAV", "fcf")
    assert (failed.status, failed.value) == ("FAILED", 0)
    assert all(u.figure.value < 0 for u in failed.used)


def test_revenue_against_five_years_before() -> None:
    passed = outcome("ITW", "revenue")
    assert passed.status == "PASSED"
    assert passed.parts == {"revenue": 16_044e6, "earlier": 12_574e6}
    assert [u.year_end for u in passed.used] == [date(2025, 12, 31), date(2020, 12, 31)]
    # Embecta: 1,080.4 million in its year to September 2025, 1,085.5 five years before.
    failed = outcome("EMBC", "revenue")
    assert failed.status == "FAILED"
    assert failed.parts == {"revenue": 1_080.4e6, "earlier": 1_085.5e6}


# --- the warning signs, each with its filing ------------------------------------------------------


def test_a_restatement_with_its_8k() -> None:
    # Monolithic Power's 8-K with item 4.02, 27 February 2026.
    found = outcome("MPWR", "warning:restatement")
    assert found.status == "FAILED"
    assert found.found == (
        Evidence(
            accession="0001437749-26-006112",
            form="8-K",
            filed=date(2026, 2, 27),
            url="https://www.sec.gov/Archives/edgar/data/1280452/000143774926006112/mpwr20260225_8k.htm",
        ),
    )
    assert outcome("ITW", "warning:restatement").status == "PASSED"


def test_an_auditor_change_with_its_8k() -> None:
    # Momentus' 8-K with item 4.01, 14 August 2026.
    found = outcome("MNTS", "warning:auditor_change")
    assert found.status == "FAILED"
    assert [(e.form, e.accession, e.filed) for e in found.found] == [
        ("8-K", "0001140361-26-033135", date(2026, 8, 14))
    ]
    assert found.found[0].url.endswith("/000114036126033135/ny20080239x1_8k.htm")
    assert outcome("ITW", "warning:auditor_change").status == "PASSED"


def test_a_late_filing_with_its_notice() -> None:
    # Momentus' NT 10-Q of 14 November 2025.
    found = outcome("MNTS", "warning:late_filing")
    assert found.status == "FAILED"
    assert [(e.form, e.accession, e.filed) for e in found.found] == [
        ("NT 10-Q", "0001140361-25-042371", date(2025, 11, 14))
    ]
    assert outcome("ITW", "warning:late_filing").status == "PASSED"


def test_a_sign_counts_from_a_year_before_the_day_to_the_day() -> None:
    # The NT 10-Q of 14 November 2025 counts through 14 November 2026, and not after.
    assert outcome("MNTS", "warning:late_filing", date(2026, 11, 14)).status == "FAILED"
    assert outcome("MNTS", "warning:late_filing", date(2026, 11, 15)).status == "PASSED"
    # The 8-K of 14 August 2026 had not been filed on the 13th.
    assert outcome("MNTS", "warning:auditor_change", date(2026, 8, 13)).status == "PASSED"


def test_dilution_from_the_weighted_average_count() -> None:
    # AeroVironment paid for an acquisition in stock: 49.1 million shares against 28.0, up 75%,
    # both from its 10-K of June 2026.
    found = outcome("AVAV", "warning:dilution")
    assert found.status == "FAILED"
    assert found.value == pytest.approx(49_087_346 / 28_018_656 - 1)
    assert [(e.form, e.accession, e.filed) for e in found.found] == [
        ("10-K", "0001104659-26-078906", date(2026, 6, 29))
    ]
    assert found.found[0].url.endswith("/avav-20260430x10k.htm")
    # Fastenal split two for one in May 2025: its cover count doubled, its weighted average — the
    # 2025 10-K's, restated for the split — did not.
    before, after = (y.shares for y in figures("FAST").years[-2:])
    assert isinstance(before, Known) and isinstance(after, Known)
    assert after.value / before.value == pytest.approx(2.0, abs=0.01)
    passed = outcome("FAST", "warning:dilution")
    assert passed.status == "PASSED"
    assert passed.value == pytest.approx(0.0019, abs=1e-4)


def test_going_concern_is_read_last_and_only_after_every_other_check_passed() -> None:
    itw = health("ITW")
    assert itw.outcome("warning:going_concern") is None
    assert checks.going_concern_due(itw)
    assert not itw.healthy  # not read yet
    url = itw.tenk_url
    assert (
        url == "https://www.sec.gov/Archives/edgar/data/49826/000004982626000008/itw-20251231.htm"
    )
    clean = checks.with_going_concern(itw, gc.NotFound(url=url))
    assert clean.healthy
    assert [o.check for o in clean.outcomes] == list(STAGE_ONE)
    assert not checks.going_concern_due(clean)
    # A company that failed another check is not read.
    mpwr = health("MPWR")
    assert not checks.going_concern_due(mpwr)
    with pytest.raises(ValueError, match="only after every other check passed"):
        checks.with_going_concern(mpwr, gc.NotFound(url=mpwr.tenk_url))
    with pytest.raises(ValueError, match="a reading of"):
        checks.with_going_concern(itw, gc.NotFound(url=mpwr.tenk_url))


def test_going_concern_found_links_the_10k_and_its_sentence() -> None:
    itw = health("ITW")
    sentence = (
        "These conditions raise substantial doubt about its ability to continue as a going concern."
    )
    doubt = checks.with_going_concern(itw, gc.Found(url=itw.tenk_url, sentence=sentence))
    sign = doubt.outcome("warning:going_concern")
    assert sign is not None and sign.status == "FAILED"
    assert sign.found == (
        Evidence(
            accession="0000049826-26-000008",
            form="10-K",
            filed=date(2026, 2, 13),
            url=itw.tenk_url,
            quote=sentence,
        ),
    )
    assert doubt.warnings == (sign,)
    assert not doubt.healthy
    alleviated = checks.with_going_concern(itw, gc.NotFound(url=itw.tenk_url, alleviated=True))
    gone = alleviated.outcome("warning:going_concern")
    assert gone is not None and (gone.status, gone.note) == ("PASSED", "the doubt was alleviated")
    unread = checks.with_going_concern(
        itw, gc.Unreadable(url=itw.tenk_url, kind="fetch", reason="timed out")
    )
    unknown = unread.outcome("warning:going_concern")
    assert unknown is not None and unknown.status == "UNKNOWN"
    assert unknown.missing == ("the text of the 10-K 0000049826-26-000008 (fetch: timed out)",)
    assert not unread.healthy


# --- the owner's debt rule (2026-10-24) -----------------------------------------------------------


def test_no_debt_tag_and_no_interest_is_no_debt_reported() -> None:
    # Manhattan Associates tags no debt and no interest: debt is nothing, and the row says so.
    manh = health("MANH")
    debt, roc = manh.outcome("debt"), manh.outcome("roc")
    assert debt is not None and roc is not None
    assert (debt.status, debt.note) == ("PASSED", "no debt reported, net cash")
    assert debt.parts["net_debt"] == -debt.parts["cash"]
    (used,) = [u for u in debt.used if u.name == "debt"]
    assert isinstance(used.figure, NoDebtReported)
    assert (used.figure.accession, used.figure.marker) == (
        "0001193125-26-037138",
        "no debt reported",
    )
    # Return on capital over equity alone.
    assert roc.status == "PASSED"
    assert roc.parts["debt"] == 0 and roc.parts["capital"] == roc.parts["equity"]


def test_no_debt_tag_with_interest_is_unknown_and_fails() -> None:
    # Deckers reports interest expense and no debt tag: return on capital and debt are unknown.
    deck = health("DECK")
    for name in ("roc", "debt"):
        got = deck.outcome(name)
        assert got is not None
        assert (got.status, got.missing) == ("UNKNOWN", ("debt at 2026-03-31",))
    assert not checks.going_concern_due(deck)
    assert not deck.healthy


# --- unknown fails, and is counted apart ----------------------------------------------------------


def test_unknown_fails_and_is_counted_apart() -> None:
    # Kenvue has no fiscal year five years before its latest: revenue growth is unknown.
    kvue = outcome("KVUE", "revenue")
    assert (kvue.status, kvue.missing) == ("UNKNOWN", ("a fiscal year ending about 2020-12-28",))
    results = [health(t) for t in MEMBERS]
    assert not any(r.healthy for r in results)  # going concern is not read yet
    assert [r.cik for r in results if checks.going_concern_due(r)] == [
        CIKS[t] for t in ("ITW", "FAST", "MANH", "AOS")
    ]
    counts = {f.check_name: (f.failed, f.unknown) for f in checks.failures(results)}
    assert counts == {
        "size": (1, 0),  # Momentus
        "roc": (2, 1),  # AeroVironment, Momentus; Deckers unknown
        "margin": (2, 0),  # AeroVironment, Embecta
        "debt": (2, 1),  # AeroVironment, Embecta; Deckers unknown
        "fcf": (2, 0),  # AeroVironment, Momentus
        "revenue": (1, 0),  # Embecta
        "warning:going_concern": (0, 0),
        "warning:restatement": (2, 0),  # Monolithic Power, AeroVironment
        "warning:auditor_change": (1, 0),  # Momentus
        "warning:late_filing": (1, 0),  # Momentus
        "warning:dilution": (2, 0),  # AeroVironment, Momentus
    }


def test_failures_are_in_the_shape_the_store_takes_every_check_named() -> None:
    got = checks.failures([])
    assert [f.check_name for f in got] == list(STAGE_ONE)
    assert all(isinstance(f, CheckFailures) and (f.failed, f.unknown) == (0, 0) for f in got)


# --- each check's edges, on figures made here -----------------------------------------------------

CIK = "0000000001"
ACCESSION = "0000000001-25-000001"


def known(value: float, end: date, *, at_end: bool = False, accession: str = ACCESSION) -> Known:
    """A value over the year to ``end``, or at ``end``, as one 10-K filed it."""
    start = None if at_end else end - timedelta(days=364)
    source = Source(
        concept="us-gaap:Synthetic",
        value=value,
        accession=accession,
        form="10-K",
        filed=end + timedelta(days=45),
        start=start,
        end=end,
    )
    return Known(value=value, start=start, end=end, sources=(source,))


UNKNOWN = Unknown(reason="NOT_FOR_PERIOD", tried=("us-gaap:Synthetic",))


def a_year(end: date, **figures: float | Known | Unknown | NoDebtReported) -> FiscalYear:
    """A fiscal year to ``end``: revenue 100, operating income 20, D&A 5, cash from operations
    25, capital spending 5, equity 80, debt 30, cash 10, 50 shares — unless given."""
    values: dict[str, float | Known | Unknown | NoDebtReported] = {
        "revenue": 100,
        "operating_income": 20,
        "net_income": 15,
        "depreciation": 5,
        "operating_cash": 25,
        "capital_spending": 5,
        "equity": 80,
        "debt": 30,
        "cash": 10,
        "shares": 50,
        "weighted_shares": 50,
    } | figures
    at_end = {"equity", "debt", "cash", "shares"}
    made = {
        name: known(v, end, at_end=name in at_end) if isinstance(v, int | float) else v
        for name, v in values.items()
    }
    return FiscalYear.model_validate({"start": end - timedelta(days=364), "end": end, **made})


def years(*changes: dict[str, float | Known | Unknown | NoDebtReported]) -> list[FiscalYear]:
    """Consecutive calendar years to 2025, the last given last."""
    first = 2026 - len(changes)
    return [a_year(date(first + i, 12, 31), **c) for i, c in enumerate(changes)]


def six(**latest: float | Known | Unknown | NoDebtReported) -> list[FiscalYear]:
    return years({}, {}, {}, {}, {}, latest)


def test_size_at_the_floor_passes_and_unknown_revenue_is_unknown() -> None:
    assert checks.size(six(revenue=100e6), CONFIG).status == "PASSED"
    assert checks.size(six(revenue=100e6 - 1), CONFIG).status == "FAILED"
    got = checks.size(six(revenue=UNKNOWN), CONFIG)
    assert (got.status, got.missing) == ("UNKNOWN", ("revenue for the year to 2025-12-31",))
    assert checks.size([], CONFIG).missing == ("a fiscal year",)


def test_return_on_capital_edges() -> None:
    # 20 × 0.79 ÷ (80 + 30) = 14.4%.
    got = checks.return_on_capital(six(), CONFIG)
    assert got.status == "PASSED" and got.value == pytest.approx(15.8 / 110)
    # Equity and debt at or below zero: a return on no capital says nothing, and fails.
    nothing = checks.return_on_capital(six(equity=-30, debt=30), CONFIG)
    assert (nothing.status, nothing.value) == ("FAILED", None)
    assert nothing.note == "equity and debt at or below zero"
    # Any of the three unknown: unknown.
    for name in ("operating_income", "equity", "debt"):
        assert checks.return_on_capital(six(**{name: UNKNOWN}), CONFIG).status == "UNKNOWN"


def test_margin_at_the_threshold_passes_as_the_settings_say() -> None:
    # The settings' own example: 12% against an average of 14% passes at 2.0 points, against
    # 14.5% it does not.
    def margins(*m: float) -> list[FiscalYear]:
        return years(*({"operating_income": x} for x in m))

    below = checks.margin(margins(14.5, 14.5, 14.5, 14.5, 10.0), CONFIG)
    # (14.5 × 4 + 10) ÷ 5 = 13.6 average, 10 latest: 3.6 points below.
    assert (below.status, below.value) == ("FAILED", pytest.approx(3.6))
    exact = checks.margin(margins(14.5, 14.5, 14.5, 14.5, 12.0), CONFIG)
    # (58 + 12) ÷ 5 = 14.0: exactly 2 points.
    assert exact.status == "PASSED"
    assert exact.value == pytest.approx(2.0)
    over = checks.margin(margins(15.125, 15.125, 15.125, 15.125, 12.0), CONFIG)
    # (60.5 + 12) ÷ 5 = 14.5: 2.5 points.
    assert over.status == "FAILED"


def test_margin_needs_five_years_and_revenue_above_zero() -> None:
    assert checks.margin(years({}, {}, {}, {}), CONFIG).missing == ("5 fiscal years, of 4",)
    zero = checks.margin(years({}, {"revenue": 0}, {}, {}, {}), CONFIG)
    assert (zero.status, zero.note) == (
        "FAILED",
        "revenue at or below zero in the year to 2022-12-31",
    )
    gap = checks.margin(years({}, {"operating_income": UNKNOWN}, {}, {}, {}), CONFIG)
    assert gap.status == "UNKNOWN"


def test_debt_edges() -> None:
    # (30 − 10) ÷ (20 + 5) = 0.8.
    assert checks.net_debt(six(), CONFIG).value == pytest.approx(0.8)
    # Exactly two years passes.
    assert checks.net_debt(six(debt=60, cash=10), CONFIG).status == "PASSED"
    assert checks.net_debt(six(debt=60.01, cash=10), CONFIG).status == "FAILED"
    # Net cash passes whatever the earnings, so they need not be known.
    cash_rich = checks.net_debt(six(debt=5, cash=10, depreciation=UNKNOWN), CONFIG)
    assert (cash_rich.status, cash_rich.value, cash_rich.note) == ("PASSED", None, "net cash")
    assert cash_rich.missing == ()
    # Net debt with earnings unknown: unknown.
    assert checks.net_debt(six(depreciation=UNKNOWN), CONFIG).status == "UNKNOWN"
    # Debt or cash unknown: unknown.
    assert checks.net_debt(six(debt=UNKNOWN), CONFIG).missing == ("debt at 2025-12-31",)
    assert checks.net_debt(six(cash=UNKNOWN), CONFIG).status == "UNKNOWN"


def test_no_debt_reported_is_nothing_in_both_checks() -> None:
    none = NoDebtReported(
        end=date(2025, 12, 31), accession=ACCESSION, form="10-K", filed=date(2026, 2, 14)
    )
    debt = checks.net_debt(six(debt=none, operating_income=-1, depreciation=0), CONFIG)
    assert (debt.status, debt.note) == ("PASSED", "no debt reported, net cash")
    roc = checks.return_on_capital(six(debt=none), CONFIG)
    assert roc.value == pytest.approx(15.8 / 80)
    assert [u.figure for u in roc.used if u.name == "debt"] == [none]
    # With no cash either, nothing is owed: net debt of zero, which passes.
    nothing = checks.net_debt(six(debt=none, cash=0), CONFIG)
    assert (nothing.status, nothing.note) == ("PASSED", "no debt reported, no net debt")


@pytest.mark.parametrize(
    ("flows", "status", "value"),
    [
        ((1, 1, 1, 1, 1), "PASSED", 5),
        ((-1, 1, 1, 1, 1), "PASSED", 4),
        ((-1, -1, 1, 1, 1), "FAILED", 3),
        # Four known above zero: the unknown year cannot change the answer.
        ((None, 1, 1, 1, 1), "PASSED", 4),
        # Two below zero: even an unknown year above zero would leave three.
        ((None, -1, -1, 1, 1), "FAILED", 2),
        # Three above zero and one unknown: it turns on the unknown year.
        ((None, -1, 1, 1, 1), "UNKNOWN", None),
        # Zero is not above zero.
        ((0, 0, 1, 1, 1), "FAILED", 3),
    ],
)
def test_free_cash_flow_years_unknown_only_when_it_could_change_the_answer(
    flows: tuple[float | None, ...], status: str, value: float | None
) -> None:
    given = years(
        *(
            {"operating_cash": UNKNOWN}
            if f is None
            else {"operating_cash": 5 + f, "capital_spending": 5}
            for f in flows
        )
    )
    got = checks.free_cash_flow_years(given, CONFIG)
    assert (got.status, got.value) == (status, value)


def test_free_cash_flow_with_fewer_years_than_counted() -> None:
    got = checks.free_cash_flow_years(years({}, {}, {}), CONFIG)
    assert got.status == "UNKNOWN"
    assert got.missing == ("2 more fiscal years, of 5",)
    # Two years below zero, three not there: four above zero cannot be reached.
    short = years({"operating_cash": 0}, {"operating_cash": 0})
    assert checks.free_cash_flow_years(short, CONFIG).status == "FAILED"


def test_revenue_five_fiscal_years_before_on_a_52_week_calendar() -> None:
    # Years ending on the Saturday nearest the end of December: 2 January 2021 is "about" 28
    # December 2020 five years before 27 December 2025.
    ends = [date(2021, 1, 2), date(2022, 1, 1), date(2022, 12, 31), date(2023, 12, 30),
            date(2024, 12, 28), date(2025, 12, 27)]  # fmt: skip
    given = [a_year(end, revenue=100 + i) for i, end in enumerate(ends)]
    got = checks.revenue_growth(given, CONFIG)
    assert got.status == "PASSED"
    assert [u.year_end for u in got.used] == [date(2025, 12, 27), date(2021, 1, 2)]
    assert got.value == pytest.approx(105 / 100 - 1)
    # Revenue equal to five years before is not above it.
    flat = checks.revenue_growth(years({}, {}, {}, {}, {}, {}), CONFIG)
    assert (flat.status, flat.value) == ("FAILED", 0.0)
    # Earlier revenue at zero: the growth cannot be formed, the comparison still can.
    from_zero = checks.revenue_growth(years({"revenue": 0}, {}, {}, {}, {}, {}), CONFIG)
    assert (from_zero.status, from_zero.value) == ("PASSED", None)


def test_dilution_edges() -> None:
    def shares(before: float | Known | Unknown, now: float | Known | Unknown) -> Outcome:
        return checks.dilution(
            years({"weighted_shares": before}, {"weighted_shares": now}),
            synthetic_submissions(),
            CONFIG,
        )

    # Up exactly 10% is not more than 10%.
    assert shares(100, 110).status == "PASSED"
    found = shares(100, 110.01)
    assert found.status == "FAILED"
    # The 10-K is not among the recent filings here: the sign links its folder.
    assert found.found[0].url == "https://www.sec.gov/Archives/edgar/data/1/000000000125000001"
    assert shares(UNKNOWN, 110).status == "UNKNOWN"
    # The two years from two filings: a split restated in one and not the other would read as
    # dilution, so the comparison is not made.
    other = known(100, date(2024, 12, 31), accession="0000000001-24-000001")
    apart = shares(other, 110)
    assert apart.status == "UNKNOWN"
    assert "in the filing 0000000001-25-000001" in apart.missing[0]
    assert shares(0, 110).status == "UNKNOWN"
    assert checks.dilution(years({}), synthetic_submissions(), CONFIG).missing == (
        "a fiscal year ending about 2024-12-31",
    )


def synthetic_submissions(*filings: Filing) -> Submissions:
    return Submissions(
        cik=CIK,
        name="Synthetic Co",
        entity_type="operating",
        sic=3560,
        sic_description=None,
        tickers=(),
        exchanges=(),
        fiscal_year_end="1231",
        filings=filings,
    )


def a_filing(
    form: str, filed: date, items: tuple[str, ...] = (), document: str = "d.htm"
) -> Filing:
    return Filing(
        accession=f"0000000001-{filed:%y}-{filed.toordinal() % 1_000_000:06d}",
        form=form,
        filed=filed,
        report_date=None,
        items=items,
        primary_document=document,
    )


def test_the_8k_signs_by_item_and_the_late_notices_by_form() -> None:
    day = date(2026, 10, 24)
    found = synthetic_submissions(
        a_filing("8-K", date(2026, 3, 2), ("4.02", "9.01")),
        a_filing("8-K/A", date(2026, 3, 9), ("4.02",)),
        a_filing("8-K", date(2026, 4, 1), ("2.02", "9.01")),
        a_filing("8-K", date(2025, 10, 23), ("4.01",)),  # a year and a day before
        a_filing("NT 10-K", date(2026, 3, 3), document=""),
        a_filing("NT 10-Q/A", date(2026, 5, 20)),
        a_filing("10-K", date(2026, 3, 30), ("4.02",)),  # items are an 8-K's
    )
    restated = checks.restatement(found, day)
    assert [(e.form, e.filed) for e in restated.found] == [
        ("8-K/A", date(2026, 3, 9)),
        ("8-K", date(2026, 3, 2)),
    ]
    assert restated.value == 2
    assert checks.auditor_change(found, day).status == "PASSED"
    late = checks.late_filing(found, day)
    assert [(e.form, e.filed) for e in late.found] == [
        ("NT 10-Q/A", date(2026, 5, 20)),
        ("NT 10-K", date(2026, 3, 3)),
    ]
    # A filing with no main document named links its folder.
    assert late.found[1].url.startswith("https://www.sec.gov/Archives/edgar/data/1/")
    assert not late.found[1].url.endswith(".htm")


@pytest.mark.parametrize(
    "check",
    [
        checks.size,
        checks.return_on_capital,
        checks.margin,
        checks.net_debt,
        checks.free_cash_flow_years,
        checks.revenue_growth,
    ],
)
def test_no_fiscal_year_at_all_is_unknown(check: Callable[..., Outcome]) -> None:
    assert check([], CONFIG).status == "UNKNOWN"


def test_no_fiscal_year_and_an_earlier_year_unknown() -> None:
    assert checks.dilution([], synthetic_submissions(), CONFIG).status == "UNKNOWN"
    assert checks.years_before([], 1) is None
    earlier = checks.revenue_growth(years({"revenue": UNKNOWN}, {}, {}, {}, {}, {}), CONFIG)
    assert earlier.missing == ("revenue for the year to 2020-12-31",)


def test_a_year_ending_on_29_february_has_its_year_before_on_the_28th() -> None:
    given = [a_year(date(2023, 2, 28)), a_year(date(2024, 2, 29))]
    assert checks.years_before(given, 1) == given[0]


# --- the models refuse what cannot be -------------------------------------------------------------


def test_an_outcome_is_consistent() -> None:
    with pytest.raises(ValueError, match="names what is missing"):
        Outcome(check="roc", status="UNKNOWN")
    with pytest.raises(ValueError, match="names what is missing"):
        Outcome(check="roc", status="PASSED", missing=("debt",))
    with pytest.raises(ValueError, match="with its filing"):
        Outcome(check="warning:restatement", status="FAILED")
    evidence = Evidence(
        accession=ACCESSION, form="8-K", filed=date(2026, 1, 1), url="https://www.sec.gov/x"
    )
    with pytest.raises(ValueError, match="only a warning sign found"):
        Outcome(check="roc", status="FAILED", found=(evidence,))


def test_a_health_holds_every_check_once_in_order() -> None:
    itw = health("ITW")
    with pytest.raises(ValueError, match="in order"):
        Health(cik=itw.cik, annual_report=itw.annual_report, outcomes=itw.outcomes[::-1])
    with pytest.raises(ValueError, match="stage 1 without"):
        Health(cik=itw.cik, annual_report=itw.annual_report, outcomes=itw.outcomes[1:])


def test_stage_one_refuses_another_companys_figures() -> None:
    with pytest.raises(ValueError, match="for 0000049826"):
        checks.stage_one(member("ITW"), figures("FAST"), submissions("ITW"), CONFIG, DAY)
