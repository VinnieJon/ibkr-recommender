"""A company's figures from its XBRL facts (candidates t06; PRD AC-03, AC-04; sad.md §8;
research.md §2).

What the checks need, each typed and each with the filing it came from:

- **an annual series by fiscal year** — revenue, operating income, net income, depreciation and
  amortisation, cash from operations, capital spending — from 10-K and 10-K/A values over about a
  year (350 to 380 days: a 52- or 53-week year is 364 or 371);
- **values at each fiscal year's end** — equity, debt, cash — from the same filings' balance sheets,
  and the shares outstanding on the cover of that year's 10-K;
- **the year's weighted average share count**, which later 10-Ks restate for a split, so that one
  year compares with another where the cover counts cannot (t07's dilution);
- **the trailing twelve months** of net income and of free cash flow (PRD AC-04);
- **the latest share count filed**, for the market value.

Rules that hold for every figure:

- **The latest filed value for the period**, restatements included: this is a list for today, not a
  test of the past (sad.md §8). One filing that gives two different values for one period and tag
  gives neither: which is right cannot be told.
- **Tags in a documented order** (the tuples below, from research.md §2's table and a count over the
  whole ``companyfacts.zip`` of 2026-10-24, in t06's findings). The order is tried *per period*: a
  company that moved from ``SalesRevenueNet`` to ``RevenueFromContract…`` in 2018 keeps its older
  years. A :class:`Way` may add several tags — debt is the sum of its parts — and names which must
  be there for it to count.
- **Unknown, never zero.** A figure no tag gives is :class:`Unknown`, saying whether the company has
  no such tag at all (``NO_TAG``) or none for that period (``NOT_FOR_PERIOD``). It is never read as
  0 (AC-03) — with one exception, below.
- **No debt reported** (the owner, 2026-10-24, tracker C1: "Без боргу, якщо немає й відсотків" —
  no debt, if there is no interest either). A year's debt that no way gives is
  :class:`NoDebtReported`, taken as nothing, when both hold:

  - its end has no value other than zero under any tag of :data:`DEBT_LIKE` — the debt tags, finance
    leases, the instruments the ways do not add, a debt instrument's own disclosures;
  - the year has no interest expense other than zero under any tag of :data:`INTEREST_EXPENSE`.

  A balance sheet is needed to say so: it cites the latest 10-K that gave one at the year's end. A
  debt tag with no interest, or interest with no debt tag, leaves the debt :class:`Unknown`.
- **Every known figure carries its sources** — concept, accession, form, filed date and period of
  each value it is made of — and the span it covers itself.
- Only US dollars, and shares for the counts; a value filed before its own period ended is not one.

**Fiscal years.** A fiscal year is a period of about a year that one of the six annual figures was
reported for. Two such periods ending within 14 days of each other are one year — a filer's 31
December against 1 January of a 52-week calendar — named by the period of the latest filed of them.
A company that changes its fiscal year end has two overlapping years at the change. ``years`` is
oldest first; a year with none of the six annual figures known is not one.

**Trailing twelve months** are the last fiscal year, plus the latest 10-Q's year to date, less the
same span a year before — all three under one way of the figure. With no 10-Q after the last fiscal
year, or one that lacks a part, the last fiscal year stands, and the figure's own span says so.
Free cash flow is cash from operations less capital spending, both over the same months.

**Dividends paid** (candidates-additions PRD AC-01 – AC-03): the cash a company paid its common
holders, from the cash-flow statement — :data:`DIVIDENDS_PAID`, annual in a 10-K and a year to date
in a 10-Q. Over the trailing twelve months, made as above and ending where they end; and over the
twelve months before them, the same made a year earlier, for the one-off mark. The twelve months
are dated by the 10-Qs — from the day after the year to date a year before ends, as they date it,
to the end of the latest — so every reading of them, paid or none, spans the same days, and a
filing that dates the dividends a day apart from its other figures moves nothing. Two differences
from the other trailing figures: with a 10-Q after the last fiscal year that lacks a part, the
dividend is never the last fiscal year's — a period is missing (AC-02); and with no 10-Q dating the
year to date a year before, the twelve months before cannot be made.

**No dividend** is the second reading of an absence (sad.md §8). Twelve months whose every part
the cash-flow statements give as zero are :class:`NoDividend`, citing those zeros. Where no way
gives every part, they are :class:`NoDividend`, taken as none, when no value other than zero is
reported under any tag of :data:`DIVIDEND_LIKE` for a period ending from the fiscal year's first day
to the twelve months' last — no dividend tag there at all, or each one zero; what was paid after
them is not theirs. A value other than zero for one of those periods while another one needed is
missing, or one filing giving two values for a period, leaves the dividend :class:`Unknown`. Either
way it cites the report that ends the twelve months.

**Fiscal quarters** (PRD AC-06, AC-09), each standing alone, for revenue, operating income and
dividends paid, and each a :class:`Known` with its own span — so a 14-week quarter shows 98 days
beside a 13-week one's 91 — and the sources of every value it is made of:

- a quarter's three months as a 10-Q gives them;
- else the difference of two years to date of the same fiscal year — six months less three, nine
  less six — both under one way;
- the fourth quarter, always, as the 10-K's year less the nine months to date of the same year
  (the third quarter's 10-Q's, or the 10-K's own where it gives them).

A fiscal year's quarters are framed by its 10-Qs' periods — the ends of its years to date, and of
the three months they give — and the fourth runs from the nine months' end to the year's. A quarter
is named by its latest filed value, and found by every end its values carry: a later filing may date
it a day apart.

**A report's quarter and the same quarter a year before** (:func:`report_quarters`): the quarter
ending where the report's own latest value ends, within INTERIM_SLACK. Every value of both is the
one the report itself gives for its period, when it gives one — its comparative column for the
quarter a year before — and else the latest filed for that period. A 10-Q's comparison is then like
for like, restated as the report restates it. :func:`latest_report_quarters` gives them for the
report that ends the trailing twelve months, apart from :func:`figures`, so that the universe is not
framed for the rows alone.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.sec.bulk_facts import ACCESSION, CompanyFacts, Fact

USD: Final = "USD"
SHARES: Final = "shares"
# A fiscal year's span in days: a 52- or 53-week year is 364 or 371, a calendar one 364 or 365.
ANNUAL_DAYS: Final = (350, 380)
# Two annual periods ending this close are one fiscal year.
SAME_YEAR: Final = timedelta(days=14)
# A balance sheet dated this close to a fiscal year's end is that year's.
BALANCE_SHEET_SLACK: Final = timedelta(days=7)
# A 10-Q's year to date starts the day after the last fiscal year, give or take a 52-week calendar.
INTERIM_SLACK: Final = timedelta(days=14)
# A fiscal year's own 10-K is filed within this of its end; a later one only repeats it.
OWN_REPORT: Final = timedelta(days=300)
# A quarter's span in days, both ends counted: 13 weeks are 91, 14 weeks 98, a calendar quarter 90
# to 92. A year to date of n quarters spans n times as much.
QUARTER_DAYS: Final = (84, 98)
# The same quarter a year before ends about this long before; a 52- or 53-week year moves it by
# days, which SAME_YEAR allows.
A_YEAR: Final = timedelta(days=365)
_DAY: Final = timedelta(days=1)

_TEN_K: Final = frozenset({"10-K", "10-K/A"})
_TEN_Q: Final = frozenset({"10-Q", "10-Q/A"})
_REPORTS: Final = _TEN_K | _TEN_Q


@dataclass(frozen=True)
class Way:
    """One way the filings can give a figure: the sum of every tag in ``anchor`` — all of which must
    be reported for the period — and of each tag in ``extra`` that is. With no anchor, at least one
    extra must be reported."""

    anchor: tuple[str, ...]
    extra: tuple[str, ...] = ()

    @property
    def tags(self) -> tuple[str, ...]:
        return self.anchor + self.extra


Recipe = tuple[Way, ...]


def _gaap(name: str) -> str:
    return f"us-gaap:{name}"


def _one(name: str) -> Way:
    return Way((_gaap(name),))


# --- the tags, in the order they are tried --------------------------------------------------------

REVENUE: Final[Recipe] = (
    _one("Revenues"),
    _one("RevenueFromContractWithCustomerExcludingAssessedTax"),
    _one("RevenueFromContractWithCustomerIncludingAssessedTax"),
    # Retired in 2018 for the two above; older years still carry it.
    _one("SalesRevenueNet"),
    Way((), (_gaap("SalesRevenueGoodsNet"), _gaap("SalesRevenueServicesNet"))),
)
_PRETAX = _gaap(
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
)
OPERATING_INCOME: Final[Recipe] = (
    _one("OperatingIncomeLoss"),
    # Earnings before interest and tax, where a company shows no operating line (research.md §2).
    Way((_PRETAX, _gaap("InterestExpense"))),
    Way((_PRETAX, _gaap("InterestExpenseNonoperating"))),
)
NET_INCOME: Final[Recipe] = (
    _one("NetIncomeLoss"),
    # Including the minority's share: only where the parent's alone is not given.
    _one("ProfitLoss"),
    _one("NetIncomeLossAvailableToCommonStockholdersBasic"),
)
DEPRECIATION: Final[Recipe] = (
    _one("DepreciationDepletionAndAmortization"),
    _one("DepreciationAndAmortization"),
    _one("DepreciationAmortizationAndAccretionNet"),
    Way((_gaap("Depreciation"),), (_gaap("AmortizationOfIntangibleAssets"),)),
)
OPERATING_CASH: Final[Recipe] = (
    _one("NetCashProvidedByUsedInOperatingActivities"),
    _one("NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
)
CAPITAL_SPENDING: Final[Recipe] = (
    _one("PaymentsToAcquirePropertyPlantAndEquipment"),
    _one("PaymentsToAcquireProductiveAssets"),
    _one("PaymentsToAcquireOtherPropertyPlantAndEquipment"),
    _one("PaymentsForCapitalImprovements"),
    _one("PaymentsToAcquireMachineryAndEquipment"),
    _one("PaymentsToAcquireOilAndGasPropertyAndEquipment"),
)
EQUITY: Final[Recipe] = (
    _one("StockholdersEquity"),
    _one("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
)
CASH: Final[Recipe] = (
    _one("CashAndCashEquivalentsAtCarryingValue"),
    _one("Cash"),
    # Restricted cash included: only where no other is given.
    _one("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
)
# Dividends paid, from the cash-flow statement (candidates-additions PRD AC-01).
DIVIDENDS_PAID: Final[Recipe] = (
    _one("PaymentsOfDividendsCommonStock"),
    # Preferred holders' and a subsidiary's minority's included: only where the common holders'
    # alone is not given.
    _one("PaymentsOfDividends"),
)
# What shows a dividend to common holders besides the payments the recipe reads: the same payments
# under the taxonomy's other name, and the dividends a company declares, from its statement of
# equity. Where the payments do not give the twelve months whole, a value other than zero under any
# of them leaves the dividend unknown, never "no" (AC-02), as DEBT_LIKE does for debt: a company
# paying under a tag the recipe does not read is not one that pays none.
_DIVIDEND_LIKE_BESIDES: Final = tuple(
    _gaap(name)
    for name in ("PaymentsOfOrdinaryDividends", "DividendsCommonStock", "DividendsCommonStockCash")
)

# Debt is the sum of its parts (sad.md §8): long-term debt with its current maturities, short-term
# borrowings and commercial paper. The taxonomy names the same money several ways, so the ways are
# ordered to add each part once: a total tag first, then its parts. ``DebtCurrent`` holds the
# current maturities, short-term borrowings and commercial paper together, so it is added only with
# a non-current tag and replaces those three. Leases are not debt here.
_LTD = _gaap("LongTermDebt")
_LTD_NONCURRENT = _gaap("LongTermDebtNoncurrent")
_LTD_CURRENT = _gaap("LongTermDebtCurrent")
_LEASES_NONCURRENT = _gaap("LongTermDebtAndCapitalLeaseObligations")
_LEASES_CURRENT = _gaap("LongTermDebtAndCapitalLeaseObligationsCurrent")
_LEASES_TOTAL = _gaap("LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")
_DEBT_CURRENT = _gaap("DebtCurrent")
_SHORT_TERM = (_gaap("ShortTermBorrowings"), _gaap("CommercialPaper"))
# Instruments some companies tag instead of any of the above: notes, convertibles, credit lines,
# loans, each by its current and non-current parts.
_INSTRUMENTS = tuple(
    _gaap(name)
    for name in (
        "LongTermNotesPayable",
        "NotesPayableCurrent",
        "ConvertibleDebtNoncurrent",
        "ConvertibleDebtCurrent",
        "ConvertibleLongTermNotesPayable",
        "ConvertibleNotesPayableCurrent",
        "LongTermLineOfCredit",
        "LinesOfCreditCurrent",
        "LongTermLoansPayable",
        "LoansPayableCurrent",
        "OtherLongTermDebtNoncurrent",
        "SecuredLongTermDebt",
    )
)
# The same instruments by their totals, where the parts are not given. Two of them may name the same
# notes — senior notes are notes — so this last way can count debt twice: it errs to more debt.
_INSTRUMENT_TOTALS = tuple(
    _gaap(name)
    for name in (
        "NotesPayable",
        "ConvertibleNotesPayable",
        "ConvertibleDebt",
        "SeniorNotes",
        "LineOfCredit",
        "LoansPayable",
        "UnsecuredLongTermDebt",
        "UnsecuredDebt",
        "OtherLongTermDebt",
    )
)
DEBT: Final[Recipe] = (
    _one("DebtLongtermAndShorttermCombinedAmount"),
    Way((_LTD,), _SHORT_TERM),
    Way((_LTD_NONCURRENT, _DEBT_CURRENT)),
    Way((_LTD_NONCURRENT,), (_LTD_CURRENT, *_SHORT_TERM)),
    Way((_LEASES_TOTAL,), _SHORT_TERM),
    Way((_LEASES_NONCURRENT, _DEBT_CURRENT)),
    Way((_LEASES_NONCURRENT,), (_LEASES_CURRENT, *_SHORT_TERM)),
    Way((_DEBT_CURRENT,)),
    Way((_LTD_CURRENT,), _SHORT_TERM),
    Way((_LEASES_CURRENT,), _SHORT_TERM),
    Way((), _SHORT_TERM),
    # Debt with finance leases in one total: only where nothing above is given.
    _one("DebtAndCapitalLeaseObligations"),
    Way((), _INSTRUMENTS),
    Way((), _INSTRUMENT_TOTALS),
)

# What shows debt of some kind at a year's end (the owner's rule above): every tag the ways read
# (DEBT_LIKE, below), and these. Chosen from the tags that the members whose debt no way gives
# report at their latest year end, in the companyfacts.zip of 2026-10-24 (t07's findings): finance
# leases, which debt here leaves out, but which are owed as debt is; instruments the ways do not
# add; a debt instrument's carrying, face and fair values, its discount and its maturities. Not: the
# debt securities a company holds, notes and loans it is owed, a credit line's capacity, letters of
# credit, the costs of a credit line not drawn.
_DEBT_LIKE_BESIDES: Final = tuple(
    _gaap(name)
    for name in (
        "FinanceLeaseLiability",
        "FinanceLeaseLiabilityCurrent",
        "FinanceLeaseLiabilityNoncurrent",
        "CapitalLeaseObligations",
        "CapitalLeaseObligationsCurrent",
        "CapitalLeaseObligationsNoncurrent",
        "SeniorLongTermNotes",
        "SeniorNotesCurrent",
        "SeniorNotesNoncurrent",
        "SecuredDebt",
        "SecuredDebtCurrent",
        "UnsecuredDebtCurrent",
        "SubordinatedDebt",
        "SubordinatedLongTermDebt",
        "ConvertibleSubordinatedDebt",
        "ConvertibleSubordinatedDebtNoncurrent",
        "LoansPayableToBank",
        "LoansPayableToBankCurrent",
        "LoansPayableToBankNoncurrent",
        "LongTermLoansFromBank",
        "NotesPayableToBankCurrent",
        "NotesPayableToBankNoncurrent",
        "OtherNotesPayable",
        "OtherNotesPayableCurrent",
        "OtherLongTermNotesPayable",
        "NotesPayableRelatedPartiesClassifiedCurrent",
        "NotesPayableRelatedPartiesNoncurrent",
        "NotesAndLoansPayable",
        "NotesAndLoansPayableCurrent",
        "LongTermNotesAndLoans",
        "OtherLoansPayableCurrent",
        "OtherLongTermDebtCurrent",
        "OtherShortTermBorrowings",
        "ShortTermBankLoansAndNotesPayable",
        "BankOverdrafts",
        "BridgeLoan",
        "ConstructionLoan",
        "LongTermConstructionLoan",
        "LongTermConstructionLoanCurrent",
        "LineOfCreditFacilityAmountOutstanding",
        "LineOfCreditFacilityFairValueOfAmountOutstanding",
        "DebtInstrumentCarryingAmount",
        "DebtInstrumentFaceAmount",
        "DebtInstrumentFairValue",
        "LongTermDebtFairValue",
        "ConvertibleDebtFairValueDisclosures",
        "DebtInstrumentUnamortizedDiscount",
        "DebtInstrumentUnamortizedDiscountPremiumNet",
        "DebtInstrumentCollateralAmount",
        "DebtDefaultLongtermDebtAmount",
        "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
        "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo",
        "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree",
        "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour",
        "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive",
        "LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive",
    )
)
# Interest expense over a year: InterestExpense and the tags the members use for it instead, in the
# same file. Not the interest a company pays in cash (InterestPaidNet): Monster Beverage pays $5
# million of it and has no debt. Not the interest on finance leases, a part of lease cost; nor the
# net of interest income and expense.
INTEREST_EXPENSE: Final = tuple(
    _gaap(name)
    for name in (
        "InterestExpense",
        "InterestExpenseNonoperating",
        "InterestExpenseDebt",
        "InterestAndDebtExpense",
        "InterestExpenseOperating",
        "InterestExpenseOther",
        "InterestExpenseBorrowings",
        "InterestExpenseLongTermDebt",
        "InterestExpenseDebtExcludingAmortization",
        "InterestExpenseShortTermBorrowings",
        "InterestExpenseRelatedParty",
        "FinancingInterestExpense",
        "InterestCostsIncurred",
    )
)

# Shares outstanding as sec/shares.py reads them: the cover page's count, else the balance sheet's.
COVER_SHARES: Final = "dei:EntityCommonStockSharesOutstanding"
BALANCE_SHEET_SHARES: Final = _gaap("CommonStockSharesOutstanding")
# The year's weighted average count. Each 10-K restates its earlier years for a split, so the latest
# filed values compare across one, where a cover count jumps tenfold at a ten-for-one split.
WEIGHTED_SHARES: Final[Recipe] = (
    _one("WeightedAverageNumberOfSharesOutstandingBasic"),
    _one("WeightedAverageNumberOfShareOutstandingBasicAndDiluted"),
)
_COUNTS: Final = frozenset({COVER_SHARES, BALANCE_SHEET_SHARES})

_ANNUAL: Final = (
    REVENUE,
    OPERATING_INCOME,
    NET_INCOME,
    DEPRECIATION,
    OPERATING_CASH,
    CAPITAL_SPENDING,
)
_AT_YEAR_END: Final = (EQUITY, DEBT, CASH)


def _tags(recipes: Iterable[Recipe]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tag for recipe in recipes for way in recipe for tag in way.tags))


DEBT_LIKE: Final = _tags((DEBT,)) + _DEBT_LIKE_BESIDES
DIVIDEND_LIKE: Final = _tags((DIVIDENDS_PAID,)) + _DIVIDEND_LIKE_BESIDES
# The figures whose 10-Q periods frame a fiscal year's quarters.
_FRAME_TAGS: Final = _tags((REVENUE, OPERATING_INCOME, NET_INCOME, OPERATING_CASH, DIVIDENDS_PAID))

# Every concept the figures read: what the bulk reader is asked to keep (sec.bulk_facts.facts).
CONCEPTS: Final = frozenset(
    _tags(_ANNUAL + _AT_YEAR_END + (WEIGHTED_SHARES,))
    + DEBT_LIKE
    + INTEREST_EXPENSE
    + DIVIDEND_LIKE
    + tuple(_COUNTS)
)
# Counted in shares; every other concept in US dollars.
_IN_SHARES: Final = _COUNTS | frozenset(_tags((WEIGHTED_SHARES,)))


# --- the models -----------------------------------------------------------------------------------


class Source(BaseModel):
    """One value as one filing reported it."""

    model_config = ConfigDict(frozen=True)

    concept: str
    value: float
    accession: str = Field(pattern=ACCESSION)
    form: str
    filed: date
    # None for a value at one date: a balance sheet's, a cover page's.
    start: date | None
    end: date


class Known(BaseModel):
    """A figure the filings give: its value, the span it covers, and every value it is made of."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["KNOWN"] = "KNOWN"
    value: float
    start: date | None
    end: date
    sources: tuple[Source, ...] = Field(min_length=1)

    @property
    def filed(self) -> date:
        """When the newest of its values was filed."""
        return max(s.filed for s in self.sources)


UnknownReason = Literal["NO_TAG", "NOT_FOR_PERIOD"]


class Unknown(BaseModel):
    """A figure the filings do not give: never zero (PRD AC-03)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["UNKNOWN"] = "UNKNOWN"
    # NO_TAG: the company reports none of the tags at all; NOT_FOR_PERIOD: none for this period.
    reason: UnknownReason
    tried: tuple[str, ...]


Figure = Annotated[Known | Unknown, Field(discriminator="kind")]

# The marker a row carries where debt is taken as nothing (the owner, 2026-10-24).
NO_DEBT_REPORTED: Final = "no debt reported"


class NoDebtReported(BaseModel):
    """A year's debt taken as nothing, by the owner's rule of 2026-10-24 (tracker C1): its end has
    no debt-like value but zero, and the year no interest expense but zero (the module's rule). Its
    filing is the 10-K whose balance sheet shows none."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["NO_DEBT_REPORTED"] = "NO_DEBT_REPORTED"
    end: date
    accession: str = Field(pattern=ACCESSION)
    form: str
    filed: date
    # What the filings do say: a debt-like tag at the year's end, or interest expense over the
    # year, reported as zero. Empty when nothing is reported at all.
    zeros: tuple[Source, ...] = ()

    @property
    def value(self) -> float:
        return 0.0

    @property
    def marker(self) -> str:
        return NO_DEBT_REPORTED


Debt = Annotated[Known | Unknown | NoDebtReported, Field(discriminator="kind")]


class NoDividend(BaseModel):
    """Twelve months with no dividend paid (the module's rule; PRD AC-02): every part the cash-flow
    statements give as zero, or — no way giving every part — no value other than zero under any tag
    of :data:`DIVIDEND_LIKE` over the periods they are made of. Its filing is the report that ends
    the twelve months."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["NO_DIVIDEND"] = "NO_DIVIDEND"
    start: date
    end: date
    accession: str = Field(pattern=ACCESSION)
    form: str
    filed: date
    # What the filings do say: a dividend tag reported as zero. Empty when none is reported at all.
    zeros: tuple[Source, ...] = ()

    @property
    def value(self) -> float:
        return 0.0


# A Known of zero comes only from parts that are not all zero — paid in the fiscal year's first
# months and none since: none paid over the twelve months, by the sum, not by an absence.
Dividends = Annotated[Known | Unknown | NoDividend, Field(discriminator="kind")]


class FiscalQuarter(BaseModel):
    """One fiscal quarter, its figures standing alone (the module's rules): each a :class:`Known`
    over the quarter's own span, or :class:`Unknown`."""

    model_config = ConfigDict(frozen=True)

    # 1 to 4 within its fiscal year.
    number: int = Field(ge=1, le=4)
    start: date
    end: date
    revenue: Figure
    operating_income: Figure
    dividends: Figure

    @property
    def days(self) -> int:
        """Its length, both ends counted: 91 for 13 weeks, 98 for 14."""
        return (self.end - self.start).days + 1


class ReportQuarters(BaseModel):
    """The quarter a 10-Q or 10-K reports — a 10-K's the fourth — and the same quarter a year
    before, each value the one the report gives where it gives one (:func:`report_quarters`)."""

    model_config = ConfigDict(frozen=True)

    accession: str = Field(pattern=ACCESSION)
    form: str
    filed: date
    # The fiscal year as the report names it (its facts' ``fy``); None when it names none.
    fiscal_year: int | None
    quarter: FiscalQuarter
    # None when the filings frame no such quarter a year before.
    year_before: FiscalQuarter | None


class FiscalYear(BaseModel):
    """One fiscal year's figures: six over the year, four at its end, and the year's weighted
    average share count."""

    model_config = ConfigDict(frozen=True)

    start: date
    end: date
    revenue: Figure
    operating_income: Figure
    net_income: Figure
    depreciation: Figure
    operating_cash: Figure
    capital_spending: Figure
    equity: Figure
    # Unknown, or none reported, where no way gives it (the owner's rule, NoDebtReported).
    debt: Debt
    cash: Figure
    # The cover page's count on the year's own 10-K, as filed: a split, or a filer's slip, shows.
    shares: Figure
    # Restated for later splits (WEIGHTED_SHARES): the count to compare one year with another.
    weighted_shares: Figure


class Figures(BaseModel):
    """Everything the checks read of one company, and what its row adds (candidates-additions)."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=r"^\d{10}$")
    years: tuple[FiscalYear, ...]
    trailing_net_income: Figure
    trailing_free_cash_flow: Figure
    # The count of the report filed last, for the market value (PRD AC-04).
    shares: Figure
    # Dividends paid over the trailing twelve months, and over the twelve months before them
    # (candidates-additions PRD AC-01 – AC-03). The latest quarter's, which the cut mark compares,
    # come from latest_report_quarters: framing quarters is left to the companies shown.
    dividends: Dividends
    dividends_before: Dividends


def free_cash_flow(year: FiscalYear) -> Known | Unknown:
    """Cash from operations less capital spending over the year (PRD §8 T5)."""
    return _less(year.operating_cash, year.capital_spending)


# --- forming them ---------------------------------------------------------------------------------


def figures(company: CompanyFacts) -> Figures:
    """The company's figures, from its facts."""
    book = _Book(company)
    years = _years(book, _periods(book))
    net_income, cash_flow = _trailing(book, years)
    dividends, dividends_before = _dividends(book, years)
    return Figures(
        cik=company.cik,
        years=tuple(years),
        trailing_net_income=net_income,
        trailing_free_cash_flow=cash_flow,
        shares=_latest_shares(book, years),
        dividends=dividends,
        dividends_before=dividends_before,
    )


def quarters(company: CompanyFacts) -> tuple[FiscalQuarter, ...]:
    """Every fiscal quarter the company's filings frame, oldest first, each value the latest filed
    for its period."""
    book = _Book(company, quarters=True)
    return tuple(_quarter(book, frame, None) for frame in _frames(book, _periods(book)))


def report_quarters(company: CompanyFacts, accession: str) -> ReportQuarters | None:
    """The quarter the 10-Q or 10-K ``accession`` reports and the same quarter a year before, each
    value the one that report gives for its period where it gives one, else the latest filed.

    None when the facts hold no value of that report over a period — its figures not readable yet
    (PRD AC-12) — or the filings frame no quarter ending where it ends: a 10-K whose year has no
    nine months to date, say.
    """
    book = _Book(company, quarters=True)
    return _report(book, _frames(book, _periods(book)), accession)


def latest_report_quarters(company: CompanyFacts) -> ReportQuarters | None:
    """:func:`report_quarters` for the report that ends the trailing twelve months of
    :func:`figures`: the latest 10-Q after the last fiscal year, else the year's 10-K — its quarter's
    dividends against the same quarter's a year before are what the cut mark compares (PRD AC-03).
    None with no fiscal year, or a quarter the filings do not frame.

    Apart from :func:`figures`, which every company of the universe goes through: framing quarters
    there would add up to a fifth to its time, for the twenty or so rows that show them.
    """
    book = _Book(company, quarters=True)
    periods = _periods(book)
    years = _years(book, periods)
    if not years:
        return None
    dated = _latest_interim(book, years[-1])
    accession = _year_report(years[-1]).accession if dated is None else dated.accn
    return _report(book, _frames(book, periods), accession)


_Pick = Callable[[str], Fact | None]


class _Book:
    """A company's facts by tag, indexed for one lookup per period rather than a scan. What only
    quarters read is indexed for ``quarters`` alone: :func:`figures` goes through every company of
    the universe."""

    def __init__(self, company: CompanyFacts, *, quarters: bool = False) -> None:
        self.annual: dict[str, dict[date, list[Fact]]] = defaultdict(lambda: defaultdict(list))
        self.balance: dict[str, dict[date, list[Fact]]] = defaultdict(lambda: defaultdict(list))
        self.interim: dict[str, list[Fact]] = defaultdict(list)
        self.counts: dict[str, list[Fact]] = defaultdict(list)
        # Values over a span in a 10-K or a 10-Q, by their end — quarters and years to date — of
        # the dividend-like tags, and with ``quarters`` of every tag.
        self.spans: dict[str, dict[date, list[Fact]]] = defaultdict(lambda: defaultdict(list))
        spanned = CONCEPTS if quarters else frozenset(DIVIDEND_LIKE)
        # With ``quarters``, each report's values over a span, of the figures that frame quarters:
        # where they end dates the report's own quarter.
        self.reports: dict[str, list[Fact]] = defaultdict(list)
        framing = _FRAME_TAGS if quarters else ()
        self.present: set[str] = set()
        for concept in CONCEPTS:
            unit = SHARES if concept in _IN_SHARES else USD
            for fact in company.of(concept, unit):
                if fact.end > fact.filed or (fact.start is not None and fact.start >= fact.end):
                    continue
                self.present.add(concept)
                if concept in _COUNTS:
                    if fact.val > 0 and fact.start is None:
                        self.counts[concept].append(fact)
                    continue
                if fact.start is None:
                    if fact.form in _TEN_K:
                        self.balance[concept][fact.end].append(fact)
                    continue
                if fact.form in _REPORTS and concept in spanned:
                    self.spans[concept][fact.end].append(fact)
                    if concept in framing:
                        self.reports[fact.accn].append(fact)
                if fact.form in _TEN_K and _annual(fact):
                    self.annual[concept][fact.end].append(fact)
                elif fact.form in _TEN_Q:
                    self.interim[concept].append(fact)


def _annual(fact: Fact) -> bool:
    return ANNUAL_DAYS[0] <= (fact.end - _start(fact)).days <= ANNUAL_DAYS[1]


def _order(fact: Fact) -> tuple[date, str]:
    """When a value was filed, and by which report: the latest is the greatest."""
    return fact.filed, fact.accn


def _latest(found: Iterable[Fact]) -> Fact | None:
    """The value filed last; none when that filing gives two different values."""
    ranked = sorted(found, key=_order)
    if not ranked:
        return None
    last = ranked[-1]
    rivals = {f.val for f in ranked if _order(f) == _order(last)}
    return last if len(rivals) == 1 else None


def _zeros(groups: Iterable[tuple[str, Sequence[Fact]]]) -> list[Source] | None:
    """The rule behind each reading of an absence: every group — one tag's values for one period —
    zero or not reported, each the latest filed of its group. The zeros reported, as sources; None
    when one is not zero, or its filing gives two values, so one of them is not."""
    zeros: list[Source] = []
    for tag, found in groups:
        if not found:
            continue
        fact = _latest(found)
        if fact is None or fact.val != 0:
            return None
        zeros.append(_source(tag, fact))
    return zeros


def _source(concept: str, fact: Fact) -> Source:
    return Source(
        concept=concept,
        value=fact.val,
        accession=fact.accn,
        form=fact.form,
        filed=fact.filed,
        start=fact.start,
        end=fact.end,
    )


def _parts(way: Way, pick: _Pick) -> list[tuple[str, Fact]] | None:
    """The values this way adds for one period, or None when it does not apply."""
    anchors = [(tag, pick(tag)) for tag in way.anchor]
    if any(fact is None for _, fact in anchors):
        return None
    found = [(tag, fact) for tag, fact in anchors if fact is not None]
    found += [(tag, fact) for tag in way.extra if (fact := pick(tag)) is not None]
    return found or None


def _figure(
    book: _Book, recipe: Recipe, pick: _Pick, start: date | None, end: date
) -> Known | Unknown:
    for way in recipe:
        parts = _parts(way, pick)
        if parts is not None:
            return Known(
                value=sum(fact.val for _, fact in parts),
                start=start,
                end=end,
                sources=tuple(_source(tag, fact) for tag, fact in parts),
            )
    return _unknown(book, recipe)


def _unknown(book: _Book, recipe: Recipe) -> Unknown:
    tried = _tags((recipe,))
    reported = any(tag in book.present for tag in tried)
    return Unknown(reason="NOT_FOR_PERIOD" if reported else "NO_TAG", tried=tried)


@dataclass(frozen=True)
class _Period:
    """A fiscal year: its span, and every period end that counts as its own."""

    start: date
    end: date
    ends: frozenset[date]


def _years(book: _Book, periods: Sequence[_Period]) -> list[FiscalYear]:
    years: list[FiscalYear] = []
    for period in periods:

        def over_year(tag: str, period: _Period = period) -> Fact | None:
            return _latest(f for end in period.ends for f in book.annual[tag].get(end, ()))

        def at_end(tag: str, period: _Period = period) -> Fact | None:
            low, high = _year_end(period)
            dates = book.balance[tag]
            return _latest(f for day, found in dates.items() if low <= day <= high for f in found)

        annual = [_figure(book, r, over_year, period.start, period.end) for r in _ANNUAL]
        if not any(isinstance(f, Known) for f in annual):
            continue
        equity, owed, cash = (_figure(book, r, at_end, None, period.end) for r in _AT_YEAR_END)
        none_owed = _no_debt(book, period) if isinstance(owed, Unknown) else None
        years.append(
            FiscalYear(
                start=period.start,
                end=period.end,
                revenue=annual[0],
                operating_income=annual[1],
                net_income=annual[2],
                depreciation=annual[3],
                operating_cash=annual[4],
                capital_spending=annual[5],
                equity=equity,
                debt=owed if none_owed is None else none_owed,
                cash=cash,
                shares=_year_shares(book, period),
                weighted_shares=_figure(book, WEIGHTED_SHARES, over_year, period.start, period.end),
            )
        )
    return years


def _no_debt(book: _Book, period: _Period) -> NoDebtReported | None:
    """The year's debt as none reported, when the owner's rule holds for it: no debt-like value at
    its end, nor interest expense over it, but zero — each the latest filed for its tag, as every
    figure is — and a balance sheet at its end to cite."""
    low, high = _year_end(period)

    def at_end(tag: str) -> list[Fact]:
        return [f for day, found in book.balance[tag].items() if low <= day <= high for f in found]

    def over_year(tag: str) -> list[Fact]:
        return [f for end in period.ends for f in book.annual[tag].get(end, ())]

    zeros = _zeros(
        [(t, at_end(t)) for t in DEBT_LIKE] + [(t, over_year(t)) for t in INTEREST_EXPENSE]
    )
    if zeros is None:
        return None
    sheet = [f for tag in _tags((EQUITY, CASH)) for f in at_end(tag)]
    if not sheet:
        return None
    report = max(sheet, key=_order)
    return NoDebtReported(
        end=period.end,
        accession=report.accn,
        form=report.form,
        filed=report.filed,
        zeros=tuple(zeros),
    )


def _year_end(period: _Period) -> tuple[date, date]:
    """The dates a balance sheet at the year's end may carry."""
    return min(period.ends) - BALANCE_SHEET_SLACK, max(period.ends) + BALANCE_SHEET_SLACK


def _periods(book: _Book) -> list[_Period]:
    """The fiscal years the annual figures were reported for, oldest first."""
    by_end: dict[date, list[Fact]] = defaultdict(list)
    for tag in _tags(_ANNUAL):
        for end, found in book.annual[tag].items():
            by_end[end].extend(found)
    groups: list[list[date]] = []
    for end in sorted(by_end):
        if groups and end - groups[-1][-1] <= SAME_YEAR:
            groups[-1].append(end)
        else:
            groups.append([end])
    periods = []
    for ends in groups:
        named = max((f for end in ends for f in by_end[end]), key=_order)
        periods.append(_Period(start=_start(named), end=named.end, ends=frozenset(ends)))
    return periods


def _year_shares(book: _Book, period: _Period) -> Known | Unknown:
    """The count on the cover of the year's own 10-K — the one that first reported the year, filed
    within :data:`OWN_REPORT` of its end — else the balance sheet's count at the year's end."""
    reported = [
        f for tag in _tags(_ANNUAL) for end in period.ends for f in book.annual[tag].get(end, ())
    ]
    own = min(reported, key=_order) if reported else None
    if own is not None and own.filed - period.end <= OWN_REPORT:
        cover = [f for f in book.counts[COVER_SHARES] if f.accn == own.accn]
        if cover:
            dated = max(f.end for f in cover)
            count = _latest(f for f in cover if f.end == dated)
            if count is not None:
                return _count(COVER_SHARES, count)
    low, high = _year_end(period)
    balance = _latest(
        f for f in book.counts[BALANCE_SHEET_SHARES] if f.form in _TEN_K and low <= f.end <= high
    )
    if balance is not None:
        return _count(BALANCE_SHEET_SHARES, balance)
    return _no_count(book)


def _latest_shares(book: _Book, years: Sequence[FiscalYear]) -> Known | Unknown:
    """The count of the latest 10-K or 10-Q that gives one: its cover page's, else its balance
    sheet's at the report's date (as sec/shares.py chooses per report).

    Only a report filed after the last fiscal year ended counts. A company that has given counts
    per share class alone since 2015 — A. O. Smith — still has its 2015 count in the facts, and a
    market value from it would be eleven years stale; unknown is the truer answer.
    """
    since = years[-1].end if years else date.min
    reports: dict[str, list[tuple[str, Fact]]] = defaultdict(list)
    for concept in (COVER_SHARES, BALANCE_SHEET_SHARES):
        for fact in book.counts[concept]:
            if fact.form in _TEN_K | _TEN_Q and fact.filed > since:
                reports[fact.accn].append((concept, fact))
    for accession in sorted(reports, key=lambda a: (reports[a][0][1].filed, a), reverse=True):
        for concept in (COVER_SHARES, BALANCE_SHEET_SHARES):
            found = [f for c, f in reports[accession] if c == concept]
            if found:
                dated = max(f.end for f in found)
                count = _latest(f for f in found if f.end == dated)
                if count is not None:
                    return _count(concept, count)
    return _no_count(book)


def _count(concept: str, fact: Fact) -> Known:
    return Known(value=fact.val, start=None, end=fact.end, sources=(_source(concept, fact),))


def _no_count(book: _Book) -> Unknown:
    tried = (COVER_SHARES, BALANCE_SHEET_SHARES)
    reported = any(book.counts[tag] for tag in tried)
    return Unknown(reason="NOT_FOR_PERIOD" if reported else "NO_TAG", tried=tried)


def _trailing(book: _Book, years: Sequence[FiscalYear]) -> tuple[Known | Unknown, Known | Unknown]:
    """Net income and free cash flow over the trailing twelve months."""
    if not years:
        return _unknown(book, NET_INCOME), _unknown(book, OPERATING_CASH + CAPITAL_SPENDING)
    last = years[-1]
    dated = _latest_interim(book, last)
    if dated is None:
        return last.net_income, free_cash_flow(last)
    through = dated.end
    net_income = _over_twelve_months(book, NET_INCOME, last, through)
    operating = _over_twelve_months(book, OPERATING_CASH, last, through)
    capital = _over_twelve_months(book, CAPITAL_SPENDING, last, through)
    if operating is None or capital is None or _span(operating) != _span(capital):
        return net_income or last.net_income, free_cash_flow(last)
    return net_income or last.net_income, _less(operating, capital)


def _span(figure: Known) -> tuple[date | None, date]:
    return figure.start, figure.end


def _years_to_date(book: _Book, opens: date, tags: Iterable[str]) -> Iterator[Fact]:
    """The 10-Q values of ``tags`` over a year to date from ``opens``, within INTERIM_SLACK."""
    return (
        f
        for tag in tags
        for f in book.interim[tag]
        if f.start is not None and abs(f.start - opens) <= INTERIM_SLACK
    )


def _latest_interim(book: _Book, last: FiscalYear) -> Fact | None:
    """The latest 10-Q's year to date after the last fiscal year, if any: at its latest end, the
    value filed last — its report is the one that dates the trailing twelve months."""
    found = (
        f
        for f in _years_to_date(book, last.end + _DAY, _tags((NET_INCOME, OPERATING_CASH)))
        if f.end > last.end
    )
    return max(found, key=lambda f: (f.end, *_order(f)), default=None)


def _annual_pick(book: _Book, end: date) -> _Pick:
    """A tag's latest filed value over the fiscal year ending about ``end``."""

    def pick(tag: str) -> Fact | None:
        return _latest(
            f
            for day, found in book.annual[tag].items()
            if abs(day - end) <= SAME_YEAR
            for f in found
        )

    return pick


def _over_twelve_months(
    book: _Book, recipe: Recipe, last: FiscalYear, through: date, year_ago: date | None = None
) -> Known | None:
    """The last fiscal year plus the year to date less the same span a year before, all three under
    the first way that gives all three with the same tags; None when no way does. It runs from the
    day after the year to date a year before ends to ``through``.

    With ``year_ago``, the twelve months are the caller's, dated by the 10-Qs (the dividends'): it
    starts the day after ``year_ago``, whatever the figure's own values carry, and each year to
    date is the one ending within INTERIM_SLACK of its date — a filing may date one figure a day
    apart from another."""
    a_year_before = through - A_YEAR if year_ago is None else year_ago
    slack = timedelta(0) if year_ago is None else INTERIM_SLACK

    def to_date(tag: str) -> Fact | None:
        return _latest(
            f
            for f in _years_to_date(book, last.end + _DAY, (tag,))
            if abs(f.end - through) <= slack
        )

    def before(tag: str) -> Fact | None:
        return _latest(
            f
            for f in _years_to_date(book, last.start, (tag,))
            if abs(f.end - a_year_before) <= INTERIM_SLACK
        )

    for way in recipe:
        spans = [_parts(way, pick) for pick in (_annual_pick(book, last.end), to_date, before)]
        if any(s is None for s in spans):
            continue
        whole, now, then = (s for s in spans if s is not None)
        if not (_same_tags(whole, now) and _same_tags(now, then)):
            continue
        value = sum(f.val for _, f in whole + now) - sum(f.val for _, f in then)
        prior_end = max(f.end for _, f in then) if year_ago is None else year_ago
        return Known(
            value=value,
            start=prior_end + _DAY,
            end=through,
            sources=tuple(_source(t, f) for t, f in whole + now + then),
        )
    return None


def _less(a: Known | Unknown, b: Known | Unknown) -> Known | Unknown:
    """``a`` less ``b`` over the same span, with both their sources; unknown if either is."""
    if isinstance(a, Unknown):
        return a
    if isinstance(b, Unknown):
        return b
    if (a.start, a.end) != (b.start, b.end):
        raise ValueError(f"{a.start}–{a.end} and {b.start}–{b.end} are not the same span")
    return Known(value=a.value - b.value, start=a.start, end=a.end, sources=a.sources + b.sources)


def _start(fact: Fact) -> date:
    """A value's first day: every value the book indexes over a span has one."""
    if fact.start is None:
        raise ValueError(f"{fact.accn}: a value at one date where one over a span was looked for")
    return fact.start


def _chosen(found: Iterable[Fact], prefer: str | None) -> Fact | None:
    """The value the report ``prefer`` gives, where it gives one; else the latest filed. Either
    way, none when that filing gives two different values."""
    found = list(found)
    own = [f for f in found if f.accn == prefer]
    return _latest(own or found)


def _same_tags(a: list[tuple[str, Fact]], b: list[tuple[str, Fact]]) -> bool:
    return [tag for tag, _ in a] == [tag for tag, _ in b]


# --- dividends paid -------------------------------------------------------------------------------

# The figures whose 10-Q values date the year to date a year before: those that date the latest
# (_latest_interim's), and the dividends'.
_DATING_TAGS: Final = _tags((NET_INCOME, OPERATING_CASH, DIVIDENDS_PAID))


@dataclass(frozen=True)
class _Twelve:
    """Twelve months as the filings date them: ``year``, plus the year to date after it that
    ``now`` ends, less the year to date a year before that ``then`` ends — or ``year`` alone, with
    no 10-Q after it. ``now`` and ``then`` are the values that date them, each the latest filed at
    its end. With ``now`` and no ``then``, no 10-Q dates the year to date a year before."""

    year: FiscalYear
    now: Fact | None = None
    then: Fact | None = None

    @property
    def start(self) -> date:
        if self.now is None:
            return self.year.start
        if self.then is None:
            return self.now.end - A_YEAR + _DAY
        return self.then.end + _DAY

    @property
    def end(self) -> date:
        return self.year.end if self.now is None else self.now.end

    def cited(self) -> tuple[str, str, date]:
        """The report that ends them — its accession, form and filing day."""
        if self.now is not None:
            return self.now.accn, self.now.form, self.now.filed
        report = _year_report(self.year)
        return report.accession, report.form, report.filed


def _twelve(book: _Book, year: FiscalYear, now: Fact | None) -> _Twelve:
    return _Twelve(year, now, None if now is None else _year_ago(book, year, now.end))


def _year_ago(book: _Book, year: FiscalYear, through: date) -> Fact | None:
    """The value that dates the year to date a year before the one ending ``through``: of the
    10-Qs' years to date in ``year`` ending within INTERIM_SLACK of 365 days before it, the one
    ending closest, the latest filed there."""
    approx = through - A_YEAR
    found = (
        f
        for f in _years_to_date(book, year.start, _DATING_TAGS)
        if abs(f.end - approx) <= INTERIM_SLACK
    )
    return max(found, key=lambda f: (-abs(f.end - approx), f.end, *_order(f)), default=None)


def _year_report(year: FiscalYear) -> Source:
    """The latest filed of the values the year's figures over it are made of: its 10-K, or a later
    report restating it. A fiscal year has at least one such figure known (:func:`_years`)."""
    over_year = (
        year.revenue,
        year.operating_income,
        year.net_income,
        year.depreciation,
        year.operating_cash,
        year.capital_spending,
    )
    return max(
        (s for f in over_year if isinstance(f, Known) for s in f.sources),
        key=lambda s: (s.filed, s.accession),
    )


def _dividends(book: _Book, years: Sequence[FiscalYear]) -> tuple[Dividends, Dividends]:
    """Dividends paid over the trailing twelve months, and over the twelve months before them."""
    if not years:
        return _unknown(book, DIVIDENDS_PAID), _unknown(book, DIVIDENDS_PAID)
    last = years[-1]
    now = _twelve(book, last, _latest_interim(book, last))
    prior = years[-2] if len(years) > 1 else None
    if (
        prior is None
        or abs(last.start - _DAY - prior.end) > SAME_YEAR
        # No 10-Q dates the year to date a year before: nothing to make the twelve before of.
        or (now.now is not None and now.then is None)
    ):
        return _paid(book, now), _unknown(book, DIVIDENDS_PAID)
    return _paid(book, now), _paid(book, _twelve(book, prior, now.then))


def _paid(book: _Book, twelve: _Twelve) -> Dividends:
    """Dividends paid over the twelve months: whole where a way gives every part — none paid when
    every part is zero — and otherwise none paid by the rule, or unknown."""
    if twelve.now is None:
        read = _figure(
            book, DIVIDENDS_PAID, _annual_pick(book, twelve.year.end), twelve.start, twelve.end
        )
        whole = read if isinstance(read, Known) else None
    elif twelve.then is None:
        whole = None
    else:
        whole = _over_twelve_months(
            book, DIVIDENDS_PAID, twelve.year, twelve.end, year_ago=twelve.then.end
        )
    if whole is not None:
        if any(s.value != 0 for s in whole.sources):
            return whole
        return _none_paid(twelve, whole.sources)
    zeros = _zeros(_dividend_like(book, twelve))
    return _unknown(book, DIVIDENDS_PAID) if zeros is None else _none_paid(twelve, tuple(zeros))


def _dividend_like(book: _Book, twelve: _Twelve) -> list[tuple[str, list[Fact]]]:
    """Each dividend-like tag's values by period, for every period within the fiscal year and the
    year to date after it — ending from the year's first day to the twelve months' last."""
    groups: list[tuple[str, list[Fact]]] = []
    for tag in DIVIDEND_LIKE:
        periods: dict[tuple[date, date], list[Fact]] = defaultdict(list)
        for day, found in book.spans[tag].items():
            if twelve.year.start <= day <= twelve.end:
                for f in found:
                    periods[(_start(f), day)].append(f)
        groups += [(tag, periods[p]) for p in sorted(periods, key=lambda p: (p[1], p[0]))]
    return groups


def _none_paid(twelve: _Twelve, zeros: tuple[Source, ...]) -> NoDividend:
    accession, form, filed = twelve.cited()
    return NoDividend(
        start=twelve.start, end=twelve.end, accession=accession, form=form, filed=filed, zeros=zeros
    )


# --- fiscal quarters ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Frame:
    """One fiscal quarter's span, and where its values are found."""

    number: int
    start: date
    end: date
    # The fiscal year's first day, which its years to date start at (within INTERIM_SLACK).
    opens: date
    # Every end the quarter's values carry — a later filing may date it a day apart — the quarter
    # named by the latest filed; the fourth's are its fiscal year's.
    ends: frozenset[date]
    # The ends of the year to date before it; none for the first.
    prior: frozenset[date]


def _quarters_in(opens: date, end: date) -> int | None:
    """How many quarters, one to three, a span from ``opens`` to ``end`` covers; None for another
    length."""
    days = (end - opens).days + 1
    return next((n for n in (1, 2, 3) if n * QUARTER_DAYS[0] <= days <= n * QUARTER_DAYS[1]), None)


def _a_quarter_long(start: date, end: date) -> bool:
    return QUARTER_DAYS[0] <= (end - start).days + 1 <= QUARTER_DAYS[1]


def _frames(book: _Book, periods: Sequence[_Period]) -> list[_Frame]:
    """Every fiscal quarter the 10-Qs' periods frame, oldest first: the first three of each fiscal
    year — the years :func:`_periods` finds and the one open after the last — and the fourth of a
    year with its 10-K."""
    if not periods:
        return []
    years: list[tuple[date, _Period | None]] = sorted(
        [(p.start, p) for p in periods] + [(periods[-1].end + _DAY, None)], key=lambda y: y[0]
    )
    opened = [opens for opens, _ in years]
    # By year, by the number of quarters into it: the 10-Q values that end there.
    found: list[dict[int, list[Fact]]] = [defaultdict(list) for _ in years]
    for tag in _FRAME_TAGS:
        for fact in book.interim[tag]:
            start = _start(fact)
            at = bisect_right(opened, start + INTERIM_SLACK) - 1
            if at < 0:
                continue
            opens = opened[at]
            # A year to date — the first quarter's three months among them — or a later quarter's
            # three months; either ends within three quarters of the year's start, so before its
            # end.
            if abs(start - opens) > INTERIM_SLACK and not _a_quarter_long(start, fact.end):
                continue
            n = _quarters_in(opens, fact.end)
            if n is not None:
                found[at][n].append(fact)
    frames: list[_Frame] = []
    for (opens, period), ending in zip(years, found, strict=True):
        frames.extend(_year_frames(opens, period, ending))
    return frames


def _year_frames(opens: date, period: _Period | None, found: dict[int, list[Fact]]) -> list[_Frame]:
    """One fiscal year's quarters, from the 10-Q values ending one, two and three quarters into
    it: each runs from the day after the one before it ends — the first from the year's own first
    day, a quarter whose predecessor is not framed from the start of its three months — and the
    fourth from the nine months' end to the year's. Each is named by its latest filed value."""
    latest = {n: max(facts, key=_order) for n, facts in found.items()}
    ends = {n: frozenset(f.end for f in facts) for n, facts in found.items()}
    frames: list[_Frame] = []
    before: date | None = None
    for n in (1, 2, 3):
        named = latest.get(n)
        if named is None:
            before = None
            continue
        if n == 1:
            start = _start(named)
        elif before is not None:
            start = before + _DAY
        else:
            alone = [f for f in found[n] if _a_quarter_long(_start(f), f.end)]
            if not alone:
                continue
            start = _start(max(alone, key=_order))
        prior = frozenset() if n == 1 else ends.get(n - 1, frozenset({start - _DAY}))
        frames.append(_Frame(n, start, named.end, opens, ends[n], prior))
        before = named.end
    if period is not None and 3 in latest:
        frames.append(_Frame(4, latest[3].end + _DAY, period.end, opens, period.ends, ends[3]))
    return frames


def _quarter(book: _Book, frame: _Frame, prefer: str | None) -> FiscalQuarter:
    return FiscalQuarter(
        number=frame.number,
        start=frame.start,
        end=frame.end,
        revenue=_quarter_figure(book, REVENUE, frame, prefer),
        operating_income=_quarter_figure(book, OPERATING_INCOME, frame, prefer),
        dividends=_quarter_figure(book, DIVIDENDS_PAID, frame, prefer),
    )


def _quarter_figure(
    book: _Book, recipe: Recipe, frame: _Frame, prefer: str | None
) -> Known | Unknown:
    """One figure over one quarter: under the first way that gives it, its three months as a 10-Q
    gives them, else the year to date less the year to date before it — the fourth quarter always
    the year less nine months."""

    def three_months(tag: str) -> Fact | None:
        return _chosen(
            (
                f
                for end in frame.ends
                for f in book.spans[tag].get(end, ())
                if f.form in _TEN_Q and abs(_start(f) - frame.start) <= INTERIM_SLACK
            ),
            prefer,
        )

    def to_date(ends: frozenset[date]) -> _Pick:
        def pick(tag: str) -> Fact | None:
            return _chosen(
                (
                    f
                    for end in ends
                    for f in book.spans[tag].get(end, ())
                    if abs(_start(f) - frame.opens) <= INTERIM_SLACK
                ),
                prefer,
            )

        return pick

    def over_year(tag: str) -> Fact | None:
        return _chosen((f for end in frame.ends for f in book.annual[tag].get(end, ())), prefer)

    whole = over_year if frame.number == 4 else to_date(frame.ends)
    earlier = to_date(frame.prior)
    for way in recipe:
        if frame.number < 4:
            alone = _parts(way, three_months)
            if alone is not None:
                return Known(
                    value=sum(f.val for _, f in alone),
                    start=frame.start,
                    end=frame.end,
                    sources=tuple(_source(t, f) for t, f in alone),
                )
        if frame.number > 1:
            year, before = _parts(way, whole), _parts(way, earlier)
            if year is not None and before is not None and _same_tags(year, before):
                return Known(
                    value=sum(f.val for _, f in year) - sum(f.val for _, f in before),
                    start=frame.start,
                    end=frame.end,
                    sources=tuple(_source(t, f) for t, f in year + before),
                )
    return _unknown(book, recipe)


def _gap(day: date, ends: frozenset[date]) -> timedelta:
    return min(abs(day - end) for end in ends)


def _report(book: _Book, frames: Sequence[_Frame], accession: str) -> ReportQuarters | None:
    """The report's quarter — the one ending where its latest value over a span ends, within
    INTERIM_SLACK of an end the quarter's values carry — and the same quarter a year before, each
    value preferring the report's own."""
    own = book.reports.get(accession)
    if not own:
        return None
    end = max(f.end for f in own)
    near = [f for f in frames if _gap(end, f.ends) <= INTERIM_SLACK]
    if not near:
        return None
    frame = min(near, key=lambda f: _gap(end, f.ends))
    a_year_before = frame.end - A_YEAR
    earlier = next(
        (f for f in frames if f.number == frame.number and abs(f.end - a_year_before) <= SAME_YEAR),
        None,
    )
    report = own[0]
    return ReportQuarters(
        accession=accession,
        form=report.form,
        filed=report.filed,
        fiscal_year=report.fy,
        quarter=_quarter(book, frame, accession),
        year_before=None if earlier is None else _quarter(book, earlier, accession),
    )
