"""Insider labels, method version 1 (Iter 4 t15; CONTEXT.md, PRD AC-11).

Synthetic identifiers only (data-model.md § Test fixtures). Every label below is for 2026 unless a
test says otherwise, so the three years that count are 2023, 2024 and 2025.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import get_args

import pytest

from trading_agent.scoring.labels import Label, insider_label
from trading_agent.scoring.method import METHOD_VERSION, SIGNALS_OF, SIGNALS_VERSION
from trading_agent.state.schema import DISCLOSURES_V1
from trading_agent.state.disclosure_store import TradeMonth

INSIDER = "0000000002"
SRC = Path(__file__).resolve().parents[1] / "src" / "trading_agent"


def traded(*year_months: tuple[int, int], owner: str = INSIDER) -> list[TradeMonth]:
    return [TradeMonth(owner_cik=owner, year=y, month=m) for y, m in year_months]


# ------------------------------------------------------------------------ unclassified
def test_no_trades_at_all_is_unclassified() -> None:
    assert insider_label(2026, []) == "UNCLASSIFIED"


@pytest.mark.parametrize(
    ("months", "missing"),
    [
        (traded((2024, 3), (2025, 3)), "the first year of the window"),
        (traded((2023, 3), (2025, 3)), "the middle year"),
        (traded((2023, 3), (2024, 3)), "the last year before the label's"),
    ],
)
def test_a_year_without_a_trade_leaves_the_insider_unclassified(
    months: list[TradeMonth], missing: str
) -> None:
    assert insider_label(2026, months) == "UNCLASSIFIED", missing


def test_the_labels_own_year_does_not_count() -> None:
    # 2026's trades would fill the gap in 2025, but a label cannot know the year it applies to.
    assert insider_label(2026, traded((2023, 3), (2024, 3), (2026, 3))) == "UNCLASSIFIED"


def test_a_year_before_the_window_does_not_count() -> None:
    assert insider_label(2026, traded((2022, 3), (2024, 3), (2025, 3))) == "UNCLASSIFIED"


# ------------------------------------------------------------------------ routine / opportunistic
def test_the_same_month_in_each_of_the_three_years_is_routine() -> None:
    assert insider_label(2026, traded((2023, 3), (2024, 3), (2025, 3))) == "ROUTINE"


def test_one_shared_month_among_many_is_enough_for_routine() -> None:
    months = traded((2023, 1), (2023, 6), (2024, 2), (2024, 6), (2025, 6), (2025, 11))
    assert insider_label(2026, months) == "ROUTINE"


def test_a_trade_each_year_in_different_months_is_opportunistic() -> None:
    assert insider_label(2026, traded((2023, 3), (2024, 3), (2025, 4))) == "OPPORTUNISTIC"


def test_the_same_month_in_two_of_the_three_years_is_opportunistic() -> None:
    months = traded((2023, 3), (2024, 3), (2025, 4), (2025, 9))
    assert insider_label(2026, months) == "OPPORTUNISTIC"


def test_a_routine_month_outside_the_window_does_not_make_routine() -> None:
    # March in 2022, 2023 and 2024 — three in a row, but 2022 is not one of 2026's years.
    months = traded((2022, 3), (2023, 3), (2024, 3), (2025, 4))
    assert insider_label(2026, months) == "OPPORTUNISTIC"


# ------------------------------------------------------------------------ year by year
# One insider's whole history, and the label it gives each year as the window slides over it:
# 2019 nothing; 2020-2022 every March; 2023 May; 2024 nothing; 2025-2027 every May.
HISTORY = traded(
    (2020, 3), (2021, 3), (2022, 3), (2023, 5), (2025, 5), (2026, 5), (2027, 5)
)
BY_YEAR: dict[int, Label] = {
    2022: "UNCLASSIFIED",  # 2019 has no trade
    2023: "ROUTINE",  # 2020-2022: March each year
    2024: "OPPORTUNISTIC",  # 2021-2023: March, March, May
    2025: "UNCLASSIFIED",  # 2022-2024: 2024 has none
    2026: "UNCLASSIFIED",  # 2023-2025: 2024 has none
    2027: "UNCLASSIFIED",  # 2024-2026: 2024 has none
    2028: "ROUTINE",  # 2025-2027: May each year
}


@pytest.mark.parametrize(("year", "expected"), BY_YEAR.items())
def test_labels_year_by_year_over_one_history(year: int, expected: Label) -> None:
    assert insider_label(year, HISTORY) == expected


# ------------------------------------------------------------------------ inputs
def test_months_may_come_from_a_one_pass_iterable() -> None:
    def stream() -> Iterator[TradeMonth]:
        yield from traded((2023, 3), (2024, 3), (2025, 3))

    assert insider_label(2026, stream()) == "ROUTINE"


def test_a_repeated_month_changes_nothing() -> None:
    months = traded((2023, 3), (2023, 3), (2024, 3), (2025, 3))
    assert insider_label(2026, months) == "ROUTINE"


def test_months_of_two_insiders_are_refused() -> None:
    months = traded((2023, 3), (2024, 3)) + traded((2025, 3), owner="0000000003")
    with pytest.raises(ValueError, match="2 insiders"):
        insider_label(2026, months)


# ------------------------------------------------------------------------ the method's contract
def test_the_labels_are_the_ones_the_schema_accepts() -> None:
    table = next(s for s in DISCLOSURES_V1 if "TABLE IF NOT EXISTS insider_labels" in s)
    allowed = re.search(r"CHECK \(label IN \(([^)]*)\)\)", table)
    assert allowed is not None
    assert set(re.findall(r"'([A-Z]+)'", allowed.group(1))) == set(get_args(Label))


def test_the_method_version_is_defined_once() -> None:
    definitions = [
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
        and target.id in ("METHOD_VERSION", "SIGNALS_OF", "SIGNALS_VERSION")
    ]
    assert definitions == ["scoring/method.py"] * 3
    # Version 2 changed only the verdict (ADR 0018): its signals are version 1's.
    assert (METHOD_VERSION, SIGNALS_VERSION) == (2, 1)


def test_every_method_version_names_the_signals_it_reads() -> None:
    # The mapping only grows: each version reads its own signals or an earlier version's, never a
    # later one's, and a stored verdict's version keeps naming the same signals.
    assert list(SIGNALS_OF) == list(range(1, METHOD_VERSION + 1))
    assert all(1 <= SIGNALS_OF[v] <= v for v in SIGNALS_OF)
    assert list(SIGNALS_OF.values()) == sorted(SIGNALS_OF.values())
    assert SIGNALS_OF[1] == 1 and SIGNALS_OF[2] == 1
