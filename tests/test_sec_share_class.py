"""The SEC map's spelling of a share class, read alike by the universe and the broker (t20)."""

from __future__ import annotations

import pytest

from trading_agent.sec.share_class import NOT_A_CLASS, ShareClass, share_class


@pytest.mark.parametrize(
    ("ticker", "found"),
    [
        ("BRK-B", ShareClass("BRK", "B")),
        ("MOG-A", ShareClass("MOG", "A")),
        ("X2-A", ShareClass("X2", "A")),
        ("BRK.X-A", ShareClass("BRK.X", "A")),
        ("BRK", None),
        ("BRK.B", None),
        ("CDR-PB", None),
        ("ACAC-WT", None),
        ("A-B-C", None),
        ("BRK-", None),
        ("-B", None),
        ("BRK-1", None),
    ],
)
def test_one_letter_after_a_dash_is_a_class(ticker: str, found: ShareClass | None) -> None:
    assert share_class(ticker) == found


@pytest.mark.parametrize("letter", sorted(NOT_A_CLASS))
def test_a_preferred_unit_warrant_right_or_when_issued_letter_is_no_class(letter: str) -> None:
    assert share_class(f"XYZ-{letter}") is None
