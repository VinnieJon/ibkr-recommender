"""Tests for the StateStore (runs + monotonic HWM)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from trading_agent.state import handle as handle_module
from trading_agent.state.migrations import apply_migrations, connect
from trading_agent.state.store import Holding, PriceDecision, StateStore

ACCT = "DU1000001"


@pytest.fixture
def store(tmp_path: Path) -> StateStore:
    db = tmp_path / "state.db"
    apply_migrations(db)
    return StateStore(db)


def test_start_run_creates_running_row(store: StateStore) -> None:
    with store as s:
        run_id = s.start_run()
        row = s.conn.execute(
            "SELECT status, finished_at FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
    assert run_id >= 1
    assert row[0] == "RUNNING"
    assert row[1] is None


def test_finish_run_marks_ok(store: StateStore) -> None:
    with store as s:
        run_id = s.start_run()
        s.finish_run(run_id, "OK")
        row = s.conn.execute(
            "SELECT status, finished_at FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
    assert row[0] == "OK"
    assert row[1] is not None


def test_get_hwm_missing_returns_none(store: StateStore) -> None:
    with store as s:
        assert s.get_hwm(ACCT, "RUNE") is None


def _offer(
    s: StateStore, symbol: str, price: float, previous: float | None = None, account: str = ACCT
) -> PriceDecision:
    return s.offer_price(account, symbol, price, previous_price=previous)


def _last_accepted(s: StateStore, symbol: str) -> float | None:
    row = s.conn.execute(
        "SELECT last_accepted_price FROM hwm WHERE account_id = ? AND symbol = ?", (ACCT, symbol)
    ).fetchone()
    return None if row is None or row[0] is None else float(row[0])


# --- ADR 0003 / AC-06: the peak only rises (the Iter 1 tests, through the gate) ----------------


def test_hwm_first_write(store: StateStore) -> None:
    with store as s:
        assert _offer(s, "RUNE", 160.0).peak == 160.0
        assert s.get_hwm(ACCT, "RUNE") == 160.0


def test_hwm_increases(store: StateStore) -> None:
    with store as s:
        _offer(s, "RUNE", 160.0)
        assert _offer(s, "RUNE", 162.4).peak == 162.4
        assert s.get_hwm(ACCT, "RUNE") == 162.4


def test_hwm_is_monotonic(store: StateStore) -> None:
    """Critical invariant: a lower price must never lower the HWM."""
    with store as s:
        _offer(s, "RUNE", 162.4)
        decision = _offer(s, "RUNE", 155.0)
        assert decision.accepted and decision.peak == 162.4
        assert s.get_hwm(ACCT, "RUNE") == 162.4


def test_hwm_equal_price_no_change(store: StateStore) -> None:
    with store as s:
        _offer(s, "RUNE", 162.4)
        assert _offer(s, "RUNE", 162.4).peak == 162.4


def test_hwm_isolated_per_account_and_symbol(store: StateStore) -> None:
    with store as s:
        _offer(s, "RUNE", 160.0)
        _offer(s, "WEBO", 90.0)
        _offer(s, "RUNE", 200.0, account="DU7654321")
        assert s.get_hwm(ACCT, "RUNE") == 160.0
        assert s.get_hwm(ACCT, "WEBO") == 90.0
        assert s.get_hwm("DU7654321", "RUNE") == 200.0


# --- AC-11: a first price only has to be a positive number -------------------------------------


@pytest.mark.parametrize("price", [0.0, -1.0, float("nan"), float("inf")])
def test_a_first_price_that_is_not_a_positive_number_is_refused(
    store: StateStore, price: float
) -> None:
    # -1 is what the broker reports when market data is not entitled.
    with store as s, capture_logs() as logs:
        decision = _offer(s, "XYZ", price)
        assert decision == PriceDecision(reason="not_positive", peak=None)
        assert s.get_hwm(ACCT, "XYZ") is None
    assert [e["event"] for e in logs] == ["price_refused"]


def test_any_positive_first_price_is_accepted(store: StateStore) -> None:
    with store as s:
        assert _offer(s, "XYZ", 0.01) == PriceDecision(reason="first_price", peak=0.01
        )
        assert _last_accepted(s, "XYZ") == 0.01


# --- AC-03: twenty percent from the last accepted price ----------------------------------------


@pytest.mark.parametrize("price", [80.0, 120.0])
def test_twenty_percent_exactly_is_accepted(store: StateStore, price: float) -> None:
    with store as s:
        _offer(s, "XYZ", 100.0)
        assert _offer(s, "XYZ", price).reason == "within_band"


def test_a_glitch_is_refused_and_changes_nothing(store: StateStore) -> None:
    # The worked example: $96, then $950 from a misplaced decimal point.
    with store as s, capture_logs() as logs:
        _offer(s, "WEBO", 96.0)
        decision = _offer(s, "WEBO", 950.0, previous=96.0)
        assert decision == PriceDecision(reason="implausible_move", peak=96.0)
        assert s.get_hwm(ACCT, "WEBO") == 96.0
        assert _last_accepted(s, "WEBO") == 96.0
    refused = [e for e in logs if e["event"] == "price_refused"]
    assert len(refused) == 1
    assert refused[0]["refused"] == 950.0
    assert refused[0]["last_accepted"] == 96.0
    assert refused[0]["log_level"] == "warning"


def test_a_glitch_is_not_confirmed_by_a_normal_next_reading(store: StateStore) -> None:
    with store as s:
        _offer(s, "WEBO", 96.0)
        _offer(s, "WEBO", 950.0, previous=96.0)
        decision = _offer(s, "WEBO", 97.0, previous=950.0)
        assert decision.reason == "within_band"
        assert s.get_hwm(ACCT, "WEBO") == 97.0


# --- AC-03 as amended 2026-10-11: a move the next reading confirms -----------------------------


def test_a_real_jump_is_accepted_once_the_next_reading_confirms_it(store: StateStore) -> None:
    # The worked example: $100, then earnings — $130, then $131.
    with store as s:
        _offer(s, "XYZ", 100.0)
        assert _offer(s, "XYZ", 130.0, previous=100.0).reason == "implausible_move"
        decision = _offer(s, "XYZ", 131.0, previous=130.0)
        assert decision == PriceDecision(reason="confirmed", peak=131.0)
        assert _last_accepted(s, "XYZ") == 131.0
        # From here on the new level is the baseline: no endless refusals.
        assert _offer(s, "XYZ", 133.0, previous=131.0).reason == "within_band"


def test_a_real_fall_is_accepted_once_confirmed_and_the_peak_stays(store: StateStore) -> None:
    with store as s:
        _offer(s, "XYZ", 100.0)
        _offer(s, "XYZ", 70.0, previous=100.0)
        decision = _offer(s, "XYZ", 69.0, previous=70.0)
        assert decision == PriceDecision(reason="confirmed", peak=100.0)
        assert _last_accepted(s, "XYZ") == 69.0


@pytest.mark.parametrize("previous", [None, 0.0, -1.0, 100.0])
def test_without_a_confirming_previous_reading_the_move_is_refused(
    store: StateStore, previous: float | None
) -> None:
    # None: the previous reading had no price (AC-10). 0 or -1: it was a placeholder.
    with store as s:
        _offer(s, "XYZ", 100.0)
        assert _offer(s, "XYZ", 150.0, previous=previous).reason == "implausible_move"


def test_the_account_id_is_not_logged(store: StateStore) -> None:
    with store as s, capture_logs() as logs:
        _offer(s, "XYZ", 100.0)
        _offer(s, "XYZ", 500.0, previous=100.0)
        _offer(s, "XYZ", -1.0, previous=500.0)
    assert {e["event"] for e in logs} == {"hwm_updated", "price_refused"}
    assert ACCT not in repr(logs)


def test_store_outside_context_raises(store: StateStore) -> None:
    with pytest.raises(RuntimeError):
        store.start_run()


def _origin(s: StateStore, symbol: str) -> str:
    row = s.conn.execute(
        "SELECT hwm_origin FROM hwm WHERE account_id = ? AND symbol = ?", (ACCT, symbol)
    ).fetchone()
    return str(row[0])


def test_new_peak_is_observed(store: StateStore) -> None:
    with store as s:
        _offer(s, "XYZ", 100.0)
        assert _origin(s, "XYZ") == "OBSERVED"


def test_raising_a_repaired_peak_makes_it_observed(store: StateStore) -> None:
    with store as s:
        _offer(s, "XYZ", 100.0)
        with s.conn:
            s.conn.execute(
                "UPDATE hwm SET hwm_price = 90.0, hwm_origin = 'REPAIRED' "
                "WHERE account_id = ? AND symbol = ?",
                (ACCT, "XYZ"),
            )
        _offer(s, "XYZ", 85.0)  # accepted, but below the peak: the peak is untouched
        assert _origin(s, "XYZ") == "REPAIRED"
        _offer(s, "XYZ", 95.0)  # above it: the peak is now an observed price
        assert _origin(s, "XYZ") == "OBSERVED"


# --- from the review of PR #16 ------------------------------------------------------------------


def test_accepted_is_derived_from_the_reason() -> None:
    assert PriceDecision(reason="confirmed", peak=1.0).accepted
    assert not PriceDecision(reason="implausible_move", peak=1.0).accepted
    with pytest.raises(ValidationError):
        PriceDecision(accepted=True, reason="implausible_move", peak=1.0)  # type: ignore[call-arg]


def test_a_peak_from_before_version_2_is_not_a_first_price(store: StateStore) -> None:
    # An Iter 1 row: a peak, and no last accepted price. The glitch must not pass as "first".
    with store as s:
        with s.conn:
            s.conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at) "
                "VALUES (?, 'WEBO', 96.0, 't')",
                (ACCT,),
            )
        assert _offer(s, "WEBO", 950.0).reason == "implausible_move"
        assert s.get_hwm(ACCT, "WEBO") == 96.0
        assert _offer(s, "WEBO", 100.0).reason == "within_band"
        assert (s.get_hwm(ACCT, "WEBO"), _last_accepted(s, "WEBO")) == (100.0, 100.0)


@pytest.mark.parametrize("previous", [float("inf"), float("nan")])
def test_a_previous_reading_that_is_not_a_number_confirms_nothing(
    store: StateStore, previous: float
) -> None:
    with store as s:
        _offer(s, "XYZ", 100.0)
        assert _offer(s, "XYZ", 950.0, previous=previous).reason == "implausible_move"


def test_a_confirmed_previous_reading_counts_towards_the_peak(store: StateStore) -> None:
    # $135 refused, then $125 confirms the level: both were real, and $135 was the high.
    with store as s:
        _offer(s, "XYZ", 100.0)
        _offer(s, "XYZ", 135.0, previous=100.0)
        decision = _offer(s, "XYZ", 125.0, previous=135.0)
        assert decision == PriceDecision(reason="confirmed", peak=135.0)
        assert _last_accepted(s, "XYZ") == 125.0


def test_the_gate_takes_the_write_lock_before_it_reads(store: StateStore, tmp_path: Path) -> None:
    # Two writers must not both act on the same old peak: while another connection holds the
    # write lock, the gate cannot even read. busy_timeout 0 turns the wait into an error.
    other = connect(tmp_path / "state.db")
    try:
        with store as s:
            _offer(s, "XYZ", 100.0)
            s.conn.execute("PRAGMA busy_timeout = 0")
            other.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                _offer(s, "XYZ", 110.0)
            other.execute("ROLLBACK")
            assert _offer(s, "XYZ", 110.0).peak == 110.0
    finally:
        other.close()


def test_a_failure_inside_the_gate_writes_nothing_and_releases_the_lock(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_agent.state import store as store_module

    with store as s:
        _offer(s, "XYZ", 100.0)

        def broken() -> str:
            raise RuntimeError("clock")

        with monkeypatch.context() as m:
            m.setattr(store_module, "utcnow", broken)
            with pytest.raises(RuntimeError):
                _offer(s, "XYZ", 110.0)
        assert not s.conn.in_transaction
        assert s.get_hwm(ACCT, "XYZ") == 100.0
        assert _offer(s, "XYZ", 110.0).peak == 110.0


# --- t05 / AC-07, AC-08: when a peak begins, and a re-opened position ---------------------------


def _row(s: StateStore, symbol: str, account: str = ACCT) -> tuple[object, ...] | None:
    row = s.conn.execute(
        "SELECT hwm_price, position_opened_at, position_closed_at FROM hwm "
        "WHERE account_id = ? AND symbol = ?",
        (account, symbol),
    ).fetchone()
    return None if row is None else tuple(row)


def test_the_opening_moment_is_recorded_with_the_first_price(store: StateStore) -> None:
    with store as s:
        _offer(s, "WEBO", 96.0)
        opened = _row(s, "WEBO")[1]  # type: ignore[index]
        assert opened is not None
        _offer(s, "WEBO", 99.0)
        assert _row(s, "WEBO")[1] == opened  # type: ignore[index]  # an update never moves it


def test_a_symbol_missing_from_a_successful_reading_is_closed_not_forgotten(
    store: StateStore,
) -> None:
    with store as s:
        _offer(s, "WEBO", 96.0)
        _offer(s, "RUNE", 150.0)
        assert s.reconcile_holdings(ACCT, {"RUNE"}) == []
        peak, _, closed = _row(s, "WEBO")  # type: ignore[misc]
        assert (peak, closed is not None) == (96.0, True)
        assert _row(s, "RUNE")[2] is None  # type: ignore[index]


def test_held_again_after_an_absence_starts_a_new_peak(store: StateStore) -> None:
    with store as s, capture_logs() as logs:
        _offer(s, "WEBO", 120.0)
        s.reconcile_holdings(ACCT, set())  # sold
        assert s.reconcile_holdings(ACCT, {"WEBO"}) == ["WEBO"]  # bought again
        assert _row(s, "WEBO") is None
        decision = _offer(s, "WEBO", 96.0)  # far below the old peak: a fresh first price
        assert decision == PriceDecision(reason="first_price", peak=96.0)
    reopened = [e for e in logs if e["event"] == "position_reopened"]
    assert [(e["symbol"], e["discarded_peak"]) for e in reopened] == [("WEBO", 120.0)]
    assert ACCT not in repr(logs)


def test_a_same_day_sell_and_rebuy_resets_the_peak(store: StateStore) -> None:
    # One absence is enough: waiting for two would keep the stale peak, which AC-08 forbids.
    with store as s:
        _offer(s, "WEBO", 120.0)
        s.reconcile_holdings(ACCT, set())
        s.reconcile_holdings(ACCT, {"WEBO"})
        assert _offer(s, "WEBO", 100.0).peak == 100.0


def test_a_failed_cycle_never_counts_as_a_closure(store: StateStore) -> None:
    # A failed cycle does not reconcile at all, so an outage of any length keeps every peak.
    with store as s:
        _offer(s, "WEBO", 120.0)
        # ... cycles fail: no reconcile_holdings call ...
        s.reconcile_holdings(ACCT, {"WEBO"})  # the next successful reading
        assert _offer(s, "WEBO", 110.0).peak == 120.0


def test_a_price_for_a_closed_position_is_refused_not_taken_as_a_rebuy(
    store: StateStore,
) -> None:
    # Only reconcile_holdings re-opens, from what the broker reports held; a price alone does not.
    with store as s, capture_logs() as logs:
        _offer(s, "WEBO", 120.0)
        s.reconcile_holdings(ACCT, set())
        assert _offer(s, "WEBO", 96.0) == PriceDecision(reason="position_closed", peak=120.0)
        peak, _, closed = _row(s, "WEBO")  # type: ignore[misc]
        assert (peak, closed is not None) == (120.0, True)
    assert "position_reopened" not in [e["event"] for e in logs]


def test_a_reopened_position_whose_first_price_is_refused_has_no_peak(store: StateStore) -> None:
    with store as s:
        _offer(s, "WEBO", 120.0)
        s.reconcile_holdings(ACCT, set())
        s.reconcile_holdings(ACCT, {"WEBO"})
        assert _offer(s, "WEBO", -1.0) == PriceDecision(reason="not_positive", peak=None)
        assert _row(s, "WEBO") is None


def test_a_single_string_is_not_a_set_of_symbols(store: StateStore) -> None:
    with store as s:
        _offer(s, "WEBO", 96.0)
        with pytest.raises(TypeError):
            s.reconcile_holdings(ACCT, "WEBO")  # type: ignore[arg-type]
        assert _row(s, "WEBO")[2] is None  # type: ignore[index]


def test_reconciling_one_account_leaves_another_alone(store: StateStore) -> None:
    with store as s:
        _offer(s, "WEBO", 96.0)
        _offer(s, "WEBO", 90.0, account="DU7654321")
        s.reconcile_holdings(ACCT, set())
        assert _row(s, "WEBO", "DU7654321")[2] is None  # type: ignore[index]


def test_a_position_already_closed_stays_closed_from_its_first_absence(store: StateStore) -> None:
    with store as s:
        _offer(s, "WEBO", 96.0)
        s.reconcile_holdings(ACCT, set())
        first = _row(s, "WEBO")[2]  # type: ignore[index]
        s.reconcile_holdings(ACCT, set())
        assert _row(s, "WEBO")[2] == first  # type: ignore[index]


# --- t09: one reading, applied whole ------------------------------------------------------------


def _holding(symbol: str, price: float | None, qty: float = 1.0) -> Holding:
    return Holding(symbol=symbol, quantity=qty, average_cost=90.0, price=price)


def _history_rows(s: StateStore) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in s.conn.execute("SELECT symbol, last_price FROM positions_history ORDER BY id")
    ]


def test_a_reading_is_applied_whole(store: StateStore) -> None:
    with store as s:
        decisions = s.apply_reading(
            ACCT, [_holding("WEBO", 96.0), _holding("RUNE", None)], run_id=s.start_run()
        ).decisions
        assert decisions == [PriceDecision(reason="first_price", peak=96.0)]
        assert _history_rows(s) == [("WEBO", 96.0), ("RUNE", None)]
        assert s.get_hwm(ACCT, "RUNE") is None  # no price: recorded, peak left alone (AC-10)


def test_a_reading_that_fails_part_way_leaves_nothing(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    with store as s:
        s.apply_reading(
            ACCT, [_holding("WEBO", 100.0), _holding("RUNE", 150.0)], run_id=s.start_run()
        )

        def broken_record(*_args: object) -> None:
            raise RuntimeError("disk")

        monkeypatch.setattr(s, "_record", broken_record)
        with capture_logs() as logs, pytest.raises(RuntimeError):
            # WEBO rises and RUNE is gone: both would be written before the failure.
            s.apply_reading(ACCT, [_holding("WEBO", 110.0)], run_id=s.start_run())
        assert s.get_hwm(ACCT, "WEBO") == 100.0
        assert _row(s, "RUNE")[2] is None  # type: ignore[index]  # not closed
        assert not s.conn.in_transaction
    assert logs == []  # nothing was committed, so nothing is reported


def test_a_reading_may_hold_each_symbol_once(store: StateStore) -> None:
    with store as s, pytest.raises(ValueError):
        s.apply_reading(ACCT, [_holding("WEBO", 96.0), _holding("WEBO", 140.0)], run_id=s.start_run())


def test_the_previous_reading_is_the_latest_row_not_the_latest_clock(store: StateStore) -> None:
    # A clock stepped back between two readings must not make the older one "previous".
    with store as s:
        with s.conn:
            s.conn.execute(
                "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, "
                "avg_cost, last_price) VALUES ('2026-10-12T15:00', ?, 'XYZ', 1, 90, 100.0)",
                (ACCT,),
            )
            s.conn.execute(
                "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, "
                "avg_cost, last_price) VALUES ('2026-10-12T14:00', ?, 'XYZ', 1, 90, 130.0)",
                (ACCT,),
            )
        assert s.previous_price(ACCT, "XYZ") == 130.0


def test_a_reading_reopens_a_position_and_reports_it_after_the_commit(store: StateStore) -> None:
    with store as s, capture_logs() as logs:
        s.apply_reading(ACCT, [_holding("WEBO", 120.0)], run_id=s.start_run())
        # Sold: an empty reading closes nothing until the next one confirms it (ADR 0023).
        s.apply_reading(ACCT, [], run_id=s.start_run())
        s.apply_reading(ACCT, [], run_id=s.start_run())
        decisions = s.apply_reading(  # bought again
            ACCT, [_holding("WEBO", 96.0)], run_id=s.start_run()
        ).decisions
        assert decisions == [PriceDecision(reason="first_price", peak=96.0)]
    assert [(e["symbol"], e["discarded_peak"]) for e in logs if e["event"] == "position_reopened"] == [
        ("WEBO", 120.0)
    ]


class _CommitFails(sqlite3.Connection):
    """A connection whose next COMMIT fails, as one does with the file locked by a reader."""

    fail_next_commit = False

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql == "COMMIT" and _CommitFails.fail_next_commit:
            _CommitFails.fail_next_commit = False
            raise sqlite3.OperationalError("database is locked")
        return super().execute(sql, *args)


def test_a_failed_commit_is_rolled_back_and_the_next_write_starts_afresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    monkeypatch.setattr(
        handle_module, "connect", lambda path, **_: sqlite3.connect(path, factory=_CommitFails)
    )
    with StateStore(db) as s:
        _CommitFails.fail_next_commit = True
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            s.apply_reading(ACCT, [_holding("WEBO", 120.0)], run_id=s.start_run())
        # Left inside the failed transaction, the next write would fail to begin, or a later
        # commit would keep the reading that was reported as failed.
        assert not s.conn.in_transaction
        assert s.apply_reading(ACCT, [_holding("RUNE", 80.0)], run_id=s.start_run()).decisions == [
            PriceDecision(reason="first_price", peak=80.0)
        ]
    with StateStore(db) as s:
        assert s.get_hwm(ACCT, "WEBO") is None
        assert s.get_hwm(ACCT, "RUNE") == 80.0
