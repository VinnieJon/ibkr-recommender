"""A candidate's dividend, its yield and its marks (candidates-additions t03; PRD AC-01 - AC-03;
sad.md §8).

Pure: from the figures' twelve months of dividends paid to common holders (``Figures.dividends``),
the twelve months before them (``dividends_before``), the latest report's quarter against the same
quarter a year before (``figures.latest_report_quarters``), and the market value on the row:

- **YES** — twelve months' dividends above zero; the yield is them over the market value, the same
  twelve months the row's P/FCF uses. Example: $410M over $15.2B is 2.7%.
- **NO** — read, never assumed (AC-02): the filings report no dividend paid over the twelve months
  (``NoDividend``), or a sum of zero or below, paid early in the year and none since.
- **UNKNOWN** — the filings cannot say either way: a period missing, two values for one period. And
  a yield above 100%, which no filing can make true: a figure gone wrong is not shown as one.

Marks, on YES only, so a special payment or a cut does not pass as the regular yield (AC-03):
*may have been cut* when the latest quarter's dividends are less than the settings'
``dividend_cut_ratio`` (0.5) times the same quarter's a year before; *may include a one-off payment*
when the twelve months are more than ``dividend_jump_ratio`` (1.5) times the twelve before. When both
hold, the cut wins: it is the later fact, and the one that changes the yield to come. A mark needs
both of its figures known and the earlier above zero; without them, no mark — never a guess. The
latest report's quarters are looked at only for dividends paid (:func:`reads_quarters`), so the
caller frames them for those alone; quarters it could not frame are ``None``: the dividend and its
yield stand, with no cut mark.

Every figure a dividend stands on is named as the row's figures name it (PRD N7) — the rule says
which is which, so no caller tells them apart by position.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_agent.candidates.figures import Dividends, Known, NoDividend, ReportQuarters

State = Literal["YES", "NO", "UNKNOWN"]
Mark = Literal["ONE_OFF", "CUT"]
# The figures a dividend stands on, by the names the row's figures give them (candidates.db).
UsedName = Literal[
    "dividends_paid",  # the twelve months
    "dividends_paid_before",  # the twelve months before them, which a jump compared
    "dividends_quarter",  # the latest quarter's, which a cut compared
    "dividends_quarter_year_before",  # the same quarter's a year before
    "no_dividend_reported",  # twelve months the filings report none for (AC-02)
]
NO_DIVIDEND_REPORTED: UsedName = "no_dividend_reported"


class Used(BaseModel):
    """One figure a dividend stands on, with its name and its filing (PRD N7)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: UsedName
    figure: Annotated[Known | NoDividend, Field(discriminator="kind")]

    @model_validator(mode="after")
    def _none_reported_is_named_so(self) -> Self:
        if (self.name == NO_DIVIDEND_REPORTED) != isinstance(self.figure, NoDividend):
            raise ValueError("twelve months with no dividend reported, and only they, are so named")
        return self


class Dividend(BaseModel):
    """A candidate's dividend as its row shows it, with the figures it stands on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: State
    dividend_yield: float | None = None  # a fraction, with YES only
    mark: Mark | None = None  # with YES only
    why: str | None = None  # with UNKNOWN: what the filings do not give
    # The twelve months' dividends — or that none was reported — and the figures a mark compared,
    # each named, with its filing (N7).
    used: tuple[Used, ...] = ()

    @model_validator(mode="after")
    def _as_its_state_says(self) -> Self:
        paid = self.state == "YES"
        if paid != (self.dividend_yield is not None):
            raise ValueError("a yield comes with a dividend paid, and only with one")
        if self.mark is not None and not paid:
            raise ValueError("a mark comes with a dividend paid only")
        if (self.state == "UNKNOWN") != (self.why is not None):
            raise ValueError("an unknown dividend says why, and only it")
        return self


def dividend(
    twelve_months: Dividends,
    twelve_before: Dividends,
    latest: ReportQuarters | None,
    market_value: float,
    *,
    jump_ratio: float,
    cut_ratio: float,
) -> Dividend:
    """The row's dividend. ``market_value`` is the row's, above zero. ``latest`` is looked at only
    when :func:`reads_quarters` says so."""
    if isinstance(twelve_months, NoDividend):
        return Dividend(state="NO", used=(Used(name=NO_DIVIDEND_REPORTED, figure=twelve_months),))
    if not isinstance(twelve_months, Known):
        return Dividend(state="UNKNOWN", why=f"dividends paid: {twelve_months.reason}")
    paid = Used(name="dividends_paid", figure=twelve_months)
    if twelve_months.value <= 0:
        return Dividend(state="NO", used=(paid,))
    dividend_yield = twelve_months.value / market_value
    if not 0 < dividend_yield <= 1:
        return Dividend(
            state="UNKNOWN",
            why=f"a yield of {dividend_yield:.0%} cannot be right",
            used=(paid,),
        )
    used = [paid]
    mark: Mark | None = None
    cut = _cut(latest, cut_ratio)
    if cut is not None:
        mark = "CUT"
        used.extend(cut)
    elif isinstance(twelve_before, Known) and twelve_before.value > 0:
        if twelve_months.value > jump_ratio * twelve_before.value:
            mark = "ONE_OFF"
            used.append(Used(name="dividends_paid_before", figure=twelve_before))
    return Dividend(state="YES", dividend_yield=dividend_yield, mark=mark, used=tuple(used))


def reads_quarters(twelve_months: Dividends) -> bool:
    """Whether :func:`dividend` looks at the latest report's quarters for these twelve months: only
    for dividends paid, above zero, where a cut can be marked."""
    return isinstance(twelve_months, Known) and twelve_months.value > 0


def _cut(latest: ReportQuarters | None, cut_ratio: float) -> tuple[Used, Used] | None:
    """The latest quarter's dividends and the same quarter's a year before, if a cut: less than
    ``cut_ratio`` times the earlier, which was above zero."""
    if latest is None or latest.year_before is None:
        return None
    now, then = latest.quarter.dividends, latest.year_before.dividends
    if not (isinstance(now, Known) and isinstance(then, Known)) or then.value <= 0:
        return None
    if now.value >= cut_ratio * then.value:
        return None
    return (
        Used(name="dividends_quarter", figure=now),
        Used(name="dividends_quarter_year_before", figure=then),
    )
