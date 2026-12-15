"""The recommended stop, `Dist%` and the flag, exactly as `CONTEXT.md` defines them.

stop = peak × (1 − trailing percent); `Dist%` = (last − stop) / stop; the flag is `NEW` when no prior
peak existed for the position, `STOP TRIGGERED` at or below 0%, `WATCH` below 2%, `OK` otherwise.
The peak itself is the store's (ADR 0003, 0007); a stop only falls when the percent does (ADR 0017).

The stop is the price the user sees, rounded to the cent — to the hundredth of a cent below $1,
where shares trade in finer steps — and the flag is judged against that price in decimal arithmetic.
In binary floating point $10.00 at 7% is 9.299999999999999, and a last price of $9.30, exactly at
the stop the user sees, would read as just above it: `WATCH` instead of `STOP TRIGGERED`.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

Flag = Literal["OK", "WATCH", "STOP TRIGGERED", "NEW"]

WATCH_BELOW = Decimal("0.02")  # CONTEXT.md, Flag: WATCH when within 2% above the stop

_CENT = Decimal("0.01")
_SUB_PENNY = Decimal("0.0001")


class Stop(BaseModel):
    """One holding's recommendation for this cycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stop: float | None  # None while the position has no peak yet
    dist: float | None  # a fraction: 0.017 is 1.7%; None without a stop
    flag: Flag


def _decimal(value: float) -> Decimal:
    # repr, not the float itself: 9.3 is the decimal 9.3, not 9.2999999999999998223643160599749535.
    return Decimal(repr(value))


def _stop(peak: float, pct: float) -> Decimal:
    if peak <= 0:
        raise ValueError(f"a peak is positive: {peak}")
    if not 0 < pct < 100:
        raise ValueError(f"a trailing percent lies between 0 and 100: {pct}")
    exact = _decimal(peak) * (1 - _decimal(pct) / 100)
    step = _CENT if exact >= 1 else _SUB_PENNY
    return exact.quantize(step, rounding=ROUND_HALF_UP)


def stop_price(peak: float, pct: float) -> float:
    """The recommended stop for a peak and a trailing percent given in percent (8.0 is 8%)."""
    return float(_stop(peak, pct))


def recommend(peak: float | None, pct: float, last: float | None, *, new: bool) -> Stop:
    """The stop, `Dist%` and flag for one holding.

    ``last`` is the last accepted price — this cycle's, or an earlier one when this cycle's was
    missing or refused (AC-07). ``new`` is true when no peak existed for the position before this
    reading. A position never priced has no peak and is `NEW` with a blank stop; one with a peak
    always has a last accepted price, the one the peak was set or kept by, and the caller passes it.
    """
    if peak is None:
        return Stop(stop=None, dist=None, flag="NEW")
    if last is None:
        raise ValueError("a position with a peak has a last accepted price")
    stop = _stop(peak, pct)
    price = _decimal(last)
    gap = price - stop
    dist = float(gap / stop)
    if new:
        flag: Flag = "NEW"
    elif gap <= 0:
        flag = "STOP TRIGGERED"
    elif gap < stop * WATCH_BELOW:
        flag = "WATCH"
    else:
        flag = "OK"
    return Stop(stop=float(stop), dist=dist, flag=flag)
