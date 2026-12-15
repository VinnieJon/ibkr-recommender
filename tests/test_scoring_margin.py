"""The margin of an average outcome (Iter 4 t19; sad.md §8 *Margin*, tracker O10).

Each calendar month counts as one observation: the spread between the months' own averages, scaled
by how the average weighs them, with Student's t on one degree of freedom fewer than the months. A
standard error clustered by month was tried and rejected: see the 300-signal test.
"""

from __future__ import annotations

import math
import random
import statistics
from datetime import date

import pytest

from trading_agent.scoring.margin import (
    _beta_fraction,
    _incomplete_beta,
    lead_and_margin,
    mean_and_margin,
    t_quantile,
)

JAN, FEB, MAR = date(2025, 1, 15), date(2025, 2, 14), date(2025, 3, 14)


@pytest.mark.parametrize(
    ("df", "expected"),
    [
        (1, 12.7062),
        (2, 4.3027),
        (3, 3.1824),
        (5, 2.5706),
        (10, 2.2281),
        (30, 2.0423),
        (120, 1.9799),
        (1000, 1.9623),
    ],
)
def test_student_t_matches_its_tables_at_the_95_percent_level(df: int, expected: float) -> None:
    assert t_quantile(0.975, df) == pytest.approx(expected, abs=5e-5)


def test_student_t_at_other_points() -> None:
    assert t_quantile(0.5, 4) == pytest.approx(0.0, abs=1e-12)
    assert t_quantile(0.95, 7) == pytest.approx(1.8946, abs=5e-5)
    # Far into the tail, past the first guess of the search.
    assert t_quantile(0.9995, 1) == pytest.approx(636.619, rel=1e-4)


def test_the_incomplete_beta_at_its_ends() -> None:
    assert _incomplete_beta(1.5, 0.5, 0.0) == 0.0
    assert _incomplete_beta(1.5, 0.5, 1.0) == 1.0
    # I_x(1, 1) is x itself.
    assert _incomplete_beta(1.0, 1.0, 0.3) == pytest.approx(0.3)


def test_an_unconverged_fraction_is_refused_not_returned() -> None:
    # Far outside Student's t's parameters, the fraction needs thousands of terms: no silent value.
    with pytest.raises(ArithmeticError, match="did not converge"):
        _beta_fraction(1e7, 1e7, 0.5)


def test_a_thin_wild_month_errs_wide() -> None:
    # Twelve months of 100 signals at +2% ± 1%, and one month of one signal at +80%: the average
    # barely moves, but the spread counts every month alike, so the margin widens — the cautious
    # side, "cannot tell yet".
    crowded = [(date(2024, m, 15), 0.02 + (0.01 if i % 2 else -0.01)) for m in range(1, 13)
               for i in range(100)]
    calm = mean_and_margin(crowded)
    wild = mean_and_margin([*crowded, (date(2025, 1, 15), 0.80)])
    assert calm is not None and wild is not None
    assert wild[0] == pytest.approx(calm[0], abs=0.001)
    assert wild[1] > 10 * calm[1]


@pytest.mark.parametrize(("p", "df"), [(0.4, 3), (1.0, 3), (0.975, 0)])
def test_student_t_refuses_what_it_does_not_compute(p: float, df: int) -> None:
    with pytest.raises(ValueError):
        t_quantile(p, df)


def test_no_outcome_gives_no_average() -> None:
    assert mean_and_margin([]) is None


def test_one_month_gives_no_interval_at_all() -> None:
    # Tracker O10: unbounded, which reaches both sides of any line and reads "cannot tell yet".
    assert mean_and_margin([(JAN, 0.02)]) == (0.02, math.inf)
    assert mean_and_margin([(JAN, 0.01), (date(2025, 1, 31), 0.03)]) == (
        pytest.approx(0.02),
        math.inf,
    )


def test_every_signal_weighs_the_same_in_the_average() -> None:
    # Three signals in January, one in February: the average is of four signals, not of two months.
    found = mean_and_margin([(JAN, 0.03), (JAN, 0.03), (JAN, 0.03), (FEB, -0.01)])
    assert found is not None
    assert found[0] == pytest.approx(0.02)


def test_the_margin_by_hand() -> None:
    # Two months, one signal each, +4% and 0%: mean 2%. The months' averages spread by
    # (0.02² + 0.02²) / 1 = 0.0008; each month weighs one half, so the variance is
    # 0.0008 × (½² + ½²) = 0.0004, a standard error of 2%, times t(0.975, 1) = 12.706.
    found = mean_and_margin([(JAN, 0.04), (FEB, 0.0)])
    assert found is not None
    mean, margin = found
    assert mean == pytest.approx(0.02)
    assert margin == pytest.approx(12.7062 * 0.02, rel=1e-4)


def test_with_months_of_equal_size_it_is_the_t_interval_of_the_monthly_averages() -> None:
    outcomes = [(JAN, 0.01), (JAN, 0.03), (FEB, 0.05), (FEB, 0.07), (MAR, -0.02), (MAR, 0.0)]
    found = mean_and_margin(outcomes)
    assert found is not None
    averages = [0.02, 0.06, -0.01]
    assert found[0] == pytest.approx(statistics.fmean(averages))
    expected = t_quantile(0.975, 2) * statistics.stdev(averages) / math.sqrt(3)
    assert found[1] == pytest.approx(expected)


def test_months_with_the_same_outcome_have_no_spread() -> None:
    assert mean_and_margin([(JAN, 0.01), (FEB, 0.01), (MAR, 0.01)]) == (
        pytest.approx(0.01),
        pytest.approx(0.0),
    )


def test_300_signals_in_one_month_do_not_narrow_the_margin_as_300_independent_ones() -> None:
    # 300 insiders bought together in January, +5% each give or take; one bought in February, -5%.
    january = [(JAN, 0.05 + (0.001 if i % 2 else -0.001)) for i in range(300)]
    outcomes = [*january, (FEB, -0.05)]
    found = mean_and_margin(outcomes)
    assert found is not None
    _, margin = found
    values = [x for _, x in outcomes]
    independent = 1.96 * statistics.stdev(values) / math.sqrt(len(values))
    assert margin > 10 * independent
    # The average is January's in all but name, so its margin is as wide as the two months lie
    # apart: t(0.975, 1) × the spread of +5% and -5%, nearly ±90%.
    assert margin == pytest.approx(12.7062 * math.sqrt(0.005 * ((300 / 301) ** 2 + (1 / 301) ** 2)),
                                   rel=1e-3)
    # And all 300 in one month alone tell nothing about the spread between months.
    only = mean_and_margin(january)
    assert only is not None and only[1] == math.inf


def test_more_months_narrow_the_margin() -> None:
    def spread(months: int) -> float:
        found = mean_and_margin(
            [(date(2020 + m // 12, m % 12 + 1, 15), 0.03 if m % 2 else -0.01) for m in range(months)]
        )
        assert found is not None
        return found[1]

    assert spread(4) > spread(12) > spread(48)


def test_an_outcome_that_is_not_a_number_is_refused() -> None:
    with pytest.raises(ValueError, match="finite"):
        mean_and_margin([(JAN, math.nan)])


# ------------------------------------------------------------------ the lead (method version 2)
def at(session: date, value: float, stratum: str = "SMALL") -> tuple[date, str, float]:
    return session, stratum, value


def test_the_lead_is_the_difference_month_by_month() -> None:
    # ADR 0018. Three months, one signal of each label in each: the differences are 1%, 3%, 2%.
    leading = [at(JAN, 0.05), at(FEB, 0.06), at(MAR, 0.01)]
    control = [at(JAN, 0.04), at(FEB, 0.03), at(MAR, -0.01)]
    found = lead_and_margin(leading, control)
    assert (found.months, found.leading, found.control) == (3, 3, 3)
    assert found.mean == pytest.approx(0.02)
    # Equal months: the plain interval of the three differences.
    spread = statistics.stdev([0.01, 0.03, 0.02]) / math.sqrt(3)
    assert found.margin == pytest.approx(t_quantile(0.975, 2) * spread)


def test_a_move_shared_by_both_labels_cancels() -> None:
    # Every stock 10% up in February: the leading average swings with it, the lead does not.
    leading = [at(JAN, 0.01), at(FEB, 0.11), at(MAR, 0.01)]
    control = [at(JAN, 0.0), at(FEB, 0.10), at(MAR, 0.0)]
    own, found = mean_and_margin([(s, x) for s, _, x in leading]), lead_and_margin(leading, control)
    assert own is not None
    assert (found.mean, found.margin) == (pytest.approx(0.01), pytest.approx(0.0, abs=1e-12))
    assert own[1] > 0.1


def test_a_month_weighs_by_its_thinner_side() -> None:
    # The review of PR #94: a month of 300 leading signals and one control rests on that one, so
    # it weighs 300·1/301 ≈ 1, beside a month of 10 and 10 that weighs 5.
    leading = [*[at(JAN, 0.04)] * 300, *[at(FEB, 0.0)] * 10]
    control = [at(JAN, 0.01), *[at(FEB, 0.0)] * 10]
    found = lead_and_margin(leading, control)
    january = 300 * 1 / 301
    assert found.mean == pytest.approx(january * 0.03 / (january + 5))
    assert (found.leading, found.control) == (310, 11)


def test_a_thin_control_cannot_narrow_the_margin() -> None:
    # The review's case, with no lead at all: one month of 300 against 1, eleven of 10 against 10,
    # every outcome drawn alike. Weighed by the leading side alone, the interval missed zero in a
    # quarter of the trials; weighed by both, in about one in twenty.
    rng = random.Random(94)
    trials, missed = 600, 0
    months = [date(2025, m, 15) for m in range(1, 13)]
    for _ in range(trials):
        leading = [at(months[0], rng.gauss(0, 0.15)) for _ in range(300)]
        control = [at(months[0], rng.gauss(0, 0.15))]
        for m in months[1:]:
            leading += [at(m, rng.gauss(0, 0.15)) for _ in range(10)]
            control += [at(m, rng.gauss(0, 0.15)) for _ in range(10)]
        found = lead_and_margin(leading, control)
        assert found.mean is not None and found.margin is not None
        missed += abs(found.mean) > found.margin
    assert missed / trials < 0.08


def test_a_different_mix_of_sizes_stays_out_of_the_lead() -> None:
    # The review of PR #94: within each size the labels are alike, but the leading one is mostly
    # small companies and the control mostly large. Compared within each size, there is no lead.
    leading, control = [], []
    for m in range(1, 13):
        month = date(2025, m, 15)
        leading += [*[at(month, -0.04, "SMALL")] * 9, at(month, 0.05, "LARGE")]
        control += [at(month, -0.04, "SMALL"), *[at(month, 0.05, "LARGE")] * 9]
    found = lead_and_margin(leading, control)
    assert found.mean == pytest.approx(0.0, abs=1e-12)
    assert (found.months, found.leading, found.control) == (12, 120, 120)


def test_a_cell_of_one_label_alone_is_left_out() -> None:
    # Only February has both: one difference, so no spread to measure (tracker O10). January's
    # large signal has no large control beside it.
    found = lead_and_margin(
        [at(JAN, 0.5), at(FEB, 0.02), at(FEB, 0.9, "LARGE")], [at(FEB, 0.01), at(MAR, -0.5)]
    )
    assert (found.mean, found.margin) == (pytest.approx(0.01), math.inf)
    assert (found.months, found.leading, found.control) == (1, 1, 1)


def test_no_cell_with_both_has_no_lead() -> None:
    for leading, control in (
        ([at(JAN, 0.02)], [at(FEB, 0.01)]),
        ([], [at(FEB, 0.01)]),
        ([at(JAN, 0.02)], []),
        ([at(JAN, 0.02, "LARGE")], [at(JAN, 0.01, "SMALL")]),
    ):
        found = lead_and_margin(leading, control)
        assert (found.months, found.leading, found.control, found.mean, found.margin) == (
            0, 0, 0, None, None
        )


def test_the_lead_refuses_an_outcome_that_is_not_finite() -> None:
    with pytest.raises(ValueError, match="finite"):
        lead_and_margin([at(JAN, math.nan)], [at(JAN, 0.0)])
    with pytest.raises(ValueError, match="finite"):
        lead_and_margin([at(JAN, 0.0)], [at(JAN, math.inf)])
