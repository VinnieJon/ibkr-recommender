"""Purchase exclusions, method version 1 (Iter 4 t15; PRD US-07, AC-04; sad.md §8).

Synthetic identifiers and companies only (data-model.md § Test fixtures).
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any, get_args

import pytest

from trading_agent.scoring.exclusions import (
    ExclusionReason,
    FactExclusion,
    PriceExclusion,
    company_plan_kinds,
    describes_company_plan,
    describes_offering,
    first_exclusion,
)
from trading_agent.sec import bulk
from trading_agent.state.disclosure_store import Filing, Issuer, Purchase

ISSUER = "0000000001"
INSIDER = "0000000002"
FILING = "0000000001-26-000001"
# The cut 2026Q3 data set recorded by t08 (tests/fixtures/sec/README.md): real filings, real names.
SEC_QUARTER = Path(__file__).parent / "fixtures" / "sec" / "2026q3_form345-cut.zip"
BOLT = "0001193125-26-396890"  # Bolt Biotherapeutics: a director and officer, one ESPP purchase
DATA_MODEL = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "modules"
    / "signals"
    / "features"
    / "iter4-insider-signals"
    / "data-model.md"
)


def issuer(**overrides: Any) -> Issuer:
    row: dict[str, Any] = {
        "cik": ISSUER,
        "name": "Test Co",
        "ticker": "TSTC",
        "exchange": "Nasdaq",
        "map_date": date(2026, 10, 1),
    }
    return Issuer(**(row | overrides))


def filing(**overrides: Any) -> Filing:
    row: dict[str, Any] = {
        "accession": FILING,
        "issuer_cik": ISSUER,
        "form_type": "4",
        "filed_date": date(2026, 10, 9),
        "accepted_at": None,
    }
    return Filing(**(row | overrides))


def purchase(**overrides: Any) -> Purchase:
    row: dict[str, Any] = {
        "accession": FILING,
        "line_no": 1,
        "owner_cik": INSIDER,
        "role": "DIRECTOR",
        "transaction_date": date(2026, 10, 8),
        "shares": 1000.0,
        "price": 12.5,
        "ticker_as_filed": "TSTC",
        "footnotes": "The price reported is a weighted average of purchases from $12.40 to $12.60.",
        "held_in_paper": None,
    }
    return Purchase(**(row | overrides))


VANISHED = {"ticker": None, "exchange": None}


def test_an_ordinary_purchase_is_kept() -> None:
    assert first_exclusion(purchase(), filing(), issuer()) is None


# ------------------------------------------------------------------------ each reason
@pytest.mark.parametrize("price", [None, 0.0, -1.0])
def test_a_missing_zero_or_negative_price_is_not_a_price(price: float | None) -> None:
    assert first_exclusion(purchase(price=price), filing(), issuer()) == "NOT_A_PRICE"


def test_a_purchase_reported_in_an_amended_filing_is_excluded() -> None:
    assert first_exclusion(purchase(), filing(form_type="4/A"), issuer()) == "AMENDED"


@pytest.mark.parametrize(
    "footnotes",
    [
        "Shares purchased in the Issuer's private placement.",
        "Acquired in a private-placement transaction with the Issuer.",
        "Purchased in the Issuer's registered direct offering.",
        "Purchased in the Issuer's underwritten public offering at the offering price.",
        "Represents units, each consisting of one share and one half of a warrant.",
        "Each Unit consists of one share of Common Stock.",
        "Units purchased at $2.50 per unit, each unit comprised of one share and one warrant.",
        "Shares purchased together with WARRANTS to buy 500 more.",
        "Shares and accompanying warrants were bought from the Issuer.",
    ],
)
def test_footnotes_describing_an_offering_exclude_the_purchase(footnotes: str) -> None:
    assert describes_offering(footnotes)
    assert first_exclusion(purchase(footnotes=footnotes), filing(), issuer()) == "OFFERING_WORDS"


@pytest.mark.parametrize(
    "footnotes",
    [
        None,
        "",
        "The price reported is a weighted average of purchases from $12.40 to $12.60.",
        "Held by a trust for the benefit of the reporting person's children.",
        # Whole words only: these contain an offering word's letters but are not one.
        "Purchased through the Unity Community Fund; the seller gave no warranty.",
        "The placement agent was not involved; this was a direct open-market purchase.",
        # Units and warrants named for reasons other than an offering (review of PR #39).
        "Includes 12,000 shares underlying restricted stock units previously granted.",
        "Each restricted stock unit represents a right to receive one share.",
        "Common units representing limited partner interests, bought on the open market.",
        "The reporting person also holds warrants to purchase 5,000 shares.",
    ],
)
def test_ordinary_footnotes_keep_the_purchase(footnotes: str | None) -> None:
    assert first_exclusion(purchase(footnotes=footnotes), filing(), issuer()) is None


@pytest.mark.parametrize(
    ("footnotes", "kind"),
    [
        (
            "These shares were acquired under the Issuer's Employee Stock Purchase Plan in"
            " transactions that were exempt under Rule 16b-3(c).",
            "employee",
        ),
        ("Purchased through the Company's 2019 employee stock purchase plan.", "employee"),
        ("Shares bought under the Employee Share Purchase Plan at a 15% discount.", "employee"),
        ("Acquired pursuant to the Issuer's ESPP.", "employee"),
        ("Purchases under the Company's Employee Stock Purchase Plans.", "employee"),
        # Ways of naming the plan the review of PR #59 listed.
        ("Acquired under the Employees' Stock Purchase Plan.", "employee"),
        ("Acquired under the Employees Stock Purchase Plan.", "employee"),
        ("Purchased through the Employee Stock Purchase Program.", "employee"),
        ("Purchased under the Employee Stock-Purchase Plan.", "employee"),
        ("Shares bought through the Company's ESPPs.", "employee"),
        ("Acquired under the Associate Stock Purchase Plan.", "employee"),
        # Negated in another sentence, and named again here: it counts.
        ("The shares were not sold. They were acquired under the ESPP.", "employee"),
        # A director's plan and a dividend reinvested, as 2026Q3 words them (tracker O17).
        ("Shares purchased through the Director Stock Purchase Plan.", "director"),
        ("Acquired under the Non-Employee Directors' Stock Purchase Plan.", "director"),
        ("Shares acquired from the Dividend Reinvestment Plan", "dividend reinvestment"),
        (
            "Purchase of shares through the Dividend Reinvestment and Stock Purchase Plan on"
            " 8/17/2026.",
            "dividend reinvestment",
        ),
        (
            "This transaction was the result of the automatic reinvestment of dividends received"
            " on shares of issuer common stock pursuant to a broker-sponsored dividend"
            " reinvestment plan.",
            "dividend reinvestment",
        ),
        (
            "Shares were acquired through dividend reinvestment on August 21, 2026.",
            "dividend reinvestment",
        ),
        ("Shares acquired under the Issuer's DRSPP.", "dividend reinvestment"),
        # A negating word too far back in its sentence to negate the plan (review of PR #62).
        (
            "Shares not previously reported were acquired through the Issuer's Dividend"
            " Reinvestment Plan.",
            "dividend reinvestment",
        ),
        (
            "These shares, which were not held in a 10b5-1 account, were acquired under the DRIP.",
            "dividend reinvestment",
        ),
    ],
)
def test_footnotes_naming_a_company_plan_exclude_the_purchase(footnotes: str, kind: str) -> None:
    assert company_plan_kinds(footnotes) == {kind}
    assert describes_company_plan(footnotes)
    assert first_exclusion(purchase(footnotes=footnotes), filing(), issuer()) == "COMPANY_PLAN"


def test_a_directors_fees_spent_through_the_dividend_plan_are_one_reason_of_two_kinds() -> None:
    # As 2026Q3 words it, for twelve purchases: a director's fees spent through the company's
    # dividend reinvestment and stock purchase plan — one purchase, one reason.
    footnotes = (
        "The reported transaction was effected pursuant to a prior election made by the Reporting"
        " Person to use a portion of his director compensation to purchase shares of common stock"
        " through participation in the Issuer's Dividend Reinvestment and Stock Purchase Plan."
    )
    assert company_plan_kinds(footnotes) == {"director", "dividend reinvestment"}
    assert first_exclusion(purchase(footnotes=footnotes), filing(), issuer()) == "COMPANY_PLAN"


@pytest.mark.parametrize(
    "footnotes",
    [
        # A trading plan, and a plan of no named kind.
        "Purchased under a Rule 10b5-1 trading plan adopted by the reporting person.",
        "Shares purchased under a stock purchase plan.",
        # Not decided by the owner, so the method scores them (tracker O17): a retirement plan,
        # and a buying programme in the open market.
        "Shares purchased through 401(k) plan.",
        "The shares were purchased in the open market as part of the management share purchase"
        " plan announced by the Company.",
        # Whole words only.
        "The reporting person is an employee of the Issuer's subsidiary.",
        "Shares purchased on the open market; the ESPPX fund is unrelated.",
        "Purchased in the open market from the DRIPPING Springs fund.",
        # A mention the sentence itself negates (review of PR #59).
        "Purchased in the open market and not pursuant to the Issuer's Employee Stock Purchase"
        " Plan.",
        "The total excludes shares later acquired under the ESPP.",
        "Bought on the open market, other than the shares held in the ESPP.",
        "Bought in the open market; the reporting person does not take part in the dividend"
        " reinvestment plan.",
        "Purchased in the open market, not through the Director Stock Purchase Plan.",
        # Cash the insider chose to put in through a dividend plan, as 2026Q3 words it: no
        # dividend reinvested (review of PR #62).
        "Voluntary Cash for DRIP.",
        "Purchases made with optional cash contribution pursuant to the RGC Resources, Inc."
        " Dividend Reinvestment and Stock Purchase Plan.",
        # A direct stock purchase plan is no plan of the decided kinds.
        "Purchased through the Issuer's DSPP.",
        "Purchased through the Issuer's direct stock purchase plan.",
        # Leaving a plan, said shortly before naming it.
        "Purchased in the open market following the reporting person's withdrawal from the"
        " dividend reinvestment plan.",
        "Bought in the open market after the reporting person opted out of the DRIP.",
    ],
)
def test_footnotes_that_name_no_company_plan_keep_the_purchase(footnotes: str) -> None:
    assert company_plan_kinds(footnotes) == frozenset()
    assert not describes_company_plan(footnotes)
    assert first_exclusion(purchase(footnotes=footnotes), filing(), issuer()) is None


def test_the_recorded_espp_purchase_of_bolt_biotherapeutics_is_excluded() -> None:
    # t08's example, read from the recorded data set as the collection reads it: 637 shares at
    # $3.88 on 5 June 2026, its coding's footnote naming the plan (tracker O15).
    facts = bulk.read_quarter(SEC_QUARTER.read_bytes())
    (bought,) = [p for p in facts.purchases if p.accession == BOLT]
    (filed,) = [f for f in facts.filings if f.accession == BOLT]
    (company,) = [i for i in facts.issuers if i.cik == filed.issuer_cik]
    assert (bought.transaction_date, bought.shares, bought.price) == (date(2026, 6, 5), 637.0, 3.88)
    assert first_exclusion(bought, filed, company) == "COMPANY_PLAN"


@pytest.mark.parametrize(
    "as_filed",
    [None, "", "  ", "NONE", "none", "None.", "N/A", "NA", "N.A.", "-", "--", "Not Applicable"],
)
def test_a_vanished_company_with_no_ticker_as_filed_is_no_company(as_filed: str | None) -> None:
    excluded = first_exclusion(purchase(ticker_as_filed=as_filed), filing(), issuer(**VANISHED))
    assert excluded == "NO_COMPANY"


@pytest.mark.parametrize("as_filed", ["OLDT", "BRK.B", " oldt "])
def test_a_vanished_company_with_a_ticker_as_filed_is_kept(as_filed: str) -> None:
    # Priced from the free source by that ticker (sad.md §4) — whether it has prices is later.
    excluded = first_exclusion(purchase(ticker_as_filed=as_filed), filing(), issuer(**VANISHED))
    assert excluded is None


def test_a_blank_ticker_in_the_map_is_read_as_vanished() -> None:
    company = issuer(ticker="  ", exchange=None)
    assert first_exclusion(purchase(ticker_as_filed=None), filing(), company) == "NO_COMPANY"


def test_a_living_company_needs_no_ticker_as_filed() -> None:
    # The current map's ticker prices it; what the filer typed does not matter.
    assert first_exclusion(purchase(ticker_as_filed=None), filing(), issuer()) is None


@pytest.mark.parametrize(
    ("bought", "excluded"),
    [
        (date(2033, 11, 18), "DATED_AFTER_FILING"),  # as in a filing of 18 November 2022
        (date(2026, 10, 10), "DATED_AFTER_FILING"),  # a day after it: as impossible
        (date(2026, 10, 9), None),  # the day it was filed: a Form 4 may be
        (date(2026, 10, 1), None),
    ],
)
def test_a_purchase_dated_after_its_own_filing_is_excluded(
    bought: date, excluded: str | None
) -> None:
    # The filing is dated 9 October 2026 (tracker O19: 47 of 317,663 in the history).
    assert first_exclusion(purchase(transaction_date=bought), filing(), issuer()) == excluded


# ------------------------------------------------------------------------ the first one wins
EVERYTHING_WRONG = {
    "price": None,
    "footnotes": "Bought in the private placement, and under the Employee Stock Purchase Plan.",
    "ticker_as_filed": None,
    # The filing is dated 9 October 2026: a decade later is a typo'd year (tracker O19).
    "transaction_date": date(2036, 10, 8),
}
# Repairing the offering leaves the plan's words; repairing the plan leaves no footnotes at all.
FOOTNOTES_AFTER = {"offering": "Bought under the Employee Stock Purchase Plan.", "plan": None}


REPAIRS: list[tuple[tuple[str, ...], FactExclusion | None]] = [
    ((), "NOT_A_PRICE"),
    (("price",), "AMENDED"),
    (("price", "form_type"), "OFFERING_WORDS"),
    (("price", "form_type", "offering"), "COMPANY_PLAN"),
    (("price", "form_type", "offering", "plan"), "NO_COMPANY"),
    (("price", "form_type", "offering", "plan", "company"), "DATED_AFTER_FILING"),
    (("price", "form_type", "offering", "plan", "company", "transaction_date"), None),
]


@pytest.mark.parametrize(("fixed", "expected"), REPAIRS)
def test_the_first_reason_that_applies_wins(
    fixed: tuple[str, ...], expected: FactExclusion | None
) -> None:
    # Start from a purchase every reason applies to, and repair one reason at a time, in order.
    wrong = {k: v for k, v in EVERYTHING_WRONG.items() if k not in fixed}
    for step in ("offering", "plan"):
        if step in fixed:
            wrong["footnotes"] = FOOTNOTES_AFTER[step]
    bought = purchase(**wrong)
    filed = filing(form_type="4" if "form_type" in fixed else "4/A")
    company = issuer() if "company" in fixed else issuer(**VANISHED)
    assert first_exclusion(bought, filed, company) == expected


# ------------------------------------------------------------------------ inputs and contract
def test_a_purchase_from_another_filing_is_refused() -> None:
    with pytest.raises(ValueError, match="do not belong together"):
        first_exclusion(purchase(), filing(accession="0000000001-26-000002"), issuer())


def test_a_filing_of_another_company_is_refused() -> None:
    with pytest.raises(ValueError, match="do not belong together"):
        first_exclusion(purchase(), filing(), issuer(cik="0000000009"))


def test_the_reasons_are_the_ones_the_data_model_lists_in_its_order() -> None:
    # The first reason that applies is the one recorded, so the order is part of the method.
    text = DATA_MODEL.read_text(encoding="utf-8")
    listed = re.search(r"Reasons in version 1, validated in code: ([A-Z_,\s-]+)\.", text)
    assert listed is not None
    reasons = [r.strip(" -\n") for r in listed.group(1).split(",")]
    assert reasons == [*get_args(FactExclusion), *get_args(PriceExclusion)]
    # And the order first_exclusion applies them in, as the repairs above walk it, is the same.
    assert [reason for _, reason in REPAIRS if reason] == list(get_args(FactExclusion))
    assert set(reasons) == set(get_args(ExclusionReason))


def test_the_calendar_and_the_day_range_are_left_for_later() -> None:
    assert get_args(PriceExclusion) == ("NOT_A_SESSION", "OUTSIDE_DAY_RANGE")
    assert set(get_args(ExclusionReason)) - set(get_args(FactExclusion)) == set(
        get_args(PriceExclusion)
    )
