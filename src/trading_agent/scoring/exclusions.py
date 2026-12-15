"""Why a purchase is left out of scoring (PRD US-07, AC-04; sad.md §8).

The reasons the facts alone can decide are tried in a fixed order, and the first that applies is
the one recorded, so an excluded purchase is counted once. Two more follow, for the purchases kept
here, once the calendar and that day's prices exist (:func:`.signals.day_range`): ``NOT_A_SESSION``
for a transaction date on which no session was held — a weekend or a holiday, most likely a wrong
date rather than an offering, so it is counted apart (owner's decision, tracker O13) — and then
``OUTSIDE_DAY_RANGE``. A purchase in no company has no prices to compare, so it reaches neither.

The full order, as data-model.md lists it: NOT_A_PRICE, AMENDED, OFFERING_WORDS, COMPANY_PLAN,
NO_COMPANY, DATED_AFTER_FILING, NOT_A_SESSION, OUTSIDE_DAY_RANGE. ``COMPANY_PLAN`` sits with
``OFFERING_WORDS`` because both read the same footnotes for the same reason — a price or a calendar
the company set rather than the market — and after it, so the offering count stays what it was
before the plan reason existed (tracker O15, O17). ``DATED_AFTER_FILING`` comes last of the facts
for the same reason: added after the others (tracker O19), it takes nothing from their counts.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal

from .method import (
    COMPANY_PLAN_WORDS,
    NEGATING_WORDS,
    NEGATION_REACH,
    OFFERING_WORDS,
    OPTIONAL_CASH_WORDS,
    PlanKind,
)

if TYPE_CHECKING:
    # For annotations only, so the store can import this package's names without a cycle.
    from trading_agent.state.disclosure_store import Filing, Issuer, Purchase

# The reasons the facts alone decide, here; the two that need the calendar and the day's prices are
# decided later, in that order.
FactExclusion = Literal[
    "NOT_A_PRICE", "AMENDED", "OFFERING_WORDS", "COMPANY_PLAN", "NO_COMPANY", "DATED_AFTER_FILING"
]
PriceExclusion = Literal["NOT_A_SESSION", "OUTSIDE_DAY_RANGE"]
# Every reason of the method's version, as data-model.md lists them; the store validates against
# this, because a CHECK could not grow with a later version.
ExclusionReason = Literal[FactExclusion, PriceExclusion]
# Why a signal, rather than one purchase, is left unscored (data-model.md § Derived): validated in
# code for the same reason.
SignalExclusion = Literal["NO_SIZE_CLASS", "NO_PRICE"]

_OFFERING: Final = re.compile(r"\b(?:" + "|".join(OFFERING_WORDS) + r")\b", re.IGNORECASE)
_COMPANY_PLAN: Final = {
    kind: re.compile(r"\b(?:" + "|".join(words) + r")\b", re.IGNORECASE)
    for kind, words in COMPANY_PLAN_WORDS.items()
}
_OPTIONAL_CASH: Final = re.compile(r"\b(?:" + "|".join(OPTIONAL_CASH_WORDS) + r")\b", re.IGNORECASE)
# A negating word at most NEGATION_REACH words before the mention, with no full stop or semicolon
# between: "not previously reported, the shares were acquired under the DRIP" is no negation.
_NEGATED: Final = re.compile(
    r"\b(?:" + "|".join(NEGATING_WORDS) + r")\b"
    rf"(?:[^\w.;]+[\w'’-]+){{0,{NEGATION_REACH}}}[^\w.;]*$",
    re.IGNORECASE,
)

# What a filer writes in the ticker field of a company with no ticker, compared on letters and
# digits alone, so "N/A", "N.A." and "--" are caught with "NA" and "".
_NO_TICKER: Final = frozenset({"", "NONE", "NA", "NOTAPPLICABLE"})


def describes_offering(footnotes: str) -> bool:
    """Whether a purchase's footnotes describe the company's own offering (PRD AC-04)."""
    return _OFFERING.search(footnotes) is not None


def company_plan_kinds(footnotes: str) -> frozenset[PlanKind]:
    """The kinds of company stock plan a purchase's footnotes say it was bought under, if any.

    The scoring needs only whether there is one (:func:`describes_company_plan`); the kinds are
    what the 2026Q3 measurement in tracker O17 counts, and what each kind's words are tested by.
    """
    return frozenset(kind for kind in _COMPANY_PLAN if _names(kind, footnotes))


def describes_company_plan(footnotes: str) -> bool:
    """Whether a purchase's footnotes say it was bought under a company stock plan."""
    return any(_names(kind, footnotes) for kind in _COMPANY_PLAN)


def _names(kind: PlanKind, footnotes: str) -> bool:
    # A mention negated shortly before it in its own sentence — "in the open market and not
    # pursuant to the Issuer's Employee Stock Purchase Plan" — says the opposite, so it does not
    # count; nor does a dividend plan's, in a footnote about cash the insider chose to put in.
    if kind == "dividend reinvestment" and _OPTIONAL_CASH.search(footnotes):
        return False
    return any(
        _NEGATED.search(footnotes, 0, m.start()) is None
        for m in _COMPANY_PLAN[kind].finditer(footnotes)
    )


def first_exclusion(purchase: Purchase, filing: Filing, issuer: Issuer) -> FactExclusion | None:
    """The first reason that leaves ``purchase`` out, or ``None`` if it is kept for now.

    ``None`` is not "scored": a kept purchase still faces the day-range check once prices exist.

    In order: no usable price; reported in an amended filing (owner's choice, data-model.md);
    footnotes describing an offering; footnotes naming a company stock plan — employee, director
    or dividend reinvestment (owner's choice, tracker O15, O17); a company that is neither living
    nor has a ticker as filed to price it by as vanished (sad.md §4); a transaction dated after its
    own filing — a typo'd year, '2033-11-18' in a filing of 18 November 2022 — which no day's prices
    could check before that date, and none truthfully after it (owner's choice, tracker O19).
    """
    if purchase.accession != filing.accession or filing.issuer_cik != issuer.cik:
        raise ValueError("the purchase, its filing and its company do not belong together")

    if purchase.price is None or purchase.price <= 0:
        return "NOT_A_PRICE"
    if filing.form_type == "4/A":
        return "AMENDED"
    if purchase.footnotes is not None and describes_offering(purchase.footnotes):
        return "OFFERING_WORDS"
    if purchase.footnotes is not None and describes_company_plan(purchase.footnotes):
        return "COMPANY_PLAN"
    if _no_ticker(issuer.ticker) and _no_ticker(purchase.ticker_as_filed):
        return "NO_COMPANY"
    if purchase.transaction_date > filing.filed_date:
        return "DATED_AFTER_FILING"
    return None


def _no_ticker(ticker: str | None) -> bool:
    return ticker is None or re.sub(r"[^A-Z0-9]", "", ticker.upper()) in _NO_TICKER
