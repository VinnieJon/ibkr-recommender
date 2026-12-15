"""The post-sale watch's store (post-sale watch t03; data-model.md § state.db version 8): open and
ended watches, the agent's own listings of a stock it held, and what is told once. Synthetic values
only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from trading_agent.reentry import Typed
from trading_agent.reentry.state import EndedWatch, Listing, WatchState
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.sold_store import SoldWatches, new_york_day
from trading_agent.state.store import Holding, StateStore

ACCOUNT = "DU1"
T0 = datetime(2026, 11, 17, 15, 45, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StateStore]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def _watch(**change: object) -> WatchState:
    base: dict[str, object] = {
        "symbol": "RUNE",
        "sold_on": date(2026, 11, 16),
        "sale_price": 225.0,
        "avg_cost": 205.0,
        "started_at": T0,
    }
    return WatchState(**{**base, **change})  # type: ignore[arg-type]


def _reading(store: StateStore, holdings: list[Holding], at: str) -> None:
    run = store.start_run()
    store.apply_reading(ACCOUNT, holdings, run_id=run)
    # The moment as the reading's own, so the New York day is the test's.
    with store.conn:
        store.conn.execute(
            "UPDATE positions_history SET captured_at = ? WHERE captured_at = "
            "(SELECT MAX(captured_at) FROM positions_history)",
            (at,),
        )


def test_a_reading_records_the_brokers_id(store: StateStore) -> None:
    run = store.start_run()
    store.apply_reading(
        ACCOUNT,
        [
            Holding(symbol="RUNE", quantity=0.5, average_cost=205, price=225.0, instrument_id=10079),
            Holding(symbol="WEBO", quantity=1, average_cost=120, price=128.0),
        ],
        run_id=run,
    )
    assert store.conn.execute(
        "SELECT symbol, instrument_id FROM positions_history ORDER BY symbol"
    ).fetchall() == [("RUNE", 10079), ("WEBO", None)]


def test_an_open_watch_is_saved_read_and_updated_in_place(store: StateStore) -> None:
    sold = SoldWatches(store)
    assert sold.open(ACCOUNT) == {}
    sold.save(ACCOUNT, ended=[], open_watches=[_watch()], refusals={})
    assert sold.open(ACCOUNT) == {"RUNE": _watch()}

    priced = _watch(
        instrument_id=10079,
        exchange="NASDAQ",
        history_on=date(2026, 11, 18),
        history_low=210.0,
        history_low_on=date(2026, 11, 17),
        quote_low=212.0,
        quote_low_at=T0,
        last_price=218.0,
        last_price_at=T0,
        signalled_low=210.0,
        unpriced_since=T0,
        split_ratio=2.0,
    )
    sold.save(ACCOUNT, ended=[], open_watches=[priced], refusals={})
    assert sold.open(ACCOUNT) == {"RUNE": priced}
    assert sold.open(ACCOUNT)["RUNE"].low == 112.5  # 225 / 2 on the current basis
    # The typed values stay as typed: the split is the ratio's.
    assert sold.open(ACCOUNT)["RUNE"].typed == Typed(sale_price=225.0, avg_cost=205.0)
    # Another account's watches are its own.
    assert sold.open("DU2") == {}


def test_an_ended_watch_leaves_the_open_ones_and_is_kept(store: StateStore) -> None:
    sold = SoldWatches(store)
    sold.save(ACCOUNT, ended=[], open_watches=[_watch(), _watch(symbol="WEBO")], refusals={})
    sold.save(ACCOUNT, ended=[("RUNE", "HELD_AGAIN")], open_watches=[], refusals={})
    assert set(sold.open(ACCOUNT)) == {"WEBO"}
    ended = sold.ended(ACCOUNT, {"RUNE", "NUKO"})
    assert list(ended) == ["RUNE"]
    (only,) = ended["RUNE"]
    assert (only.sold_on, only.sale_price, only.why) == (date(2026, 11, 16), 225.0, "HELD_AGAIN")
    assert isinstance(only, EndedWatch)


def test_ended_watches_come_newest_first(store: StateStore) -> None:
    sold = SoldWatches(store)
    sold.save(ACCOUNT, ended=[], open_watches=[_watch()], refusals={})
    sold.save(ACCOUNT, ended=[("RUNE", "HELD_AGAIN")], open_watches=[], refusals={})
    sold.save(
        ACCOUNT,
        ended=[],
        open_watches=[_watch(sold_on=date(2026, 12, 1), sale_price=231.0)],
        refusals={},
    )
    sold.save(ACCOUNT, ended=[("RUNE", "CLEARED")], open_watches=[], refusals={})
    assert [w.sale_price for w in sold.ended(ACCOUNT, {"RUNE"})["RUNE"]] == [231.0, 225.0]


def test_a_second_open_watch_of_a_symbol_is_refused_and_nothing_is_kept(
    store: StateStore,
) -> None:
    sold = SoldWatches(store)
    sold.save(ACCOUNT, ended=[], open_watches=[_watch()], refusals={})
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        sold.save(
            ACCOUNT,
            ended=[],
            open_watches=[_watch(symbol="WEBO"), _watch(sold_on=date(2026, 12, 1))],
            refusals={"NUKO": "never_held: 100"},
        )
    # The whole save rolled back: WEBO not opened, NUKO's refusal not kept.
    assert set(sold.open(ACCOUNT)) == {"RUNE"}
    assert sold.refused_since(ACCOUNT) == {}


def test_listings_say_when_a_stock_was_last_listed_and_at_what_price(
    store: StateStore,
) -> None:
    _reading(
        store,
        [Holding(symbol="RUNE", quantity=0.5, average_cost=205, price=226.0, instrument_id=7)],
        "2026-11-16T19:45:00+00:00",
    )
    # 00:45 UTC on the 17th is the evening of the 16th in New York.
    _reading(
        store,
        [Holding(symbol="RUNE", quantity=0.5, average_cost=205, price=None)],
        "2026-11-17T00:45:00+00:00",
    )
    sold = SoldWatches(store)
    assert sold.listings(ACCOUNT, {"RUNE", "NUKO"}) == {
        "RUNE": Listing(
            symbol="RUNE",
            last_listed_on=date(2026, 11, 16),
            last_price=226.0,
            instrument_id=7,
            # The broker's cost at the last reading: a typed price's cost (ADR 0027).
            avg_cost=205.0,
        )
    }


def test_a_new_york_day_is_the_sessions() -> None:
    assert new_york_day("2026-11-16T21:30:00+00:00") == date(2026, 11, 16)
    assert new_york_day("2026-11-17T04:59:00+00:00") == date(2026, 11, 16)
    assert new_york_day("2026-11-17T05:00:00+00:00") == date(2026, 11, 17)


def test_a_refusal_is_new_once_while_its_value_stays(store: StateStore) -> None:
    sold = SoldWatches(store)
    first = sold.save(
        ACCOUNT, ended=[], open_watches=[], refusals={"RUNE": "far_from_last: 22.5"}
    )
    assert first == ["RUNE"]
    since = sold.refused_since(ACCOUNT)["RUNE"]
    # The same value next cycle: nothing new to tell, the episode unchanged.
    assert sold.save(ACCOUNT, ended=[], open_watches=[], refusals={"RUNE": "far_from_last: 22.5"}) == []
    assert sold.refused_since(ACCOUNT)["RUNE"] == since
    # A different value is new again.
    assert sold.save(
        ACCOUNT, ended=[], open_watches=[], refusals={"RUNE": "far_from_last: 2250"}
    ) == ["RUNE"]
    # `Mine` unread: the refusals stay as they were.
    assert sold.save(ACCOUNT, ended=[], open_watches=[], refusals=None) == []
    assert set(sold.refused_since(ACCOUNT)) == {"RUNE"}
    # Put right: gone.
    assert sold.save(ACCOUNT, ended=[], open_watches=[], refusals={}) == []
    assert sold.refused_since(ACCOUNT) == {}


def test_a_watch_never_touches_a_held_stocks_peak_or_percent(store: StateStore) -> None:
    # N5: the watches' writes are their own tables.
    _reading(
        store,
        [Holding(symbol="WEBO", quantity=1, average_cost=120, price=128.0)],
        "2026-11-17T15:45:00+00:00",
    )
    before = store.peaks(ACCOUNT)
    SoldWatches(store).save(
        ACCOUNT,
        ended=[("RUNE", "CLEARED")],
        open_watches=[_watch(symbol="WEBO")],
        refusals={"WEBO": "still_held: 130"},
    )
    assert store.peaks(ACCOUNT) == before
