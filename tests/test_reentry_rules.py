"""The post-sale watch's rules (post-sale watch t02; PRD AC-01 - AC-08, N2; ADR 0024).

Numbers are the PRD's own examples where it gives them: RUNE sold at 225, bought at 205, a low of
210 and a level of 226.80 at the default 8%.
"""

from __future__ import annotations

import random
from datetime import date
from typing import Any

import pytest

from trading_agent.reentry import (
    Keep,
    Known,
    PassOver,
    Refuse,
    SoldRow,
    Take,
    Typed,
    Wait,
    current_low,
    distance_pct,
    judge,
    level,
    parse_price,
    profit_per_share,
    is_no,
    same_price,
    session_low,
    sessions_since,
    signal_due,
    split_ratio,
    suggest,
    why,
)

LIMITS: dict[str, Any] = {"open_count": 1, "max_watches": 20, "typo_pct": 20.0}
# The cost is the broker's, at the last reading that listed the stock (ADR 0027).
SOLD = Known(held=False, ever_held=True, cost=205.0, last_price=225.42)


def _row(sold_at: Any = 225.0) -> SoldRow:
    return SoldRow(symbol="RUNE", sold_at=sold_at)


# ------------------------------------------------------------------------ typed values
@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        (225, 225.0),
        (225.5, 225.5),
        ("225.50", 225.5),
        ("225,50", 225.5),  # a decimal comma, as a Kyiv-locale sheet may keep it
        (" 225 ", 225.0),
        ("225.1234", 225.1234),
        ("1,000", None),  # a thousands separator is not a price
        ("225,505", None),
        ("225.12345", None),
        ("=A1", None),
        ("abc", None),
        (True, None),  # a tick box
        (None, None),
        (float("inf"), None),
    ],
)
def test_a_typed_price_is_read_as_a_number_or_nothing(cell: Any, expected: float | None) -> None:
    assert parse_price(cell) == expected


def test_two_prices_are_the_same_to_the_cent() -> None:
    assert same_price(225.0, 225.004)
    assert not same_price(225.0, 225.01)


REFUSALS: list[tuple[SoldRow, Known, dict[str, Any], str, str]] = [
    (_row(sold_at="abc"), SOLD, LIMITS, "not_a_number", "abc"),
    (_row(sold_at=0), SOLD, LIMITS, "not_positive", "0"),
    (_row(sold_at=-5), SOLD, LIMITS, "not_positive", "-5"),
    (_row(), SOLD.model_copy(update={"cost": None}), LIMITS, "no_cost", "225.0"),
    (_row(), Known(held=False, ever_held=False), LIMITS, "never_held", "225.0"),
    # 22.5 for 225: 90% from the agent's own last price.
    (_row(sold_at=22.5), SOLD, LIMITS, "far_from_last", "22.5"),
    (_row(sold_at=271.0), SOLD, LIMITS, "far_from_last", "271.0"),
    (
        _row(),
        Known(held=False, ever_held=True, cost=205.0, last_price=225.42, previous_sale_price=225.0),
        LIMITS,
        "same_as_before",
        "225.0",
    ),
    (_row(), SOLD, {**LIMITS, "open_count": 20}, "too_many", "225.0"),
]


@pytest.mark.parametrize(
    ("row", "known", "limits", "reason", "value"),
    REFUSALS,
    ids=[f"{r[3]}-{i}" for i, r in enumerate(REFUSALS)],
)
def test_a_value_the_agent_cannot_use_is_refused_with_its_reason(
    row: SoldRow, known: Known, limits: dict[str, Any], reason: str, value: str
) -> None:
    judged = judge(row, known, **limits)
    assert judged == Refuse(reason=reason, value=value)  # type: ignore[arg-type]
    assert isinstance(judged, Refuse) and judged.message == why(judged.reason)


def test_a_sale_price_within_the_typo_bound_is_taken() -> None:
    # 20% from 225.42 either way is taken: 180.34 and 270.50 lie inside it.
    for sale in (181.0, 270.0):
        assert isinstance(judge(_row(sold_at=sale), SOLD, **LIMITS), Take)


def test_a_new_sale_begins_a_watch() -> None:
    assert judge(_row(), SOLD, **LIMITS) == Take(
        typed=Typed(sale_price=225.0, avg_cost=205.0), changes_open=False
    )


def test_with_no_price_read_before_the_sale_there_is_no_typo_bound() -> None:
    known = Known(held=False, ever_held=True, cost=205.0)
    assert isinstance(judge(_row(sold_at=22.5), known, **LIMITS), Take)


def test_typed_before_the_sale_the_value_waits() -> None:
    held = Known(held=True, ever_held=True, cost=205.0)
    assert judge(_row(), held, **LIMITS) == Wait(typed=Typed(sale_price=225.0, avg_cost=205.0))


def test_a_sale_price_a_re_buy_ended_is_passed_over_while_held() -> None:
    held = Known(held=True, ever_held=True, cost=205.0, rebought_sale_price=225.0)
    assert judge(_row(), held, **LIMITS) == PassOver()
    # A new value typed while held again waits for the new paper sale.
    assert isinstance(judge(_row(sold_at=231.0), held, **LIMITS), Wait)


def test_the_open_watch_unchanged_is_kept() -> None:
    known = Known(
        held=False,
        ever_held=True,
        cost=205.0,
        last_price=225.42,
        open=Typed(sale_price=225, avg_cost=205),
    )
    assert judge(_row(sold_at="225,00"), known, **LIMITS) == Keep()
    # A cost typed before ADR 0027 stands: only the sale price is compared.
    other = known.model_copy(update={"cost": 180.46})
    assert judge(_row(), other, **LIMITS) == Keep()


def test_a_corrected_price_changes_the_open_watch() -> None:
    known = Known(
        held=False,
        ever_held=True,
        cost=205.0,
        last_price=225.42,
        open=Typed(sale_price=225, avg_cost=205),
    )
    assert judge(_row(sold_at=224.5), known, **{**LIMITS, "open_count": 20}) == Take(
        typed=Typed(sale_price=224.5, avg_cost=205.0), changes_open=True
    )
    # The same price as an earlier watch is no refusal while this sale's watch is open.
    known = known.model_copy(update={"previous_sale_price": 224.5})
    assert isinstance(judge(_row(sold_at=224.5), known, **LIMITS), Take)


@pytest.mark.parametrize(
    ("cell", "off"),
    [("no", True), ("No", True), (" NO ", True), ("nope", False), (225, False), (None, False)],
)
def test_no_in_sold_at_switches_the_watch_off(cell: Any, off: bool) -> None:
    assert _row(sold_at=cell).switched_off is off
    assert is_no(cell) is off


# ------------------------------------------------------------------------ the low and the level
def test_the_sale_day_and_sessions_without_a_low_are_left_out() -> None:
    lows = [
        (date(2026, 11, 16), 219.0),  # the sale's day: part of it before the sale
        (date(2026, 11, 17), 221.5),
        (date(2026, 11, 18), None),
        (date(2026, 11, 19), 210.0),
        (date(2026, 11, 20), 214.0),
    ]
    assert session_low(lows, date(2026, 11, 16)) == (210.0, date(2026, 11, 19))
    assert session_low(lows[:1], date(2026, 11, 16)) is None


def test_the_low_starts_at_the_sale_price() -> None:
    assert current_low(225.0, 1.0, None, None) == 225.0
    assert current_low(225.0, 1.0, 210.0, 212.0) == 210.0
    assert current_low(225.0, 1.0, 230.0, 208.5) == 208.5
    # After a 2-for-1 split the sale price is 112.50 on the current basis.
    assert current_low(225.0, 2.0, 115.0, None) == 112.5


def test_the_level_is_the_low_raised_by_the_default_percent() -> None:
    assert level(210.0, 8.0) == pytest.approx(226.80)
    assert distance_pct(218.0, 226.80) == pytest.approx(4.0367, abs=1e-4)
    assert distance_pct(227.1, 226.80) < 0


def test_a_signal_comes_once_per_low() -> None:
    at = level(210.0, 8.0)
    assert signal_due(227.10, at, 210.0, None)
    assert not signal_due(226.0, at, 210.0, None)  # below the level
    # Sent at 210: the price about the level is not told again.
    assert not signal_due(228.0, at, 210.0, 210.0)
    # A new low of 200 and its level of 216: told once more.
    assert signal_due(216.5, level(200.0, 8.0), 200.0, 210.0)
    assert not signal_due(217.0, level(200.0, 8.0), 200.0, 200.0)


# ------------------------------------------------------------------------ the suggestion
def test_the_profit_is_a_ceiling_not_a_target() -> None:
    # +60 a share at 226.80 would allow 26.5%: the default 8% is suggested, risking 18.14 of it.
    s = suggest(60.0, 226.80, 8.0, 4.0)
    assert (s.kind, s.pct) == ("CAPPED", 8.0)
    assert s.stop == pytest.approx(208.656)
    assert (s.risk, s.from_profit, s.own) == pytest.approx((18.144, 18.144, 0.0))


def test_a_profit_below_the_default_sets_the_percent() -> None:
    # +10 at 226.80: 4.409...% rounded down to 4.4, risking 9.98 of the 10.
    s = suggest(10.0, 226.80, 8.0, 4.0)
    assert (s.kind, s.pct) == ("LIMITED", 4.4)
    assert s.risk == pytest.approx(9.9792)
    assert s.risk <= 10.0 and s.own == 0.0


def test_too_small_a_profit_suggests_the_default_with_the_own_money_shown() -> None:
    # +5 at 226.80 is 2.2%: inside ordinary swings. The default risks 18.14: 5 earned, 13.14 own.
    s = suggest(5.0, 226.80, 8.0, 4.0)
    assert (s.kind, s.pct) == ("TOO_SMALL", 8.0)
    assert (s.risk, s.from_profit, s.own) == pytest.approx((18.144, 5.0, 13.144))


@pytest.mark.parametrize("profit", [0.0, -15.0])
def test_with_no_profit_all_of_the_risk_is_own_money(profit: float) -> None:
    s = suggest(profit, 226.80, 8.0, 4.0)
    assert (s.kind, s.pct) == ("NO_PROFIT", 8.0)
    assert (s.from_profit, s.own) == pytest.approx((0.0, 18.144))


def test_the_floor_itself_is_a_limited_stop() -> None:
    # Exactly 4% of 250: suggested as 4.0, not the default.
    assert (suggest(10.0, 250.0, 8.0, 4.0).kind, suggest(10.0, 250.0, 8.0, 4.0).pct) == (
        "LIMITED",
        4.0,
    )


def test_n2_a_re_buy_at_the_level_never_loses_more_than_the_profit() -> None:
    # N2: levels 1 to 10,000, profits from 4% of the level to 10,000; 0 exceptions.
    rng = random.Random(20261116)
    cases = [(1.0, 0.04), (226.80, 9.0721), (10_000.0, 10_000.0), (3.33, 0.1332)]
    cases += [
        (lv, rng.uniform(0.04 * lv, max(0.04 * lv, 10_000.0)))
        for lv in (rng.uniform(1.0, 10_000.0) for _ in range(20_000))
    ]
    for at, profit in cases:
        s = suggest(profit, at, 8.0, 4.0)
        assert s.risk <= profit * (1 + 1e-12), (at, profit, s)
        assert s.pct <= 8.0 and s.stop == pytest.approx(at * (1 - s.pct / 100))


def test_profit_per_share_follows_a_split() -> None:
    typed = Typed(sale_price=225.0, avg_cost=205.0)
    assert profit_per_share(typed, 1.0) == pytest.approx(20.0)
    assert profit_per_share(typed, 2.0) == pytest.approx(10.0)


# ------------------------------------------------------------------------ a split
@pytest.mark.parametrize(
    ("own", "restated", "expected"),
    [
        (225.42, 224.0, 1.0),  # a day's drift, no split
        (225.42, 205.0, 1.0),  # 9.96%: within 10%, still none
        (225.42, 112.0, 2.0),  # 2-for-1, read as 2 though the day drifted
        (225.42, 150.3, 1.5),  # 3-for-2
        (2.25, 22.4, 0.1),  # 1-for-10: the history now reads higher
        (100.0, 26.0, 4.0),  # 4-for-1
    ],
)
def test_a_split_is_read_from_the_history_against_the_agents_own_price(
    own: float, restated: float, expected: float
) -> None:
    assert split_ratio(own, restated, 10.0) == pytest.approx(expected)


def test_a_ratio_far_from_any_simple_fraction_is_kept_as_measured() -> None:
    # 7.13 is no simple split within a tight tolerance: kept as measured rather than snapped.
    assert split_ratio(713.0, 100.0, 0.5) == pytest.approx(7.13)


# ------------------------------------------------------------------------ unpriced
def test_sessions_are_counted_on_weekdays() -> None:
    friday, monday = date(2026, 11, 20), date(2026, 11, 23)
    assert sessions_since(friday, friday) == 0
    assert sessions_since(friday, monday) == 1
    assert sessions_since(friday, date(2026, 11, 27)) == 5
