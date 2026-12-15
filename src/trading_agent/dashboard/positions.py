"""The Positions tab (PRD AC-01, AC-02, AC-07 - AC-09; contracts/sheets-template.md § Positions)."""

from __future__ import annotations

from datetime import datetime
from typing import Final

from trading_agent.dashboard.cells import NO_CALENDAR, NO_DATE, Cell, serial, serial_date
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.view import PositionView

NO_HOLDINGS: Final = "No holdings in the account"


def _row(p: PositionView, calendar_known: bool, calendar_note: str | None) -> tuple[Cell, ...]:
    if calendar_note is not None:
        earnings: Cell = calendar_note
    elif not calendar_known:
        earnings = NO_CALENDAR  # unlike "no date", which the calendar says of a company
    else:
        earnings = serial_date(p.earnings) if p.earnings is not None else NO_DATE
    return (
        p.symbol,
        p.flag,
        p.dist,
        p.last,
        serial(p.last_as_of) if p.last_as_of is not None else None,
        p.stop,
        p.peak,
        p.pct / 100,
        p.qty,
        earnings,
        p.price_note,
        p.avg_cost,
    )


def positions_tab(
    positions: list[PositionView],
    now: datetime,
    *,
    calendar_known: bool,
    calendar_note: str | None = None,
) -> TabContent:
    """Lowest `Dist%` first — a stock below its stop leads — and a holding without a stop last;
    beyond the tab's limit, the nearest their stop are kept and the account line says so.
    ``calendar_note`` stands in every Earnings cell when the calendar could not be read this
    cycle (t09), so a calendar kept is never shown as missing."""
    ordered = sorted(
        positions, key=lambda p: (p.dist is None, p.dist if p.dist is not None else 0, p.symbol)
    )
    limit = LAYOUTS["positions"].max_rows
    if not ordered:
        account = NO_HOLDINGS
    elif len(ordered) > limit:
        account = (
            f"{limit} shown, {len(ordered) - limit} more not shown: the {limit} nearest their stop"
        )
    else:
        account = ""
    rows = tuple(_row(p, calendar_known, calendar_note) for p in ordered[:limit])
    return TabContent(tab="positions", lines=(freshness_line(now, prices=True), account), rows=rows)
