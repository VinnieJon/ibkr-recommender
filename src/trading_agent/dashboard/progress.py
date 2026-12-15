"""The Progress tab (portfolio progress PRD AC-11 - AC-16, AC-19; ADR 0027;
contracts/sheets-template.md § Progress).

Four lines, then three tables side by side under one header row (``layout.LAYOUTS["progress"]``):

- ``A2``, the total to set beside the broker's statement: the realized profit of every sale since
  the first trade the agent holds, plus the profit held at the last session's close, with that
  session's date and what it leaves out (AC-11). Before the first point, when it comes.
- ``A3``, the stop sales' verdicts: how many are fixed and what they saved or cost in all, how many
  are pending (AC-14). ``A4``, the holdings' return since the first point beside the S&P 500's over
  the same sessions (AC-16).
- ``A:D``, each stock at the last close: its realized profit, its profit held, their sum, the
  largest gain first (AC-13). ``F:M``, each full sale's verdict, the newest first. ``O:T``, every
  session from the first point to the last, oldest first, for the template's two charts: a session
  without a point is a row with its date alone — a gap, never a zero (AC-12).

Everything is read from what the session's last cycle stored, so every cycle of the next day shows
the same close until the next is made.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.config import CYCLE_TIMES_ET, CYCLE_ZONE
from trading_agent.dashboard.cells import (
    Cell,
    day_in_words,
    in_kyiv,
    in_words,
    serial_date,
    two_places,
)
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import GRACE, freshness_line, next_slot
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.notify.holidays import is_trading_day
from trading_agent.progress.points import HeldAtClose, SessionPoint
from trading_agent.progress.returns import Chained, chained
from trading_agent.progress.sales import Sale
from trading_agent.progress.sessions import sessions_between, sessions_from
from trading_agent.progress.shares import shares
from trading_agent.progress.verdicts import SaleVerdict

NOT_INCLUDED: Final = "dividends, interest and fees not included"
_NEW_YORK: Final = ZoneInfo(CYCLE_ZONE)
_LAST_CYCLE: Final = max(CYCLE_TIMES_ET)
# The three tables' widths, a blank column after each of the first two (contract § Progress).
_STOCKS: Final = 4
_SALES: Final = 8
_SESSIONS: Final = 6


class ProgressRead(BaseModel):
    """What the tab reads of ``state.db``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    points: tuple[SessionPoint, ...] = ()  # in session order
    # The holdings the last point was made from.
    last_held: tuple[HeldAtClose, ...] = ()
    sales: tuple[Sale, ...] = ()
    verdicts: tuple[SaleVerdict, ...] = ()
    first_trade: date | None = None
    verdict_sessions: int = Field(default=20, ge=1)

    @property
    def last_point(self) -> SessionPoint | None:
        return self.points[-1] if self.points else None


def next_close_by(now: datetime) -> datetime:
    """When the next session's point is due: its last cycle, a weekday the exchange opens, plus the
    grace a cycle at work is given."""
    after = now
    while True:
        slot = next_slot(after, (_LAST_CYCLE,), _NEW_YORK, weekdays_only=True)
        if is_trading_day(slot.astimezone(_NEW_YORK).date()):
            return slot + GRACE
        after = slot


def total_line(read: ProgressRead, now: datetime) -> str:
    """`Profit at the close of Mon 7 Dec 2026: 120.40 $ = realized 20.40 $ (sales since 2 Mar 2026)
    + held 100.00 $ · dividends, interest and fees not included` (AC-11)."""
    point = read.last_point
    if point is None:
        return (
            "No session closed yet: the first total comes with a session's last cycle, by "
            f"{in_kyiv(next_close_by(now))} · {NOT_INCLUDED}"
        )
    since = (
        f"sales since {in_words(read.first_trade)}"
        if read.first_trade is not None
        else "no trade recorded yet"
    )
    return (
        f"Profit at the close of {day_in_words(point.session)}: {two_places(point.total)} $ = "
        f"realized {two_places(point.realized_total)} $ ({since}) + held "
        f"{two_places(point.held_profit)} $ · {NOT_INCLUDED}"
    )


def _money(value: float) -> str:
    """`saved 25.10 $`, or `cost 4.00 $`: a verdict's sum in words, its sign in the verb."""
    return f"{'saved' if value >= 0 else 'cost'} {two_places(abs(value))} $"


def no_sale_yet(sessions: int) -> str:
    return f"No full sale yet: each gets a verdict {sessions} sessions after it"


def stops_line(read: ProgressRead) -> str:
    """`Stop sales: 2 fixed, saved 25.10 $ in all; 1 pending` (AC-14): the fixed verdicts of
    stop sales only; a manual sale's is on its row, never in the total."""
    if not read.verdicts:
        return no_sale_yet(read.verdict_sessions)
    stops = [v for v in read.verdicts if v.sale.stop_sale]
    fixed = [v for v in stops if v.verdict is not None and v.verdict.fixed]
    pending = len(stops) - len(fixed)
    manual = sum(1 for v in read.verdicts if v.sale.stop_sale is False)
    unknown = sum(1 for v in read.verdicts if v.sale.stop_sale is None)
    if fixed:
        total = sum(v.verdict.value or 0.0 for v in fixed if v.verdict is not None)
        said = f"Stop sales: {len(fixed)} fixed, {_money(total)} in all; {pending} pending"
    elif stops:
        said = f"Stop sales: none fixed yet; {pending} pending"
    else:
        said = "No stop sale yet"
    others = []
    if manual:
        others.append(f"{manual} manual")
    if unknown:
        others.append(f"{unknown} with the stop not known")
    return f"{said} · {', '.join(others)} on the rows" if others else said


def _percent(fraction: float) -> str:
    """`+1.2%`: a return to one decimal of a percent, with its sign."""
    return f"{fraction * 100:+.1f}%"


def return_line(read: ProgressRead, lines: Chained) -> str:
    """`Return since 7 Dec 2026: +1.2% · S&P 500 +0.8% over the same sessions · prices only`
    (AC-16)."""
    last = lines.last
    if len(read.points) < 2 or last is None:
        return (
            "Return beside the S&P 500: from the second session's close on · prices only, a "
            "purchase or a sale moving neither"
        )
    assert last.holdings is not None and last.benchmark is not None
    left = (
        f" · {lines.left_out} session{'s' if lines.left_out != 1 else ''} left out of both — "
        "holdings changed with no trade seen, nothing held, or no S&P 500 close"
        if lines.left_out
        else ""
    )
    return (
        f"Return since {in_words(read.points[0].session)}: {_percent(last.holdings)} · S&P 500 "
        f"{_percent(last.benchmark)} over the same sessions · prices only{left}"
    )


def _stock_rows(read: ProgressRead) -> list[tuple[Cell, ...]]:
    point = read.last_point
    if point is None:
        return []
    return [
        (s.symbol, s.realized, s.held, s.total)
        for s in shares(read.sales, read.last_held, through=point.session)
    ]


def _kind(sale: Sale) -> str:
    if sale.stop_sale is None:
        return "stop not known"
    return "stop sale" if sale.stop_sale else "manual"


def _status(v: SaleVerdict, sessions: int, last: date | None) -> str:
    """Fixed and how, or how many sessions have passed since the sale of the verdict's count."""
    verdict = v.verdict
    if verdict is not None and verdict.fixed and verdict.on is not None:
        how = "bought back" if verdict.compared_with == "REBUY" else "close of"
        said = f"fixed: {how} {in_words(verdict.on)}"
    else:
        passed = min(sessions_between(v.sale.sold_on, last), sessions) if last else 0
        said = f"pending: {passed} of {sessions} sessions"
        if verdict is None or verdict.price is None:
            said += ", no close yet"
    return f"{said} · price typed" if v.sale.source == "TYPED" else said


def _sale_rows(read: ProgressRead) -> list[tuple[Cell, ...]]:
    newest = sorted(read.verdicts, key=lambda v: (v.sale.sold_on, v.sale.symbol), reverse=True)
    rows: list[tuple[Cell, ...]] = []
    for v in newest:
        verdict = v.verdict
        rows.append(
            (
                serial_date(v.sale.sold_on),
                v.sale.symbol,
                v.sale.quantity,
                v.sale.net_price,
                _kind(v.sale),
                verdict.price if verdict is not None else None,
                verdict.value if verdict is not None and verdict.price is not None else None,
                _status(
                    v,
                    read.verdict_sessions,
                    read.last_point.session if read.last_point else None,
                ),
            )
        )
    return rows


def _session_rows(read: ProgressRead, lines: Chained) -> list[tuple[Cell, ...]]:
    if not read.points:
        return []
    by_day = {p.session: p for p in read.points}
    returns = {r.session: r for r in lines.points}
    rows: list[tuple[Cell, ...]] = []
    # Every session between the first point and the last, and any point on a day the calendar
    # thinks closed, so no point counted in the return is missing from the rows.
    days = sorted(set(sessions_from(read.points[0].session, read.points[-1].session)) | set(by_day))
    for day in days:
        point = by_day.get(day)
        if point is None:
            rows.append((serial_date(day), None, None, None, None, None))  # a gap, never a zero
            continue
        r = returns[day]
        rows.append(
            (
                serial_date(day),
                point.total,
                point.realized_total,
                point.held_profit,
                r.holdings,
                r.benchmark,
            )
        )
    return rows


def _side_by_side(*tables: tuple[Sequence[tuple[Cell, ...]], int]) -> list[tuple[Cell, ...]]:
    """The tables' rows laid side by side, a blank column after each but the last."""
    height = max((len(rows) for rows, _ in tables), default=0)
    out: list[tuple[Cell, ...]] = []
    for i in range(height):
        row: list[Cell] = []
        for n, (rows, width) in enumerate(tables):
            row.extend(rows[i] if i < len(rows) else (None,) * width)
            if n < len(tables) - 1:
                row.append(None)
        out.append(tuple(row))
    return out


def progress_tab(read: ProgressRead, now: datetime) -> TabContent:
    """The four lines and the three tables. The sessions are the longest: past the tab's rows, the
    newest are kept."""
    lines = chained(read.points)
    limit = LAYOUTS["progress"].max_rows
    rows = _side_by_side(
        (_stock_rows(read)[:limit], _STOCKS),
        (_sale_rows(read)[:limit], _SALES),
        (_session_rows(read, lines)[-limit:], _SESSIONS),
    )
    return TabContent(
        tab="progress",
        lines=(freshness_line(now), total_line(read, now), stops_line(read), return_line(read, lines)),
        rows=tuple(rows),
    )
