"""A candidate's dividend, its yield and its marks (candidates-additions t03; PRD AC-01 - AC-03).
Figures made here, synthetic identifiers only."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from tests.test_candidates_checks import ACCESSION, UNKNOWN, known
from trading_agent.candidates.dividends import Dividend, Used, dividend, reads_quarters
from trading_agent.candidates.figures import FiscalQuarter, Known, NoDividend, ReportQuarters

END = date(2026, 9, 30)
VALUE = 15.2e9  # the row's market value
RATIOS = {"jump_ratio": 1.5, "cut_ratio": 0.5}


def _quarter(dividends: float | None, end: date) -> FiscalQuarter:
    paid = UNKNOWN if dividends is None else known(dividends, end)
    return FiscalQuarter(
        number=3,
        start=end - timedelta(days=90),
        end=end,
        revenue=known(100, end),
        operating_income=known(20, end),
        dividends=paid,
    )


def _latest(now: float | None, then: float | None) -> ReportQuarters:
    return ReportQuarters(
        accession=ACCESSION,
        form="10-Q",
        filed=END + timedelta(days=35),
        fiscal_year=2026,
        quarter=_quarter(now, END),
        year_before=_quarter(then, END - timedelta(days=365)),
    )


REGULAR = _latest(102.5e6, 100e6)
NONE = NoDividend(
    start=END - timedelta(days=364), end=END, accession=ACCESSION, form="10-Q", filed=END
)


def test_the_prds_example_pays_2_7_percent() -> None:
    got = dividend(known(410e6, END), known(400e6, END), REGULAR, VALUE, **RATIOS)
    assert (got.state, got.mark) == ("YES", None)
    assert got.dividend_yield == pytest.approx(0.027, abs=5e-4)
    # The figure it stands on, named, with its filing (N7).
    assert [(u.name, u.figure.value) for u in got.used] == [("dividends_paid", 410e6)]


def test_none_reported_is_no() -> None:
    got = dividend(NONE, NONE, None, VALUE, **RATIOS)
    assert (got.state, got.dividend_yield, got.mark) == ("NO", None, None)
    # "no" read from an absence cites the report that shows none (AC-02, N7).
    assert got.used == (Used(name="no_dividend_reported", figure=NONE),)


def test_a_sum_of_zero_is_no_with_the_figure_behind_it() -> None:
    # Paid early in the fiscal year and none since: none over the twelve months, by the sum.
    zero = known(0, END)
    got = dividend(zero, known(400e6, END), REGULAR, VALUE, **RATIOS)
    assert got.state == "NO" and got.used == (Used(name="dividends_paid", figure=zero),)


def test_unknown_is_unknown_never_no_and_never_zero() -> None:
    got = dividend(UNKNOWN, known(400e6, END), REGULAR, VALUE, **RATIOS)
    assert (got.state, got.dividend_yield) == ("UNKNOWN", None)
    assert got.why == "dividends paid: NOT_FOR_PERIOD"


def test_a_yield_that_cannot_be_right_is_not_shown() -> None:
    got = dividend(known(20e9, END), known(400e6, END), REGULAR, VALUE, **RATIOS)
    assert got.state == "UNKNOWN" and got.why == "a yield of 132% cannot be right"


def test_a_special_payment_is_marked_a_one_off() -> None:
    # Costco's kind: a special dividend lifts twelve months far above the twelve before.
    got = dividend(known(2.7e9, END), known(0.6e9, END), REGULAR, VALUE, **RATIOS)
    assert got.mark == "ONE_OFF"
    assert [(u.name, u.figure.value) for u in got.used] == [
        ("dividends_paid", 2.7e9),
        ("dividends_paid_before", 0.6e9),
    ]


def test_exactly_half_again_is_not_a_jump() -> None:
    assert dividend(known(600, END), known(400, END), REGULAR, 1e5, **RATIOS).mark is None
    assert dividend(known(601, END), known(400, END), REGULAR, 1e5, **RATIOS).mark == "ONE_OFF"


def test_a_cut_is_marked_from_the_latest_quarter() -> None:
    got = dividend(known(410e6, END), known(400e6, END), _latest(40e6, 100e6), VALUE, **RATIOS)
    assert got.mark == "CUT"
    assert [(u.name, u.figure.value) for u in got.used] == [
        ("dividends_paid", 410e6),
        ("dividends_quarter", 40e6),
        ("dividends_quarter_year_before", 100e6),
    ]


def test_exactly_half_is_not_a_cut() -> None:
    assert dividend(known(400, END), known(400, END), _latest(50, 100), 1e5, **RATIOS).mark is None
    assert dividend(known(400, END), known(400, END), _latest(49, 100), 1e5, **RATIOS).mark == "CUT"


def test_when_both_hold_the_cut_wins() -> None:
    got = dividend(known(2.7e9, END), known(0.6e9, END), _latest(10e6, 100e6), VALUE, **RATIOS)
    assert got.mark == "CUT"


@pytest.mark.parametrize(
    "latest",
    [
        None,
        _latest(40e6, None),  # the year before not known
        _latest(None, 100e6),  # this quarter not known
        _latest(0, 0),  # nothing paid a year before: nothing to cut from
        ReportQuarters(
            accession=ACCESSION, form="10-Q", filed=END, fiscal_year=None,
            quarter=_quarter(40e6, END), year_before=None,
        ),
    ],
)  # fmt: skip
def test_no_mark_without_both_of_its_figures(latest: ReportQuarters | None) -> None:
    got = dividend(known(410e6, END), UNKNOWN, latest, VALUE, **RATIOS)
    assert (got.state, got.mark) == ("YES", None)


def test_nothing_paid_before_is_no_jump_to_mark() -> None:
    got = dividend(known(410e6, END), NONE, REGULAR, VALUE, **RATIOS)
    assert got.mark is None


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "YES"},  # no yield
        {"state": "NO", "dividend_yield": 0.01},
        {"state": "NO", "mark": "CUT"},
        {"state": "UNKNOWN"},  # no reason
        {"state": "NO", "why": "x"},
    ],
)
def test_a_dividend_is_as_its_state_says(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Dividend.model_validate(fields)


def test_a_known_is_what_the_used_figures_are() -> None:
    got = dividend(known(410e6, END), known(400e6, END), REGULAR, VALUE, **RATIOS)
    assert all(isinstance(u.figure, Known) and u.figure.sources for u in got.used)


def test_only_none_reported_is_named_so() -> None:
    with pytest.raises(ValidationError, match="no dividend reported"):
        Used(name="no_dividend_reported", figure=known(0, END))
    with pytest.raises(ValidationError, match="no dividend reported"):
        Used(name="dividends_paid", figure=NONE)


@pytest.mark.parametrize(
    ("twelve_months", "reads"),
    [(known(410e6, END), True), (known(0, END), False), (NONE, False), (UNKNOWN, False)],
)
def test_the_quarters_are_read_for_dividends_paid_alone(twelve_months: object, reads: bool) -> None:
    # Only a dividend paid can be marked a cut, so only its quarters are framed (the caller's read).
    assert reads_quarters(twelve_months) is reads  # type: ignore[arg-type]
