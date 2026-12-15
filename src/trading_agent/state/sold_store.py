"""The post-sale watch's rows in ``state.db`` (version 8; data-model.md; ADR 0024).

Open watches and the ones ended, what is told once about a typed sale price or cost, and what the
agent's own readings say of a stock it held. It shares the cycle's ``state.db`` connection, so a
cycle's watches are stored in a transaction of their own after the reading — never inside it: a
watch never touches a held stock's peak, stop or percent (PRD N5). Raw SQL lives only in the
``state`` package.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

from trading_agent.reentry.state import EndedWatch, EndWhy, Listing, WatchState

from .handle import Handle
from .migrations import utcnow

_NEW_YORK = ZoneInfo("America/New_York")

_COLUMNS = (
    "symbol, sold_on, sale_price, avg_cost, split_ratio, instrument_id, exchange, history_on, "
    "history_low, history_low_on, quote_low, quote_low_at, last_price, last_price_at, "
    "signalled_low, unpriced_since, started_at"
)


def _date(text: str | None) -> date | None:
    return None if text is None else date.fromisoformat(text)


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def _iso(value: date | datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def new_york_day(captured_at: str) -> date:
    """The New York date of a reading's UTC moment: the session it belongs to."""
    return datetime.fromisoformat(captured_at).astimezone(_NEW_YORK).date()


class SoldWatches:
    """The watches of one ``state.db``, on the connection of the handle given (the cycle's)."""

    def __init__(self, handle: Handle) -> None:
        self._handle = handle

    # ------------------------------------------------------------------ reads
    def open(self, account_id: str) -> dict[str, WatchState]:
        """Every open watch, by symbol."""
        rows = self._handle.conn.execute(
            f"SELECT {_COLUMNS} FROM sold_watches WHERE account_id = ? AND ended_at IS NULL",
            (account_id,),
        ).fetchall()
        watches = (
            WatchState(
                symbol=r[0],
                sold_on=date.fromisoformat(r[1]),
                sale_price=r[2],
                avg_cost=r[3],
                split_ratio=r[4],
                instrument_id=r[5],
                exchange=r[6],
                history_on=_date(r[7]),
                history_low=r[8],
                history_low_on=_date(r[9]),
                quote_low=r[10],
                quote_low_at=_moment(r[11]),
                last_price=r[12],
                last_price_at=_moment(r[13]),
                signalled_low=r[14],
                unpriced_since=_moment(r[15]),
                started_at=datetime.fromisoformat(r[16]),
            )
            for r in rows
        )
        return {w.symbol: w for w in watches}

    def ended(self, account_id: str, symbols: Collection[str]) -> dict[str, tuple[EndedWatch, ...]]:
        """The watches ended, newest first, by symbol, for the symbols asked."""
        found: dict[str, list[EndedWatch]] = {}
        for symbol, sold_on, sale_price, why, ended_at in self._handle.conn.execute(
            "SELECT symbol, sold_on, sale_price, ended_why, ended_at FROM sold_watches "
            "WHERE account_id = ? AND ended_at IS NOT NULL ORDER BY ended_at DESC, sold_on DESC",
            (account_id,),
        ):
            if symbol in symbols:
                found.setdefault(symbol, []).append(
                    EndedWatch(
                        symbol=symbol,
                        sold_on=date.fromisoformat(sold_on),
                        sale_price=sale_price,
                        why=why,
                        ended_at=datetime.fromisoformat(ended_at),
                    )
                )
        return {symbol: tuple(watches) for symbol, watches in found.items()}

    def listings(self, account_id: str, symbols: Collection[str]) -> dict[str, Listing]:
        """For each symbol asked that a reading ever listed: the last such reading's New York date
        and the broker's average cost at it, the last price any reading recorded and the last broker
        id. "Last" is by row id, which only
        grows, as ``StateStore.previous_price`` reads it."""
        conn = self._handle.conn
        found: dict[str, Listing] = {}
        for symbol in symbols:
            last = conn.execute(
                "SELECT captured_at, avg_cost FROM positions_history WHERE account_id = ? "
                "AND symbol = ? ORDER BY id DESC LIMIT 1",
                (account_id, symbol),
            ).fetchone()
            if last is None:
                continue
            price = conn.execute(
                "SELECT last_price FROM positions_history WHERE account_id = ? AND symbol = ? "
                "AND last_price IS NOT NULL ORDER BY id DESC LIMIT 1",
                (account_id, symbol),
            ).fetchone()
            instrument = conn.execute(
                "SELECT instrument_id FROM positions_history WHERE account_id = ? AND symbol = ? "
                "AND instrument_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                (account_id, symbol),
            ).fetchone()
            found[symbol] = Listing(
                symbol=symbol,
                last_listed_on=new_york_day(last[0]),
                last_price=None if price is None else price[0],
                instrument_id=None if instrument is None else instrument[0],
                avg_cost=last[1] if last[1] is not None and last[1] > 0 else None,
            )
        return found

    def refused_since(self, account_id: str) -> dict[str, datetime]:
        """When each sale price or cost kept as refused, or waiting, was first told, by symbol: the
        episode a message about it is told once in."""
        rows = self._handle.conn.execute(
            "SELECT symbol, since FROM sold_refusals WHERE account_id = ?", (account_id,)
        ).fetchall()
        return {symbol: datetime.fromisoformat(since) for symbol, since in rows}

    # ------------------------------------------------------------------ the one write
    def save(
        self,
        account_id: str,
        *,
        ended: Sequence[tuple[str, EndWhy]],
        open_watches: Sequence[WatchState],
        refusals: Mapping[str, str] | None,
    ) -> list[str]:
        """One cycle's watches, whole or not at all: the watches that ended, then every open one
        as it now stands, then what is told once. ``refusals`` maps each symbol with a refused or
        waiting value to its "why: value"; ``None`` when `Mine` was not read, which keeps them as
        they were. Returns the symbols whose refusal is new or changed: those to tell."""
        now = utcnow()
        conn = self._handle.conn
        with self._handle.write_transaction():
            for symbol, why in ended:
                conn.execute(
                    "UPDATE sold_watches SET ended_at = ?, ended_why = ? "
                    "WHERE account_id = ? AND symbol = ? AND ended_at IS NULL",
                    (now, why, account_id, symbol),
                )
            for w in open_watches:
                values = (
                    account_id,
                    w.symbol,
                    w.sold_on.isoformat(),
                    w.sale_price,
                    w.avg_cost,
                    w.split_ratio,
                    w.instrument_id,
                    w.exchange,
                    _iso(w.history_on),
                    w.history_low,
                    _iso(w.history_low_on),
                    w.quote_low,
                    _iso(w.quote_low_at),
                    w.last_price,
                    _iso(w.last_price_at),
                    w.signalled_low,
                    _iso(w.unpriced_since),
                    w.started_at.isoformat(),
                )
                conn.execute(
                    f"INSERT INTO sold_watches (account_id, {_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (account_id, symbol, sold_on) DO UPDATE SET "
                    "sale_price = excluded.sale_price, avg_cost = excluded.avg_cost, "
                    "split_ratio = excluded.split_ratio, instrument_id = excluded.instrument_id, "
                    "exchange = excluded.exchange, history_on = excluded.history_on, "
                    "history_low = excluded.history_low, history_low_on = excluded.history_low_on, "
                    "quote_low = excluded.quote_low, quote_low_at = excluded.quote_low_at, "
                    "last_price = excluded.last_price, last_price_at = excluded.last_price_at, "
                    "signalled_low = excluded.signalled_low, "
                    "unpriced_since = excluded.unpriced_since, "
                    # A sale price cleared and typed again for the same sale opens its watch again.
                    "ended_at = NULL, ended_why = NULL",
                    values,
                )
            if refusals is None:
                return []
            return self._keep_refusals(account_id, refusals, now)

    def _keep_refusals(self, account_id: str, current: Mapping[str, str], now: str) -> list[str]:
        """Inside the write transaction: the refusals still in their cells, and the new ones."""
        conn = self._handle.conn
        stored = dict(
            conn.execute(
                "SELECT symbol, value FROM sold_refusals WHERE account_id = ?", (account_id,)
            ).fetchall()
        )
        for gone in set(stored) - set(current):
            conn.execute(
                "DELETE FROM sold_refusals WHERE account_id = ? AND symbol = ?",
                (account_id, gone),
            )
        new = sorted(symbol for symbol, value in current.items() if stored.get(symbol) != value)
        for symbol in new:
            conn.execute(
                "INSERT INTO sold_refusals (account_id, symbol, value, since) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (account_id, symbol) DO UPDATE SET "
                "value = excluded.value, since = excluded.since",
                (account_id, symbol, current[symbol], now),
            )
        return new
