"""The margin of error of an average outcome (sad.md §8 *Margin*; method version 1).

Every signal weighs the same in the average, but signals of one month are not independent of each
other: insiders buy together, and one market move carries them all. So each calendar month is one
observation of the spread: the variance is how far the months' own averages lie apart — every
month one value, alike — scaled by how the average weighs the months, the sum of their squared
shares of the signals. With months of equal size that is the plain t-interval of the monthly
averages; when one month holds nearly every signal, the average rests on that month alone and its
margin is as wide as one month's — 300 insiders in one month do not narrow it as 300 independent
ones would. The interval uses Student's t with one degree of freedom fewer than the months.

Counting every month alike errs wide when a thin month is wild: one signal at +80% beside twelve
months of a hundred widens the margin though it barely moves the average. That is the cautious
side — "cannot tell yet" — which the honest-verdict goal prefers (sad.md §1).

From method version 2 the verdict is judged on a lead (ADR 0018): how far opportunistic signals lay
above routine ones of the same month and size class. Each month with both is one observation again —
the weighed difference of its two labels' averages — and the margin is the one above, on those
differences: see :func:`lead_and_margin`.

Python's standard library has no Student's t, so its quantile is computed here from the
regularized incomplete beta function, by bisection on the distribution function.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from trading_agent.scoring.method import MARGIN_LEVEL


def month_of(session: date) -> tuple[int, int]:
    """The calendar month a signal is observed in: its entry session's."""
    return session.year, session.month


def mean_and_margin(outcomes: Iterable[tuple[date, float]]) -> tuple[float, float] | None:
    """The average of ``(entry session, outcome)`` pairs and the half-width of its interval.

    ``None`` without any outcome. With fewer than two calendar months the margin is ``inf``: one
    month gives no spread between months to measure (tracker O10).
    """
    pairs = list(outcomes)
    if not pairs:
        return None
    by_month = _by_month(pairs)
    n = len(pairs)
    mean = math.fsum(x for _, x in pairs) / n
    averages = [math.fsum(xs) / len(xs) for xs in by_month.values()]
    return mean, _margin(averages, [len(xs) / n for xs in by_month.values()])


@dataclass(frozen=True)
class Lead:
    """How far one label's outcomes lay above another's, and on what it rests."""

    months: int  # calendar months with a cell of both labels: the observations of the margin
    leading: int  # the leading label's outcomes in those cells
    control: int  # the control's outcomes in those cells
    mean: float | None  # None when no cell has both
    margin: float | None


def lead_and_margin(
    leading: Iterable[tuple[date, str, float]], control: Iterable[tuple[date, str, float]]
) -> Lead:
    """How far ``leading`` outcomes lay above ``control`` ones of the same calendar month and
    stratum — the size class — and the half-width of its interval (method version 2, ADR 0018).
    Each outcome is ``(entry session, stratum, outcome)``.

    A cell is one month and one stratum; only cells with both labels are compared, since a cell of
    one label alone has nothing to compare with. In each, the difference of the two averages. It is
    only as sure as its thinner side: a cell of 300 leading outcomes and one control rests on that
    one. So a cell weighs ``n·m / (n + m)`` — 300 and 1 weigh about 1, as 2 and 2 do, and 10 and 10
    weigh 5 — which is how surely its difference is known when every outcome is alike noisy.
    Comparing within a stratum keeps a different large/small mix between the labels out of the
    lead. A month in which every stock rose carries both labels alike and cancels.

    Each month is one observation, as in :func:`mean_and_margin`: its cells' weighed difference,
    weighing their sum. The lead is the weighed average of the months, and the margin is
    :func:`mean_and_margin`'s on the months' differences. With one month the margin is ``inf``
    (tracker O10); with none, there is no lead.
    """
    ahead, behind = _by_cell(list(leading)), _by_cell(list(control))
    cells = [c for c in ahead if c in behind]
    by_month: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for cell in cells:
        xs, ys = ahead[cell], behind[cell]
        weight = len(xs) * len(ys) / (len(xs) + len(ys))
        difference = math.fsum(xs) / len(xs) - math.fsum(ys) / len(ys)
        by_month.setdefault(cell[0], []).append((weight, difference))
    counted = Lead(
        months=len(by_month),
        leading=sum(len(ahead[c]) for c in cells),
        control=sum(len(behind[c]) for c in cells),
        mean=None,
        margin=None,
    )
    if not by_month:
        return counted
    weights = [math.fsum(w for w, _ in month) for month in by_month.values()]
    differences = [
        math.fsum(w * d for w, d in month) / total
        for month, total in zip(by_month.values(), weights, strict=True)
    ]
    shares = [w / math.fsum(weights) for w in weights]
    mean = math.fsum(w * d for w, d in zip(shares, differences, strict=True))
    return Lead(
        months=counted.months,
        leading=counted.leading,
        control=counted.control,
        mean=mean,
        margin=_margin(differences, shares),
    )


def _by_month(pairs: list[tuple[date, float]]) -> dict[tuple[int, int], list[float]]:
    if any(not math.isfinite(x) for _, x in pairs):
        raise ValueError("an outcome is a finite number")
    by_month: dict[tuple[int, int], list[float]] = {}
    for session, x in pairs:
        by_month.setdefault(month_of(session), []).append(x)
    return by_month


def _by_cell(
    outcomes: list[tuple[date, str, float]],
) -> dict[tuple[tuple[int, int], str], list[float]]:
    if any(not math.isfinite(x) for _, _, x in outcomes):
        raise ValueError("an outcome is a finite number")
    by_cell: dict[tuple[tuple[int, int], str], list[float]] = {}
    for session, stratum, x in outcomes:
        by_cell.setdefault((month_of(session), stratum), []).append(x)
    return by_cell


def _margin(values: list[float], shares: list[float]) -> float:
    """The half-width of the interval around ``values``, one per month, weighed by ``shares``."""
    months = len(values)
    if months < 2:
        return math.inf
    # The spread between months: the sample variance of their values, each month one value.
    centre = math.fsum(values) / months
    between = math.fsum((v - centre) ** 2 for v in values) / (months - 1)
    # The average weighs month g by its share w_g, so its variance is the spread times the sum of
    # w_g squared: 1 / months when the months are equal, nearly 1 when one holds all.
    weights = math.fsum(w**2 for w in shares)
    level = 1 - (1 - MARGIN_LEVEL) / 2
    return t_quantile(level, months - 1) * math.sqrt(between * weights)


def t_quantile(p: float, df: int) -> float:
    """The ``p`` quantile of Student's t with ``df`` degrees of freedom, for ``0.5 <= p < 1``."""
    if not 0.5 <= p < 1:
        raise ValueError(f"a quantile from the median up, not {p!r}")
    if df < 1:
        raise ValueError(f"at least one degree of freedom, not {df!r}")
    low, high = 0.0, 1.0
    while _t_cdf(high, df) < p:
        low, high = high, high * 2
    for _ in range(200):
        middle = (low + high) / 2
        if _t_cdf(middle, df) < p:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _t_cdf(t: float, df: int) -> float:
    """Student's t distribution function, for ``t >= 0``."""
    return 1 - 0.5 * _incomplete_beta(df / 2, 0.5, df / (df + t * t))


def _incomplete_beta(a: float, b: float, x: float) -> float:
    """The regularized incomplete beta function I_x(a, b), by its continued fraction."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    # The fraction converges quickly on this side of its mean; the other side is the mirror.
    if x < (a + 1) / (a + b + 2):
        return front * _beta_fraction(a, b, x) / a
    return 1 - front * _beta_fraction(b, a, 1 - x) / b


def _beta_fraction(a: float, b: float, x: float) -> float:
    """The continued fraction of the incomplete beta function, by Lentz's method."""
    tiny = 1e-300
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    result = d
    for m in range(1, 500):
        for numerator in (
            m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            d = 1 + numerator * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + numerator / c
            c = c if abs(c) > tiny else tiny
            result *= c * d
        if abs(c * d - 1) < 1e-15:
            return result
    raise ArithmeticError(f"the incomplete beta fraction did not converge for a={a}, b={b}, x={x}")
