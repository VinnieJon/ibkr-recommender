"""What the store keeps from one reported filing, whichever source reported it (Iter 4 t08, t09;
CONTEXT.md: insider purchase; PRD AC-08). Synthetic filings, as data-model.md § Test fixtures asks.
"""

from __future__ import annotations

import math
from datetime import date

import pytest
from structlog.testing import capture_logs

from trading_agent.sec import bulk
from trading_agent.sec.filing import (
    Line,
    Owner,
    Reported,
    facts,
    number,
    ordered_footnotes,
    owner_cik,
)

DIRECTOR = Owner(cik="0000000002", name="Test Director", director=True, officer=False)


def reported(
    *lines: Line, owners: tuple[Owner, ...] = (DIRECTOR,), ticker: str | None = "TEST"
) -> Reported:
    return Reported(
        accession="0000000001-26-000001",
        document_type="4",
        filed_date=date(2026, 10, 1),
        accepted_at=None,
        issuer_cik="0000000001",
        issuer_name="Test Company",
        ticker=ticker,
        owners=owners,
        lines=lines,
    )


def line(n: int = 1, code: str = "P", **values: object) -> Line:
    fields: dict[str, object] = {
        "line_no": n,
        "code": code,
        "transaction_date": date(2026, 9, 30),
        "shares": 100.0,
        "price": 10.0,
        "acquired": True,
    }
    fields.update(values)
    return Line.model_validate(fields)


@pytest.mark.parametrize(
    ("held", "mark"), [(frozenset({"TEST"}), True), (frozenset({"OTHER"}), False), (None, None)]
)
def test_a_purchase_is_marked_held_only_when_the_broker_was_read(
    held: frozenset[str] | None, mark: bool | None
) -> None:
    (purchase,) = facts([reported(line())], held=held).purchases
    assert purchase.held_in_paper is mark


def test_a_ticker_as_filed_is_matched_without_case_or_spaces() -> None:
    (purchase,) = facts([reported(line(), ticker=" test ")], held=frozenset({"TEST"})).purchases
    assert (purchase.ticker_as_filed, purchase.held_in_paper) == ("test", True)
    (blank,) = facts([reported(line(), ticker="  ")]).purchases
    assert blank.ticker_as_filed is None


@pytest.mark.parametrize(
    ("filed", "mark"),
    [("BRK-B", True), ("BRK.B", True), ("brk b", True), ("BRKB", False), ("BRK-A", False)],
)
def test_a_class_share_the_broker_spells_with_a_space_is_held(filed: str, mark: bool) -> None:
    # The broker reports Berkshire's class B as `BRK B`; a filing types it its own way (t20).
    (purchase,) = facts([reported(line(), ticker=filed)], held=frozenset({"BRK B"})).purchases
    assert purchase.held_in_paper is mark


def test_a_filing_without_an_open_market_line_stores_nothing() -> None:
    got = facts([reported(line(code="A"), line(2, code="M"))])
    assert (got.filings, got.purchases, got.trade_months, got.insiders) == ((), (), (), ())
    assert (got.no_insider, got.trade_lines) == (0, 0)


@pytest.mark.parametrize(
    "values",
    [
        {"transaction_date": None},
        # A filer's typo for 2013, as in 2013Q2: no date, not a purchase in year 13.
        {"transaction_date": date(13, 5, 8)},
        {"transaction_date": date(2101, 1, 2)},
        {"shares": None},
        {"shares": 0.0},
        {"acquired": False},
    ],
)
def test_a_p_line_that_cannot_be_a_purchase_is_counted(values: dict[str, object]) -> None:
    got = facts([reported(line(**values))])
    assert (got.purchases, got.filings, got.malformed) == ((), (), 1)


@pytest.mark.parametrize("day", [None, date(13, 5, 8), date(1989, 12, 31), date(2101, 1, 2)])
def test_a_line_without_a_date_a_month_can_name_marks_no_month(day: date | None) -> None:
    # The 2013Q2 sale dated '08-MAY-0013' refused its trade month, and the first collection on the
    # host with it (t23, 2026-10-17): it costs that line alone.
    with capture_logs() as logs:
        got = facts([reported(line(code="S", transaction_date=day), line(2, code="S"))])
    assert {(m.year, m.month) for m in got.trade_months} == {(2026, 9)}
    assert got.trade_lines == 2
    misdated = [e for e in logs if e["event"] == "insider_line_misdated"]
    if day is None:
        assert misdated == []  # a blank is no news
    else:
        (event,) = misdated
        assert (event["line_no"], event["code"]) == (1, "S")
        assert event["transaction_date"] == day.isoformat()


@pytest.mark.parametrize("day", [date(1990, 1, 1), date(2100, 12, 31)])
def test_the_first_and_last_year_a_month_can_name_are_dates(day: date) -> None:
    filed = reported(line(transaction_date=day), line(2, code="S", transaction_date=day))
    got = facts([filed.model_copy(update={"filed_date": day})])
    assert {(m.year, m.month) for m in got.trade_months} == {(day.year, day.month)}
    (purchase,) = got.purchases
    assert purchase.transaction_date == day


def test_a_line_dated_after_its_filing_marks_no_month_but_its_purchase_is_kept() -> None:
    # O19: '2033' in a filing of 2022 — the purchase is stored for the method to exclude and count,
    # but neither line marks a month that never happened. Filed on 1 October 2026.
    later = date(2036, 10, 1)
    with capture_logs() as logs:
        got = facts([reported(line(transaction_date=later), line(2, code="S", transaction_date=later),
                              line(3, code="S"))])
    assert {(m.year, m.month) for m in got.trade_months} == {(2026, 9)}
    (purchase,) = got.purchases
    assert purchase.transaction_date == later and got.malformed == 0
    misdated = [e for e in logs if e["event"] == "insider_line_misdated"]
    assert [(e["line_no"], e["filed_date"]) for e in misdated] == [(1, "2026-10-01"), (2, "2026-10-01")]


def test_a_filing_a_fact_model_refuses_costs_only_itself() -> None:
    # Any refused value, not only a date: here a share count no Purchase accepts.
    refused = reported(line(shares=math.inf)).model_copy(update={"accession": "0000000001-26-000002"})
    with capture_logs() as logs:
        got = facts([refused, reported(line())])
    assert [f.accession for f in got.filings] == ["0000000001-26-000001"]
    assert len(got.purchases) == 1 and got.trade_lines == 1
    (event,) = [e for e in logs if e["event"] == "insider_filing_unreadable"]
    assert event["accession"] == "0000000001-26-000002" and "ValidationError" in event["why"]
    assert got.refused == 1  # counted, for the rule on a day or a quarter mostly lost


def test_a_missing_price_is_kept_for_the_method_to_judge() -> None:
    (purchase,) = facts([reported(line(price=None))]).purchases
    assert purchase.price is None  # NOT_A_PRICE, counted by t15


def test_an_officer_is_an_officer() -> None:
    officer = Owner(cik="0000000003", name="Test Officer", director=False, officer=True)
    (purchase,) = facts([reported(line(), owners=(officer,))]).purchases
    assert purchase.role == "OFFICER"


def test_footnotes_are_joined_in_order_and_none_is_none() -> None:
    (noted,) = facts([reported(line(footnotes=("First.", "Second.")))]).purchases
    assert noted.footnotes == "First.\nSecond."
    (plain,) = facts([reported(line())]).purchases
    assert plain.footnotes is None


def test_footnotes_read_alike_from_either_source() -> None:
    # The quarterly sets list a field's ids in any order ('F4, F3') and keep line breaks; the
    # Form 4 lists them in document order. Both give the same text.
    notes = {"F1": "One.", "F3": "Three,\n  wrapped.", "F4": "Four.", "F10": "Ten."}
    assert ordered_footnotes(["F4", "F3", "F10", "F1", "F3", "F9"], notes) == (
        "One.",
        "Three, wrapped.",
        "Four.",
        "Ten.",
    )


@pytest.mark.parametrize(
    ("text", "cik"), [("1468748", "0001468748"), (" 0000849145 ", "0000849145")]
)
def test_a_cik_is_zero_padded(text: str, cik: str) -> None:
    assert owner_cik(text) == cik


@pytest.mark.parametrize("text", ["", "12345678901", "ABC"])
def test_a_cik_that_is_not_one_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="not a CIK"):
        owner_cik(text)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("31-JUL-2026", date(2026, 7, 31)),
        ("31-jul-2026", date(2026, 7, 31)),
        ("", None),
        ("2026-07-31", None),
        ("31-JUN-2026", None),
        # A filer's typo, read as written; the facts builder treats it as no date.
        ("08-MAY-0013", date(13, 5, 8)),
    ],
)
def test_the_data_sets_dates(text: str, day: date | None) -> None:
    assert bulk._date(text) == day


@pytest.mark.parametrize(
    ("text", "value"),
    [("16514.0", 16514.0), ("", None), ("n/a", None), ("nan", None), ("inf", None)],
)
def test_the_data_sets_numbers(text: str, value: float | None) -> None:
    assert number(text) == value
