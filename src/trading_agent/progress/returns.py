"""The holdings' return beside the S&P 500 (portfolio progress PRD AC-16; data-model.md
``period_factor``; sad.md §4).

Chained session by session from the holdings at the previous close: each period's factor is the
value at this close, less the money the session's buys put in and plus what its sells took out,
over the value at the previous close. So buying or selling moves the line on no day — a purchase
of 1,000 $ is not a 1,000 $ gain — and the S&P 500's fund, SPY, is chained over the same periods,
its split-restated close, prices only, as the profit is.

A period's factor is not known, and both lines leave that period out, when nothing was held at the
previous close; when a holding changed and the session's fills do not explain it — a trade the
agent did not see, or a split; when a holding changed and the previous point is not the session
before, since the sessions between have no flows of their own; and when either close of the
S&P 500's fund is missing.

Pure: no clock, no store.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.progress.points import HeldAtClose, SessionPoint
from trading_agent.progress.sales import SHARE_EPSILON
from trading_agent.trailing.percent import normalize_symbol


def _by_symbol(pairs: Iterable[tuple[str, float]]) -> dict[str, float]:
    """Quantities by normalized symbol, two spellings of one stock summed."""
    out: dict[str, float] = defaultdict(float)
    for symbol, quantity in pairs:
        out[normalize_symbol(symbol)] += quantity
    return dict(out)


def period_factor(
    previous: SessionPoint | None,
    previous_held: Sequence[HeldAtClose],
    held: Sequence[HeldAtClose],
    *,
    flows: tuple[float, float],
    net_bought: Mapping[str, float],
    follows_previous: bool,
) -> float | None:
    """This session's factor against the previous point, or None when it cannot be known.

    ``flows`` are the session's buys with their commissions and its sells less theirs;
    ``net_bought`` each stock's shares bought less sold in the session's fills; ``follows_previous``
    whether the previous point is the session just before this one."""
    if previous is None or previous.value_at_close <= 0:
        return None
    before = _by_symbol((h.symbol, h.quantity) for h in previous_held)
    now = _by_symbol((h.symbol, h.quantity) for h in held)
    bought = _by_symbol(net_bought.items())
    changed = False
    for symbol in before.keys() | now.keys() | bought.keys():
        change = now.get(symbol, 0.0) - before.get(symbol, 0.0)
        if abs(change) > SHARE_EPSILON:
            changed = True
        if abs(change - bought.get(symbol, 0.0)) > SHARE_EPSILON:
            return None  # a change no fill explains, or a fill the holdings do not show
    if changed and not follows_previous:
        return None
    flows_in, flows_out = flows
    value = sum(h.value for h in held)
    factor = (value - flows_in + flows_out) / previous.value_at_close
    return factor if factor > 0 else None


class ReturnPoint(BaseModel):
    """The two lines at one session's close: each a return since the first point, as a fraction;
    None where that session's period is left out."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session: date
    holdings: float | None = Field(default=None, allow_inf_nan=False)
    benchmark: float | None = Field(default=None, allow_inf_nan=False)


class Chained(BaseModel):
    """The two lines over every point, and how many periods both leave out."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    points: tuple[ReturnPoint, ...]
    left_out: int = 0

    @property
    def last(self) -> ReturnPoint | None:
        """The latest session the lines are known at: both, or neither, by :func:`chained`."""
        return next((p for p in reversed(self.points) if p.holdings is not None), None)


def chained(points: Sequence[SessionPoint]) -> Chained:
    """The holdings' return and the S&P 500's, chained over the same periods from the first point,
    which is where both start at 0."""
    ordered = sorted(points, key=lambda p: p.session)
    rows: list[ReturnPoint] = []
    holdings = benchmark = 1.0
    left_out = 0
    for i, point in enumerate(ordered):
        if i == 0:
            rows.append(ReturnPoint(session=point.session, holdings=0.0, benchmark=0.0))
            continue
        before = ordered[i - 1].benchmark_close
        if point.period_factor is None or before is None or point.benchmark_close is None:
            left_out += 1
            rows.append(ReturnPoint(session=point.session))
            continue
        holdings *= point.period_factor
        benchmark *= point.benchmark_close / before
        rows.append(
            ReturnPoint(session=point.session, holdings=holdings - 1, benchmark=benchmark - 1)
        )
    return Chained(points=tuple(rows), left_out=left_out)
