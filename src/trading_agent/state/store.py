"""The store for ``state.db``: ``runs``, the peak (``hwm``) and ``positions_history``; from Iter 6
the trailing percent in force, its changes and refusals, the cycle's events and its tabs; from
Iter 5 (candidates) the user's portfolio rules in force and their events.

``recommendations`` accessors arrive with its writer. ``disclosures.db`` has its own store,
:mod:`.disclosure_store` (ADR 0013). Raw SQL lives only in the ``state`` package.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, get_args

import structlog
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from trading_agent.trailing import InForce, Outcome, Refusal, normalize_symbol
from trading_agent.trailing.gate import Accepted, Refused

from .handle import Handle
from .migrations import utc_text, utcnow

log = structlog.get_logger(__name__)

# PRD AC-03: a price more than this far from the last accepted one is refused — unless the previous
# reading already showed the new level (amended 2026-10-11, see offer_price).
PLAUSIBLE_MOVE = 0.20

_REFUSED: frozenset[str] = frozenset(get_args(Refused))


class Holding(BaseModel):
    """One holding as one successful reading saw it: what ``apply_reading`` takes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    quantity: float
    average_cost: float
    # None when the reading had no price for it (AC-10): recorded, and the peak left alone.
    price: float | None
    # The broker's own time for the price (ADR 0010; Iter 6 t05), kept only beside a price.
    price_as_of: AwareDatetime | None = None
    # The broker's own id for the stock, recorded with the reading (state.db version 8): what a
    # quote of it is asked for by once it is sold and watched (ADR 0024). None for a holding an
    # empty reading kept, which no fresh reading saw.
    instrument_id: int | None = None
    # The broker's previous close from the same quote (market-or-stock t04): the market reading's
    # start. Not stored; None when the quote brought none.
    previous_close: float | None = Field(default=None, gt=0, allow_inf_nan=False)


@dataclass(frozen=True)
class _Offer:
    """What the gate decided for one price, with what it judged by — for the log, after commit."""

    symbol: str
    decision: PriceDecision
    old_peak: float | None
    price: float
    baseline: float | None
    previous: float | None


class PriceDecision(BaseModel):
    """What the peak gate did with one offered price."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: Accepted | Refused
    # The stored peak after the decision; None only when a first price was refused.
    peak: float | None

    @property
    def accepted(self) -> bool:
        # Derived, so "accepted with a refusal reason" cannot be represented.
        return self.reason not in _REFUSED


class AppliedReading(BaseModel):
    """What one reading did, as ``apply_reading`` decided it inside its transaction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The gate's decisions, in the order of the holdings with a price.
    decisions: list[PriceDecision]
    # ADR 0023: the reading listed no positions, the previous one did not confirm it, and there was
    # something to keep — an open peak or a percent in force. Nothing was closed.
    kept: bool = False
    # ADR 0023: the reading listed no positions and confirmed the previous one while something was
    # still held — an open peak or a percent in force — so all of it closed, even with no peak open.
    # An empty account read empty again confirms nothing: there is nothing left to close.
    confirmed: bool = False
    # ADR 0023: the reading listed no positions and confirmed the previous one, so every open peak
    # closed: how many. The step no repair undoes, so the caller says it aloud.
    closed: int = Field(default=0, ge=0)
    # ADR 0023: the reading lists positions again after one that listed none and kept what was held:
    # the empty reading closed nothing.
    listed_again: bool = False

    @model_validator(mode="after")
    def _one_outcome(self) -> AppliedReading:
        if self.kept + self.confirmed + self.listed_again > 1:
            raise ValueError("a reading is kept, confirmed or listed again, at most one of them")
        if self.closed and not self.confirmed:
            raise ValueError("only a confirmed empty reading closes every open peak")
        return self


def _usable(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value > 0


def _within(price: float, reference: float) -> bool:
    return abs(price - reference) <= PLAUSIBLE_MOVE * reference


class StateStore(Handle):
    """Context-managed handle to the SQLite state database."""

    # ------------------------------------------------------------------ runs
    def start_run(self) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO runs (started_at, status) VALUES (?, 'RUNNING')",
                (utcnow(),),
            )
        run_id = cur.lastrowid
        assert run_id is not None
        return run_id

    def finish_run(
        self,
        run_id: int,
        status: RunStatus,
        error: str | None = None,
        tabs: Sequence[TabOutcome] = (),
    ) -> None:
        """Close a run (Iter 6 sad.md §6): FAILED stored nothing and publishes no tab record; a run
        that reached publishing is OK when every tab was written and PARTIAL when one was not."""
        if status not in _RUN_STATUSES:
            raise ValueError(f"not a run status: {status!r}")
        named = [t.tab for t in tabs]
        if len(named) != len(set(named)):
            raise ValueError(f"a tab is recorded once per run: {named}")
        unwritten = [t for t in tabs if not t.written]
        if status == "FAILED" and tabs:
            raise ValueError("a failed run stored nothing, so it records no tab")
        if status == "PARTIAL" and not unwritten:
            raise ValueError("a partial run names the tab it did not write")
        if status == "OK" and unwritten:
            raise ValueError(f"a run that did not write {unwritten[0].tab} is not OK")
        with self.conn:
            self.conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, error_message = ? "
                "WHERE id = ?",
                (utcnow(), status, error, run_id),
            )
            self.conn.executemany(
                "INSERT INTO run_tabs (run_id, tab, outcome, reason) VALUES (?, ?, ?, ?)",
                [
                    (run_id, t.tab, "WRITTEN" if t.written else "NOT_WRITTEN", t.reason)
                    for t in tabs
                ],
            )

    # ------------------------------------------------------------------- hwm
    def get_hwm(self, account_id: str, symbol: str) -> float | None:
        row = self.conn.execute(
            "SELECT hwm_price FROM hwm WHERE account_id = ? AND symbol = ?",
            (account_id, symbol),
        ).fetchone()
        return float(row[0]) if row is not None else None

    def offer_price(
        self,
        account_id: str,
        symbol: str,
        price: float,
        *,
        previous_price: float | None,
        as_of: datetime | None = None,
    ) -> PriceDecision:
        """The one way a price reaches the peak: both plausibility gates, then the one-way rule.

        - AC-11, a first price (no peak yet): accepted if it is a positive number.
        - AC-03, every later price: accepted within twenty percent of the last accepted price — or,
          for a peak written before schema version 2, which has none, of the peak itself.
        - AC-03 as amended 2026-10-11: a price outside that band is still accepted when it is
          within twenty percent of ``previous_price`` — the price the previous successful reading
          observed. One outlier is refused; a level the next reading confirms is real, and both
          readings count towards the peak. Without this, a genuine move of more than twenty
          percent would be refused every hour from then on.
        - ADR 0003 / AC-06: an accepted price raises the peak, or leaves it; never lowers it. The
          maximum is taken in SQL, inside one locked transaction.

        The caller supplies ``previous_price`` from the immediately previous successful reading,
        read before this one is recorded. A refusal changes nothing and emits ``price_refused``.
        """
        with self.write_transaction():
            offer = self._offer(account_id, symbol, price, previous_price, as_of)
        _log_offer(offer)
        return offer.decision

    def _offer(
        self,
        account_id: str,
        symbol: str,
        price: float,
        previous_price: float | None,
        as_of: datetime | None = None,
    ) -> _Offer:
        """Inside a write transaction: the gate's decision for one price, and its write."""
        row = self.conn.execute(
            "SELECT hwm_price, last_accepted_price, position_closed_at FROM hwm "
            "WHERE account_id = ? AND symbol = ?",
            (account_id, symbol),
        ).fetchone()
        peak: float | None = float(row[0]) if row is not None else None
        last: float | None = float(row[1]) if row is not None and row[1] is not None else None
        closed = row is not None and row[2] is not None
        # What a later price is judged against: the last accepted one, or for a peak from
        # before schema version 2 the peak, so that no stored peak can be passed as "first".
        baseline = last if last is not None else peak

        reason: Accepted | Refused
        candidate = price
        if closed:
            # Only reconciliation re-opens a position, from what the broker reports held.
            # A price offered for a closed one is a caller out of order, not a re-purchase.
            reason = "position_closed"
        elif not _usable(price):
            reason = "not_positive"
        elif baseline is None:
            reason = "first_price"
        elif _within(price, baseline):
            reason = "within_band"
        elif (
            previous_price is not None
            and _usable(previous_price)
            and _within(price, previous_price)
        ):
            reason = "confirmed"
            # The previous reading is now confirmed too; if it was higher, it was the high.
            candidate = max(price, previous_price)
        else:
            reason = "implausible_move"

        def outcome(decision: PriceDecision) -> _Offer:
            return _Offer(symbol, decision, peak, price, baseline, previous_price)

        if reason in _REFUSED:
            return outcome(PriceDecision(reason=reason, peak=peak))

        now = utcnow()
        # On insert the position is first seen now (AC-07); an update never touches it.
        self.conn.execute(
            "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at, "
            "last_accepted_price, last_accepted_at, last_accepted_as_of, position_opened_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(account_id, symbol) DO UPDATE SET "
            # Every right-hand side reads the row as it was, so the order does not matter.
            "hwm_price = MAX(hwm.hwm_price, excluded.hwm_price), "
            "hwm_set_at = CASE WHEN excluded.hwm_price > hwm.hwm_price "
            "THEN excluded.hwm_set_at ELSE hwm.hwm_set_at END, "
            # A peak raised by a price is observed, even if the one it replaces was repaired.
            "hwm_origin = CASE WHEN excluded.hwm_price > hwm.hwm_price "
            "THEN 'OBSERVED' ELSE hwm.hwm_origin END, "
            "last_accepted_price = excluded.last_accepted_price, "
            "last_accepted_at = excluded.last_accepted_at, "
            # The broker's time moves with the price: this price's, or none (data-model.md, Iter 6).
            "last_accepted_as_of = excluded.last_accepted_as_of",
            (account_id, symbol, candidate, now, price, now, _iso(as_of), now),
        )
        new_peak = candidate if peak is None else max(peak, candidate)
        return outcome(PriceDecision(reason=reason, peak=new_peak))

    def reconcile_holdings(self, account_id: str, held: AbstractSet[str]) -> list[str]:
        """Bring the stored peaks in line with one **successful** reading of what is held (AC-08).

        A peak whose symbol the reading omits is marked closed from now. A closed peak whose symbol
        is held again is discarded, so the next accepted price starts a new one. Returns the symbols
        re-opened. Call it before offering this reading's prices: ``offer_price`` refuses a price
        for a closed position rather than guess that it was bought again.

        Call it only after a successful reading: a failed cycle must count for nothing, or an outage
        would discard every peak. One absence is enough — waiting for two would keep a stale peak
        across a sell and re-buy with one reading between them, the defect AC-08 exists to prevent.
        A sell and re-buy with **no** reading between them leaves no absence and is not detected:
        the stale peak stays (a known limit, see t05). An empty reading is held back by
        ``apply_reading`` until the next one confirms it (ADR 0023); this takes ``held`` as given.
        """
        if isinstance(held, str):
            # A str is iterable too: "WEBO" would become {"W", "M", "T"} and close every position.
            raise TypeError("held must be a set of symbols, not a single string")
        with self.write_transaction():
            reopened = self._reconcile(account_id, set(held))
        for symbol, peak in reopened:
            _log_reopened(symbol, peak)
        return [symbol for symbol, _ in reopened]

    def _reconcile(self, account_id: str, held: set[str]) -> list[tuple[str, float]]:
        """Inside a write transaction: close what is missing, discard what is held again."""
        reopened: list[tuple[str, float]] = []
        rows = self.conn.execute(
            "SELECT symbol, hwm_price, position_closed_at FROM hwm WHERE account_id = ?",
            (account_id,),
        ).fetchall()
        now = utcnow()
        for symbol, peak, closed_at in rows:
            if symbol not in held and closed_at is None:
                self.conn.execute(
                    "UPDATE hwm SET position_closed_at = ? WHERE account_id = ? AND symbol = ?",
                    (now, account_id, symbol),
                )
            elif symbol in held and closed_at is not None:
                self._discard(account_id, symbol)
                reopened.append((symbol, float(peak)))
        return reopened

    def _discard(self, account_id: str, symbol: str) -> None:
        """Inside a write transaction: drop the peak of a position that closed and is held again."""
        self.conn.execute(
            "DELETE FROM hwm WHERE account_id = ? AND symbol = ?", (account_id, symbol)
        )

    # ------------------------------------------------------- one reading, applied whole
    def apply_reading(
        self, account_id: str, holdings: Sequence[Holding], *, run_id: int
    ) -> AppliedReading:
        """Apply one successful reading in **one** transaction: all of it, or none of it.

        Records on the run how many positions the reading listed, reads each symbol's previous
        price (AC-03 as amended), reconciles what is held (AC-08), offers every price there is to
        the gate — a holding without one is recorded and its peak left alone (AC-10) — and records
        the reading in ``positions_history``. The broker has already been read in full by then, so a
        cycle that fails on the network writes nothing, and one that fails here rolls everything
        back: a failed cycle means nothing either way. Events are logged after the commit. Returns
        the gate's decisions, in the order of ``holdings``, with what an empty reading did.

        A reading that lists **no** positions at all closes nothing — no peak, no percent in force —
        unless the previous run that read the broker listed none either (ADR 0023): one false empty
        reading would otherwise lower every stop for good. The result says whether it was kept, or,
        confirmed, how many open peaks it closed.
        """
        symbols = [h.symbol for h in holdings]
        if len(set(symbols)) != len(symbols):
            # Two holdings, one peak: whichever came second would be judged against the first.
            raise ValueError("a reading may hold each symbol once")
        with self.write_transaction():
            updated = self.conn.execute(
                "UPDATE runs SET positions_read = ? WHERE id = ?", (len(holdings), run_id)
            ).rowcount
            if updated != 1:
                raise ValueError(f"no run {run_id} to record the reading on")
            closing = 0
            held = self._anything_held(account_id)
            after_empty = self._empty_confirmed(run_id)
            if not holdings:
                if not after_empty:
                    return AppliedReading(decisions=[], kept=held)
                closing = self._open_peaks(account_id)
            previous = {sym: self.previous_price(account_id, sym) for sym in symbols}
            reopened = self._reconcile(account_id, set(symbols))
            # A position no longer held loses its percent in the same transaction that closes it,
            # so a re-bought one never inherits an old `Mine` percent — even one never priced,
            # which has no peak to close (the review of PR #82).
            self.conn.execute(
                "DELETE FROM trail_in_force WHERE account_id = ? "
                f"AND symbol NOT IN ({','.join('?' * len(symbols))})",
                (account_id, *symbols),
            )
            offers = [
                self._offer(account_id, h.symbol, h.price, previous[h.symbol], h.price_as_of)
                for h in holdings
                if h.price is not None
            ]
            self._record(account_id, holdings)
        for symbol, peak in reopened:
            _log_reopened(symbol, peak)
        for offer in offers:
            _log_offer(offer)
        return AppliedReading(
            decisions=[offer.decision for offer in offers],
            confirmed=held and not holdings,
            closed=closing,
            # Listed again after an empty reading: if anything is still held, that one kept it.
            listed_again=bool(holdings) and after_empty and held,
        )

    def previous_price(self, account_id: str, symbol: str) -> float | None:
        """The price the previous successful reading recorded for a symbol, if it had one.

        Only whole successful readings are recorded (``apply_reading``), so the latest row is the
        previous successful one. "Latest" is by row id, which only grows, not by ``captured_at``:
        a clock stepped back would otherwise pick an older reading.
        """
        row = self.conn.execute(
            "SELECT last_price FROM positions_history WHERE account_id = ? AND symbol = ? "
            "ORDER BY id DESC LIMIT 1",
            (account_id, symbol),
        ).fetchone()
        return float(row[0]) if row is not None and row[0] is not None else None

    def _empty_confirmed(self, run_id: int) -> bool:
        """Whether the run before ``run_id`` that read the broker listed no positions: an empty
        reading now confirms it, a reading with positions follows it.

        Runs that never read the broker — failed before it, or written before schema version 7 —
        have no count and are passed over; with no earlier count at all, nothing confirms."""
        row = self.conn.execute(
            "SELECT positions_read FROM runs WHERE id < ? AND positions_read IS NOT NULL "
            "ORDER BY id DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        return row is not None and row[0] == 0

    def _open_peaks(self, account_id: str) -> int:
        """Inside a transaction: how many of the account's peaks are open."""
        row = self.conn.execute(
            "SELECT COUNT(*) FROM hwm WHERE account_id = ? AND position_closed_at IS NULL",
            (account_id,),
        ).fetchone()
        return int(row[0])

    def _anything_held(self, account_id: str) -> bool:
        """Inside a transaction: whether an open peak or a percent in force says something is held."""
        row = self.conn.execute(
            "SELECT EXISTS (SELECT 1 FROM hwm WHERE account_id = ? AND position_closed_at IS NULL) "
            "OR EXISTS (SELECT 1 FROM trail_in_force WHERE account_id = ?)",
            (account_id, account_id),
        ).fetchone()
        return bool(row[0])

    def kept_holdings(self, account_id: str) -> list[Holding]:
        """The positions an unconfirmed empty reading kept (ADR 0023): every one with an open peak
        or a percent in force — a peak whose cycle stopped before its percent was recorded has the
        first, a position never priced the second — as its latest reading recorded it, without a
        price this cycle. One that no reading recorded has no quantity to show and is left out."""
        rows = self.conn.execute(
            "WITH kept AS ("
            "  SELECT symbol FROM hwm WHERE account_id = :a AND position_closed_at IS NULL"
            "  UNION SELECT symbol FROM trail_in_force WHERE account_id = :a"
            "), latest AS ("
            "  SELECT symbol, MAX(id) AS id FROM positions_history WHERE account_id = :a"
            "  GROUP BY symbol"
            ") "
            "SELECT p.symbol, p.quantity, p.avg_cost FROM kept "
            "JOIN latest ON latest.symbol = kept.symbol "
            "JOIN positions_history AS p ON p.id = latest.id "
            "ORDER BY p.symbol",
            {"a": account_id},
        ).fetchall()
        return [
            Holding(symbol=symbol, quantity=float(qty), average_cost=float(cost), price=None)
            for symbol, qty, cost in rows
        ]

    def _record(self, account_id: str, holdings: Sequence[Holding]) -> None:
        """Inside a write transaction: one reading's rows, all under one moment."""
        captured_at = utcnow()
        self.conn.executemany(
            "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, avg_cost, "
            "last_price, price_as_of, instrument_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    captured_at,
                    account_id,
                    h.symbol,
                    h.quantity,
                    h.average_cost,
                    h.price,
                    _iso(h.price_as_of) if h.price is not None else None,
                    h.instrument_id,
                )
                for h in holdings
            ],
        )

    # ---------------------------------------------------------------- repair (ADR 0007)
    def check_repair(
        self, account_id: str, symbol: str, new_price: float
    ) -> tuple[float | None, RepairRefusal | None]:
        """The repair rules, without writing: the stored peak, and why a repair would be refused.

        One copy of the rules for both the command, which refuses before it asks, and
        ``repair_hwm``, which checks again inside its transaction. The peak is None when the
        position is not held as of the last successful reading.
        """
        row = self.conn.execute(
            "SELECT hwm_price FROM hwm WHERE account_id = ? AND symbol = ? "
            "AND position_closed_at IS NULL",
            (account_id, symbol),
        ).fetchone()
        peak = float(row[0]) if row is not None else None
        if peak is None:
            return None, "not_held"
        if not _usable(new_price):
            return peak, "not_positive"
        if new_price >= peak:
            return peak, "not_below_peak"
        return peak, None

    def repair_hwm(
        self,
        account_id: str,
        symbol: str,
        new_price: float,
        *,
        expected_old: float,
        repaired_by: str,
    ) -> float:
        """Lower a stored peak deliberately — the only write that may (ADR 0007). Returns the old peak.

        Raises :class:`RepairRefused` unless, inside the transaction, the peak is still
        ``expected_old`` — the value the operator confirmed — and ``check_repair`` finds nothing
        against it. A changed peak is reported first: whatever else is wrong, the operator was
        answering a question about a value that no longer exists. A repair also lowers the last
        accepted price when that is higher, or is missing (a peak from before schema version 2):
        otherwise the repaired-away value would go on judging every new price.
        """
        with self.write_transaction():
            old, refusal = self.check_repair(account_id, symbol, new_price)
            if old is not None and old != expected_old:
                raise RepairRefused("peak_changed", current=old)
            if refusal is not None:
                raise RepairRefused(refusal, current=old)
            assert old is not None  # check_repair refuses "not_held" when it is None
            now = utcnow()
            self.conn.execute(
                "UPDATE hwm SET hwm_price = ?, hwm_set_at = ?, hwm_origin = 'REPAIRED', "
                # Both columns move together, as the table's CHECK requires.
                "last_accepted_at = CASE WHEN last_accepted_price IS NULL "
                "OR last_accepted_price > ? THEN ? ELSE last_accepted_at END, "
                "last_accepted_price = CASE WHEN last_accepted_price IS NULL "
                "OR last_accepted_price > ? THEN ? ELSE last_accepted_price END, "
                # A repaired price was never the broker's, so it has no broker time.
                "last_accepted_as_of = CASE WHEN last_accepted_price IS NULL "
                "OR last_accepted_price > ? THEN NULL ELSE last_accepted_as_of END "
                "WHERE account_id = ? AND symbol = ?",
                (new_price, now, new_price, now, new_price, new_price, new_price, account_id, symbol),
            )
            self.conn.execute(
                "INSERT INTO hwm_repairs "
                "(repaired_at, account_id, symbol, old_price, new_price, repaired_by) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now, account_id, symbol, old, new_price, repaired_by),
            )
        # critical: the one write that breaks the one-way rule must never sit in a quiet level.
        log.critical("hwm_repaired", symbol=symbol, old=old, new=new_price, repaired_by=repaired_by)
        return old


    # ------------------------------------------------- Iter 6: percents, events, publishing
    def percents_in_force(self, account_id: str) -> dict[str, InForce]:
        """The trailing percent each held position's stop is computed with, by symbol."""
        rows = self.conn.execute(
            "SELECT symbol, pct, source FROM trail_in_force WHERE account_id = ?", (account_id,)
        ).fetchall()
        return {symbol: InForce(pct=pct, source=source) for symbol, pct, source in rows}

    def apply_percents(
        self,
        run_id: int,
        account_id: str,
        outcome: Outcome,
        stops: Mapping[str, StopChange],
    ) -> list[Refusal]:
        """Store one cycle's percents in one transaction (ADR 0017; data-model.md, Iter 6).

        Each held position's percent in force. A change is judged against the percent stored, read
        inside this transaction — the one source of truth — and recorded as a ``trail_changes`` row
        with the stops before and after, which ``stops`` must give for every symbol that changed.
        When `Mine` was read, the refusals are kept per symbol while their value, and why it was
        refused, stay the same, and the ones that are new are returned, so each is recorded once
        (PRD AC-05); when it was not, nothing is known of it and the kept refusals stay.
        """
        now = utcnow()
        new_refusals: list[Refusal] = []
        with self.write_transaction():
            stored = self.percents_in_force(account_id)
            for r in outcome.held:
                before = stored.get(r.symbol)
                changed = before is not None and before != r.in_force
                if changed and r.symbol not in stops:
                    raise ValueError(f"no stops given for {r.symbol}, whose percent changed")
                self.conn.execute(
                    "INSERT INTO trail_in_force (account_id, symbol, pct, source, since) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(account_id, symbol) DO UPDATE SET "
                    "pct = excluded.pct, source = excluded.source, "
                    "since = CASE WHEN ? THEN excluded.since ELSE trail_in_force.since END",
                    (account_id, r.symbol, r.in_force.pct, r.in_force.source, now, changed),
                )
                if changed:
                    assert before is not None
                    stop = stops[r.symbol]
                    self.conn.execute(
                        "INSERT INTO trail_changes (changed_at, run_id, account_id, symbol, "
                        "old_pct, old_source, new_pct, new_source, old_stop, new_stop) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            now,
                            run_id,
                            account_id,
                            r.symbol,
                            before.pct,
                            before.source,
                            r.in_force.pct,
                            r.in_force.source,
                            stop.old_stop,
                            stop.new_stop,
                        ),
                    )
            if outcome.mine_read:
                new_refusals = self._keep_refusals(account_id, outcome, now)
        return new_refusals

    def _keep_refusals(self, account_id: str, outcome: Outcome, now: str) -> list[Refusal]:
        """Inside a write transaction: the refusals still in their cells, and the new ones.

        Kept as "why: value", so a value that stays but is refused for another reason — 60 for a
        stock not held, then above the bound once it is bought — is new again (the review of PR #82).
        """
        refusals = [r.refusal for r in outcome.held if r.refusal is not None]
        refusals += outcome.unheld_refusals
        current = {normalize_symbol(r.symbol): r for r in refusals}
        stored = dict(
            self.conn.execute(
                "SELECT symbol, value FROM mine_refusals WHERE account_id = ?", (account_id,)
            ).fetchall()
        )
        for gone in set(stored) - set(current):
            self.conn.execute(
                "DELETE FROM mine_refusals WHERE account_id = ? AND symbol = ?",
                (account_id, gone),
            )
        new = [r for key, r in current.items() if stored.get(key) != _kept_as(r)]
        for refusal in new:
            self.conn.execute(
                "INSERT INTO mine_refusals (account_id, symbol, value, since) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(account_id, symbol) DO UPDATE SET "
                "value = excluded.value, since = excluded.since",
                (account_id, normalize_symbol(refusal.symbol), _kept_as(refusal), now),
            )
        return new

    def refused_since(self, account_id: str) -> dict[str, datetime]:
        """When each value kept as refused on `Mine` was first refused, by symbol as kept
        (``normalize_symbol``): the episode a message about it is told once in — a value put right
        and refused again later is refused since then (Iter 7 data-model.md § Told once)."""
        rows = self.conn.execute(
            "SELECT symbol, since FROM mine_refusals WHERE account_id = ?", (account_id,)
        ).fetchall()
        return {symbol: datetime.fromisoformat(since) for symbol, since in rows}

    def record_event(
        self,
        run_id: int,
        event: CycleEvent,
        level: Level,
        detail: str,
        *,
        symbol: str | None = None,
        at: datetime | None = None,
    ) -> None:
        """One row for the Log tab beyond the run itself (sad.md §8), at ``at`` — the cycle's own
        moment, when a rule compares rows by it — or now."""
        if event not in _CYCLE_EVENTS:
            raise ValueError(f"not a cycle event: {event!r}")
        with self.conn:
            self.conn.execute(
                "INSERT INTO cycle_events (run_id, at, event, level, symbol, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, utcnow() if at is None else utc_text(at), event, level, symbol, detail),
            )

    def events_since(self, event: CycleEvent, since: datetime) -> set[tuple[str | None, str]]:
        """The (symbol, detail) of every ``event`` recorded at or after ``since``: what a cycle
        checks before telling the Log tab again what it said earlier the same day."""
        if event not in _CYCLE_EVENTS:
            raise ValueError(f"not a cycle event: {event!r}")
        rows = self.conn.execute(
            "SELECT symbol, detail FROM cycle_events WHERE event = ? AND at >= ?",
            (event, utc_text(since)),
        ).fetchall()
        return {(symbol, detail) for symbol, detail in rows}

    def peaks(self, account_id: str) -> dict[str, PeakRecord]:
        """Every stored peak with its last accepted price, by symbol — the rows a cycle shows when
        this reading had no fresh price for a holding (PRD AC-07)."""
        rows = self.conn.execute(
            "SELECT symbol, hwm_price, last_accepted_price, last_accepted_as_of, "
            "position_closed_at FROM hwm WHERE account_id = ?",
            (account_id,),
        ).fetchall()
        return {
            symbol: PeakRecord(
                peak=peak,
                last_price=last,
                last_as_of=datetime.fromisoformat(as_of) if as_of is not None else None,
                closed=closed is not None,
            )
            for symbol, peak, last, as_of, closed in rows
        }

    def recent_runs(self, limit: int) -> list[RunRecord]:
        """The newest runs first, with the tabs a run did not write and why."""
        runs = self.conn.execute(
            "SELECT id, started_at, finished_at, status, error_message FROM runs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        not_written: dict[int, list[tuple[str, str]]] = {}
        written: dict[int, int] = {}
        for run_id, tab, outcome, reason in self.conn.execute(
            "SELECT run_id, tab, outcome, reason FROM run_tabs WHERE run_id IN "
            "(SELECT id FROM runs ORDER BY id DESC LIMIT ?) ORDER BY run_id, tab",
            (limit,),
        ):
            if outcome == "WRITTEN":
                written[run_id] = written.get(run_id, 0) + 1
            else:
                not_written.setdefault(run_id, []).append((tab, reason))
        return [
            RunRecord(
                id=run_id,
                started_at=datetime.fromisoformat(started),
                finished_at=datetime.fromisoformat(finished) if finished else None,
                status=status,
                error=error,
                not_written=tuple(not_written.get(run_id, ())),
                tabs_written=written.get(run_id, 0),
            )
            for run_id, started, finished, status, error in runs
        ]

    def recent_events(self, limit: int) -> list[EventRecord]:
        rows = self.conn.execute(
            "SELECT run_id, at, event, level, symbol, detail FROM cycle_events "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            EventRecord(
                run_id=run_id,
                at=datetime.fromisoformat(at),
                event=event,
                level=level,
                symbol=symbol,
                detail=detail,
            )
            for run_id, at, event, level, symbol, detail in rows
        ]

    def trail_changes_since(self, account_id: str, since: datetime) -> list[TrailChangeRecord]:
        """The account's changes of a percent in force recorded at or after ``since``, oldest first:
        what the cycle tells of them, read back from where they were recorded, so a change stored by
        a cycle that died before it told it is told by the next (Iter 7 t10)."""
        rows = self.conn.execute(
            "SELECT changed_at, symbol, old_pct, old_source, new_pct, new_source, old_stop, "
            "new_stop FROM trail_changes WHERE account_id = ? AND changed_at >= ? ORDER BY id",
            (account_id, utc_text(since)),
        ).fetchall()
        return [_trail_change(row) for row in rows]

    def recent_trail_changes(self, limit: int) -> list[TrailChangeRecord]:
        rows = self.conn.execute(
            "SELECT changed_at, symbol, old_pct, old_source, new_pct, new_source, old_stop, "
            "new_stop FROM trail_changes ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [_trail_change(row) for row in rows]

    def recent_repairs(self, limit: int) -> list[RepairRecord]:
        rows = self.conn.execute(
            "SELECT repaired_at, symbol, old_price, new_price, repaired_by FROM hwm_repairs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            RepairRecord(
                at=datetime.fromisoformat(at),
                symbol=symbol,
                old_price=old,
                new_price=new,
                repaired_by=by,
            )
            for at, symbol, old, new, by in rows
        ]

    # ------------------------------------------- Iter 5: the portfolio rules (candidates AC-19)
    def rules_in_force(self) -> dict[Rule, RuleInForce]:
        """The user's rules in force, by rule; a rule never set, or cleared, has no entry."""
        rows = self.conn.execute("SELECT rule, pct, since_run FROM rules_in_force").fetchall()
        return {rule: RuleInForce(pct=pct, since_run=since) for rule, pct, since in rows}

    def set_rule(self, run_id: int, rule: Rule, pct: float | None) -> RuleChange | None:
        """Put ``pct`` in force for ``rule``, or clear it with None, as the cycle read the cell.

        A change is judged against the rule stored, read inside this transaction, and recorded as a
        ``CHANGED`` event in it, with the old and new percent (AC-19), as a percent's change is with
        ``trail_in_force``. The value already in force changes nothing and writes nothing. Returns
        the change, or None. A percent outside 1–100 is refused before anything is written: the
        caller refuses the cell's value first, with its reason, and records that as an event.
        """
        if rule not in _RULES:
            raise ValueError(f"not a portfolio rule: {rule!r}")
        if pct is not None:
            pct = _rule_pct(pct)
        with self.write_transaction():
            row = self.conn.execute(
                "SELECT pct FROM rules_in_force WHERE rule = ?", (rule,)
            ).fetchone()
            old: float | None = None if row is None else float(row[0])
            if old == pct:
                return None
            if pct is None:
                self.conn.execute("DELETE FROM rules_in_force WHERE rule = ?", (rule,))
            else:
                self.conn.execute(
                    "INSERT INTO rules_in_force (rule, pct, since_run) VALUES (?, ?, ?) "
                    "ON CONFLICT(rule) DO UPDATE SET pct = excluded.pct, "
                    "since_run = excluded.since_run",
                    (rule, pct, run_id),
                )
            self.conn.execute(
                "INSERT INTO rules_events (run_id, rule, kind, old_pct, new_pct) "
                "VALUES (?, ?, 'CHANGED', ?, ?)",
                (run_id, rule, old, pct),
            )
        return RuleChange(rule=rule, old_pct=old, new_pct=pct)

    def record_rule_event(self, run_id: int, event: RuleEvent) -> None:
        """One refusal or one unread `Rules` tab, for the Log tab (AC-19). A change is recorded by
        :meth:`set_rule` only, with the change itself."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO rules_events (run_id, rule, kind, value, reason) VALUES (?, ?, ?, ?, ?)",
                (run_id, event.rule, event.kind, event.value, event.reason),
            )

    def recent_rule_events(self, limit: int) -> list[RuleEventRecord]:
        """The newest rule events first, for the Log tab."""
        rows = self.conn.execute(
            f"SELECT {_RULE_EVENT_COLUMNS} FROM rules_events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_rule_event(row) for row in rows]

    def latest_rule_events(self) -> dict[Rule, RuleEventRecord]:
        """Each rule's newest event, by rule: what tells a refusal still in its cell from a new one
        (candidates t14, AC-19). A rule never read has no entry."""
        rows = self.conn.execute(
            f"SELECT {_RULE_EVENT_COLUMNS} FROM rules_events WHERE id IN "
            "(SELECT MAX(id) FROM rules_events GROUP BY rule)"
        ).fetchall()
        return {event.rule: event for event in map(_rule_event, rows)}

    def recent_rule_log(self, limit: int) -> list[RuleLogRecord]:
        """The newest rule events first, each at the start of the run that recorded it: the table
        keeps no time of its own, and a run reads `Rules` as it begins publishing."""
        columns = ", ".join(f"e.{c}" for c in RuleEventRecord.model_fields)
        rows = self.conn.execute(
            f"SELECT r.started_at, {columns} FROM rules_events AS e "
            "JOIN runs AS r ON r.id = e.run_id ORDER BY e.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            RuleLogRecord(at=datetime.fromisoformat(at), event=_rule_event(rest))
            for at, *rest in rows
        ]


def _rule_event(row: Sequence[object]) -> RuleEventRecord:
    return RuleEventRecord.model_validate(dict(zip(RuleEventRecord.model_fields, row, strict=True)))


def _rule_pct(pct: float) -> float:
    """A rule's percent as the table's CHECK holds it: a number from 1 to 100."""
    if isinstance(pct, bool) or not isinstance(pct, int | float) or not math.isfinite(pct):
        raise ValueError(f"a rule's percent is a finite number, not {pct!r}")
    if not MIN_RULE_PCT <= pct <= MAX_RULE_PCT:
        raise ValueError(
            f"a rule's percent is from {MIN_RULE_PCT:g} to {MAX_RULE_PCT:g}, not {pct:g}"
        )
    return float(pct)


def _trail_change(row: Sequence[Any]) -> TrailChangeRecord:
    at, symbol, old_pct, old_source, new_pct, new_source, old_stop, new_stop = row
    return TrailChangeRecord(
        at=datetime.fromisoformat(at),
        symbol=symbol,
        old=InForce(pct=old_pct, source=old_source),
        new=InForce(pct=new_pct, source=new_source),
        old_stop=old_stop,
        new_stop=new_stop,
    )


def _iso(moment: datetime | None) -> str | None:
    """A moment as every ``*_at`` column holds it: ISO 8601 in UTC (data-model.md conventions)."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        raise ValueError(f"a moment carries its time zone: {moment!r}")
    return moment.astimezone(timezone.utc).isoformat()


def _kept_as(refusal: Refusal) -> str:
    return f"{refusal.reason}: {refusal.value}"


# ------------------------------------------------------------------ Iter 6: what the store records
RunStatus = Literal["OK", "FAILED", "PARTIAL"]
_RUN_STATUSES: frozenset[str] = frozenset(get_args(RunStatus))
# The tabs the agent writes (sad.md §5): Iter 6's four, and from Iter 5 (candidates t12)
# `candidates` and `findings`. `Mine` and `Rules` are the user's and never among them. `congress`
# left with the Congress tab (ADR 0019): `run_tabs` rows that name it are read back as plain text,
# by the Log tab, and its column has no CHECK, so they stay valid — as the new names are.
Tab = Literal[
    "positions", "scorecard", "log", "calendar", "candidates", "findings", "sold", "progress"
]
# What the cycle records for the Log tab beyond its run; each is a name in the log event catalogue
# when the cycle emits it (t09). `tabs_skipped`: the tabs a run passed over for want of an id
# (candidates t12), shown on the run's own Log row rather than a row of its own. `positions_kept`:
# a reading listed no positions and the peaks were kept until the next confirms it (Iter 7 t04);
# `positions_all_closed`: the next confirmed it, and every open peak closed; `positions_listed_again`:
# the next listed them again instead, and nothing closed (Iter 7 t12).
CycleEvent = Literal[
    "price_refused",
    "mine_value_refused",
    "mine_unread",
    "tab_not_written",
    "trailing_overrides_unused",
    "tabs_skipped",
    "positions_kept",
    "positions_all_closed",
    "positions_listed_again",
    # The post-sale watch (ADR 0024).
    "watch_columns_unread",
    "watch_begun",
    "watch_changed",
    "watch_ended",
    "watch_value_refused",
    "watch_waiting",
    "watch_split",
    "watch_signalled",
    "watch_pricing_stopped",
    "watches_not_decided",
    # Portfolio progress (ADR 0027): the session's close — its point, the verdicts, SPY.
    "progress_point_made",
    "progress_point_not_made",
    "progress_step_failed",
    "progress_verdict_fixed",
    "progress_close_unpriced",
    "progress_benchmark_filled",
    # The broker's record of the day's fills, read each cycle (ADR 0027, portfolio progress t05).
    "fills_unread",
    "sale_recorded",
    "sale_not_recorded",
    # The market reading of a stop message left out (market-or-stock AC-09).
    "reading_left_out",
]
_CYCLE_EVENTS: frozenset[str] = frozenset(get_args(CycleEvent))
Level = Literal["info", "warning", "error", "critical"]


class TabOutcome(BaseModel):
    """How one tab fared in a run that got as far as publishing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tab: Tab
    written: bool
    reason: str | None = None

    @model_validator(mode="after")
    def _a_tab_not_written_says_why(self) -> TabOutcome:
        if self.written == (self.reason is not None):
            raise ValueError("a tab not written says why, and a tab written says nothing")
        return self


class StopChange(BaseModel):
    """The stop before and after one change of a percent; None while the position has no peak."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    old_stop: float | None
    new_stop: float | None


class PeakRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    peak: float
    last_price: float | None
    last_as_of: datetime | None
    closed: bool


class RunRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    started_at: datetime
    finished_at: datetime | None
    status: Literal["RUNNING", "OK", "FAILED", "PARTIAL"]
    error: str | None
    not_written: tuple[tuple[str, str], ...]
    # How many tabs the run wrote: none for the runs before the dashboard, which read the broker only.
    tabs_written: int = 0


class EventRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    at: datetime
    event: CycleEvent
    level: Level
    symbol: str | None
    detail: str


class TrailChangeRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    symbol: str
    old: InForce
    new: InForce
    old_stop: float | None
    new_stop: float | None


class RepairRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    symbol: str
    old_price: float
    new_price: float
    repaired_by: str


RepairRefusal = Literal["not_held", "not_positive", "not_below_peak", "peak_changed"]


# ---------------------------------------------- Iter 5: what the store records of the rules
# The user's two rules on the Rules tab, each a percent of the account's holdings at market
# value (candidates PRD AC-08, AC-19). The table's CHECKs hold the same names and bounds.
Rule = Literal["MAX_PER_COMPANY", "MAX_PER_INDUSTRY"]
_RULES: frozenset[str] = frozenset(get_args(Rule))
MIN_RULE_PCT = 1.0
MAX_RULE_PCT = 100.0
RuleEventKind = Literal["CHANGED", "REFUSED", "UNREAD"]


class RuleInForce(BaseModel):
    """A rule's percent in force, and the run that put it there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pct: float
    since_run: int


class RuleChange(BaseModel):
    """One accepted change of a rule: set (no old percent), changed, or cleared (no new one)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: Rule
    old_pct: float | None
    new_pct: float | None


class RuleEvent(BaseModel):
    """What the cycle records of the `Rules` tab beyond a change (AC-19): a value it refused, with
    the cell's text and why, or the tab unread, with why — the rules last read staying in force."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    rule: Rule
    kind: Literal["REFUSED", "UNREAD"]
    value: str | None = None
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _a_refusal_names_its_value(self) -> RuleEvent:
        if (self.kind == "REFUSED") != (self.value is not None):
            raise ValueError("a refusal names the value refused, and an unread tab has none")
        return self


class RuleEventRecord(BaseModel):
    """A rule event as stored; fields named and ordered as the table's columns."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    run_id: int
    rule: Rule
    kind: RuleEventKind
    old_pct: float | None
    new_pct: float | None
    value: str | None
    reason: str | None


_RULE_EVENT_COLUMNS = ", ".join(RuleEventRecord.model_fields)


class RuleLogRecord(BaseModel):
    """A rule event with the moment the Log tab shows it at: its run's start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    event: RuleEventRecord


class RepairRefused(Exception):
    """A repair the store will not make: ``reason`` says which rule, ``current`` the peak now."""

    def __init__(self, reason: RepairRefusal, *, current: float | None) -> None:
        super().__init__(reason)
        self.reason: RepairRefusal = reason
        self.current = current


def _log_offer(offer: _Offer) -> None:
    # The account id is a secret (PRD §6.1) and stays out of the log.
    decision = offer.decision
    if not decision.accepted:
        log.warning(
            "price_refused",
            symbol=offer.symbol,
            rule=decision.reason,
            refused=offer.price,
            last_accepted=offer.baseline,
            previous_observed=offer.previous,
        )
    elif decision.peak is not None and (offer.old_peak is None or decision.peak > offer.old_peak):
        log.info(
            "hwm_updated",
            symbol=offer.symbol,
            old=offer.old_peak,
            new=decision.peak,
            rule=decision.reason,
        )


def _log_reopened(symbol: str, peak: float) -> None:
    # The account id is a secret (PRD §6.1) and stays out of the log.
    log.info("position_reopened", symbol=symbol, discarded_peak=peak)
