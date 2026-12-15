"""Revenue growth and its label (candidates-additions t03; PRD AC-04, AC-05). Figures made here,
synthetic identifiers only, with the checks tests' year builders."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from tests.test_candidates_checks import UNKNOWN, a_year, years
from trading_agent.candidates.growth import TOO_FEW_YEARS, Growth, growth

MIN = 0.10


def test_the_prds_example_is_growing() -> None:
    # AC-04: 3.32B three fiscal years before, 4.27B the year before, 4.80B the latest.
    got = growth(years({"revenue": 3.32e9}, {}, {"revenue": 4.27e9}, {"revenue": 4.80e9}), MIN)
    assert got.last_year == pytest.approx(0.124, abs=5e-4)
    assert got.cagr3 == pytest.approx(0.131, abs=5e-4)
    assert got.label == "GROWING"
    # The three revenues it stands on, newest first, each with its filing.
    assert [r.value for r in got.revenues] == [4.80e9, 4.27e9, 3.32e9]
    assert all(r.sources for r in got.revenues)


def test_compound_not_a_plain_average_of_yearly_rates() -> None:
    # -20%, -10%, then +45%: the yearly rates average +5%; the compound rate is about +1.4%.
    got = growth(years({"revenue": 100}, {"revenue": 80}, {"revenue": 72}, {"revenue": 104.4}), MIN)
    assert got.cagr3 == pytest.approx((104.4 / 100) ** (1 / 3) - 1)
    assert got.label == "STEADY"


@pytest.mark.parametrize(
    ("revenues", "label"),
    [
        ((100, 110, 121, 133.1), "GROWING"),  # exactly 10% a year
        ((100, 110, 121, 133.0), "STEADY"),  # a hair under 10%
        ((100, 120, 150, 140), "STEADY"),  # 12% a year, but last year down: not growing
        ((100, 98, 97, 99.9), "SHRINKING"),  # last year up, the three years down
        ((100, 100, 100, 100), "STEADY"),
    ],
)
def test_the_label_by_its_rule(revenues: tuple[float, ...], label: str) -> None:
    got = growth(years(*({"revenue": r} for r in revenues)), MIN)
    assert got.label == label


def test_the_threshold_is_the_settings() -> None:
    four = years({"revenue": 100}, {"revenue": 105}, {"revenue": 110}, {"revenue": 116})
    assert growth(four, 0.05).label == "GROWING"
    assert growth(four, 0.06).label == "STEADY"


def test_too_few_years_gives_what_it_can_and_no_label() -> None:
    # AC-05: two fiscal years — last year's growth, but no three-year average.
    got = growth(years({"revenue": 100}, {"revenue": 112}), MIN)
    assert got.last_year == pytest.approx(0.12)
    assert (got.cagr3, got.cagr3_why, got.label) == (None, TOO_FEW_YEARS, None)
    assert [r.value for r in got.revenues] == [112, 100]


def test_no_years_at_all() -> None:
    got = growth([], MIN)
    assert (got.last_year_why, got.cagr3_why, got.label, got.revenues) == (
        TOO_FEW_YEARS, TOO_FEW_YEARS, None, (),
    )  # fmt: skip


@pytest.mark.parametrize(
    "changes",
    [
        ({"revenue": UNKNOWN}, {}, {}, {}),  # three years before: unknown
        ({"revenue": 0}, {}, {}, {}),  # three years before: nothing to grow from
        ({"revenue": -5}, {}, {}, {}),
    ],
)
def test_an_unknown_or_empty_year_is_unknown_never_zero(changes: tuple[dict, ...]) -> None:
    got = growth(years(*changes), MIN)
    assert got.last_year == 0.0  # the latest two are known
    assert (got.cagr3, got.cagr3_why, got.label) == (None, "UNKNOWN", None)


def test_an_unknown_latest_revenue_leaves_both_unknown() -> None:
    got = growth(years({}, {}, {}, {"revenue": UNKNOWN}), MIN)
    assert (got.last_year_why, got.cagr3_why, got.label, got.revenues) == (
        "UNKNOWN", "UNKNOWN", None, (),
    )  # fmt: skip


def test_a_missing_year_is_not_bridged() -> None:
    # Fiscal years to 2021, 2022 and 2025: no year ends near 2024, so no last-year growth.
    got = growth(
        [
            a_year(date(2021, 12, 31)),
            a_year(date(2022, 12, 31), revenue=100),
            a_year(date(2025, 12, 31), revenue=130),
        ],
        MIN,
    )
    assert (got.last_year, got.last_year_why) == (None, TOO_FEW_YEARS)
    assert got.cagr3 == pytest.approx((130 / 100) ** (1 / 3) - 1)
    assert got.label is None


def test_a_52_week_calendar_still_finds_its_years() -> None:
    ends = [date(2022, 1, 1), date(2022, 12, 31), date(2023, 12, 30), date(2024, 12, 28)]
    got = growth([a_year(e, revenue=r) for e, r in zip(ends, (100, 110, 121, 133.1), strict=True)],
                 MIN)  # fmt: skip
    assert got.label == "GROWING"


def test_a_figure_or_its_reason() -> None:
    with pytest.raises(ValidationError, match="never both"):
        Growth(last_year=0.1, cagr3=None, label=None, last_year_why="UNKNOWN", cagr3_why="UNKNOWN")
    with pytest.raises(ValidationError, match="never both"):
        Growth(last_year=None, cagr3=None, label=None, cagr3_why="UNKNOWN")
    with pytest.raises(ValidationError, match="stands on both"):
        Growth(last_year=0.1, cagr3=None, label="STEADY", cagr3_why=TOO_FEW_YEARS)


def test_a_reason_is_a_code_never_the_words() -> None:
    # The codes candidates.db stores; the tab alone puts them in words.
    assert (TOO_FEW_YEARS, "UNKNOWN") == ("TOO_FEW_YEARS", "UNKNOWN")
    with pytest.raises(ValidationError):
        Growth(last_year=0.1, cagr3=None, label=None, cagr3_why="too few years")
