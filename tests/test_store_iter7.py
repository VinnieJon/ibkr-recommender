"""The store's Iter 7 part (t04; ADR 0023): a reading that lists no positions closes nothing until
the next reading confirms it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from trading_agent.state.migrations import apply_migrations
from trading_agent.state.store import AppliedReading, Holding, StateStore, StopChange
from trading_agent.trailing import resolve

ACCOUNT = "DU1000001"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StateStore]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def _holding(symbol: str, price: float | None, qty: float = 2.0) -> Holding:
    return Holding(symbol=symbol, quantity=qty, average_cost=50.0, price=price)


def _cycle(store: StateStore, holdings: list[Holding]) -> AppliedReading:
    """A cycle as the cycle runs it: the reading, then the percents (the default for each)."""
    run = store.start_run()
    applied = store.apply_reading(ACCOUNT, holdings, run_id=run)
    shown = store.kept_holdings(ACCOUNT) if applied.kept else holdings
    outcome = resolve([h.symbol for h in shown], None, store.percents_in_force(ACCOUNT), 8.0)
    stops = {r.symbol: StopChange(old_stop=1.0, new_stop=1.0) for r in outcome.held if r.change}
    store.apply_percents(run, ACCOUNT, outcome, stops)
    return applied


def _open(store: StateStore) -> list[str]:
    return sorted(s for s, p in store.peaks(ACCOUNT).items() if not p.closed)


def test_an_empty_reading_after_holdings_closes_nothing_and_says_it_was_kept(
    store: StateStore,
) -> None:
    _cycle(store, [_holding("WEBO", 100.0), _holding("RUNE", 150.0, qty=5)])

    applied = _cycle(store, [])

    assert applied == AppliedReading(decisions=[], kept=True, closed=0)
    assert _open(store) == ["RUNE", "WEBO"]
    assert sorted(store.percents_in_force(ACCOUNT)) == ["RUNE", "WEBO"]
    # As the last reading recorded them, without a price this cycle.
    assert store.kept_holdings(ACCOUNT) == [
        _holding("RUNE", None, qty=5),
        _holding("WEBO", None),
    ]


def test_the_next_empty_reading_confirms_it_and_says_how_many_peaks_it_closed(
    store: StateStore,
) -> None:
    _cycle(store, [_holding("WEBO", 100.0), _holding("RUNE", 150.0), _holding("TJX", None)])
    _cycle(store, [])

    applied = _cycle(store, [])

    # Two open peaks — TJX was never priced and has none — closed for good, and said so.
    assert applied == AppliedReading(decisions=[], confirmed=True, closed=2)
    assert _open(store) == []
    assert store.percents_in_force(ACCOUNT) == {}
    assert store.kept_holdings(ACCOUNT) == []


def test_a_third_empty_reading_has_nothing_left_to_close_or_keep(store: StateStore) -> None:
    _cycle(store, [_holding("WEBO", 100.0)])
    _cycle(store, [])
    _cycle(store, [])

    # Nothing is held any more: an empty account read empty confirms nothing.
    assert _cycle(store, []) == AppliedReading(decisions=[])


def test_a_confirmed_reading_that_closed_no_peak_still_says_it_confirmed(
    store: StateStore,
) -> None:
    # TJX was never priced: no peak, only its percent in force — which the confirmation removes.
    _cycle(store, [_holding("TJX", None, qty=7)])
    _cycle(store, [])

    assert _cycle(store, []) == AppliedReading(decisions=[], confirmed=True, closed=0)
    assert store.percents_in_force(ACCOUNT) == {}


def test_an_open_peak_without_a_percent_is_kept_too(store: StateStore) -> None:
    # A cycle that stopped after the reading but before the percents: WEBO has a peak and no
    # percent in force. It is still a held position, and still kept.
    run = store.start_run()
    store.apply_reading(ACCOUNT, [_holding("WEBO", 100.0, qty=3)], run_id=run)
    assert store.percents_in_force(ACCOUNT) == {}

    applied = _cycle(store, [])

    assert applied.kept
    assert _open(store) == ["WEBO"]
    assert store.kept_holdings(ACCOUNT) == [_holding("WEBO", None, qty=3)]


def test_a_held_position_never_priced_is_kept_by_its_percent(store: StateStore) -> None:
    _cycle(store, [_holding("TJX", None, qty=7)])

    applied = _cycle(store, [])

    assert applied.kept
    assert store.kept_holdings(ACCOUNT) == [_holding("TJX", None, qty=7)]


def test_holdings_back_after_a_kept_reading_continue_their_peaks(store: StateStore) -> None:
    _cycle(store, [_holding("WEBO", 120.0)])
    _cycle(store, [])

    run = store.start_run()
    applied = store.apply_reading(ACCOUNT, [_holding("WEBO", 110.0)], run_id=run)

    # Not re-opened: the peak was never closed, so 110 is judged against it, not taken as a first.
    assert [d.reason for d in applied.decisions] == ["within_band"]
    assert not applied.kept and applied.closed == 0
    assert applied.listed_again  # the empty reading closed nothing: said once, here
    assert store.peaks(ACCOUNT)["WEBO"].peak == 120.0


def test_holdings_after_a_confirmed_reading_are_not_listed_again(store: StateStore) -> None:
    _cycle(store, [_holding("WEBO", 120.0)])
    _cycle(store, [])
    _cycle(store, [])

    applied = _cycle(store, [_holding("WEBO", 90.0)])

    # Its peak closed: WEBO starts afresh, a new holding, not one the empty readings kept.
    assert not applied.listed_again
    assert store.peaks(ACCOUNT)["WEBO"].peak == 90.0


@pytest.mark.parametrize(
    "fields",
    [
        {"kept": True, "confirmed": True},
        {"kept": True, "listed_again": True},
        {"confirmed": True, "listed_again": True},
        {"closed": 2},
    ],
)
def test_a_reading_has_one_outcome(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        AppliedReading.model_validate({"decisions": [], **fields})


def test_one_holding_missing_from_a_non_empty_reading_closes_at_once(store: StateStore) -> None:
    _cycle(store, [_holding("WEBO", 100.0), _holding("RUNE", 150.0)])

    applied = _cycle(store, [_holding("RUNE", 151.0)])

    # Closed as before, and not counted: `closed` speaks only of an empty reading.
    assert not applied.kept and applied.closed == 0 and not applied.listed_again
    assert _open(store) == ["RUNE"]
    assert list(store.percents_in_force(ACCOUNT)) == ["RUNE"]


def test_runs_that_never_read_the_broker_are_passed_over(store: StateStore) -> None:
    _cycle(store, [_holding("WEBO", 100.0)])
    failed = store.start_run()
    store.finish_run(failed, "FAILED", error="BrokerUnreachable: timed out")

    applied = _cycle(store, [])

    # The run before that read the broker listed WEBO, so this empty reading is not confirmed.
    assert applied.kept
    assert _open(store) == ["WEBO"]


def test_with_no_earlier_count_an_empty_reading_is_kept(store: StateStore) -> None:
    # A peak from before version 7: its run has no count, so nothing confirms an empty reading.
    with store.conn:
        store.conn.execute(
            "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at) VALUES (?, 'WEBO', 100, 't')",
            (ACCOUNT,),
        )
        store.conn.execute("INSERT INTO runs (started_at, status) VALUES ('t', 'OK')")

    applied = store.apply_reading(ACCOUNT, [], run_id=store.start_run())

    assert applied.kept
    assert _open(store) == ["WEBO"]
    # No reading recorded it, so it has no quantity to show: kept, but not listed.
    assert store.kept_holdings(ACCOUNT) == []


def test_an_empty_reading_with_nothing_held_keeps_nothing(store: StateStore) -> None:
    assert store.apply_reading(ACCOUNT, [], run_id=store.start_run()) == AppliedReading(
        decisions=[]
    )


def test_every_reading_records_its_count_on_its_run(store: StateStore) -> None:
    _cycle(store, [_holding("WEBO", 100.0), _holding("RUNE", None)])
    _cycle(store, [])
    _cycle(store, [])

    counts = store.conn.execute("SELECT positions_read FROM runs ORDER BY id").fetchall()
    assert counts == [(2,), (0,), (0,)]


def test_a_reading_needs_its_run(store: StateStore) -> None:
    with pytest.raises(ValueError, match="no run 999"):
        store.apply_reading(ACCOUNT, [_holding("WEBO", 100.0)], run_id=999)
    assert store.peaks(ACCOUNT) == {}
    assert not store.conn.in_transaction
