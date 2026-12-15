"""Portfolio progress's rows in ``state.db`` (version 9; data-model.md; ADR 0027).

The fills the broker's record or the statement gave, the sales made of them, a point per session,
and the stop each reading published. Shares the cycle's ``state.db`` connection, as the watches'
store does; each write is a transaction of its own after the reading's, so nothing here touches a
held stock's peak, stop or percent (PRD N6). Raw SQL lives only in the ``state`` package.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from trading_agent.progress.points import HeldAtClose, SessionPoint
from trading_agent.progress.sessions import sessions_between
from trading_agent.progress.verdicts import ReBuy, SaleVerdict, Verdict
from trading_agent.config import CYCLE_ZONE
from trading_agent.progress.sales import (
    Fill,
    Listing,
    Sale,
    is_stop_sale,
    natural_keys,
    session_of,
)
from trading_agent.trailing.percent import normalize_symbol

from .handle import Handle
from .migrations import utc_text, utcnow

_NEW_YORK = ZoneInfo(CYCLE_ZONE)
# A session's close: a reading taken at or after it is its last cycle's, 16:15 New York, or later.
_CLOSE = time(16, 0)

_SALE_COLUMNS = (
    "symbol, sold_on, source, kind, quantity, net_price, commission, realized, avg_cost, "
    "held_before, rec_stop, rebuy_price"
)
_SALE_WIDTH = 12


def _sale(r: Sequence[object], stop_within_pct: float) -> Sale:
    """A sale from the first :data:`_SALE_WIDTH` columns of a row, in :data:`_SALE_COLUMNS`'
    order, its stop-sale mark worked out again from the stop it was set against."""
    names = [c.strip() for c in _SALE_COLUMNS.split(",")]
    sale = Sale.model_validate(dict(zip(names, r[:_SALE_WIDTH], strict=True)))
    return sale.model_copy(
        update={"stop_sale": is_stop_sale(sale.net_price, sale.rec_stop, stop_within_pct)}
    )


class ProgressStore:
    """The progress rows of one ``state.db``, on the connection of the handle given."""

    def __init__(self, handle: Handle) -> None:
        self._handle = handle

    # ------------------------------------------------------------------ fills
    def store_fills(
        self,
        account_id: str,
        fills: Sequence[Fill],
        *,
        source: Literal["BROKER", "STATEMENT"],
        seen_at: datetime,
    ) -> int:
        """Every fill whose report is in, once: a fill already stored — by the broker's id, or by
        its natural key from the other source — is skipped (N4), but for a broker's fill the broker
        has corrected since, which is stored as corrected. ``fills`` in their source's order, which
        numbers their natural keys. Returns how many were new."""
        keyed = [
            (f, natural)
            for f, natural in zip(fills, natural_keys(fills), strict=True)
            if f.complete
        ]
        conn = self._handle.conn
        seen = utc_text(seen_at)
        stored = 0
        with self._handle.write_transaction():
            for f, natural in keyed:
                realized = f.realized if f.side == "SELL" else None
                if source == "BROKER" and f.key is not None:
                    # A correction keeps the execution's id and changes its figures (ADR 0027).
                    conn.execute(
                        "UPDATE fills SET natural_key = ?, side = ?, filled_at = ?, session = ?, "
                        "quantity = ?, price = ?, commission = ?, realized = ?, seen_at = ? "
                        "WHERE account_id = ? AND fill_key = ? AND source = 'BROKER' AND NOT "
                        "(natural_key = ? AND side = ? AND commission = ? AND realized IS ?)",
                        (
                            natural,
                            f.side,
                            utc_text(f.filled_at.replace(microsecond=0)),
                            session_of(f.filled_at).isoformat(),
                            f.quantity,
                            f.price,
                            f.commission,
                            realized,
                            seen,
                            account_id,
                            f.key,
                            natural,
                            f.side,
                            f.commission,
                            realized,
                        ),
                    )
                stored += conn.execute(
                    "INSERT INTO fills (account_id, fill_key, natural_key, symbol, side, "
                    "filled_at, session, quantity, price, commission, realized, source, seen_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (
                        account_id,
                        f.key or natural,
                        natural,
                        normalize_symbol(f.symbol),
                        f.side,
                        utc_text(f.filled_at.replace(microsecond=0)),  # to the second
                        session_of(f.filled_at).isoformat(),
                        f.quantity,
                        f.price,
                        f.commission,
                        realized,
                        source,
                        seen,
                    ),
                ).rowcount
        return stored

    def first_broker_session(self, account_id: str) -> date | None:
        """The first New York day the broker's own record of fills gave a fill: a statement must
        end before it, or the two would count one day's trades twice (data-model.md)."""
        row = self._handle.conn.execute(
            "SELECT MIN(session) FROM fills WHERE account_id = ? AND source = 'BROKER'",
            (account_id,),
        ).fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])

    def session_flows(self, account_id: str, session: date) -> tuple[float, float]:
        """The session's buys with their commissions, and its sells less theirs: the money that
        came in and went out of the holdings that day (AC-16)."""
        row = self._handle.conn.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN side = 'BUY' THEN quantity * price + commission END), 0), "
            "COALESCE(SUM(CASE WHEN side = 'SELL' THEN quantity * price - commission END), 0) "
            "FROM fills WHERE account_id = ? AND session = ?",
            (account_id, session.isoformat()),
        ).fetchone()
        return float(row[0]), float(row[1])

    # ------------------------------------------------------------------ sales
    def save_sale(self, account_id: str, sale: Sale, *, today: date) -> bool:
        """A sale as it stands, its fills pointed at it by their natural keys. Decided again only
        while its day is ``today`` (New York): a past day's sale is stored once and then kept, as
        is any sale whose verdict is fixed (AC-15). A value the new decision does not know — a
        cost, a stop, with no reading given — never erases one already stored, and the source is
        the first that told it. Returns whether the sale was written."""
        conn = self._handle.conn
        day = sale.sold_on.isoformat()
        values = (
            account_id,
            sale.symbol,
            day,
            sale.source,
            sale.kind,
            sale.quantity,
            sale.net_price,
            sale.commission,
            sale.realized,
            sale.avg_cost,
            sale.held_before,
            sale.rec_stop,
            sale.rebuy_price,
            # A buy-back sales_of sees is its own day's; one on a later day ends the verdict and
            # is written with it.
            day if sale.rebuy_price is not None else None,
            utcnow(),
        )
        insert = (
            f"INSERT INTO sales (account_id, {_SALE_COLUMNS}, rebuy_on, first_seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        )
        if sale.sold_on == today:
            upsert = insert + (
                "ON CONFLICT (account_id, symbol, sold_on) DO UPDATE SET "
                "kind = excluded.kind, quantity = excluded.quantity, "
                "net_price = excluded.net_price, commission = excluded.commission, "
                "realized = excluded.realized, "
                "avg_cost = COALESCE(excluded.avg_cost, sales.avg_cost), "
                "held_before = COALESCE(excluded.held_before, sales.held_before), "
                "rec_stop = COALESCE(excluded.rec_stop, sales.rec_stop), "
                "rebuy_price = excluded.rebuy_price, rebuy_on = excluded.rebuy_on "
                "WHERE sales.verdict IS NULL"
            )
        else:
            upsert = insert + "ON CONFLICT (account_id, symbol, sold_on) DO NOTHING"
        with self._handle.write_transaction():
            if conn.execute(upsert, values).rowcount != 1:
                return False
            # Decided again with fewer fills — a buy-back undone by a later sell — leaves none
            # pointing at the sale that is no longer its.
            conn.execute(
                "UPDATE fills SET sold_on = NULL WHERE account_id = ? AND symbol = ? "
                "AND sold_on = ?",
                (account_id, sale.symbol, day),
            )
            conn.executemany(
                "UPDATE fills SET sold_on = ? WHERE account_id = ? AND natural_key = ?",
                [(day, account_id, key) for key in sale.fill_keys],
            )
        return True

    def sales(self, account_id: str, *, stop_within_pct: float) -> list[Sale]:
        """Every sale stored, oldest first, its stop-sale mark worked out again from the stop it was
        set against; its fills are in ``fills``, not on it."""
        rows = self._handle.conn.execute(
            f"SELECT {_SALE_COLUMNS} FROM sales WHERE account_id = ? ORDER BY sold_on, symbol",
            (account_id,),
        ).fetchall()
        return [_sale(r, stop_within_pct) for r in rows]

    def latest_full_sales(self, account_id: str, *, since: date | None = None) -> dict[str, Sale]:
        """Each stock's latest sale in full from the broker's record or statement — never one typed
        — by symbol, on or after ``since`` when given: what a watch begins from and a holding gone
        is told with (ADR 0027)."""
        rows = self._handle.conn.execute(
            f"SELECT {_SALE_COLUMNS} FROM sales s WHERE account_id = ? AND kind = 'FULL' "
            "AND source <> 'TYPED' AND sold_on >= ? AND sold_on = ("
            "SELECT MAX(sold_on) FROM sales WHERE account_id = s.account_id "
            "AND symbol = s.symbol AND kind = 'FULL' AND source <> 'TYPED')",
            (account_id, "" if since is None else since.isoformat()),
        ).fetchall()
        return {r[0]: _sale(r, 0.0) for r in rows}

    # ------------------------------------------------------------------ verdicts
    def full_sales(self, account_id: str, *, stop_within_pct: float) -> list[SaleVerdict]:
        """Every full sale — sold in full, or bought back the same day — oldest first, each with
        its verdict as stored: fixed, pending with the last close, or none yet (AC-14)."""
        rows = self._handle.conn.execute(
            f"SELECT {_SALE_COLUMNS}, split_ratio, rebuy_on, pending_close, pending_on, "
            "verdict_price, verdict, verdict_on FROM sales WHERE account_id = ? "
            "AND kind <> 'PART' ORDER BY sold_on, symbol",
            (account_id,),
        ).fetchall()
        out: list[SaleVerdict] = []
        for r in rows:
            sale = _sale(r, stop_within_pct)
            ratio, rebuy_on, pending, pending_on, price, value, on = r[_SALE_WIDTH:]
            verdict: Verdict | None = None
            if value is not None:
                day = date.fromisoformat(on)
                verdict = Verdict(
                    fixed=True,
                    price=price,
                    on=day,
                    compared_with="REBUY" if rebuy_on == on else "CLOSE",
                    sessions=sessions_between(sale.sold_on, day),
                    value=value,
                )
            elif pending is not None:
                day = date.fromisoformat(pending_on)
                verdict = Verdict(
                    fixed=False,
                    price=pending,
                    on=day,
                    compared_with="CLOSE",
                    sessions=sessions_between(sale.sold_on, day),
                    value=(sale.net_price - pending) * sale.quantity,
                )
            out.append(SaleVerdict(sale=sale, split_ratio=ratio, verdict=verdict))
        return out

    def record_verdict(
        self, account_id: str, sale: Sale, verdict: Verdict, *, split_ratio: float
    ) -> bool:
        """A sale's verdict fixed, or the last close it stands at while pending, with the split
        ratio it was compared at — never once fixed (AC-15). Returns whether the row changed."""
        if verdict.price is None or verdict.on is None or verdict.value is None:
            return False
        key = (account_id, normalize_symbol(sale.symbol), sale.sold_on.isoformat())
        on = verdict.on.isoformat()
        with self._handle.write_transaction():
            if not verdict.fixed:
                sql = (
                    "UPDATE sales SET pending_close = ?, pending_on = ?, split_ratio = ? "
                    "WHERE account_id = ? AND symbol = ? AND sold_on = ? AND verdict IS NULL"
                )
                return (
                    self._handle.conn.execute(sql, (verdict.price, on, split_ratio, *key)).rowcount
                    == 1
                )
            # A re-buy on a later day ends a full sale's verdict and is kept with it; a buy-back
            # the same day was stored with the sale.
            later = verdict.compared_with == "REBUY" and sale.kind == "FULL"
            sql = (
                "UPDATE sales SET verdict_price = ?, verdict = ?, verdict_on = ?, split_ratio = ?, "
                "pending_close = ?, pending_on = ?, "
                "rebuy_price = CASE WHEN ? THEN ? ELSE rebuy_price END, "
                "rebuy_on = CASE WHEN ? THEN ? ELSE rebuy_on END "
                "WHERE account_id = ? AND symbol = ? AND sold_on = ? AND verdict IS NULL"
            )
            values = (
                verdict.price,
                verdict.value,
                on,
                split_ratio,
                verdict.price,
                on,
                later,
                verdict.price,
                later,
                on,
                *key,
            )
            return self._handle.conn.execute(sql, values).rowcount == 1

    def rebuy_after(self, account_id: str, symbol: str, sold_on: date) -> ReBuy | None:
        """The stock bought again after its sale's day: the first session with a buy fill of it,
        at those buys' price with their commissions; without one, the first reading that lists it
        after a reading that did not, at the broker's average cost then (sad.md §6)."""
        conn = self._handle.conn
        name = normalize_symbol(symbol)
        row = conn.execute(
            "SELECT session, SUM(quantity * price + commission) / SUM(quantity) FROM fills "
            "WHERE account_id = ? AND symbol = ? AND side = 'BUY' AND session > ? "
            "GROUP BY session ORDER BY session LIMIT 1",
            (account_id, name, sold_on.isoformat()),
        ).fetchone()
        if row is not None:
            return ReBuy(on=date.fromisoformat(row[0]), price=row[1])
        # From the sale's last sell when its fills are stored, else from its day's start: a
        # reading before the sale cannot be a re-buy.
        last_sell = conn.execute(
            "SELECT MAX(filled_at) FROM fills WHERE account_id = ? AND symbol = ? AND "
            "side = 'SELL' AND sold_on = ?",
            (account_id, name, sold_on.isoformat()),
        ).fetchone()[0]
        start = last_sell or utc_text(datetime.combine(sold_on, time(0), tzinfo=_NEW_YORK))
        row = conn.execute(
            "SELECT captured_at, avg_cost FROM positions_history WHERE account_id = ? "
            "AND symbol = ? AND avg_cost > 0 AND captured_at > ("
            "  SELECT MIN(r.captured_at) FROM positions_history r WHERE r.account_id = ? "
            "  AND r.captured_at >= ? AND NOT EXISTS (SELECT 1 FROM positions_history p "
            "  WHERE p.account_id = r.account_id AND p.captured_at = r.captured_at "
            "  AND p.symbol = ?)"
            ") ORDER BY captured_at, id LIMIT 1",
            (account_id, name, account_id, start, name),
        ).fetchone()
        if row is None:
            return None
        return ReBuy(on=session_of(datetime.fromisoformat(row[0])), price=row[1])

    def net_bought(self, account_id: str, session: date) -> dict[str, float]:
        """Each stock's shares bought less sold in the session's fills (AC-16)."""
        rows = self._handle.conn.execute(
            "SELECT symbol, SUM(CASE WHEN side = 'BUY' THEN quantity ELSE -quantity END) "
            "FROM fills WHERE account_id = ? AND session = ? GROUP BY symbol",
            (account_id, session.isoformat()),
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    # ------------------------------------------------------------------ readings
    def last_listing_before(self, account_id: str, symbol: str, moment: datetime) -> Listing | None:
        """The last reading that listed the stock before ``moment`` — its first sell's — with the
        stop it published: what a sale is set against (sad.md §6)."""
        row = self._handle.conn.execute(
            "SELECT captured_at, quantity, avg_cost, rec_stop FROM positions_history "
            "WHERE account_id = ? AND symbol = ? AND captured_at < ? "
            # Newest by id, as the rest of the store: a clock stepped back cannot pick an older one.
            "ORDER BY id DESC LIMIT 1",
            (account_id, normalize_symbol(symbol), utc_text(moment)),
        ).fetchone()
        if row is None or not (row[1] > 0 and row[2] > 0):
            # No reading, or one with no shares or no cost to set a sale against.
            return None
        return Listing(
            symbol=normalize_symbol(symbol),
            listed_at=datetime.fromisoformat(row[0]),
            quantity=row[1],
            avg_cost=row[2],
            rec_stop=row[3],
        )

    def closing_reading(self, account_id: str, session: date) -> list[HeldAtClose] | str:
        """The holdings of the session's last reading taken at or after its close, at the prices
        it read: what a point filled in later is made from (t15) — or why there is none."""
        conn = self._handle.conn
        opens = datetime.combine(session, _CLOSE, tzinfo=_NEW_YORK)
        ends = datetime.combine(session + timedelta(days=1), time(0), tzinfo=_NEW_YORK)
        row = conn.execute(
            "SELECT MAX(captured_at) FROM positions_history WHERE account_id = ? "
            "AND captured_at >= ? AND captured_at < ?",
            (account_id, utc_text(opens), utc_text(ends)),
        ).fetchone()
        if row[0] is None:
            # A reading that listed nothing leaves no row either: whether it was confirmed is not
            # known now (ADR 0023), so the session stays a gap.
            return "no holdings read at the close"
        rows = conn.execute(
            "SELECT symbol, quantity, avg_cost, last_price FROM positions_history "
            "WHERE account_id = ? AND captured_at = ? ORDER BY symbol",
            (account_id, row[0]),
        ).fetchall()
        unpriced = sorted(r[0] for r in rows if r[3] is None or r[3] <= 0)
        if unpriced:
            return f"no price read at the close for {', '.join(unpriced)}"
        # The reading keeps the price as the broker gave it: one the gate refused at the close is
        # no close (Iter 6 AC-07).
        refused = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT symbol FROM cycle_events WHERE event = 'price_refused' "
                "AND at >= ? AND at < ? AND symbol IS NOT NULL",
                (utc_text(opens), utc_text(ends)),
            ).fetchall()
        }
        gated = sorted(r[0] for r in rows if r[0] in refused)
        if gated:
            return f"a price the gate refused at the close for {', '.join(gated)}"
        odd = sorted(r[0] for r in rows if r[1] <= 0 or r[2] <= 0)
        if odd:
            return f"no shares or no cost from the broker for {', '.join(odd)}"
        return [HeldAtClose(symbol=r[0], quantity=r[1], avg_cost=r[2], close=r[3]) for r in rows]

    def record_published_stops(self, account_id: str, stops: Mapping[str, float]) -> None:
        """The stop each holding's reading published (PRD AC-14's mark), on that holding's row of
        the account's latest reading only: a stock no longer held keeps its old row as it was. A
        stop that is not a price above zero is left out rather than failing the others."""
        rows = [
            (stop, account_id, normalize_symbol(symbol), account_id)
            for symbol, stop in stops.items()
            if math.isfinite(stop) and stop > 0
        ]
        with self._handle.write_transaction():
            self._handle.conn.executemany(
                "UPDATE positions_history SET rec_stop = ? WHERE id = "
                "(SELECT MAX(id) FROM positions_history WHERE account_id = ? AND symbol = ?) "
                "AND captured_at = "
                "(SELECT captured_at FROM positions_history WHERE account_id = ? "
                " ORDER BY id DESC LIMIT 1)",
                rows,
            )

    # ------------------------------------------------------------------ points
    def realized_through(self, account_id: str, session: date) -> float:
        """The realized profit of every sale stored to the session's close: a point's first half
        (AC-11). A sale typed for a day already passed counts from the next point on."""
        row = self._handle.conn.execute(
            "SELECT COALESCE(SUM(realized), 0) FROM sales WHERE account_id = ? AND sold_on <= ?",
            (account_id, session.isoformat()),
        ).fetchone()
        return float(row[0])

    def first_trade_session(self, account_id: str) -> date | None:
        """The New York day of the first trade stored — a fill of either source, or a sale typed
        without one: the realized total counts the sales since then, and the tab says so."""
        row = self._handle.conn.execute(
            "SELECT MIN(day) FROM ("
            "SELECT MIN(session) AS day FROM fills WHERE account_id = ? "
            "UNION ALL SELECT MIN(sold_on) FROM sales WHERE account_id = ?)",
            (account_id, account_id),
        ).fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])

    def sold_since(self, account_id: str, since: date, through: date) -> set[str]:
        """The stocks with a sale stored from ``since`` to ``through``, both included."""
        rows = self._handle.conn.execute(
            "SELECT DISTINCT symbol FROM sales WHERE account_id = ? AND sold_on BETWEEN ? AND ?",
            (account_id, since.isoformat(), through.isoformat()),
        ).fetchall()
        return {r[0] for r in rows}

    def held_before(self, account_id: str, moment: datetime) -> tuple[date, dict[str, float]] | None:
        """The holdings of the last reading taken before ``moment``, with its New York day: what
        the first point is checked against, having no point before it."""
        conn = self._handle.conn
        row = conn.execute(
            "SELECT MAX(captured_at) FROM positions_history WHERE account_id = ? AND "
            "captured_at < ?",
            (account_id, utc_text(moment)),
        ).fetchone()
        if row[0] is None:
            return None
        rows = conn.execute(
            "SELECT symbol, quantity FROM positions_history WHERE account_id = ? AND "
            "captured_at = ?",
            (account_id, row[0]),
        ).fetchall()
        return session_of(datetime.fromisoformat(row[0])), {r[0]: r[1] for r in rows}

    def has_point(self, account_id: str, session: date) -> bool:
        return (
            self._handle.conn.execute(
                "SELECT 1 FROM session_points WHERE account_id = ? AND session = ?",
                (account_id, session.isoformat()),
            ).fetchone()
            is not None
        )

    def write_point(
        self, account_id: str, point: SessionPoint, held: Sequence[HeldAtClose] = ()
    ) -> bool:
        """A session's point and the holdings it was made from, once, in one transaction: False,
        and nothing written, if the session has one (AC-12)."""
        conn = self._handle.conn
        day = point.session.isoformat()
        with self._handle.write_transaction():
            written = (
                conn.execute(
                    "INSERT INTO session_points (account_id, session, realized_total, "
                    "held_profit, value_at_close, flows_in, flows_out, period_factor, "
                    "benchmark_close, made_by, written_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (account_id, session) DO NOTHING",
                    (
                        account_id,
                        day,
                        point.realized_total,
                        point.held_profit,
                        point.value_at_close,
                        point.flows_in,
                        point.flows_out,
                        point.period_factor,
                        point.benchmark_close,
                        point.made_by,
                        utcnow(),
                    ),
                ).rowcount
                == 1
            )
            if written:
                conn.executemany(
                    "INSERT INTO point_holdings (account_id, session, symbol, quantity, avg_cost, "
                    "close_price) VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (account_id, day, normalize_symbol(h.symbol), h.quantity, h.avg_cost, h.close)
                        for h in held
                    ],
                )
        return written

    def points(self, account_id: str) -> list[SessionPoint]:
        """Every session's point, in session order."""
        rows = self._handle.conn.execute(
            "SELECT session, realized_total, held_profit, value_at_close, flows_in, flows_out, "
            "period_factor, benchmark_close, made_by FROM session_points WHERE account_id = ? "
            "ORDER BY session",
            (account_id,),
        ).fetchall()
        return [
            SessionPoint(
                session=date.fromisoformat(r[0]),
                realized_total=r[1],
                held_profit=r[2],
                value_at_close=r[3],
                flows_in=r[4],
                flows_out=r[5],
                period_factor=r[6],
                benchmark_close=r[7],
                made_by=r[8],
            )
            for r in rows
        ]

    def first_cycle_point(self, account_id: str) -> date | None:
        """The first session a last cycle made the point of: the points before it are filled in
        once from stored readings, never after (t15)."""
        row = self._handle.conn.execute(
            "SELECT MIN(session) FROM session_points WHERE account_id = ? AND made_by = 'CYCLE'",
            (account_id,),
        ).fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])

    def points_without_benchmark(self, account_id: str, since: date) -> list[date]:
        """The sessions from ``since`` on whose point has no S&P 500 close, in order: SPY's history
        and price both failed that evening (8 Dec 2026, the live gateway's history farm down)."""
        rows = self._handle.conn.execute(
            "SELECT session FROM session_points WHERE account_id = ? AND session >= ? "
            "AND benchmark_close IS NULL ORDER BY session",
            (account_id, since.isoformat()),
        ).fetchall()
        return [date.fromisoformat(r[0]) for r in rows]

    def fill_benchmarks(
        self, account_id: str, sessions: Sequence[date], closes: Mapping[date, float | None]
    ) -> list[date]:
        """SPY's close from ``closes`` set on each of ``sessions``' points that still has none:
        the sessions set, in order. Only a missing close is set — a point's own is never changed,
        nor anything else of it (AC-12) — and only a price: none, 0, -1 or NaN is no close."""
        usable = {
            day: close
            for day in sessions
            if (close := closes.get(day)) is not None and math.isfinite(close) and close > 0
        }
        filled: list[date] = []
        if not usable:
            return filled
        with self._handle.write_transaction():
            for day, close in sorted(usable.items()):
                if self._handle.conn.execute(
                    "UPDATE session_points SET benchmark_close = ? "
                    "WHERE account_id = ? AND session = ? AND benchmark_close IS NULL",
                    (close, account_id, day.isoformat()),
                ).rowcount:
                    filled.append(day)
        return filled

    def last_point_before(self, account_id: str, session: date) -> SessionPoint | None:
        """The latest point of a session before ``session``."""
        earlier = [p for p in self.points(account_id) if p.session < session]
        return earlier[-1] if earlier else None

    def point_holdings(self, account_id: str, session: date) -> list[HeldAtClose]:
        """The holdings a session's point was made from, by symbol; none for a session without
        one, or one made while nothing was held."""
        rows = self._handle.conn.execute(
            "SELECT symbol, quantity, avg_cost, close_price FROM point_holdings "
            "WHERE account_id = ? AND session = ? ORDER BY symbol",
            (account_id, session.isoformat()),
        ).fetchall()
        return [HeldAtClose(symbol=r[0], quantity=r[1], avg_cost=r[2], close=r[3]) for r in rows]
