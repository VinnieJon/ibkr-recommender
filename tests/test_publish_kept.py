"""A kept row's price note (Iter 7 t04, ADR 0023): the broker listed no positions, said beside the
row's own reason for having no new price — never a peak it lacks."""

from __future__ import annotations

import pytest

from trading_agent.publish import KEPT_WORDS, NO_LAST_PRICE, position_views
from trading_agent.state.store import Holding, PeakRecord
from trading_agent.trailing import resolve


@pytest.mark.parametrize(
    ("peak", "note"),
    [
        pytest.param(
            PeakRecord(peak=120.0, last_price=110.0, last_as_of=None, closed=False),
            "no new price: the broker listed no positions; kept until the next reading",
            id="a peak and its last price",
        ),
        pytest.param(
            None,
            "no price yet: the broker listed no positions; kept until the next reading",
            id="never priced",
        ),
        pytest.param(
            PeakRecord(peak=120.0, last_price=None, last_as_of=None, closed=False),
            f"{NO_LAST_PRICE} — {KEPT_WORDS}",
            id="a peak with no last price",
        ),
    ],
)
def test_a_kept_row_says_the_broker_listed_none_beside_its_own_reason(
    peak: PeakRecord | None, note: str
) -> None:
    held = [Holding(symbol="WEBO", quantity=3, average_cost=90, price=None)]
    outcome = resolve(["WEBO"], None, {}, 8.0)
    peaks = {"WEBO": peak} if peak is not None else {}

    (view,) = position_views(held, {}, peaks, outcome, {}, kept=True)

    assert view.price_note == note


def test_a_row_not_kept_keeps_its_own_words() -> None:
    held = [Holding(symbol="WEBO", quantity=3, average_cost=90, price=None)]
    outcome = resolve(["WEBO"], None, {}, 8.0)
    peaks = {"WEBO": PeakRecord(peak=120.0, last_price=110.0, last_as_of=None, closed=False)}

    (view,) = position_views(held, {}, peaks, outcome, {})

    assert view.price_note == "no new price: the broker sent none"
