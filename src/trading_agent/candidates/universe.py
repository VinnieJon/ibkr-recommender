"""Which companies the selection checks (candidates t05; PRD AC-02; sad.md §5).

The universe is the US companies whose common stock trades on NYSE, Nasdaq or NYSE American, that
file 10-Ks, and that report at least six fiscal years of figures, which five years of change need.

**Listed.** From the SEC's ticker map. The map writes an exchange as ``NYSE``, ``Nasdaq``, ``OTC``,
``CBOE``, ``TXSE`` or nothing; it writes companies listed on NYSE American as ``NYSE`` (Imperial
Oil, Uranium Energy, Chicago Rivet: checked against the map of 2026-10-24), so ``NYSE`` covers
both. ``NYSE American`` is accepted too, should the SEC start to tell them apart.

**One company, one ticker.** The map lists a company once per ticker — share classes, preferreds,
warrants, units, rights, notes. A company is one CIK, and its ticker is the first of its tickers, in
the map's order, that is on one of the three exchanges and reads as common stock: the SEC's own
first choice, unless the SEC put a warrant or a unit first, as it does for a few (HeartBeam's BEATW
before BEAT). A ticker does not read as common stock when:

- its suffix after a dash is longer than a letter (``-PA`` a preferred, ``-WT`` a warrant, ``-UN``
  a unit, ``-RI`` a right, ``-WI`` when issued), or is a single P, U, W, R or V; a class letter
  (``BRK-B``, ``MOG-A``) is common stock;
- it is a Nasdaq ticker of five letters that is another of the company's tickers with one letter
  added (``BEATW`` beside ``BEAT``, ``HBANP`` beside ``HBAN``), or whose fifth letter is one of
  Nasdaq's for a warrant, unit or right (W, U, R), a preferred (P, O, N, M), a convertible (G, H,
  I), or the L and Z its notes carry (``XELLL``, ``HWCPZ``). Every five-letter Nasdaq ticker in the
  map of 2026-10-24 with such a letter and no shorter sibling was a note or a preferred.

Alphabet's GOOGL is GOOG with a letter added, so the company is GOOG, its other common stock: one
company either way. A company none of whose tickers qualifies is not listed: its common stock does
not trade there — Triton's preferred ``TRTN-PA``, CHS's five preferreds.

**Out**, each counted by the first reason that applies, in this order:

1. ``NO_SUBMISSIONS`` — the SEC has no submissions for the CIK;
2. ``NO_SIC`` — the SEC gives the company no industry code, so finance and utilities cannot be told;
3. ``FINANCE`` — SIC 6000–6799: banks, insurers, real estate, REITs, blank-check companies;
4. ``UTILITY`` — SIC 4900–4999;
5. ``FOREIGN`` — the latest annual report is a 20-F or a 40-F;
6. ``NOT_OPERATING`` — an entity type other than ``operating``: a fund, or a new registrant;
7. ``NO_10K`` — no annual report among the recent filings;
8. ``FEW_YEARS`` — fewer than six fiscal years of figures (:mod:`.figures`).

The industry reasons come first because they are the PRD's own; ``FOREIGN`` comes before
``NOT_OPERATING`` because the SEC types most foreign filers ``other``, and they would otherwise be
counted as not operating. The size floor (PRD §8 T1) is applied with the checks, from the settings.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.candidates.figures import Figures
from trading_agent.sec.bulk_facts import Filing, Submissions
from trading_agent.sec.share_class import share_class
from trading_agent.sec.tickers import Listing

EXCHANGES: Final = frozenset({"NYSE", "Nasdaq", "NYSE American"})
MIN_FISCAL_YEARS: Final = 6
FINANCE: Final = range(6000, 6800)
UTILITIES: Final = range(4900, 5000)
_TEN_K: Final = frozenset({"10-K", "10-KT"})
_FOREIGN: Final = frozenset({"20-F", "40-F"})

Exclusion = Literal[
    "NO_SUBMISSIONS",
    "NO_SIC",
    "FINANCE",
    "UTILITY",
    "FOREIGN",
    "NOT_OPERATING",
    "NO_10K",
    "FEW_YEARS",
]
EXCLUSIONS: Final[tuple[Exclusion, ...]] = get_args(Exclusion)

# Nasdaq's fifth letters for warrants, units and rights, its first to fourth preferred, its first to
# third convertible, and the two its notes carry.
_NASDAQ_FIFTH: Final = frozenset("WURPONMGHILZ")
_FIVE_LETTERS: Final = re.compile(r"[A-Z]{5}")


class Company(BaseModel):
    """A company whose common stock trades on one of the three exchanges, by that stock's ticker."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=r"^\d{10}$")
    name: str
    ticker: str
    exchange: str


class Listed(BaseModel):
    """The map's companies with a common stock on the exchanges, in the map's order."""

    model_config = ConfigDict(frozen=True)

    companies: tuple[Company, ...]
    # Companies the map lists with no common stock on the three exchanges: OTC, CBOE, a preferred
    # alone, no exchange at all.
    elsewhere: int = Field(ge=0)


class Member(BaseModel):
    """A company in the universe, with what the selection keeps of it."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=r"^\d{10}$")
    name: str
    ticker: str
    exchange: str
    sic: int
    industry: str | None
    # The latest 10-K, for the row's link and the going-concern search (PRD AC-05, AC-06).
    annual_report: Filing


class Universe(BaseModel):
    """The universe and the count of every reason a listed company is out of it (PRD AC-02)."""

    model_config = ConfigDict(frozen=True)

    listed: int = Field(ge=0)
    members: tuple[Member, ...]
    excluded: dict[Exclusion, int]


def common_stock(ticker: str, exchange: str | None, siblings: Iterable[str] = ()) -> bool:
    """Whether ``ticker`` reads as common stock on ``exchange``, ``siblings`` being the company's
    other tickers."""
    if exchange not in EXCHANGES:
        return False
    if "-" in ticker:
        # A class letter is common stock; a preferred, a unit, a warrant, a right is not (t20).
        return share_class(ticker) is not None
    if exchange == "Nasdaq" and _FIVE_LETTERS.fullmatch(ticker):
        return ticker[:4] not in set(siblings) and ticker[4] not in _NASDAQ_FIFTH
    return True


def listed(rows: Iterable[Listing]) -> Listed:
    """One company per CIK, by the first of its tickers that is common stock on an exchange."""
    by_company: dict[str, list[Listing]] = {}
    for row in rows:
        by_company.setdefault(row.cik, []).append(row)
    companies: list[Company] = []
    for cik, its in by_company.items():
        tickers = [r.ticker for r in its]
        common = next((r for r in its if common_stock(r.ticker, r.exchange, tickers)), None)
        if common is not None and common.exchange is not None:
            companies.append(
                Company(cik=cik, name=common.name, ticker=common.ticker, exchange=common.exchange)
            )
    return Listed(companies=tuple(companies), elsewhere=len(by_company) - len(companies))


def annual_report(found: Submissions) -> Filing | None:
    """The latest annual report among the recent filings — a 10-K (a transition 10-KT among them),
    a 20-F or a 40-F — newest by filing date. Amendments are not: a 10-K/A is most often the proxy
    part alone, and it changes nothing of what kind of filer the company is."""
    reports = [f for f in found.filings if f.form in _TEN_K | _FOREIGN]
    return max(reports, key=lambda f: (f.filed, f.accession), default=None)


def admit(company: Company, found: Submissions | None) -> Member | Exclusion:
    """The company as a member, or the first reason the submissions give to leave it out. Its
    fiscal years are judged after, from its figures (:func:`enough_years`)."""
    if found is None:
        return "NO_SUBMISSIONS"
    if found.cik != company.cik:
        raise ValueError(f"the submissions of {found.cik} passed for {company.cik}")
    if found.sic is None:
        return "NO_SIC"
    if found.sic in FINANCE:
        return "FINANCE"
    if found.sic in UTILITIES:
        return "UTILITY"
    report = annual_report(found)
    if report is not None and report.form in _FOREIGN:
        return "FOREIGN"
    if found.entity_type != "operating":
        return "NOT_OPERATING"
    if report is None:
        return "NO_10K"
    return Member(
        cik=company.cik,
        name=company.name,
        ticker=company.ticker,
        exchange=company.exchange,
        sic=found.sic,
        industry=found.sic_description,
        annual_report=report,
    )


def enough_years(figures: Figures | None) -> Exclusion | None:
    """``FEW_YEARS`` for a company with fewer than six fiscal years of figures, or none at all."""
    years = 0 if figures is None else len(figures.years)
    return "FEW_YEARS" if years < MIN_FISCAL_YEARS else None


def count(found: Listed, outcomes: Sequence[Member | Exclusion]) -> Universe:
    """The universe from each listed company's outcome, members in the map's order, and the count by
    reason with every reason present."""
    if len(outcomes) != len(found.companies):
        raise ValueError(f"{len(outcomes)} outcomes for {len(found.companies)} listed companies")
    members: list[Member] = []
    reasons: Counter[Exclusion] = Counter()
    for company, outcome in zip(found.companies, outcomes, strict=True):
        if not isinstance(outcome, Member):
            reasons[outcome] += 1
        elif outcome.cik == company.cik:
            members.append(outcome)
        else:
            raise ValueError(f"the member {outcome.cik} stands in the place of {company.cik}")
    return Universe(
        listed=len(found.companies),
        members=tuple(members),
        excluded={reason: reasons.get(reason, 0) for reason in EXCLUSIONS},
    )
