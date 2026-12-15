"""The broker's activity statement, read (PRD AC-09, AC-10; sad.md §6, §11 R4).

Pure: text in, the statement's account and its stock trades out, or why not. Nothing is stored here.

The statement is the broker's CSV "Activity Statement": every line starts with its section's name
and the line's kind — ``Header``, ``Data``, ``SubTotal``, ``Total`` — and a ``Header`` line names the
columns of the ``Data`` lines after it, until the next. ``Trades`` comes twice, stocks then forex,
each with a header of its own. Only stock trades in US dollars are taken; a section this does not
need is passed over, but a ``Trades`` header without a column it needs is refused, as is a stock
trade in another currency, so a changed format never stores half a statement.

Each row is one order, not one execution: its quantity is the order's, its price the average. Its
time is New York's, as the statement prints it. ``Open Positions`` gives the shares held at its
end, from which each sale's holding before and after is counted back: a sale's kind comes from the
statement itself, since the agent's readings before 5 December 2026 are the paper account's. The statement ends the day before the agent reads
the broker's own record of fills, so its orders and those fills never cover one day (data-model.md).
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from typing import Final
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trading_agent.config import CYCLE_ZONE
from trading_agent.progress.sales import Fill, Side
from trading_agent.trailing.percent import normalize_symbol

_NEW_YORK = ZoneInfo(CYCLE_ZONE)
_TRADE_COLUMNS: Final = (
    "DataDiscriminator",
    "Asset Category",
    "Currency",
    "Symbol",
    "Date/Time",
    "Quantity",
    "T. Price",
    "Comm/Fee",
    "Realized P/L",
)


class StatementRefused(Exception):
    """Why nothing of a statement is taken, in one line for the user (AC-10)."""


class StatementTrade(BaseModel):
    """One stock order of the statement, with what the import needs beside it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fill: Fill
    # The broker's cost basis per share, for a sell that gives one; None for a buy.
    basis: float | None = Field(default=None, gt=0)
    # The holding just before and just after it, counted back from the statement's end.
    held_before: float
    held_after: float


class Statement(BaseModel):
    """What the statement says that the import needs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account: str
    period: str
    period_end: date
    trades: tuple[StatementTrade, ...]  # its stock orders, in its own row order
    held_at_end: dict[str, float]  # by normalized symbol

    @property
    def fills(self) -> tuple[Fill, ...]:
        return tuple(t.fill for t in self.trades)


# Rows of a stock order the statement may print under it when lot or execution detail is asked for:
# details of the order row above, never trades of their own.
_ORDER_DETAIL: Final = frozenset({"ClosedLot", "Trade", "Execution"})
# Sections whose stock rows change a holding without a trade: counting holdings back through
# trades alone would be wrong across them, so a statement holding any is refused.
_HOLDING_CHANGES: Final = ("Corporate Actions", "Transfers")


def _number(text: str, what: str, line: int) -> float:
    try:
        return float(text.replace(",", ""))
    except ValueError:
        raise StatementRefused(f"line {line}: {what} {text!r} is not a number") from None


def _moment(text: str, line: int) -> datetime:
    try:
        naive = datetime.strptime(text.strip(), "%Y-%m-%d, %H:%M:%S")
    except ValueError:
        raise StatementRefused(f"line {line}: the trade's time {text!r} is not as expected") from None
    return naive.replace(tzinfo=_NEW_YORK)


def _period_end(period: str) -> date:
    try:
        return datetime.strptime(period.split(" - ")[-1].strip(), "%B %d, %Y").date()
    except ValueError:
        raise StatementRefused(f"the statement's period {period!r} is not as expected") from None


def _trade(row: dict[str, str], line: int) -> tuple[Fill, float | None]:
    if row["Currency"] != "USD":
        raise StatementRefused(f"line {line}: a stock traded in {row['Currency']}, not US dollars")
    quantity = _number(row["Quantity"], "the quantity", line)
    if quantity == 0:
        raise StatementRefused(f"line {line}: a trade of no shares")
    price = _number(row["T. Price"], "the price", line)
    if price <= 0:
        raise StatementRefused(f"line {line}: a trade at no price")
    fee = _number(row["Comm/Fee"], "the commission", line)
    if fee > 0:
        raise StatementRefused(f"line {line}: a commission credited, not charged")
    side: Side = "SELL" if quantity < 0 else "BUY"
    fill = Fill(
        key=None,
        symbol=row["Symbol"],
        side=side,
        filled_at=_moment(row["Date/Time"], line),
        quantity=abs(quantity),
        price=price,
        commission=-fee,
        realized=_number(row["Realized P/L"], "the realized profit", line) if side == "SELL" else None,
    )
    cost = row.get("Basis", "").strip()
    basis = abs(_number(cost, "the cost basis", line)) / fill.quantity if side == "SELL" and cost else None
    return fill, basis if basis else None


def _around(
    rows: list[tuple[Fill, float | None]], held_at_end: dict[str, float]
) -> tuple[StatementTrade, ...]:
    """Each order with its holding just before and after, counted back from the end."""
    held = dict(held_at_end)
    around: list[tuple[float, float]] = [(0.0, 0.0)] * len(rows)
    for i in sorted(range(len(rows)), key=lambda i: rows[i][0].filled_at, reverse=True):
        f = rows[i][0]
        symbol = normalize_symbol(f.symbol)
        after = held.get(symbol, 0.0)
        before = after + f.quantity if f.side == "SELL" else after - f.quantity
        held[symbol] = before
        around[i] = (before, after)
    return tuple(
        StatementTrade(fill=f, basis=b, held_before=before, held_after=after)
        for (f, b), (before, after) in zip(rows, around, strict=True)
    )


def read_statement(text: str) -> Statement:
    """The statement's account, period, stock orders and holdings at its end; ``StatementRefused``
    when it is not one, or not one this reads whole."""
    account: str | None = None
    period = ""
    rows: list[tuple[Fill, float | None]] = []
    held_at_end: dict[str, float] = {}
    headers: dict[str, list[str]] = {}
    saw_trades = False
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        for line, cells in enumerate(reader, start=1):
            if len(cells) < 2:
                continue
            section, kind, values = cells[0].strip(), cells[1].strip(), cells[2:]
            if kind == "Header":
                headers[section] = values
                saw_trades = saw_trades or section == "Trades"
                continue
            if kind != "Data":
                continue
            if section in ("Statement", "Account Information") and len(values) >= 2:
                if section == "Account Information" and values[0] == "Account":
                    account = values[1].strip()
                if section == "Statement" and values[0] == "Period":
                    period = values[1].strip()
                continue
            fields = dict(zip(headers.get(section, []), values, strict=False))
            if section in _HOLDING_CHANGES and fields.get("Asset Category") == "Stocks":
                raise StatementRefused(
                    f"line {line}: {section.lower()} change a holding without a trade: choose a "
                    "period without them"
                )
            if section == "Open Positions":
                # The Summary row only: lot rows beside it would count the holding twice.
                if fields.get("Asset Category") == "Stocks" and fields.get(
                    "DataDiscriminator"
                ) == "Summary":
                    symbol = normalize_symbol(fields.get("Symbol", ""))
                    quantity = _number(fields.get("Quantity", ""), "a holding's quantity", line)
                    held_at_end[symbol] = held_at_end.get(symbol, 0.0) + quantity
                continue
            if section != "Trades":
                continue
            header = headers.get("Trades")
            if header is None:
                raise StatementRefused(f"line {line}: a trade before the trades' header")
            if "Asset Category" not in header:
                raise StatementRefused(f"line {line}: the trades have no column 'Asset Category'")
            if fields.get("Asset Category") != "Stocks":
                continue  # forex, and whatever else the account trades: not a stock
            missing = [c for c in _TRADE_COLUMNS if c not in header]
            if missing:
                raise StatementRefused(f"line {line}: the trades have no column {missing[0]!r}")
            discriminator = fields["DataDiscriminator"]
            if discriminator in _ORDER_DETAIL:
                continue  # a detail of the order row above it
            if discriminator != "Order":
                raise StatementRefused(f"line {line}: a trade row of kind {discriminator!r}")
            rows.append(_trade(fields, line))
        if account is None:
            raise StatementRefused("no account named: not an activity statement")
        if not saw_trades:
            raise StatementRefused("no trades section: not an activity statement with its trades")
        return Statement(
            account=account,
            period=period,
            period_end=_period_end(period),
            trades=_around(rows, held_at_end),
            held_at_end=held_at_end,
        )
    except ValidationError as exc:
        raise StatementRefused(f"a figure the statement gives is not usable: {exc.errors()[0]['msg']}") from None
