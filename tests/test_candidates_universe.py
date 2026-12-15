"""The universe (candidates t05; PRD AC-02; sad.md §5).

Runs on real entries cut from the SEC's files of 2026-10-24 (tests/fixtures/candidates/README.md):
the ticker map cut to the fixture companies, their submissions, and their facts where the fiscal
years are counted. Each reason a company leaves the universe is shown on a company that leaves it.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from trading_agent.candidates import universe
from trading_agent.candidates.figures import CONCEPTS, figures
from trading_agent.candidates.universe import Company, Member
from trading_agent.sec import tickers
from trading_agent.sec.bulk_facts import Submissions, read_facts, read_submissions

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "candidates"
ITW, KVUE, RACE, HBAN = "0000049826", "0001944048", "0001648416", "0000049196"


@pytest.fixture(autouse=True)
def short_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorded map is cut to the fixture companies; the real one lists about 8,000."""
    monkeypatch.setattr(tickers, "_MIN_COMPANIES", 1)


def listed() -> universe.Listed:
    body = (FIXTURES / "company_tickers_exchange-cut.json").read_bytes()
    return universe.listed(tickers.read_listings(body).rows)


def recorded(cik: str) -> Submissions | None:
    path = FIXTURES / "submissions" / f"CIK{cik}.json"
    return read_submissions(path.read_bytes(), cik) if path.exists() else None


def edited(cik: str, **changes: Any) -> Submissions:
    document = json.loads((FIXTURES / "submissions" / f"CIK{cik}.json").read_bytes())
    recent = document["filings"]["recent"]
    for name, value in changes.pop("recent", {}).items():
        recent[name] = value
    return read_submissions(json.dumps(document | changes).encode(), cik)


def company(cik: str) -> Company:
    return next(c for c in listed().companies if c.cik == cik)


# --- listed: the exchanges and one ticker a company -----------------------------------------------


@pytest.mark.parametrize(
    ("ticker", "exchange", "siblings", "common"),
    [
        ("ITW", "NYSE", (), True),
        ("MPWR", "Nasdaq", (), True),
        # The map writes NYSE American's companies as NYSE; the name is taken too, should it come.
        ("IMO", "NYSE American", (), True),
        ("CYATY", "OTC", (), False),
        ("CBOE", "CBOE", (), False),
        ("INBT", None, (), False),
        # A class letter is common stock; a preferred, a warrant, a unit, a right is not.
        ("BRK-B", "NYSE", (), True),
        ("TRTN-PA", "NYSE", (), False),
        ("TRTN-P", "NYSE", (), False),
        ("ACAC-WT", "NYSE", (), False),
        ("HYAC-UN", "NYSE", (), False),
        ("SBXD-RI", "NYSE", (), False),
        ("MSGR-WI", "NYSE", (), False),
        # Nasdaq's five letters: a sibling with a letter added, or a fifth letter that names one.
        ("BEATW", "Nasdaq", ("BEATW", "BEAT"), False),
        ("HBANP", "Nasdaq", ("HBAN", "HBANP"), False),
        ("GOOGL", "Nasdaq", ("GOOGL", "GOOG"), False),
        ("CHSCP", "Nasdaq", ("CHSCP", "CHSCL"), False),
        ("CHSCL", "Nasdaq", ("CHSCP", "CHSCL"), False),
        ("XELLL", "Nasdaq", ("XEL", "XELLL"), False),
        ("ABCDU", "Nasdaq", ("ABCDU",), False),
        # Five letters that are a class of their own, with no shorter sibling.
        ("CMCSA", "Nasdaq", ("CMCSA", "CCZ"), True),
        ("FWONK", "Nasdaq", ("FWONA", "FWONK"), True),
    ],
)
def test_common_stock_on_the_three_exchanges(
    ticker: str, exchange: str | None, siblings: tuple[str, ...], common: bool
) -> None:
    assert universe.common_stock(ticker, exchange, siblings) is common


def test_one_company_is_one_ticker_its_first_common_stock() -> None:
    got = listed()
    by_cik = {c.cik: c.ticker for c in got.companies}
    # The SEC's first ticker unless it is not common stock.
    assert by_cik[ITW] == "ITW"
    assert by_cik["0001067983"] == "BRK-B"
    assert by_cik["0001779372"] == "BEAT"  # BEATW is listed first
    assert by_cik["0001652044"] == "GOOG"  # GOOGL is GOOG with a letter added
    assert by_cik[HBAN] == "HBAN"
    assert len(by_cik) == len(got.companies)
    # Triton and CHS list preferreds alone; one company is OTC and one has no exchange.
    for cik in ("0001660734", "0000823277", "0002070829", "0002156068"):
        assert cik not in by_cik
    assert got.elsewhere == 4
    # In the map's order: Alphabet's first row comes first.
    assert got.companies[0] == Company(
        cik="0001652044", name="Alphabet Inc.", ticker="GOOG", exchange="Nasdaq"
    )


# --- out of it, each on a recorded company --------------------------------------------------------


@pytest.mark.parametrize(
    ("cik", "reason"),
    [
        ("0001652044", "NO_SUBMISSIONS"),  # none recorded here: the reader's None
        ("0001287750", "NO_SIC"),  # Ares Capital, a business development company
        (HBAN, "FINANCE"),  # SIC 6021
        ("0001410636", "UTILITY"),  # American Water Works, SIC 4941
        (RACE, "FOREIGN"),  # Ferrari's 20-F; the SEC types it 'other'
        ("0001487326", "NOT_OPERATING"),  # OceanaGold, 'other', no annual report
        ("0002021728", "NO_10K"),  # Cerebras: operating, listed, no 10-K yet
    ],
)
def test_each_reason_on_a_company_the_submissions_leave_out(cik: str, reason: str) -> None:
    assert universe.admit(company(cik), recorded(cik)) == reason


def test_a_member_keeps_its_industry_and_latest_10k() -> None:
    got = universe.admit(company(ITW), recorded(ITW))
    assert isinstance(got, Member)
    assert (got.ticker, got.exchange, got.sic, got.industry) == (
        "ITW",
        "NYSE",
        3560,
        "General Industrial Machinery & Equipment",
    )
    assert (got.annual_report.accession, got.annual_report.filed) == (
        "0000049826-26-000008",
        date(2026, 2, 13),
    )
    assert got.annual_report.primary_document == "itw-20251231.htm"


def test_fewer_than_six_fiscal_years_of_figures_is_out() -> None:
    # Kenvue, spun off in 2023: five fiscal years, the oldest from its first 10-K's comparatives.
    young = figures(read_facts((FIXTURES / "companyfacts" / f"CIK{KVUE}.json").read_bytes(), KVUE))
    assert len(young.years) == 5
    assert universe.enough_years(young) == "FEW_YEARS"
    grown = figures(
        read_facts((FIXTURES / "companyfacts" / f"CIK{ITW}.json").read_bytes(), ITW, CONCEPTS)
    )
    assert universe.enough_years(grown) is None
    # A company with no facts entry at all has no fiscal year.
    assert universe.enough_years(None) == "FEW_YEARS"


def test_the_first_reason_that_applies_is_the_one_counted() -> None:
    # A foreign bank is out as finance; a foreign filer the SEC types 'other' is out as foreign.
    assert universe.admit(company(RACE), edited(RACE, sic="6022")) == "FINANCE"
    assert universe.admit(company(RACE), recorded(RACE)) == "FOREIGN"
    assert universe.admit(company(RACE), edited(RACE, sic="")) == "NO_SIC"


def test_the_latest_annual_report_decides_and_an_amendment_does_not() -> None:
    itw = recorded(ITW)
    assert itw is not None
    forms = [f.form for f in itw.filings]
    # A 20-F filed after the 10-Ks: the company now reports as a foreign filer.
    newest_first = ["20-F"] + forms[1:]
    assert universe.admit(company(ITW), edited(ITW, recent={"form": newest_first})) == "FOREIGN"
    # A 10-K/A after the 10-K is not an annual report of its own: the 10-K stays the one.
    amended = ["10-K/A" if f == "10-Q" else f for f in forms]
    got = universe.admit(company(ITW), edited(ITW, recent={"form": amended}))
    assert isinstance(got, Member)
    assert got.annual_report.form == "10-K"


def test_submissions_of_another_company_are_refused() -> None:
    with pytest.raises(ValueError, match="passed for"):
        universe.admit(company(ITW), recorded(HBAN))


# --- the count ------------------------------------------------------------------------------------


def test_the_universe_counts_every_reason_and_keeps_members_in_order() -> None:
    found = listed()
    outcomes: list[Member | universe.Exclusion] = []
    for c in found.companies:
        outcome = universe.admit(c, recorded(c.cik))
        if isinstance(outcome, Member):
            facts = read_facts(
                (FIXTURES / "companyfacts" / f"CIK{c.cik}.json").read_bytes(), c.cik, CONCEPTS
            )
            outcome = universe.enough_years(figures(facts)) or outcome
        outcomes.append(outcome)
    got = universe.count(found, outcomes)
    assert got.listed == 19
    assert [m.ticker for m in got.members] == [
        "ITW",
        "FAST",
        "MPWR",
        "MANH",
        "DECK",
        "AOS",
        "AVAV",
        "EMBC",
        "MNTS",
    ]
    assert got.excluded == {
        # Alphabet, Berkshire and HeartBeam: no submissions recorded here.
        "NO_SUBMISSIONS": 3,
        "NO_SIC": 1,
        "FINANCE": 1,
        "UTILITY": 1,
        "FOREIGN": 1,
        "NOT_OPERATING": 1,
        "NO_10K": 1,
        "FEW_YEARS": 1,
    }
    assert got.listed == len(got.members) + sum(got.excluded.values())


def test_outcomes_that_do_not_match_the_listed_companies_are_refused() -> None:
    found = listed()
    member = universe.admit(company(ITW), recorded(ITW))
    assert isinstance(member, Member)
    with pytest.raises(ValueError, match="outcomes for"):
        universe.count(found, [member])
    misplaced: list[Member | universe.Exclusion] = ["NO_SIC"] * len(found.companies)
    misplaced[0] = member  # Alphabet's place
    with pytest.raises(ValueError, match="stands in the place of"):
        universe.count(found, misplaced)
