"""The market reading's rule (market-or-stock t03; PRD AC-01 - AC-05, N3, N5)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from trading_agent.config import MarketConfig
from trading_agent.market import MarketReading, day_move, printed, read

RULE = MarketConfig()  # the owner's rule of 2026-12-13: 1% and 3×

# The trigger's two days, from the closes (Tiingo, 2026-12-10 and -11; sad.md §4).
SPY_THU = day_move(703.50, 724.75)
SPY_FRI = day_move(705.29, 703.50)


def test_cez_on_friday_is_its_own_move() -> None:
    # AC-01: CEZ -7.4% while the S&P 500 rose 0.3%.
    r = read(day_move(107.03, 115.57), SPY_FRI, RULE)
    assert (r.holding, r.market, r.multiple, r.reading) == (
        Decimal("-7.4"), Decimal("0.3"), None, "own"
    )
    assert r.line("CEZ") == "Today: CEZ -7.4% · S&P 500 +0.3% → own move, not the market's"


def test_nuko_on_thursday_moved_with_the_market() -> None:
    # AC-02: NUKO -5.5% while the S&P 500 fell 2.9% — 1.9 times its fall.
    r = read(day_move(125.57, 132.82), SPY_THU, RULE)
    assert (r.multiple, r.reading) == (Decimal("1.9"), "with")
    assert r.line("NUKO") == "Today: NUKO -5.5% · S&P 500 -2.9% → with the market (1.9× its fall)"


def test_cez_on_thursday_fell_with_the_market_and_less_than_it() -> None:
    # AC-02's second case: CEZ -1.4% on the market's -2.9%; no multiple is shown.
    r = read(day_move(115.57, 117.16), SPY_THU, RULE)
    assert (r.holding, r.multiple, r.reading) == (Decimal("-1.4"), None, "less")
    assert r.line("CEZ").endswith("→ with the market, less than it")


def test_any_smaller_fall_than_the_markets_is_less_than_it() -> None:
    # -19.1% against -20.0% would round to 1.0×; it is still a smaller fall (review of #210).
    assert read(-0.191, -0.2, RULE).reading == "less"
    assert read(-0.028, -0.029, RULE).reading == "less"
    # The same fall as the market's is with it, 1.0 times.
    r = read(-0.02, -0.02, RULE)
    assert (r.multiple, r.reading) == (Decimal("1.0"), "with")


def test_far_beyond_the_market_is_mostly_its_own() -> None:
    # AC-03: -8.0% on the market's -1.5%.
    r = read(-0.08, -0.015, RULE)
    assert (r.multiple, r.reading) == (Decimal("5.3"), "mostly")
    assert r.line("X") == "Today: X -8.0% · S&P 500 -1.5% → mostly its own (5.3× its fall)"


@pytest.mark.parametrize(
    ("holding", "market"),
    [(-0.002, 0.004), (0.004, -0.012), (-0.009, -0.03), (0.0, 0.0)],
)
def test_a_holding_that_barely_moved_is_a_little_move_whatever_the_market_did(
    holding: float, market: float
) -> None:
    # AC-04: down less than 1%, or up.
    r = read(holding, market, RULE)
    assert (r.reading, r.multiple) == ("little", None)
    assert r.line("WEBO").endswith("→ little move today: the fall came on earlier days")


def test_a_move_is_computed_from_the_prices_as_given_and_rounded_by_hand() -> None:
    # 59.43 against 60.00 is exactly -0.95%: -1.0% by hand, a fall (review of #210).
    assert day_move(59.43, 60.00) == Decimal("-0.0095")
    assert printed(day_move(59.43, 60.00)) == Decimal("-1.0")
    assert read(day_move(59.43, 60.00), 0.01, RULE).reading == "own"
    assert printed(day_move(98.95, 100.00)) == Decimal("-1.1")
    assert printed(day_move(100.05, 100.00)) == Decimal("0.1")
    assert printed(day_move(19.41, 20.00)) == Decimal("-3.0")


def test_the_rule_reads_the_printed_numbers() -> None:
    # AC-05: -0.96% prints as -1.0%, a fall of 1% — for the market and the holding alike.
    assert (read(-0.02, -0.0096, RULE).multiple, read(-0.02, -0.0096, RULE).reading) == (
        Decimal("2.0"), "with"
    )
    assert read(-0.0096, 0.01, RULE).reading == "own"
    # The multiple of the printed moves, printed: 9.1 / 3.0 = 3.03 prints 3.0, "with the market";
    # 9.2 / 3.0 = 3.07 prints 3.1, "mostly its own".
    assert (read(-0.091, -0.03, RULE).multiple, read(-0.091, -0.03, RULE).reading) == (
        Decimal("3.0"), "with"
    )
    assert (read(-0.092, -0.03, RULE).multiple, read(-0.092, -0.03, RULE).reading) == (
        Decimal("3.1"), "mostly"
    )
    # The holding's move rounds before the multiple is taken: -6.08% prints -6.1%, and 6.1 / 2.0
    # is 3.05, printed 3.1.
    assert read(-0.0608, -0.02, RULE).multiple == Decimal("3.1")


def test_the_same_printed_numbers_always_give_the_same_reading() -> None:
    # AC-05's second line: two moves that print alike read alike.
    assert read(-0.07351, 0.00254, RULE) == read(-0.07449, 0.00346, RULE)


def _expected(h: Decimal, m: Decimal) -> str:
    # The owner's rule as the PRD words it (§1, AC-01 - AC-05), on the printed numbers.
    holding_fell = h <= Decimal("-1.0")
    market_fell = m <= Decimal("-1.0")
    if not holding_fell:
        return "little"
    if not market_fell:
        return "own"
    if abs(h) < abs(m):
        return "less"
    shown = Decimal(abs(h) / abs(m)).quantize(Decimal("0.1"), rounding="ROUND_HALF_UP")
    return "with" if shown <= Decimal(3) else "mostly"


def test_every_printed_pair_from_minus_twenty_to_plus_five_follows_the_rule() -> None:
    # N3: 251 × 251 pairs, each from two prices — a close of 100.00 and the price the move makes —
    # through day_move, as the cycle will compute them.
    steps = [Decimal(n) / 10 for n in range(-200, 51)]
    for h in steps:
        for m in steps:
            r = read(day_move(float(100 + h), 100.0), day_move(float(100 + m), 100.0), RULE)
            assert (r.holding, r.market) == (h, m)
            assert r.reading == _expected(h, m), (h, m)


@pytest.mark.parametrize(
    ("holding", "market", "reading"),
    [
        (0.999, 0.999, "little"),
        (-0.999, 0.999, "own"),
        (-0.010, -0.999, "less"),
        (-0.999, -0.334, "with"),
        (-0.999, -0.010, "mostly"),
    ],
)
def test_the_line_stays_short_for_the_longest_symbol_and_each_reading(
    holding: float, market: float, reading: str
) -> None:
    # N5: a ten-letter symbol, moves up to 99.9% either way, the longest form of each reading.
    r = read(holding, market, RULE)
    assert r.reading == reading
    assert len(r.line("ABCDEFGH.J")) <= 95


def test_printed_never_shows_minus_zero() -> None:
    assert printed(-0.0001) == Decimal("0.0")
    assert read(-0.0001, 0.0001, RULE).line("A").startswith("Today: A 0.0% · S&P 500 0.0%")


def test_the_index_is_named_as_the_caller_says() -> None:
    assert "· QQQ -2.9%" in read(-0.055, -0.029, RULE).line("NUKO", market="QQQ")


@pytest.mark.parametrize(("price", "close"), [(0.0, 10.0), (10.0, 0.0), (-1.0, 10.0)])
def test_a_day_move_needs_two_positive_prices(price: float, close: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        day_move(price, close)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_number_that_is_not_finite_is_a_value_error(bad: float) -> None:
    # Review of #210: one except clause in the cycle catches every bad input (N2).
    with pytest.raises(ValueError, match="finite"):
        day_move(bad, 100.0)
    with pytest.raises(ValueError, match="finite"):
        read(bad, -0.02, RULE)
    with pytest.raises(ValueError, match="finite"):
        read(-0.02, bad, RULE)


def test_other_thresholds_from_the_settings_are_honoured() -> None:
    # A wider market threshold leaves a -1.5% market "no fall": the holding's own move.
    assert read(-0.05, -0.015, MarketConfig(fall_pct=2.0)).reading == "own"
    assert read(-0.05, -0.02, MarketConfig(times=2.0)).reading == "mostly"


@pytest.mark.parametrize(
    "fields",
    [
        {"holding": Decimal("-5"), "market": Decimal("-2.0"), "multiple": None, "reading": "own"},
        {"holding": Decimal("-5.0"), "market": Decimal("1E+1"), "multiple": None, "reading": "own"},
        {"holding": Decimal("-5.0"), "market": Decimal("-2.0"), "multiple": None, "reading": "with"},
        {"holding": Decimal("-1.0"), "market": Decimal("-2.0"), "multiple": Decimal("0.5"),
         "reading": "less"},
        {"holding": Decimal("-5.0"), "market": Decimal("-2.0"), "multiple": Decimal("2.50"),
         "reading": "with"},
    ],
)
def test_a_reading_that_was_not_printed_by_the_rule_is_refused(fields: dict[str, object]) -> None:
    # Review of #210: no "None×", no "1E+1%".
    with pytest.raises(ValueError):
        MarketReading.model_validate(fields)


def test_a_reading_is_frozen() -> None:
    r = read(-0.05, -0.02, RULE)
    with pytest.raises(ValueError):
        r.reading = "own"  # type: ignore[misc]
