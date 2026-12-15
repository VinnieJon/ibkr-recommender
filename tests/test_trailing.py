"""The trailing calculator (Iter 6 t04): PRD AC-02 - AC-05, AC-07; ADR 0016, ADR 0017."""

from __future__ import annotations

import math
import random

import pytest

from trading_agent.trailing import (
    InForce,
    MineRow,
    Resolution,
    check_value,
    normalize_symbol,
    recommend,
    resolve,
    stop_price,
)
from trading_agent.trailing.percent import CellValue

EIGHT = InForce(pct=8.0, source="DEFAULT")


def _one(held: tuple[Resolution, ...], symbol: str) -> Resolution:
    return next(r for r in held if r.symbol == symbol)


# ------------------------------------------------------------------ the stop and the flag (AC-02)


def test_stop_is_the_peak_less_the_percent() -> None:
    assert stop_price(140.0, 8.0) == pytest.approx(128.80)
    assert stop_price(140.0, 12.0) == pytest.approx(123.20)


@pytest.mark.parametrize(("peak", "pct"), [(0.0, 8.0), (-1.0, 8.0), (140.0, 0.0), (140.0, 100.0)])
def test_stop_refuses_what_cannot_be(peak: float, pct: float) -> None:
    with pytest.raises(ValueError):
        stop_price(peak, pct)


def test_flag_at_exactly_zero_is_stop_triggered() -> None:
    assert recommend(100.0, 50.0, 50.0, new=False).flag == "STOP TRIGGERED"
    assert recommend(100.0, 50.0, 49.0, new=False).flag == "STOP TRIGGERED"


def test_flag_at_exactly_two_percent_is_ok_and_below_it_watch() -> None:
    assert recommend(100.0, 50.0, 51.0, new=False).flag == "OK"
    assert recommend(100.0, 50.0, 50.99, new=False).flag == "WATCH"


def test_dist_is_measured_against_the_stop() -> None:
    rec = recommend(140.0, 8.0, 131.0, new=False)
    assert rec.stop == pytest.approx(128.80)
    assert rec.dist == pytest.approx((131.0 - 128.80) / 128.80)
    assert rec.flag == "WATCH"


def test_a_new_position_shows_its_stop_and_dist_but_flags_new() -> None:
    rec = recommend(131.0, 8.0, 131.0, new=True)
    assert rec.flag == "NEW"
    assert rec.stop == pytest.approx(120.52)
    assert rec.dist == pytest.approx(0.08 / 0.92)


def test_a_position_never_priced_is_new_with_no_stop() -> None:
    rec = recommend(None, 8.0, None, new=True)
    assert (rec.stop, rec.dist, rec.flag) == (None, None, "NEW")


def test_a_position_with_a_peak_needs_its_last_accepted_price() -> None:
    # NEW means no prior peak (CONTEXT.md); a peak without a price is the caller's error, not NEW.
    with pytest.raises(ValueError):
        recommend(140.0, 8.0, None, new=False)


def test_a_price_exactly_at_the_stop_the_user_sees_triggers_it() -> None:
    # $10.00 at 7% is 9.299999999999999 in binary floating point, shown as $9.30.
    rec = recommend(10.0, 7.0, 9.30, new=False)
    assert rec.stop == 9.30
    assert rec.flag == "STOP TRIGGERED"


def test_a_price_exactly_two_percent_above_the_stop_is_ok() -> None:
    # $10.00 at 5% is $9.50; $9.69 is exactly 2% above it, though the float quotient is 0.01999...
    assert recommend(10.0, 5.0, 9.69, new=False).flag == "OK"
    assert recommend(10.0, 5.0, 9.68, new=False).flag == "WATCH"


def test_the_stop_is_rounded_to_the_cent_and_below_a_dollar_finer() -> None:
    assert stop_price(131.37, 8.0) == 120.86  # 120.8604
    assert stop_price(0.333, 8.0) == 0.3064  # 0.30636


# ------------------------------------------------------- the market never lowers a stop (AC-03)


def test_with_the_percent_unchanged_no_sequence_of_prices_lowers_the_stop() -> None:
    # The peak's own rule is the store's and is tested there (ADR 0003); here, that the rounded stop
    # never falls while the peak rises and the percent stays. End to end through the store: t09.
    rng = random.Random(20261018)
    for _ in range(500):
        price = rng.uniform(5, 500)
        peak = price
        last_stop = stop_price(peak, 8.0)
        for _ in range(60):
            price = max(0.01, price * rng.uniform(0.8, 1.2))
            peak = max(peak, price)  # the store's rule (ADR 0003)
            stop = stop_price(peak, 8.0)
            assert stop >= last_stop
            last_stop = stop


# ---------------------------------------------------- a changed percent moves it at once (AC-04)


def test_loosening_on_mine_lowers_the_stop_at_once_and_is_a_change() -> None:
    out = resolve(["NUKO"], [MineRow(symbol="NUKO", value=12)], {"NUKO": EIGHT}, 8.0)
    nuko = _one(out.held, "NUKO")
    assert nuko.in_force == InForce(pct=12.0, source="MINE")
    assert nuko.change is not None and nuko.change.old == EIGHT
    assert stop_price(140.0, nuko.in_force.pct) == pytest.approx(123.20)


def test_tightening_raises_it_the_same_way() -> None:
    twelve = InForce(pct=12.0, source="MINE")
    out = resolve(["NUKO"], [MineRow(symbol="NUKO", value=5)], {"NUKO": twelve}, 8.0)
    nuko = _one(out.held, "NUKO")
    assert nuko.in_force.pct == 5.0
    assert nuko.change is not None and nuko.change.old == twelve


def test_clearing_the_cell_returns_to_the_default_as_a_change() -> None:
    twelve = InForce(pct=12.0, source="MINE")
    for value in (None, "", "   "):
        out = resolve(["NUKO"], [MineRow(symbol="NUKO", value=value)], {"NUKO": twelve}, 8.0)
        nuko = _one(out.held, "NUKO")
        assert nuko.in_force == EIGHT
        assert nuko.change is not None and nuko.change.new == EIGHT


def test_no_row_means_the_default() -> None:
    out = resolve(["NUKO"], [], {}, 8.0)
    assert _one(out.held, "NUKO").in_force == EIGHT


def test_a_holding_seen_first_takes_its_percent_without_a_change() -> None:
    out = resolve(["AMD"], [MineRow(symbol="AMD", value=10)], {}, 8.0)
    amd = _one(out.held, "AMD")
    assert amd.in_force == InForce(pct=10.0, source="MINE")
    assert amd.change is None


def test_a_changed_default_moves_holdings_without_their_own_percent() -> None:
    out = resolve(["KO"], [], {"KO": EIGHT}, 10.0)
    ko = _one(out.held, "KO")
    assert ko.in_force == InForce(pct=10.0, source="DEFAULT")
    assert ko.change is not None


def test_the_same_percent_from_another_source_is_a_change_too() -> None:
    # Clearing a cell that held the default's value moves the holding onto the default: the stop is
    # the same, but the next change of the default now moves it, so it is recorded (AC-04).
    out = resolve(["KO"], [MineRow(symbol="KO", value=8)], {"KO": EIGHT}, 8.0)
    assert _one(out.held, "KO").change is not None
    mine_eight = InForce(pct=8.0, source="MINE")
    cleared = resolve(["KO"], [], {"KO": mine_eight}, 8.0)
    ko = _one(cleared.held, "KO")
    assert ko.in_force == EIGHT
    assert ko.change is not None and ko.change.old == mine_eight


# ------------------------------------------------------ a percent that cannot be right (AC-05)


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (0.12, "below_minimum"),  # 12% in a percentage cell
        (0.5, "below_minimum"),  # 50% in a percentage cell
        (70, "above_maximum"),
        ("abc", "not_a_number"),
        ("12%", "not_a_number"),
        ("1,000", "not_a_number"),  # a thousand, not 1.0
        ("1_2", "not_a_number"),  # float() reads it as 12
        (True, "not_a_number"),
        (math.nan, "not_a_number"),
        (math.inf, "not_a_number"),
    ],
)
def test_values_that_cannot_be_right_are_refused(value: CellValue, reason: str) -> None:
    checked = check_value("NUKO", value)
    assert not isinstance(checked, float)
    assert checked.reason == reason


@pytest.mark.parametrize(
    ("value", "pct"), [(1, 1.0), (50, 50.0), ("12", 12.0), ("12,5", 12.5), (" 7.75 ", 7.75)]
)
def test_values_that_can_be_right_are_taken(value: CellValue, pct: float) -> None:
    assert check_value("NUKO", value) == pct


def test_a_refused_value_keeps_the_percent_in_force() -> None:
    twelve = InForce(pct=12.0, source="MINE")
    out = resolve(["NUKO"], [MineRow(symbol="NUKO", value="abc")], {"NUKO": twelve}, 8.0)
    nuko = _one(out.held, "NUKO")
    assert nuko.in_force == twelve
    assert nuko.change is None
    assert nuko.refusal is not None and nuko.refusal.value == "abc"


def test_a_refusal_says_why_in_words() -> None:
    refused = check_value("NUKO", 0.12)
    assert not isinstance(refused, float)
    assert "type 12 for 12%" in refused.message


def test_a_refused_value_on_a_holding_on_the_default_follows_a_changed_default() -> None:
    out = resolve(["KO"], [MineRow(symbol="KO", value="abc")], {"KO": EIGHT}, 10.0)
    ko = _one(out.held, "KO")
    assert ko.in_force == InForce(pct=10.0, source="DEFAULT")
    assert ko.refusal is not None


def test_a_refused_value_on_a_new_holding_falls_to_the_default() -> None:
    out = resolve(["AMD"], [MineRow(symbol="AMD", value=0.12)], {}, 8.0)
    amd = _one(out.held, "AMD")
    assert amd.in_force == EIGHT
    assert amd.refusal is not None and amd.refusal.reason == "below_minimum"


def test_a_row_for_a_symbol_not_held_is_refused() -> None:
    out = resolve(["NUKO"], [MineRow(symbol="TSLA", value=12)], {}, 8.0)
    assert [(r.symbol, r.reason) for r in out.unheld_refusals] == [("TSLA", "not_held")]


def test_a_blank_row_for_a_symbol_not_held_is_ignored() -> None:
    out = resolve(["NUKO"], [MineRow(symbol="TSLA", value=None), MineRow(symbol="", value=9)], {}, 8.0)
    assert out.unheld_refusals == ()


def test_a_value_on_a_later_row_for_a_symbol_not_held_is_refused_too() -> None:
    rows = [MineRow(symbol="TSLA", value=None), MineRow(symbol="TSLA", value=12)]
    out = resolve(["NUKO"], rows, {}, 8.0)
    assert [(r.symbol, r.value, r.reason) for r in out.unheld_refusals] == [("TSLA", "12", "not_held")]


def test_a_stray_blank_row_does_not_make_a_symbol_listed_twice() -> None:
    rows = [MineRow(symbol="NUKO", value=12), MineRow(symbol="NUKO", value=None)]
    out = resolve(["NUKO"], rows, {"NUKO": EIGHT}, 8.0)
    nuko = _one(out.held, "NUKO")
    assert nuko.in_force == InForce(pct=12.0, source="MINE")
    assert nuko.refusal is None


def test_a_number_or_an_empty_cell_in_the_symbol_column_is_taken_as_it_is() -> None:
    rows = [MineRow(symbol=700, value=10), MineRow(symbol=None, value=10)]
    out = resolve(["NUKO"], rows, {}, 8.0)
    assert [(r.symbol, r.reason) for r in out.unheld_refusals] == [("700", "not_held")]


def test_a_symbol_listed_twice_is_refused_and_the_percent_stays() -> None:
    rows = [MineRow(symbol="NUKO", value=10), MineRow(symbol="nuko", value=12)]
    out = resolve(["NUKO"], rows, {"NUKO": EIGHT}, 8.0)
    nuko = _one(out.held, "NUKO")
    assert nuko.in_force == EIGHT
    assert nuko.refusal is not None and nuko.refusal.reason == "listed_twice"


def test_a_symbols_values_read_the_same_whatever_the_rows_order() -> None:
    # The store keeps a refusal while its value stays: sorting `Mine` is not a new refusal.
    held = [MineRow(symbol="NUKO", value=12), MineRow(symbol="NUKO", value=10)]
    unheld = [MineRow(symbol="TSLA", value=15), MineRow(symbol="TSLA", value=9)]
    one = resolve(["NUKO"], held + unheld, {}, 8.0)
    other = resolve(["NUKO"], held[::-1] + unheld[::-1], {}, 8.0)
    nuko, again = _one(one.held, "NUKO").refusal, _one(other.held, "NUKO").refusal
    assert nuko is not None and again is not None and nuko.value == again.value == "10, 12"
    assert one.unheld_refusals == other.unheld_refusals
    assert one.unheld_refusals[0].value == "15, 9"  # as text, in one order


# ------------------------------------------------------------------------- symbols on Mine


@pytest.mark.parametrize("typed", ["brk.b", "BRK/B", "BRK-B", " brk  b ", "BRK B"])
def test_symbols_are_matched_upper_case_with_dots_and_slashes_as_spaces(typed: str) -> None:
    assert normalize_symbol(typed) == "BRK B"
    out = resolve(["BRK B"], [MineRow(symbol=typed, value=10)], {}, 8.0)
    assert _one(out.held, "BRK B").in_force.pct == 10.0


# ------------------------------------------------------------------ Mine cannot be read (AC-06)


def test_the_percent_in_force_is_found_whatever_its_spelling() -> None:
    # The store may key it as the broker spells it or otherwise: a loosening is still a change.
    out = resolve(["BRK B"], [MineRow(symbol="BRK.B", value=12)], {"BRK.B": EIGHT}, 8.0)
    brk = _one(out.held, "BRK B")
    assert brk.change is not None and brk.change.old == EIGHT


def test_when_mine_is_not_read_a_percent_set_there_stays_and_the_rest_follow_the_default() -> None:
    twelve = InForce(pct=12.0, source="MINE")
    out = resolve(["NUKO", "KO", "AMD"], None, {"NUKO": twelve, "KO": EIGHT}, 8.0)
    assert _one(out.held, "NUKO").in_force == twelve
    assert _one(out.held, "KO").in_force == EIGHT
    assert _one(out.held, "AMD").in_force == EIGHT
    assert all(r.change is None and r.refusal is None for r in out.held)
    # The default is not Mine's to decide: a changed default still reaches holdings on it.
    moved = resolve(["KO"], None, {"KO": EIGHT}, 10.0)
    assert _one(moved.held, "KO").in_force == InForce(pct=10.0, source="DEFAULT")


# -------------------------------------------------- a missing price and a changed percent (AC-07)


def test_a_changed_percent_moves_the_stop_even_without_a_new_price() -> None:
    # The peak stays at 140 and the last accepted price is an earlier cycle's; the percent wins.
    before = recommend(140.0, 8.0, 131.0, new=False)
    after = recommend(140.0, 12.0, 131.0, new=False)
    assert before.stop == pytest.approx(128.80)
    assert after.stop == pytest.approx(123.20)
