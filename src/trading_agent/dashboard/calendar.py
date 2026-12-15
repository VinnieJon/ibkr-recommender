"""The Calendar tab and the Earnings column (PRD AC-19, AC-20; contracts/sheets-template.md).

Each holding's next expected report: the calendar's earliest date for the stock from today on,
matched by the symbol rule the agent uses everywhere (`BRK.B` in the calendar is `BRK B` at the
broker). Expected, never confirmed — the tab says so above its table, always.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final

from trading_agent.dashboard.cells import (
    KYIV,
    NO_CALENDAR,
    NO_DATE,
    Cell,
    aware,
    in_words,
    serial_date,
)
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.words import TIME_WORDS
from trading_agent.earnings.models import EarningsDate
from trading_agent.trailing import normalize_symbol

EXPECTED: Final = "Dates are expected, not confirmed by the companies · from Alpha Vantage"


def _today(now: datetime) -> date:
    # The user's day, as every date on the tabs is (contracts/sheets-template.md).
    return aware(now).astimezone(KYIV).date()


def next_reports(
    held: Sequence[str], calendar: Sequence[EarningsDate], now: datetime
) -> dict[str, EarningsDate | None]:
    """Each held symbol's next expected report from today on, or None when the calendar lists
    none — keyed by the broker's spelling."""
    today = _today(now)
    keys = {normalize_symbol(symbol) for symbol in held}
    soonest: dict[str, EarningsDate] = {}
    for entry in calendar:  # the whole market's three months: only the held stocks' are kept
        key = normalize_symbol(entry.symbol)
        if key not in keys or entry.report_date < today:
            continue
        if key not in soonest or entry.report_date < soonest[key].report_date:
            soonest[key] = entry
    return {symbol: soonest.get(normalize_symbol(symbol)) for symbol in held}


def _row(symbol: str, report: EarningsDate | None, today: date, known: bool) -> tuple[Cell, ...]:
    if report is None:
        return (symbol, NO_DATE if known else NO_CALENDAR, None, None)
    words = TIME_WORDS.get(report.time_of_day) if report.time_of_day else None
    return (symbol, serial_date(report.report_date), (report.report_date - today).days, words)


def calendar_tab(
    reports: dict[str, EarningsDate | None],
    now: datetime,
    *,
    read_on: date | None,
    collection: str,
    check: str,
) -> TabContent:
    """The soonest report first, a holding with no date last; ``read_on`` is the date of the
    calendar kept, None before the first one — when every row reads "no calendar yet", not "no
    date". The collection and check lines as the caller words them (lines.collection_line,
    lines.check_line); the check line goes on to say which calendar the tab shows, so a failed
    check still dates what is under it (AC-20)."""
    today = _today(now)
    ordered = sorted(
        reports.items(),
        key=lambda item: (item[1] is None, item[1].report_date if item[1] else date.max, item[0]),
    )
    rows = [_row(s, r, today, read_on is not None) for s, r in ordered]
    limit = LAYOUTS["calendar"].max_rows
    if len(rows) > limit:
        rows = [*rows[: limit - 1], (f"{len(rows) - limit + 1} more holdings not shown", None, None, None)]
    shown = check if read_on is None else f"{check} · showing the calendar read {in_words(read_on)}"
    return TabContent(
        tab="calendar",
        lines=(freshness_line(now), collection, EXPECTED, shown),
        rows=tuple(rows),
    )
