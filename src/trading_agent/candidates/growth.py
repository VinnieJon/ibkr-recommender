"""Revenue growth and its label (candidates-additions t03; PRD AC-04, AC-05; sad.md §5, §8).

Pure: from a company's fiscal years, oldest first (``figures.Figures.years``), the last fiscal
year's revenue growth, the compound average a year over the three years before it, and a label:

- *growing* when that average is at least the settings' ``growing_min_cagr`` (10%) a year and the
  last year was not below zero;
- *shrinking* when the average is below zero;
- *steady* otherwise.

The average is compound — the latest revenue over that of three fiscal years before, to the third
root — not a plain average of the three yearly rates, which one rebound year lifts past 10% (idea
brief §9). Example: revenue 3.32B three fiscal years before the latest, 4.27B the year before it and
4.80B in it: last year +12.4%, the average +13.1% a year, *growing*.

A year is found as the checks find it (:func:`checks.years_before`): the fiscal year ending within
their slack of the latest's end so many years earlier, so a 52/53-week calendar counts. With a year
missing, or a revenue unknown or not above zero, a figure that cannot be worked out is None with its
reason — ``TOO_FEW_YEARS`` or ``UNKNOWN``, the codes ``candidates.db`` stores, which the tab alone
puts in words — the other stands, and no label is given (AC-05): unknown, never zero.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.candidates.checks import years_before
from trading_agent.candidates.figures import FiscalYear, Known

Label = Literal["GROWING", "STEADY", "SHRINKING"]
# Why a growth figure is not given: no fiscal year that many years before the latest, or a revenue
# unknown or not above zero.
Why = Literal["TOO_FEW_YEARS", "UNKNOWN"]

TOO_FEW_YEARS: Final[Why] = "TOO_FEW_YEARS"
UNKNOWN: Final[Why] = "UNKNOWN"


class Growth(BaseModel):
    """A company's growth as its row shows it, with the revenues it stands on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    last_year: float | None  # a fraction; None with last_year_why
    cagr3: float | None  # compound, a year, over three fiscal years; None with cagr3_why
    label: Label | None  # only with both figures
    last_year_why: Why | None = None
    cagr3_why: Why | None = None
    # The revenues used, newest first: the latest, the year before, three years before — each with
    # its filing (PRD AC-04, N7). Only those a figure was worked out from.
    revenues: tuple[Known, ...] = ()

    @model_validator(mode="after")
    def _a_figure_or_its_reason(self) -> Self:
        for figure, why in ((self.last_year, self.last_year_why), (self.cagr3, self.cagr3_why)):
            if (figure is None) == (why is None):
                raise ValueError("a growth figure is given, or why it is not, never both")
        if self.label is not None and (self.last_year is None or self.cagr3 is None):
            raise ValueError("a growth label stands on both of its figures")
        return self


def growth(years: Sequence[FiscalYear], growing_min_cagr: float) -> Growth:
    """``years`` oldest first, as the figures give them."""
    latest = _revenue(years[-1]) if years else None
    used: dict[int, Known] = {}
    if latest is not None:
        used[0] = latest

    last_year, last_year_why = _rate(years, latest, 1, used)
    cagr3, cagr3_why = _rate(years, latest, 3, used)
    label: Label | None = None
    if last_year is not None and cagr3 is not None:
        if cagr3 < 0:
            label = "SHRINKING"
        elif cagr3 >= growing_min_cagr and last_year >= 0:
            label = "GROWING"
        else:
            label = "STEADY"
    return Growth(
        last_year=last_year,
        cagr3=cagr3,
        label=label,
        last_year_why=last_year_why,
        cagr3_why=cagr3_why,
        revenues=tuple(used[k] for k in sorted(used))
        if last_year is not None or cagr3 is not None
        else (),
    )


def _revenue(year: FiscalYear) -> Known | None:
    """The year's revenue if known and above zero: what a growth can be worked out from."""
    revenue = year.revenue
    return revenue if isinstance(revenue, Known) and revenue.value > 0 else None


def _rate(
    years: Sequence[FiscalYear], latest: Known | None, back: int, used: dict[int, Known]
) -> tuple[float | None, Why | None]:
    """The compound rate a year from ``back`` fiscal years before the latest, or why not."""
    then = years_before(years, back) if years else None
    if then is None:
        return None, TOO_FEW_YEARS
    earlier = _revenue(then)
    if latest is None or earlier is None:
        return None, UNKNOWN
    used[back] = earlier
    return (latest.value / earlier.value) ** (1 / back) - 1, None
