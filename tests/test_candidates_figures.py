"""A company's figures from its XBRL facts (candidates t06; PRD AC-03, AC-04; sad.md §8).

Two kinds of test. On real entries cut from companyfacts.zip of 2026-10-24
(tests/fixtures/candidates/README.md): the trailing twelve months on recorded 10-Qs, a restatement,
the fallbacks real companies take, unknown kept unknown, and every figure's filing. On synthetic
facts, with synthetic identifiers only (data-model.md § Test fixtures): every way of every figure,
taken in its order; and, for candidates-additions t02, the made-up companies of
tests/candidates_data.py — fiscal quarters and dividends paid, each equal to its hand calculation
from the rows (PRD N2).
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from tests.candidates_data import (
    CALENDAR_ROWS,
    CUT,
    DIVIDENDS,
    K25,
    Q1_26,
    Q1_26A,
    Q2_25,
    Q2_26,
    Q3_25,
    RFC,
    SPECIAL,
    T_Q2_24,
    T_Q2_25,
    TAG_ROWS,
    W_FY24,
    W_FY25,
    W_K25,
    W_Q3_25,
    WEEK_ROWS,
    Report,
    Row,
    calendar_co,
    calendar_year,
    facts_of,
    quarter,
    to_date,
)
from trading_agent.candidates import figures as fig
from trading_agent.candidates.figures import (
    Figures,
    FiscalQuarter,
    FiscalYear,
    Known,
    NoDebtReported,
    NoDividend,
    ReportQuarters,
    Source,
    Unknown,
)
from trading_agent.sec.bulk_facts import CompanyFacts, Fact, read_facts

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "candidates" / "companyfacts"
ITW, MPWR, AVAV, AOS, MANH, KVUE, FAST, DECK = (
    "0000049826",
    "0001280452",
    "0001368622",
    "0000091142",
    "0001056696",
    "0001944048",
    "0000815556",
    "0000910521",
)


def recorded(cik: str) -> Figures:
    return fig.figures(read_facts((FIXTURES / f"CIK{cik}.json").read_bytes(), cik, fig.CONCEPTS))


def year(figures: Figures, end: date) -> FiscalYear:
    return next(y for y in figures.years if y.end == end)


def known(figure: Known | Unknown) -> Known:
    assert isinstance(figure, Known), figure
    return figure


def concepts(figure: Known | Unknown) -> list[str]:
    return [s.concept.split(":")[1] for s in known(figure).sources]


# --- on recorded companies ------------------------------------------------------------------------


def test_trailing_twelve_months_are_the_year_plus_the_10q_to_date_less_a_year_before() -> None:
    itw = recorded(ITW)
    ttm = known(itw.trailing_net_income)
    # 3,066 for 2025, plus 1,583 for the half year to June 2026, less 1,455 for that to June 2025.
    assert ttm.value == 3_066e6 + 1_583e6 - 1_455e6
    assert (ttm.start, ttm.end) == (date(2025, 7, 1), date(2026, 6, 30))
    assert [(s.form, s.accession, s.start, s.end, s.value) for s in ttm.sources] == [
        ("10-K", "0000049826-26-000008", date(2025, 1, 1), date(2025, 12, 31), 3_066e6),
        ("10-Q", "0000049826-26-000049", date(2026, 1, 1), date(2026, 6, 30), 1_583e6),
        ("10-Q", "0000049826-26-000049", date(2025, 1, 1), date(2025, 6, 30), 1_455e6),
    ]
    # Free cash flow over the same months: cash from operations less capital spending, each so.
    fcf = known(itw.trailing_free_cash_flow)
    assert fcf.value == (3_126e6 + 1_346e6 - 1_142e6) - (419e6 + 187e6 - 197e6)
    assert (fcf.start, fcf.end) == (ttm.start, ttm.end)
    assert len(fcf.sources) == 6


@pytest.mark.parametrize(
    ("cik", "start", "end", "value"),
    [
        # A nine-month 10-Q: Fastenal to 30 September 2026.
        (FAST, date(2025, 10, 1), date(2026, 9, 30), 1_258.4e6 + 1_124.2e6 - 964.4e6),
        # A first quarter of a year ending in April: AeroVironment, on a 52- or 53-week calendar.
        (AVAV, date(2025, 8, 3), date(2026, 8, 1), -265_122e3 - 5_066e3 + 67_370e3),
    ],
)
def test_trailing_twelve_months_on_other_quarters(
    cik: str, start: date, end: date, value: float
) -> None:
    ttm = known(recorded(cik).trailing_net_income)
    assert (ttm.start, ttm.end) == (start, end)
    assert ttm.value == pytest.approx(value)


def test_with_no_10q_after_the_last_fiscal_year_the_year_stands() -> None:
    entry = read_facts((FIXTURES / f"CIK{ITW}.json").read_bytes(), ITW, fig.CONCEPTS)
    no_10q = entry.model_copy(
        update={
            "concepts": {
                concept: {
                    unit: tuple(f for f in found if f.form.startswith("10-K"))
                    for unit, found in units.items()
                }
                for concept, units in entry.concepts.items()
            }
        }
    )
    got = fig.figures(no_10q)
    last = got.years[-1]
    assert got.trailing_net_income == last.net_income
    assert known(got.trailing_net_income).end == date(2025, 12, 31)
    assert got.trailing_free_cash_flow == fig.free_cash_flow(last)
    assert known(got.trailing_free_cash_flow).value == 3_126e6 - 419e6


def test_the_latest_filed_value_stands_a_restatement_included() -> None:
    # Monolithic Power's 2024 net income: 1,786.7 million in the 10-K of March 2025, restated to
    # 1,592.1 million in that of February 2026 — filed with its 8-K item 4.02 the same day.
    got = known(year(recorded(MPWR), date(2024, 12, 31)).net_income)
    assert got.value == 1_592_058e3
    assert [(s.accession, s.filed) for s in got.sources] == [
        ("0001437749-26-006113", date(2026, 2, 27))
    ]


def test_every_figure_carries_its_filing() -> None:
    last = recorded(ITW).years[-1]
    assert known(last.revenue).sources == (
        Source(
            concept="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
            value=16_044e6,
            accession="0000049826-26-000008",
            form="10-K",
            filed=date(2026, 2, 13),
            start=date(2025, 1, 1),
            end=date(2025, 12, 31),
        ),
    )
    assert (last.start, last.end) == (date(2025, 1, 1), date(2025, 12, 31))
    for name in FiscalYear.model_fields:
        figure = getattr(last, name)
        if isinstance(figure, Known):
            assert figure.sources, name
            assert all(s.accession and s.form and s.filed for s in figure.sources), name
            assert figure.filed == max(s.filed for s in figure.sources)
    # A value at the year's end has no span of its own.
    assert (known(last.equity).start, known(last.equity).end) == (None, date(2025, 12, 31))


def test_the_fallbacks_real_companies_take() -> None:
    itw = recorded(ITW)
    # No NetIncomeLoss at all: ProfitLoss, the second tag.
    assert concepts(itw.years[-1].net_income) == ["ProfitLoss"]
    # Revenue by its tag of the time: retired SalesRevenueNet, then Revenues, then the 2018 tag.
    assert concepts(year(itw, date(2014, 12, 31)).revenue) == ["SalesRevenueNet"]
    assert concepts(year(itw, date(2016, 12, 31)).revenue) == ["Revenues"]
    assert concepts(year(itw, date(2019, 12, 31)).revenue) == [
        "RevenueFromContractWithCustomerExcludingAssessedTax"
    ]
    # Depreciation and the amortisation of intangibles added, while both were tagged.
    da = known(year(itw, date(2015, 12, 31)).depreciation)
    assert concepts(da) == ["Depreciation", "AmortizationOfIntangibleAssets"]
    assert da.value == sum(s.value for s in da.sources)
    assert concepts(year(itw, date(2016, 12, 31)).depreciation) == ["Depreciation"]
    # Debt: long-term debt and commercial paper added; then one total.
    assert concepts(year(itw, date(2015, 12, 31)).debt) == ["LongTermDebt", "CommercialPaper"]
    assert concepts(itw.years[-1].debt) == ["DebtLongtermAndShorttermCombinedAmount"]
    aos = recorded(AOS)
    # No operating line in 2009: earnings before interest and tax.
    ebit = known(year(aos, date(2009, 12, 31)).operating_income)
    assert concepts(ebit) == [fig._PRETAX.split(":")[1], "InterestExpense"]
    assert ebit.value == sum(s.value for s in ebit.sources)
    assert concepts(year(aos, date(2015, 12, 31)).revenue) == ["SalesRevenueGoodsNet"]
    assert concepts(aos.years[-1].capital_spending) == ["PaymentsToAcquireProductiveAssets"]
    # The third revenue tag, until AeroVironment's year to April 2023.
    avav = recorded(AVAV)
    assert concepts(year(avav, date(2023, 4, 30)).revenue) == [
        "RevenueFromContractWithCustomerIncludingAssessedTax"
    ]
    assert concepts(year(avav, date(2024, 4, 30)).revenue) == [
        "RevenueFromContractWithCustomerExcludingAssessedTax"
    ]


def test_a_figure_under_no_tag_is_unknown_never_zero() -> None:
    # Deckers tagged debt to March 2021 and none at its later year ends, while it reports interest
    # expense: unknown, with every tag tried.
    debt = recorded(DECK).years[-1].debt
    assert debt == Unknown(reason="NOT_FOR_PERIOD", tried=fig._tags((fig.DEBT,)))
    assert not hasattr(debt, "value")
    # A company that never tagged capital spending at all.
    assert only_year(NetIncomeLoss=1).capital_spending == Unknown(
        reason="NO_TAG", tried=fig._tags((fig.CAPITAL_SPENDING,))
    )


# --- the owner's rule of 2026-10-24: no debt reported ---------------------------------------------


def test_no_debt_tag_and_no_interest_is_no_debt_reported() -> None:
    # Manhattan Associates has never tagged debt, nor interest expense: debt is none reported, cited
    # to the 10-K whose balance sheet shows none.
    debt = recorded(MANH).years[-1].debt
    assert debt == NoDebtReported(
        end=date(2025, 12, 31),
        accession="0001193125-26-037138",
        form="10-K",
        filed=date(2026, 2, 4),
    )
    assert (debt.value, debt.marker) == (0.0, "no debt reported")
    # AeroVironment had no debt before its acquisitions, and none at April 2020; Kenvue none in its
    # year before the spin-off.
    assert isinstance(year(recorded(AVAV), date(2020, 4, 30)).debt, NoDebtReported)
    assert isinstance(recorded(KVUE).years[0].debt, NoDebtReported)


def test_no_debt_tag_with_interest_stays_unknown() -> None:
    # Deckers reports $2.5 million of interest expense in its year to March 2026 and no debt tag:
    # its debt stays unknown. In its year to March 2022 it reported neither.
    deck = recorded(DECK)
    assert isinstance(deck.years[-1].debt, Unknown)
    assert isinstance(year(deck, date(2022, 3, 31)).debt, NoDebtReported)


@pytest.mark.parametrize(
    ("reported", "none_reported", "zeros"),
    [
        ({}, True, []),
        # A tag the filings give as zero is no debt, nor interest, either.
        ({"InterestExpense": 0}, True, ["InterestExpense"]),
        ({"FinanceLeaseLiability": 0}, True, ["FinanceLeaseLiability"]),
        # Interest paid in cash is not interest expense: a debt-free company pays it on taxes.
        ({"InterestPaidNet": 2}, True, []),
        ({"InterestExpenseNonoperating": 3}, False, []),
        ({"InterestExpenseDebt": 3}, False, []),
        # Finance leases are debt-like, though debt leaves them out.
        ({"FinanceLeaseLiability": 2}, False, []),
        # An instrument the ways do not add.
        ({"ShortTermBankLoansAndNotesPayable": 2}, False, []),
        ({"DebtInstrumentCarryingAmount": 2}, False, []),
    ],
)
def test_no_debt_reported_needs_no_debt_like_value_and_no_interest(
    reported: dict[str, float], none_reported: bool, zeros: list[str]
) -> None:
    debt = only_year(NetIncomeLoss=1, StockholdersEquity=5, **reported).debt
    if none_reported:
        assert isinstance(debt, NoDebtReported)
        assert [s.concept.split(":")[1] for s in debt.zeros] == zeros
        assert (debt.end, debt.accession, debt.form, debt.filed) == (
            FY[1],
            "0000000001-25-000001",
            "10-K",
            FILED,
        )
    else:
        assert debt == Unknown(reason="NO_TAG", tried=fig._tags((fig.DEBT,)))


def test_no_debt_reported_needs_a_balance_sheet_to_cite() -> None:
    assert isinstance(only_year(NetIncomeLoss=1).debt, Unknown)
    assert isinstance(only_year(NetIncomeLoss=1, Cash=3).debt, NoDebtReported)


def test_interest_given_twice_by_one_filing_keeps_debt_unknown() -> None:
    twice = [_fact(FY[1], 0, FY[0]), _fact(FY[1], 4, FY[0])]
    debt = only_year(NetIncomeLoss=1, StockholdersEquity=5, InterestExpense=twice).debt
    assert isinstance(debt, Unknown)


def test_the_latest_filed_interest_decides() -> None:
    # Interest restated to zero by a later 10-K/A: none, as filed last.
    first = _fact(FY[1], 4, FY[0])
    later = _fact(
        FY[1], 0, FY[0], form="10-K/A", filed=date(2025, 6, 1), accn="0000000001-25-000009"
    )
    debt = only_year(NetIncomeLoss=1, StockholdersEquity=5, InterestExpense=[first, later]).debt
    assert isinstance(debt, NoDebtReported)
    assert [s.accession for s in debt.zeros] == ["0000000001-25-000009"]


def test_a_share_count_older_than_the_last_fiscal_year_is_unknown() -> None:
    # A. O. Smith has given counts per share class alone since 2015; its last single count, of
    # August 2015, would make its market value eleven years stale.
    aos = recorded(AOS)
    assert aos.shares == Unknown(
        reason="NOT_FOR_PERIOD", tried=(fig.COVER_SHARES, fig.BALANCE_SHEET_SHARES)
    )
    assert aos.years[-1].shares == aos.shares


def test_share_counts_by_year_and_the_latest() -> None:
    itw = recorded(ITW)
    cover = known(itw.years[-1].shares)
    assert (cover.value, cover.sources[0].accession) == (288_200_000, "0000049826-26-000008")
    latest = known(itw.shares)
    assert (latest.value, latest.end, latest.sources[0].form) == (
        284_800_000,
        date(2026, 6, 30),
        "10-Q",
    )
    # Fastenal split two for one in May 2025: the cover count doubles, the weighted average —
    # restated by the 2025 10-K for the years it shows — does not.
    fast = recorded(FAST)
    before, after = year(fast, date(2024, 12, 31)), year(fast, date(2025, 12, 31))
    assert known(after.shares).value / known(before.shares).value == pytest.approx(2.0, abs=0.01)
    assert known(after.weighted_shares).value / known(before.weighted_shares).value == (
        pytest.approx(1.0, abs=0.01)
    )
    # AeroVironment paid for an acquisition in stock: the weighted average up 75%.
    avav = recorded(AVAV)
    grown = known(avav.years[-1].weighted_shares).value
    assert grown / known(year(avav, date(2025, 4, 30)).weighted_shares).value > 1.7


def test_fiscal_years_follow_the_companys_own_calendar() -> None:
    # Kenvue's 52- or 53-week years, from its first 10-K's comparatives on.
    assert [(y.start, y.end) for y in recorded(KVUE).years] == [
        (date(2021, 1, 4), date(2022, 1, 2)),
        (date(2022, 1, 3), date(2023, 1, 1)),
        (date(2023, 1, 2), date(2023, 12, 31)),
        (date(2024, 1, 1), date(2024, 12, 29)),
        (date(2024, 12, 30), date(2025, 12, 28)),
    ]


# --- on recorded companies: dividends paid (candidates-additions t02) -----------------------------

EMBC = "0001872789"


def test_a_recorded_payer_reads_its_twelve_months_of_dividends_paid() -> None:
    itw = known(recorded(ITW).dividends)
    # 1,785 for 2025, plus 928 to June 2026, less 880 to June 2025.
    assert itw.value == 1_785e6 + 928e6 - 880e6
    assert (itw.start, itw.end) == (date(2025, 7, 1), date(2026, 6, 30))
    assert concepts(itw) == ["PaymentsOfDividendsCommonStock"] * 3
    assert [(s.form, s.accession, s.start, s.end, s.value) for s in itw.sources] == [
        ("10-K", "0000049826-26-000008", date(2025, 1, 1), date(2025, 12, 31), 1_785e6),
        ("10-Q", "0000049826-26-000049", date(2026, 1, 1), date(2026, 6, 30), 928e6),
        ("10-Q", "0000049826-26-000049", date(2025, 1, 1), date(2025, 6, 30), 880e6),
    ]
    # Fastenal, under the second tag, to September 2026.
    fast = known(recorded(FAST).dividends)
    assert concepts(fast) == ["PaymentsOfDividends"] * 3
    assert fast.value == 1_004_200_000 + 849_100_000 - 751_600_000
    assert (fast.start, fast.end) == (date(2025, 10, 1), date(2026, 9, 30))


def test_recorded_companies_that_pay_none_read_no_dividend() -> None:
    # Manhattan Associates has never tagged a dividend: none paid, cited to its latest 10-Q.
    assert recorded(MANH).dividends == NoDividend(
        start=date(2025, 7, 1),
        end=date(2026, 6, 30),
        accession="0001193125-26-327591",
        form="10-Q",
        filed=date(2026, 7, 31),
    )
    for cik in (AVAV, DECK):
        assert isinstance(recorded(cik).dividends, NoDividend), cik


def test_a_recorded_cut_shows_in_the_latest_quarter() -> None:
    entry = read_facts((FIXTURES / f"CIK{EMBC}.json").read_bytes(), EMBC, fig.CONCEPTS)
    latest = fig.latest_report_quarters(entry)
    assert latest is not None
    # Embecta's third quarter of the year to September 2026: 18.4 million to June less 17.8 to
    # March, against 26.2 less 17.5 a year before — under half.
    assert (latest.quarter.number, latest.quarter.end) == (3, date(2026, 6, 30))
    now = known(latest.quarter.dividends).value
    assert latest.year_before is not None
    then = known(latest.year_before.dividends).value
    assert (now, then) == (18_400_000 - 17_800_000, 26_200_000 - 17_500_000)
    assert now < 0.5 * then


# --- on synthetic facts: every way, in order ------------------------------------------------------

CIK = "0000000001"
FY = (date(2024, 1, 1), date(2024, 12, 31))
FILED = date(2025, 2, 14)


def _fact(
    end: date,
    val: float,
    start: date | None = None,
    form: str = "10-K",
    filed: date = FILED,
    accn: str = "0000000001-25-000001",
) -> Fact:
    return Fact(start=start, end=end, val=val, accn=accn, form=form, filed=filed)


def synthetic(**tags: list[Fact] | float) -> CompanyFacts:
    """A company's facts: a number is that tag's value for the fiscal year 2024 — over it, or at its
    end for a balance-sheet tag — filed in one 10-K; a list is the tag's facts as given."""
    by_concept: dict[str, dict[str, tuple[Fact, ...]]] = {}
    for name, given in tags.items():
        concept = name if ":" in name else f"us-gaap:{name}"
        instant = concept in _AT_YEAR_END_TAGS or concept in fig._COUNTS
        facts = (
            given if isinstance(given, list) else [_fact(FY[1], given, None if instant else FY[0])]
        )
        unit = fig.SHARES if concept in fig._IN_SHARES else fig.USD
        by_concept[concept] = {unit: tuple(facts)}
    return CompanyFacts(cik=CIK, name="Synthetic Co", concepts=by_concept)


_AT_YEAR_END_TAGS = frozenset(fig._tags((fig.EQUITY, fig.CASH)) + fig.DEBT_LIKE)


def only_year(**tags: list[Fact] | float) -> FiscalYear:
    (only,) = fig.figures(synthetic(**tags)).years
    return only


@pytest.mark.parametrize(
    ("figure", "reported", "value", "taken"),
    [
        (
            "revenue",
            {"Revenues": 10, "RevenueFromContractWithCustomerExcludingAssessedTax": 9},
            10,
            ["Revenues"],
        ),
        (
            "revenue",
            {"RevenueFromContractWithCustomerExcludingAssessedTax": 9, "SalesRevenueNet": 8},
            9,
            ["RevenueFromContractWithCustomerExcludingAssessedTax"],
        ),
        (
            "revenue",
            {"RevenueFromContractWithCustomerIncludingAssessedTax": 9, "SalesRevenueNet": 8},
            9,
            ["RevenueFromContractWithCustomerIncludingAssessedTax"],
        ),
        ("revenue", {"SalesRevenueNet": 8, "SalesRevenueGoodsNet": 5}, 8, ["SalesRevenueNet"]),
        (
            "revenue",
            {"SalesRevenueGoodsNet": 5, "SalesRevenueServicesNet": 2},
            7,
            ["SalesRevenueGoodsNet", "SalesRevenueServicesNet"],
        ),
        ("revenue", {"SalesRevenueServicesNet": 2}, 2, ["SalesRevenueServicesNet"]),
        (
            "operating_income",
            {"OperatingIncomeLoss": 5, "InterestExpense": 1},
            5,
            ["OperatingIncomeLoss"],
        ),
        (
            "operating_income",
            {fig._PRETAX: 4, "InterestExpense": 1},
            5,
            [fig._PRETAX.split(":")[1], "InterestExpense"],
        ),
        (
            "operating_income",
            {fig._PRETAX: 4, "InterestExpenseNonoperating": 2},
            6,
            [fig._PRETAX.split(":")[1], "InterestExpenseNonoperating"],
        ),
        ("net_income", {"NetIncomeLoss": 3, "ProfitLoss": 4}, 3, ["NetIncomeLoss"]),
        (
            "net_income",
            {"ProfitLoss": 4, "NetIncomeLossAvailableToCommonStockholdersBasic": 2},
            4,
            ["ProfitLoss"],
        ),
        (
            "net_income",
            {"NetIncomeLossAvailableToCommonStockholdersBasic": 2},
            2,
            ["NetIncomeLossAvailableToCommonStockholdersBasic"],
        ),
        (
            "depreciation",
            {"DepreciationDepletionAndAmortization": 3, "Depreciation": 2},
            3,
            ["DepreciationDepletionAndAmortization"],
        ),
        (
            "depreciation",
            {"DepreciationAndAmortization": 3, "Depreciation": 2},
            3,
            ["DepreciationAndAmortization"],
        ),
        (
            "depreciation",
            {"DepreciationAmortizationAndAccretionNet": 3},
            3,
            ["DepreciationAmortizationAndAccretionNet"],
        ),
        (
            "depreciation",
            {"Depreciation": 2, "AmortizationOfIntangibleAssets": 1},
            3,
            ["Depreciation", "AmortizationOfIntangibleAssets"],
        ),
        ("depreciation", {"Depreciation": 2}, 2, ["Depreciation"]),
        (
            "operating_cash",
            {
                "NetCashProvidedByUsedInOperatingActivities": 6,
                "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations": 5,
            },
            6,
            ["NetCashProvidedByUsedInOperatingActivities"],
        ),
        (
            "operating_cash",
            {"NetCashProvidedByUsedInOperatingActivitiesContinuingOperations": 5},
            5,
            ["NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
        ),
        (
            "capital_spending",
            {
                "PaymentsToAcquirePropertyPlantAndEquipment": 2,
                "PaymentsToAcquireProductiveAssets": 3,
            },
            2,
            ["PaymentsToAcquirePropertyPlantAndEquipment"],
        ),
        (
            "capital_spending",
            {"PaymentsToAcquireProductiveAssets": 3, "PaymentsForCapitalImprovements": 1},
            3,
            ["PaymentsToAcquireProductiveAssets"],
        ),
        (
            "capital_spending",
            {"PaymentsToAcquireOtherPropertyPlantAndEquipment": 3},
            3,
            ["PaymentsToAcquireOtherPropertyPlantAndEquipment"],
        ),
        (
            "capital_spending",
            {"PaymentsForCapitalImprovements": 1},
            1,
            ["PaymentsForCapitalImprovements"],
        ),
        (
            "capital_spending",
            {"PaymentsToAcquireMachineryAndEquipment": 1},
            1,
            ["PaymentsToAcquireMachineryAndEquipment"],
        ),
        (
            "capital_spending",
            {"PaymentsToAcquireOilAndGasPropertyAndEquipment": 1},
            1,
            ["PaymentsToAcquireOilAndGasPropertyAndEquipment"],
        ),
        (
            "equity",
            {
                "StockholdersEquity": 9,
                "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": 10,
            },
            9,
            ["StockholdersEquity"],
        ),
        (
            "equity",
            {"StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": 10},
            10,
            ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
        ),
        (
            "cash",
            {
                "CashAndCashEquivalentsAtCarryingValue": 4,
                "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": 5,
            },
            4,
            ["CashAndCashEquivalentsAtCarryingValue"],
        ),
        (
            "cash",
            {"Cash": 3, "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": 5},
            3,
            ["Cash"],
        ),
        (
            "cash",
            {"CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": 5},
            5,
            ["CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
        ),
    ],
)
def test_each_fallback_is_taken_in_its_order(
    figure: str, reported: dict[str, float], value: float, taken: list[str]
) -> None:
    # Net income makes the year a fiscal year when the figure tested is not one over the year.
    base: dict[str, list[Fact] | float] = (
        {"NetIncomeLoss": 1} if figure in {"equity", "cash"} else {}
    )
    got = known(getattr(only_year(**(base | reported)), figure))
    assert (got.value, concepts(got)) == (value, taken)


@pytest.mark.parametrize(
    ("reported", "value", "taken"),
    [
        # A total in one tag first; LongTermDebt is not added to the parts it is the sum of.
        (
            {"DebtLongtermAndShorttermCombinedAmount": 100, "LongTermDebt": 80},
            100,
            ["DebtLongtermAndShorttermCombinedAmount"],
        ),
        (
            {
                "LongTermDebt": 80,
                "LongTermDebtNoncurrent": 70,
                "LongTermDebtCurrent": 10,
                "ShortTermBorrowings": 5,
                "CommercialPaper": 3,
            },
            88,
            ["LongTermDebt", "ShortTermBorrowings", "CommercialPaper"],
        ),
        # DebtCurrent holds the current maturities, borrowings and paper: it replaces all three.
        (
            {
                "LongTermDebtNoncurrent": 70,
                "DebtCurrent": 18,
                "LongTermDebtCurrent": 10,
                "ShortTermBorrowings": 5,
            },
            88,
            ["LongTermDebtNoncurrent", "DebtCurrent"],
        ),
        (
            {"LongTermDebtNoncurrent": 70, "LongTermDebtCurrent": 10, "ShortTermBorrowings": 5},
            85,
            ["LongTermDebtNoncurrent", "LongTermDebtCurrent", "ShortTermBorrowings"],
        ),
        (
            {
                "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 60,
                "CommercialPaper": 2,
            },
            62,
            ["LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities", "CommercialPaper"],
        ),
        (
            {"LongTermDebtAndCapitalLeaseObligations": 50, "DebtCurrent": 9},
            59,
            ["LongTermDebtAndCapitalLeaseObligations", "DebtCurrent"],
        ),
        (
            {
                "LongTermDebtAndCapitalLeaseObligations": 50,
                "LongTermDebtAndCapitalLeaseObligationsCurrent": 4,
            },
            54,
            [
                "LongTermDebtAndCapitalLeaseObligations",
                "LongTermDebtAndCapitalLeaseObligationsCurrent",
            ],
        ),
        ({"DebtCurrent": 9, "ShortTermBorrowings": 5}, 9, ["DebtCurrent"]),
        (
            {"LongTermDebtCurrent": 10, "ShortTermBorrowings": 5},
            15,
            ["LongTermDebtCurrent", "ShortTermBorrowings"],
        ),
        (
            {"LongTermDebtAndCapitalLeaseObligationsCurrent": 4},
            4,
            ["LongTermDebtAndCapitalLeaseObligationsCurrent"],
        ),
        (
            {"ShortTermBorrowings": 5, "CommercialPaper": 3},
            8,
            ["ShortTermBorrowings", "CommercialPaper"],
        ),
        ({"CommercialPaper": 3}, 3, ["CommercialPaper"]),
        (
            {"DebtAndCapitalLeaseObligations": 30, "NotesPayable": 20},
            30,
            ["DebtAndCapitalLeaseObligations"],
        ),
        (
            {"LongTermNotesPayable": 20, "NotesPayableCurrent": 2, "NotesPayable": 22},
            22,
            ["LongTermNotesPayable", "NotesPayableCurrent"],
        ),
        ({"NotesPayable": 22, "LineOfCredit": 3}, 25, ["NotesPayable", "LineOfCredit"]),
        # Zero, as filed, is a value: debt-free by the company's own word.
        ({"LongTermDebt": 0}, 0, ["LongTermDebt"]),
    ],
)
def test_debt_is_the_sum_of_its_parts_each_once(
    reported: dict[str, float], value: float, taken: list[str]
) -> None:
    got = known(only_year(NetIncomeLoss=1, **reported).debt)
    assert (got.value, concepts(got)) == (value, taken)


def test_a_way_needs_every_one_of_its_anchors() -> None:
    # Pre-tax income without an interest expense is not earnings before interest and tax.
    got = only_year(**{fig._PRETAX: 4, "NetIncomeLoss": 1}).operating_income
    assert isinstance(got, Unknown) and got.reason == "NOT_FOR_PERIOD"
    assert got.tried == fig._tags((fig.OPERATING_INCOME,))


def test_one_filing_with_two_values_for_a_period_gives_neither() -> None:
    twice = [_fact(FY[1], 10, FY[0]), _fact(FY[1], 11, FY[0])]
    got = only_year(Revenues=twice, SalesRevenueNet=9).revenue
    assert concepts(got) == ["SalesRevenueNet"]


def test_a_later_filing_replaces_an_earlier_one_for_the_same_period() -> None:
    first = _fact(FY[1], 10, FY[0])
    later = _fact(
        FY[1], 12, FY[0], form="10-K/A", filed=date(2025, 6, 1), accn="0000000001-25-000009"
    )
    got = known(only_year(Revenues=[later, first]).revenue)
    assert (got.value, got.sources[0].form, got.sources[0].accession) == (
        12,
        "10-K/A",
        "0000000001-25-000009",
    )


def test_a_value_filed_before_its_period_ended_and_values_not_annual_are_left_out() -> None:
    impossible = _fact(FY[1], 99, FY[0], filed=FY[1] - timedelta(days=1))
    quarter = _fact(FY[1], 3, date(2024, 10, 1))
    in_a_10q = _fact(FY[1], 7, FY[0], form="10-Q")
    got = fig.figures(synthetic(Revenues=[impossible, quarter, in_a_10q], NetIncomeLoss=1))
    (only,) = got.years
    assert only.revenue == Unknown(reason="NOT_FOR_PERIOD", tried=fig._tags((fig.REVENUE,)))


def test_two_period_ends_close_together_are_one_fiscal_year() -> None:
    # Revenue tagged to 31 December, net income to 1 January: one year, named by the later filed.
    revenue = _fact(date(2024, 12, 31), 10, date(2024, 1, 1))
    income = _fact(
        date(2025, 1, 1), 2, date(2024, 1, 2), filed=date(2025, 3, 1), accn="0000000001-25-000002"
    )
    (only,) = fig.figures(synthetic(Revenues=[revenue], NetIncomeLoss=[income])).years
    assert (only.start, only.end) == (date(2024, 1, 2), date(2025, 1, 1))
    assert (known(only.revenue).value, known(only.net_income).value) == (10, 2)


def test_a_company_with_no_annual_figure_has_no_fiscal_year_and_no_trailing_months() -> None:
    got = fig.figures(
        synthetic(**{"dei:EntityCommonStockSharesOutstanding": [_fact(date(2025, 1, 31), 5e6)]})
    )
    assert got.years == ()
    assert got.trailing_net_income == Unknown(reason="NO_TAG", tried=fig._tags((fig.NET_INCOME,)))
    assert isinstance(got.trailing_free_cash_flow, Unknown)
    # No fiscal year: no twelve months of dividends to read, and no quarter.
    paid = Unknown(reason="NO_TAG", tried=fig._tags((fig.DIVIDENDS_PAID,)))
    assert (got.dividends, got.dividends_before) == (paid, paid)
    alone = synthetic(Revenues=[_fact(date(2025, 3, 31), 5, date(2025, 1, 1), form="10-Q")])
    assert fig.quarters(alone) == ()
    assert fig.report_quarters(alone, "0000000001-25-000001") is None
    assert fig.latest_report_quarters(alone) is None
    # A count is still the latest count when no fiscal year has ended.
    assert known(got.shares).value == 5e6
    # An interest expense alone over a year makes no fiscal year: none of the six figures is known.
    assert fig.figures(synthetic(InterestExpense=1, **{fig._PRETAX: [_fact(FY[1], 4)]})).years == ()


def test_shares_from_the_balance_sheet_when_the_cover_gives_none() -> None:
    count = _fact(FY[1], 7e6)
    got = only_year(NetIncomeLoss=1, **{fig.BALANCE_SHEET_SHARES: [count]})
    assert (known(got.shares).value, concepts(got.shares)) == (
        7e6,
        ["CommonStockSharesOutstanding"],
    )
    assert got.weighted_shares == Unknown(reason="NO_TAG", tried=fig._tags((fig.WEIGHTED_SHARES,)))


def test_a_cover_count_of_another_report_is_not_the_years_own() -> None:
    # The year's own 10-K is the one that first reported it; a count of a later 10-K is not its.
    own = _fact(date(2025, 2, 1), 5e6)
    later = _fact(date(2026, 2, 1), 6e6, filed=date(2026, 2, 14), accn="0000000001-26-000001")
    got = fig.figures(synthetic(NetIncomeLoss=1, **{fig.COVER_SHARES: [later, own]}))
    (only,) = got.years
    assert known(only.shares).value == 5e6
    # The latest count, for the market value, is the later report's.
    assert known(got.shares).value == 6e6


def test_trailing_months_with_a_part_missing_fall_back_to_the_year() -> None:
    # Capital spending in the 10-Q but not a year before: free cash flow stays the year's.
    ytd = (date(2025, 1, 1), date(2025, 6, 30))
    prior = (date(2024, 1, 1), date(2024, 6, 30))
    q = {"form": "10-Q", "filed": date(2025, 8, 1), "accn": "0000000001-25-000050"}
    got = fig.figures(
        synthetic(
            NetIncomeLoss=[
                _fact(FY[1], 10, FY[0]),
                _fact(ytd[1], 6, ytd[0], **q),
                _fact(prior[1], 4, prior[0], **q),
            ],
            NetCashProvidedByUsedInOperatingActivities=[
                _fact(FY[1], 20, FY[0]),
                _fact(ytd[1], 9, ytd[0], **q),
                _fact(prior[1], 8, prior[0], **q),
            ],
            PaymentsToAcquirePropertyPlantAndEquipment=[
                _fact(FY[1], 5, FY[0]),
                _fact(ytd[1], 2, ytd[0], **q),
            ],
        )
    )
    assert known(got.trailing_net_income).value == 10 + 6 - 4
    fcf = known(got.trailing_free_cash_flow)
    assert (fcf.value, fcf.end) == (20 - 5, FY[1])


# --- candidates-additions t02: fiscal quarters ----------------------------------------------------


def parts(figure: Known | Unknown) -> list[tuple[str, str, date | None, date, float]]:
    """Each value a figure is made of: its tag, its report, its period and its value."""
    return [
        (s.concept.split(":")[1], s.accession, s.start, s.end, s.value)
        for s in known(figure).sources
    ]


def report(company: CompanyFacts, filed: Report) -> ReportQuarters:
    got = fig.report_quarters(company, filed.accn)
    assert got is not None
    return got


def before(got: ReportQuarters) -> FiscalQuarter:
    assert got.year_before is not None
    return got.year_before


def test_a_10q_quarter_against_its_own_comparative_column() -> None:
    got = report(calendar_co(), Q2_26)
    assert (got.accession, got.form, got.filed, got.fiscal_year) == (
        Q2_26.accn,
        "10-Q",
        Q2_26.filed,
        2026,
    )
    now, then = got.quarter, before(got)
    assert (now.number, now.start, now.end, now.days) == (2, *quarter(2026, 2), 91)
    assert (then.number, then.start, then.end, then.days) == (2, *quarter(2025, 2), 91)
    # The three months, as the 10-Q gives them.
    assert parts(now.revenue) == [("Revenues", Q2_26.accn, *quarter(2026, 2), 1150)]
    assert parts(now.operating_income) == [
        ("OperatingIncomeLoss", Q2_26.accn, *quarter(2026, 2), 240)
    ]
    # A year before, as the same 10-Q restates it: 1,040, where its own 10-Q said 1,050.
    assert parts(then.revenue) == [("Revenues", Q2_26.accn, *quarter(2025, 2), 1040)]
    assert parts(then.operating_income) == [
        ("OperatingIncomeLoss", Q2_26.accn, *quarter(2025, 2), 210)
    ]
    # Each figure spans its quarter.
    for figure in (now.revenue, now.operating_income, now.dividends):
        assert (known(figure).start, known(figure).end) == (now.start, now.end)


def test_a_reports_own_values_come_first_the_latest_filed_otherwise() -> None:
    company = calendar_co()
    got = report(company, Q2_25)
    # Q2_25's own: 1,050 for the quarter and 940 a year before, though Q2_26 restated the first.
    assert parts(got.quarter.revenue) == [("Revenues", Q2_25.accn, *quarter(2025, 2), 1050)]
    assert parts(before(got).revenue) == [("Revenues", Q2_25.accn, *quarter(2024, 2), 940)]
    # What Q2_25 does not give, the latest filed gives: its operating income, from Q2_26.
    assert parts(got.quarter.operating_income) == [
        ("OperatingIncomeLoss", Q2_26.accn, *quarter(2025, 2), 210)
    ]
    # And none gives 2024's second quarter's: unknown, never zero.
    assert before(got).operating_income == Unknown(
        reason="NOT_FOR_PERIOD", tried=fig._tags((fig.OPERATING_INCOME,))
    )
    # The list of quarters takes the latest filed: the restated 1,040.
    second = next(q for q in fig.quarters(company) if (q.start, q.end) == quarter(2025, 2))
    assert parts(second.revenue) == [("Revenues", Q2_26.accn, *quarter(2025, 2), 1040)]


def test_a_quarter_given_only_to_date_is_the_difference_of_two_years_to_date() -> None:
    company = calendar_co()
    got = report(company, Q2_26)
    # Dividends paid, a cash-flow figure, only to date: six months less three.
    assert known(got.quarter.dividends).value == 240 - 120
    assert parts(got.quarter.dividends) == [
        (DIVIDENDS, Q2_26.accn, *to_date(2026, 2), 240),
        (DIVIDENDS, Q1_26.accn, *to_date(2026, 1), 120),
    ]
    # A year before: Q2_26's own six months, less the three months Q1_26 gives as its comparative.
    assert known(before(got).dividends).value == 220 - 110
    assert parts(before(got).dividends) == [
        (DIVIDENDS, Q2_26.accn, *to_date(2025, 2), 220),
        (DIVIDENDS, Q1_26.accn, *to_date(2025, 1), 110),
    ]
    # 2025's third quarter's operating income: nine months less six.
    third = next(q for q in fig.quarters(company) if (q.start, q.end) == quarter(2025, 3))
    assert known(third.operating_income).value == 630 - 410
    assert parts(third.operating_income) == [
        ("OperatingIncomeLoss", Q3_25.accn, *to_date(2025, 3), 630),
        ("OperatingIncomeLoss", Q2_26.accn, *to_date(2025, 2), 410),
    ]


def test_a_10ks_fourth_quarter_is_the_year_less_nine_months_for_both_years() -> None:
    got = report(calendar_co(), K25)
    assert (got.form, got.fiscal_year) == ("10-K", 2025)
    now, then = got.quarter, before(got)
    assert (now.number, now.start, now.end, now.days) == (4, *quarter(2025, 4), 92)
    assert (then.number, then.start, then.end) == (4, *quarter(2024, 4))
    assert [known(f).value for f in (now.revenue, now.operating_income, now.dividends)] == [
        4200 - 3130,
        880 - 630,
        440 - 330,
    ]
    assert [known(f).value for f in (then.revenue, then.operating_income, then.dividends)] == [
        3800 - 2800,
        800 - 570,
        400 - 300,
    ]
    # The year from the 10-K, the nine months from the third quarter's 10-Q.
    assert parts(now.revenue) == [
        ("Revenues", K25.accn, *calendar_year(2025), 4200),
        ("Revenues", Q3_25.accn, *to_date(2025, 3), 3130),
    ]
    assert parts(then.revenue) == [
        ("Revenues", K25.accn, *calendar_year(2024), 3800),
        ("Revenues", Q3_25.accn, *to_date(2024, 3), 2800),
    ]


def test_a_10ks_own_nine_months_come_first_where_it_gives_them() -> None:
    got = report(calendar_co(("Revenues", K25, to_date(2025, 3), 3135)), K25)
    assert known(got.quarter.revenue).value == 4200 - 3135
    assert {s.accession for s in known(got.quarter.revenue).sources} == {K25.accn}


def test_a_53_week_years_fourth_quarter_runs_14_weeks() -> None:
    company = facts_of(WEEK_ROWS)
    got = report(company, W_K25)
    now, then = got.quarter, before(got)
    # Fourteen weeks to Saturday 3 January 2026, beside thirteen to Saturday 28 December 2024.
    assert (now.number, now.start, now.end, now.days) == (4, date(2025, 9, 28), W_FY25[1], 98)
    assert (then.number, then.start, then.end, then.days) == (4, date(2024, 9, 29), W_FY24[1], 91)
    assert (known(now.revenue).value, known(then.revenue).value) == (1200 - 870, 1000 - 750)
    assert (known(now.operating_income).value, known(then.operating_income).value) == (
        240 - 174,
        200 - 150,
    )
    assert parts(now.revenue) == [
        ("Revenues", W_K25.accn, *W_FY25, 1200),
        ("Revenues", W_Q3_25.accn, W_FY25[0], date(2025, 9, 27), 870),
    ]
    assert (known(now.revenue).start, known(now.revenue).end) == (now.start, now.end)
    # The third quarter, framed by its own three months: no second quarter's 10-Q is there.
    (third,) = (q for q in fig.quarters(company) if q.end == date(2025, 9, 27))
    assert (third.number, third.start, third.days) == (3, date(2025, 6, 29), 91)
    assert known(third.revenue).value == 300
    # With no 10-Q after the year, the 10-K is the latest report.
    assert fig.latest_report_quarters(company) == got


def test_an_amendment_replaces_the_original_for_its_period() -> None:
    company = calendar_co()
    first = next(q for q in fig.quarters(company) if (q.start, q.end) == quarter(2026, 1))
    assert parts(first.revenue) == [("Revenues", Q1_26A.accn, *quarter(2026, 1), 1120)]
    assert known(first.revenue).sources[0].form == "10-Q/A"
    # The amendment gives no operating income: the original's stands.
    assert parts(first.operating_income) == [
        ("OperatingIncomeLoss", Q1_26.accn, *quarter(2026, 1), 230)
    ]
    amended = report(company, Q1_26A)
    assert (amended.form, known(amended.quarter.revenue).value) == ("10-Q/A", 1120)
    assert parts(before(amended).revenue) == [("Revenues", Q1_26A.accn, *quarter(2025, 1), 1000)]
    # The original report, asked for itself, keeps its own value.
    assert known(report(company, Q1_26).quarter.revenue).value == 1100


def test_a_report_dated_a_day_apart_from_a_later_filing_keeps_its_quarter() -> None:
    # A 10-Q/A of 2026's second quarter, filed after it, dates the quarter's end a day early.
    q2_26a = Report("0000000011-26-000005", "10-Q/A", date(2026, 9, 15), 2026)
    company = calendar_co(("Revenues", q2_26a, (date(2026, 4, 1), date(2026, 6, 29)), 1155))
    latest = fig.latest_report_quarters(company)
    assert latest is not None
    assert latest.accession == Q2_26.accn
    assert parts(latest.quarter.revenue) == [("Revenues", Q2_26.accn, *quarter(2026, 2), 1150)]
    assert parts(before(latest).revenue) == [("Revenues", Q2_26.accn, *quarter(2025, 2), 1040)]
    # The quarter is named by its latest filed value, the amendment's; each report gives its own.
    amended = report(company, q2_26a)
    assert (amended.quarter.start, amended.quarter.end) == (date(2026, 4, 1), date(2026, 6, 29))
    assert known(amended.quarter.revenue).value == 1155
    assert known(report(company, Q2_26).quarter.revenue).value == 1150


def test_a_revenue_tag_changed_between_the_two_years_compared() -> None:
    # Each period takes the first tag that gives it: the 2018 tag now, SalesRevenueNet a year ago.
    got = report(facts_of(TAG_ROWS), T_Q2_25)
    assert parts(got.quarter.revenue) == [(RFC, T_Q2_25.accn, *quarter(2025, 2), 560)]
    assert parts(before(got).revenue) == [
        ("SalesRevenueNet", T_Q2_24.accn, *quarter(2024, 2), 500)
    ]
    # Without the three months, the half year (2018 tag) less the first quarter (SalesRevenueNet)
    # is under no one way: unknown.
    alone = (RFC, T_Q2_25, quarter(2025, 2), 560)
    got = report(facts_of(r for r in TAG_ROWS if r != alone), T_Q2_25)
    assert got.quarter.revenue == Unknown(
        reason="NOT_FOR_PERIOD", tried=fig._tags((fig.REVENUE,))
    )


def test_a_difference_needs_the_same_tags_in_both_years_to_date() -> None:
    k24 = Report("0000000014-25-000001", "10-K", date(2025, 2, 14), 2024)
    q1 = Report("0000000014-25-000002", "10-Q", date(2025, 5, 1), 2025)
    q2 = Report("0000000014-25-000003", "10-Q", date(2025, 8, 1), 2025)
    rows: list[Row] = [
        ("SalesRevenueGoodsNet", k24, calendar_year(2024), 2000),
        ("SalesRevenueGoodsNet", q1, quarter(2025, 1), 290),
        ("SalesRevenueGoodsNet", q2, to_date(2025, 2), 600),
        ("SalesRevenueServicesNet", q2, to_date(2025, 2), 100),
    ]
    first, second = fig.quarters(facts_of(rows))
    assert known(first.revenue).value == 290
    # Goods and services to June, goods alone to March: their difference is no quarter's revenue.
    assert second.revenue == Unknown(reason="NOT_FOR_PERIOD", tried=fig._tags((fig.REVENUE,)))


def test_a_quarter_a_year_before_that_no_filing_frames() -> None:
    # Without its three months, 2024's second quarter has only a half year, and no first quarter
    # to take from it.
    alone = ("SalesRevenueNet", T_Q2_24, quarter(2024, 2), 500)
    got = report(facts_of(r for r in TAG_ROWS if r != alone), T_Q2_25)
    assert known(got.quarter.revenue).value == 560
    assert got.year_before is None


def test_a_report_with_no_values_or_no_quarter_to_frame_has_none() -> None:
    assert fig.report_quarters(calendar_co(), "0000000011-26-000099") is None
    # A 10-K with no nine months to date: no fourth quarter.
    year_only = facts_of(r for r in WEEK_ROWS if r[1] == W_K25)
    assert fig.report_quarters(year_only, W_K25.accn) is None
    assert fig.latest_report_quarters(year_only) is None


def test_quarters_are_those_of_the_fiscal_years_the_10ks_report() -> None:
    q1_23 = Report("0000000011-23-000002", "10-Q", date(2023, 5, 1), 2023)
    rows = [
        *CALENDAR_ROWS,
        # A quarter of a year no 10-K reports, and a 10-Q's twelve months: neither frames one.
        ("Revenues", q1_23, quarter(2023, 1), 800),
        ("Revenues", Q2_26, (date(2025, 7, 1), date(2026, 6, 30)), 4380),
    ]
    got = fig.quarters(facts_of(rows))
    assert [(q.number, q.start, q.end, known(q.revenue).value) for q in got] == [
        (1, *quarter(2024, 1), 900),
        (2, *quarter(2024, 2), 940),
        (3, *quarter(2024, 3), 960),
        (4, *quarter(2024, 4), 3800 - 2800),
        (1, *quarter(2025, 1), 1000),
        (2, *quarter(2025, 2), 1040),
        (3, *quarter(2025, 3), 1080),
        (4, *quarter(2025, 4), 4200 - 3130),
        (1, *quarter(2026, 1), 1120),
        (2, *quarter(2026, 2), 1150),
    ]


# --- candidates-additions t02: dividends paid -----------------------------------------------------


def test_twelve_months_of_dividends_and_the_twelve_before() -> None:
    got = fig.figures(calendar_co())
    paid = got.dividends
    # 2025's 440, plus 240 to June 2026, less 220 to June 2025.
    assert isinstance(paid, Known)
    assert paid.value == 440 + 240 - 220
    assert (paid.start, paid.end) == (date(2025, 7, 1), date(2026, 6, 30))
    assert parts(paid) == [
        (DIVIDENDS, K25.accn, *calendar_year(2025), 440),
        (DIVIDENDS, Q2_26.accn, *to_date(2026, 2), 240),
        (DIVIDENDS, Q2_26.accn, *to_date(2025, 2), 220),
    ]
    # The same twelve months as the trailing net income.
    assert (paid.start, paid.end) == (
        known(got.trailing_net_income).start,
        known(got.trailing_net_income).end,
    )
    # A year earlier: 2024's 400, plus 220 to June 2025, less 200 to June 2024.
    earlier = got.dividends_before
    assert isinstance(earlier, Known)
    assert earlier.value == 400 + 220 - 200
    assert (earlier.start, earlier.end) == (date(2024, 7, 1), date(2025, 6, 30))
    assert parts(earlier) == [
        (DIVIDENDS, K25.accn, *calendar_year(2024), 400),
        (DIVIDENDS, Q2_26.accn, *to_date(2025, 2), 220),
        (DIVIDENDS, Q2_25.accn, *to_date(2024, 2), 200),
    ]
    # The latest quarter, the report's that ends the twelve months, and the same a year before.
    latest = fig.latest_report_quarters(calendar_co())
    assert latest == report(calendar_co(), Q2_26)
    assert (known(latest.quarter.dividends).value, known(before(latest).dividends).value) == (
        120,
        110,
    )


def test_the_twelve_months_are_dated_by_the_10q_whichever_figure_is_read() -> None:
    # Q2_26 dates its dividends' half year to June 2025 a day early, its other figures' not: the
    # dividends span the twelve months the 10-Q dates — the trailing net income's — as a reading of
    # none paid would.
    early = (DIVIDENDS, Q2_26, (date(2025, 1, 1), date(2025, 6, 29)), 220)
    got = fig.figures(calendar_co(early, without=[(DIVIDENDS, Q2_26, to_date(2025, 2))]))
    paid = known(got.dividends)
    assert paid.value == 440 + 240 - 220
    assert (paid.start, paid.end) == (date(2025, 7, 1), date(2026, 6, 30))
    assert (paid.start, paid.end) == (
        known(got.trailing_net_income).start,
        known(got.trailing_net_income).end,
    )
    assert parts(paid)[2] == (DIVIDENDS, Q2_26.accn, date(2025, 1, 1), date(2025, 6, 29), 220)
    # And the twelve before end where they begin, taking that half year as their own year to date.
    earlier = known(got.dividends_before)
    assert (earlier.value, earlier.start, earlier.end) == (
        400 + 220 - 200,
        date(2024, 7, 1),
        date(2025, 6, 30),
    )


def test_a_special_dividend_lifts_the_twelve_months_well_above_the_twelve_before() -> None:
    got = fig.figures(calendar_co(SPECIAL))
    # 500 more in 2025's fourth quarter: 940 + 240 - 220 against 400 + 220 - 200.
    now, earlier = known(got.dividends), known(got.dividends_before)
    assert (now.value, earlier.value) == (960, 420)
    assert now.value > 1.5 * earlier.value
    (fourth,) = (q for q in fig.quarters(calendar_co(SPECIAL)) if q.end == date(2025, 12, 31))
    assert known(fourth.dividends).value == 940 - 330


def test_a_cut_shows_in_the_latest_quarter_against_the_same_quarter_a_year_before() -> None:
    got = fig.figures(calendar_co(CUT))
    latest = fig.latest_report_quarters(calendar_co(CUT))
    assert latest is not None
    # 160 to June less 120 to March: 40, against 220 - 110 a year before.
    now, then = known(latest.quarter.dividends).value, known(before(latest).dividends).value
    assert (now, then) == (40, 110)
    assert now < 0.5 * then
    assert known(got.dividends).value == 440 + 160 - 220


def no_dividend_rows() -> list[Row]:
    return [r for r in CALENDAR_ROWS if r[0] != DIVIDENDS]


def test_a_company_with_no_dividend_tag_pays_none() -> None:
    # With a 10-Q after the year: the twelve months to June 2026, cited to that 10-Q.
    got = fig.figures(facts_of(no_dividend_rows()))
    assert got.dividends == NoDividend(
        start=date(2025, 7, 1),
        end=date(2026, 6, 30),
        accession=Q2_26.accn,
        form="10-Q",
        filed=Q2_26.filed,
    )
    assert got.dividends.value == 0.0
    # The twelve before, to June 2025: Q2_26's comparative column is the latest filed for them.
    assert got.dividends_before == NoDividend(
        start=date(2024, 7, 1),
        end=date(2025, 6, 30),
        accession=Q2_26.accn,
        form="10-Q",
        filed=Q2_26.filed,
    )
    # With none: the last fiscal year, cited to its 10-K, and the year before it.
    week = fig.figures(facts_of(WEEK_ROWS))
    assert week.dividends == NoDividend(
        start=W_FY25[0], end=W_FY25[1], accession=W_K25.accn, form="10-K", filed=W_K25.filed
    )
    assert week.dividends_before == NoDividend(
        start=W_FY24[0], end=W_FY24[1], accession=W_K25.accn, form="10-K", filed=W_K25.filed
    )


ZEROED = [(t, r, s, 0.0 if t == DIVIDENDS else v) for t, r, s, v in CALENDAR_ROWS]


def test_twelve_months_of_dividends_paid_as_zero_are_none_paid() -> None:
    got = fig.figures(facts_of(ZEROED))
    # Every part of the twelve months zero, as the cash-flow statements give them.
    assert got.dividends == NoDividend(
        start=date(2025, 7, 1),
        end=date(2026, 6, 30),
        accession=Q2_26.accn,
        form="10-Q",
        filed=Q2_26.filed,
        zeros=(
            Source(
                concept=f"us-gaap:{DIVIDENDS}",
                value=0,
                accession=K25.accn,
                form="10-K",
                filed=K25.filed,
                start=date(2025, 1, 1),
                end=date(2025, 12, 31),
            ),
            Source(
                concept=f"us-gaap:{DIVIDENDS}",
                value=0,
                accession=Q2_26.accn,
                form="10-Q",
                filed=Q2_26.filed,
                start=date(2026, 1, 1),
                end=date(2026, 6, 30),
            ),
            Source(
                concept=f"us-gaap:{DIVIDENDS}",
                value=0,
                accession=Q2_26.accn,
                form="10-Q",
                filed=Q2_26.filed,
                start=date(2025, 1, 1),
                end=date(2025, 6, 30),
            ),
        ),
    )
    # A whole reading of zero stands though dividends declared say otherwise: it is the payments.
    declared = [*ZEROED, ("DividendsCommonStock", K25, calendar_year(2025), 300)]
    assert fig.figures(facts_of(declared)).dividends == got.dividends


def test_zeros_beside_a_period_not_given_are_none_paid_by_the_rule() -> None:
    gap = (DIVIDENDS, Q2_26, to_date(2026, 2), 0.0)
    got = fig.figures(facts_of(r for r in ZEROED if r != gap))
    assert isinstance(got.dividends, NoDividend)
    # Every zero over 2025 and 2026 to June, each the latest filed for its period.
    assert [(s.start, s.end, s.accession, s.value) for s in got.dividends.zeros] == [
        (*to_date(2025, 1), Q1_26.accn, 0),
        (*to_date(2025, 2), Q2_26.accn, 0),
        (*to_date(2025, 3), Q3_25.accn, 0),
        (*calendar_year(2025), K25.accn, 0),
        (*to_date(2026, 1), Q1_26.accn, 0),
    ]


def test_a_first_dividend_within_the_last_twelve_months() -> None:
    # Calendar Co starts paying 100 a quarter in the third quarter of 2025; each 10-Q of 2026 gives
    # its year-ago column as zero, and none of 2024 gives any.
    first: list[Row] = [
        (DIVIDENDS, Q3_25, to_date(2025, 3), 100),
        (DIVIDENDS, K25, calendar_year(2025), 200),
        (DIVIDENDS, Q1_26, to_date(2026, 1), 100),
        (DIVIDENDS, Q1_26, to_date(2025, 1), 0),
        (DIVIDENDS, Q2_26, to_date(2026, 2), 200),
        (DIVIDENDS, Q2_26, to_date(2025, 2), 0),
    ]
    got = fig.figures(
        calendar_co(*first, without=[r for r in CALENDAR_ROWS if r[0] == DIVIDENDS])
    )
    # 2025's 200, plus 200 to June 2026, less none to June 2025.
    assert known(got.dividends).value == 200 + 200 - 0
    # The twelve months to June 2025 read only the zero of their own half year: what was paid
    # after them is not theirs.
    assert got.dividends_before == NoDividend(
        start=date(2024, 7, 1),
        end=date(2025, 6, 30),
        accession=Q2_26.accn,
        form="10-Q",
        filed=Q2_26.filed,
        zeros=(
            Source(
                concept=f"us-gaap:{DIVIDENDS}",
                value=0,
                accession=Q1_26.accn,
                form="10-Q",
                filed=Q1_26.filed,
                start=date(2025, 1, 1),
                end=date(2025, 3, 31),
            ),
            Source(
                concept=f"us-gaap:{DIVIDENDS}",
                value=0,
                accession=Q2_26.accn,
                form="10-Q",
                filed=Q2_26.filed,
                start=date(2025, 1, 1),
                end=date(2025, 6, 30),
            ),
        ),
    )


def test_a_dividend_tag_missing_for_a_needed_period_is_unknown() -> None:
    # Neither 10-Q gives the half year to June 2025: the twelve months, and the twelve before, lack
    # a part, while the tag is reported for other periods.
    got = fig.figures(
        calendar_co(
            without=[(DIVIDENDS, Q2_25, to_date(2025, 2)), (DIVIDENDS, Q2_26, to_date(2025, 2))]
        )
    )
    unknown = Unknown(reason="NOT_FOR_PERIOD", tried=fig._tags((fig.DIVIDENDS_PAID,)))
    assert (got.dividends, got.dividends_before) == (unknown, unknown)
    assert not hasattr(got.dividends, "value")


def test_two_values_for_one_period_leave_the_dividend_unknown() -> None:
    twice = [*CALENDAR_ROWS, (DIVIDENDS, K25, calendar_year(2025), 450)]
    got = fig.figures(facts_of(twice))
    assert got.dividends == Unknown(
        reason="NOT_FOR_PERIOD", tried=fig._tags((fig.DIVIDENDS_PAID,))
    )


@pytest.mark.parametrize(
    ("declared", "none_paid"),
    [
        # Dividends declared, as a statement of equity gives them, under no tag the recipe reads.
        (150, False),
        (0, True),
    ],
)
def test_a_dividend_declared_is_not_read_as_none_paid(declared: float, none_paid: bool) -> None:
    rows = [*WEEK_ROWS, ("DividendsCommonStock", W_K25, W_FY25, declared)]
    paid = fig.figures(facts_of(rows)).dividends
    if none_paid:
        assert isinstance(paid, NoDividend)
        assert [s.concept for s in paid.zeros] == ["us-gaap:DividendsCommonStock"]
    else:
        assert paid == Unknown(reason="NO_TAG", tried=fig._tags((fig.DIVIDENDS_PAID,)))


def test_with_no_10q_after_the_year_the_years_dividends_stand() -> None:
    rows = [
        *WEEK_ROWS,
        ("PaymentsOfDividends", W_K25, W_FY25, 200),
        ("PaymentsOfDividends", W_K25, W_FY24, 180),
    ]
    got = fig.figures(facts_of(rows))
    # The second tag, where the common holders' alone is not given.
    assert parts(got.dividends) == [("PaymentsOfDividends", W_K25.accn, *W_FY25, 200)]
    assert (known(got.dividends).start, known(got.dividends).end) == W_FY25
    assert parts(got.dividends_before) == [("PaymentsOfDividends", W_K25.accn, *W_FY24, 180)]


def test_with_no_year_ago_column_the_twelve_months_before_are_unknown() -> None:
    rows: list[Row] = [
        ("Revenues", K25, calendar_year(2025), 4200),
        ("Revenues", K25, calendar_year(2024), 3800),
        ("NetIncomeLoss", Q2_26, to_date(2026, 2), 170),
    ]
    got = fig.figures(facts_of(rows))
    # To June 2026, a year back from its end where no 10-Q dates it.
    assert got.dividends == NoDividend(
        start=date(2025, 7, 1),
        end=date(2026, 6, 30),
        accession=Q2_26.accn,
        form="10-Q",
        filed=Q2_26.filed,
    )
    assert got.dividends_before == Unknown(
        reason="NO_TAG", tried=fig._tags((fig.DIVIDENDS_PAID,))
    )


@pytest.mark.parametrize(
    "years",
    [
        # One fiscal year: none before it.
        [2025],
        # Two, not one after the other.
        [2022, 2025],
    ],
)
def test_no_twelve_months_before_without_the_fiscal_year_before(years: list[int]) -> None:
    rows: list[Row] = [
        (
            "Revenues",
            Report(f"0000000011-{(y + 1) % 100}-000001", "10-K", date(y + 1, 2, 13), y),
            calendar_year(y),
            10,
        )
        for y in years
    ]
    got = fig.figures(facts_of(rows))
    assert isinstance(got.dividends, NoDividend)
    assert got.dividends_before == Unknown(
        reason="NO_TAG", tried=fig._tags((fig.DIVIDENDS_PAID,))
    )


def test_a_value_over_a_span_with_no_first_day_is_refused() -> None:
    # Every value the book indexes over a span has one; a lookup that finds none is a mistake, said
    # as a ValueError the selection names the company for, not an assertion.
    with pytest.raises(ValueError, match="a value at one date"):
        fig._start(_fact(FY[1], 1))


def test_the_dividend_tags_are_read_from_the_bulk_file() -> None:
    assert fig.DIVIDEND_LIKE == tuple(
        f"us-gaap:{name}"
        for name in (
            "PaymentsOfDividendsCommonStock",
            "PaymentsOfDividends",
            "PaymentsOfOrdinaryDividends",
            "DividendsCommonStock",
            "DividendsCommonStockCash",
        )
    )
    assert set(fig.DIVIDEND_LIKE) <= fig.CONCEPTS
