"""The store's Iter 6 part (t05): the price's own time, percents in force, refusals, events, tabs,
and the hourly cycle's read-only view of disclosures.db."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import pytest

from trading_agent.state import migrations
from trading_agent.state.disclosure_store import DisclosureStore, unreadable_reason
from trading_agent.state.migrations import apply_disclosures_migrations, apply_migrations
from trading_agent.state.store import Holding, StateStore, StopChange, TabOutcome
from trading_agent.trailing import InForce, MineRow, Outcome, Refusal, resolve

ACCOUNT = "DU1000001"
FRIDAY = datetime(2026, 10, 16, 19, 59, tzinfo=timezone.utc)
EIGHT = InForce(pct=8.0, source="DEFAULT")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StateStore]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def _one(store: StateStore, sql: str) -> list[tuple[object, ...]]:
    return store.conn.execute(sql).fetchall()


# ----------------------------------------------------------------------- the price's own time


def test_a_reading_keeps_the_brokers_time_for_each_price(store: StateStore) -> None:
    store.apply_reading(
        ACCOUNT,
        [
            Holding(symbol="NUKO", quantity=10, average_cost=120, price=131.0, price_as_of=FRIDAY),
            Holding(symbol="KO", quantity=5, average_cost=60, price=None, price_as_of=FRIDAY),
        ], run_id=store.start_run()
    )
    rows = dict(
        (s, a) for s, a in _one(store, "SELECT symbol, price_as_of FROM positions_history")
    )
    assert rows == {"NUKO": FRIDAY.isoformat(), "KO": None}  # no time without a price
    peak = store.peaks(ACCOUNT)["NUKO"]
    assert (peak.peak, peak.last_price, peak.last_as_of) == (131.0, 131.0, FRIDAY)


def test_a_price_without_the_brokers_time_leaves_none_behind(store: StateStore) -> None:
    store.apply_reading(ACCOUNT, [Holding(symbol="NUKO", quantity=1, average_cost=1, price=131.0,
                                          price_as_of=FRIDAY)], run_id=store.start_run())
    store.apply_reading(
        ACCOUNT,
        [Holding(symbol="NUKO", quantity=1, average_cost=1, price=132.0)],
        run_id=store.start_run(),
    )
    assert store.peaks(ACCOUNT)["NUKO"].last_as_of is None


def test_a_repair_that_lowers_the_last_price_drops_its_time(store: StateStore) -> None:
    store.apply_reading(ACCOUNT, [Holding(symbol="NUKO", quantity=1, average_cost=1, price=140.0,
                                          price_as_of=FRIDAY)], run_id=store.start_run())
    store.repair_hwm(ACCOUNT, "NUKO", 100.0, expected_old=140.0, repaired_by="operator")
    peak = store.peaks(ACCOUNT)["NUKO"]
    assert (peak.peak, peak.last_price, peak.last_as_of) == (100.0, 100.0, None)


def test_a_repair_above_the_last_price_keeps_its_time(store: StateStore) -> None:
    hold = [Holding(symbol="NUKO", quantity=1, average_cost=1, price=140.0, price_as_of=FRIDAY)]
    store.apply_reading(ACCOUNT, hold, run_id=store.start_run())
    store.apply_reading(ACCOUNT, [hold[0].model_copy(update={"price": 120.0})], run_id=store.start_run())
    store.repair_hwm(ACCOUNT, "NUKO", 130.0, expected_old=140.0, repaired_by="operator")
    peak = store.peaks(ACCOUNT)["NUKO"]
    assert (peak.peak, peak.last_price, peak.last_as_of) == (130.0, 120.0, FRIDAY)


# ------------------------------------------------------------------------ percents in force


def _cycle(
    store: StateStore, held: list[str], mine: list[MineRow] | None, default: float = 8.0
) -> tuple[int, Outcome, list[Refusal]]:
    """A cycle as t09 runs it: the reading first, then the percents."""
    run = store.start_run()
    store.apply_reading(
        ACCOUNT, [Holding(symbol=s, quantity=1, average_cost=1, price=None) for s in held], run_id=run
    )
    outcome = resolve(held, mine, store.percents_in_force(ACCOUNT), default)
    stops = {
        r.symbol: StopChange(old_stop=128.8, new_stop=123.2)
        for r in outcome.held
        if r.change is not None
    }
    return run, outcome, store.apply_percents(run, ACCOUNT, outcome, stops)


def test_percents_are_kept_with_the_time_they_came_into_force(store: StateStore) -> None:
    _cycle(store, ["NUKO", "KO"], [MineRow(symbol="NUKO", value=12)])
    assert store.percents_in_force(ACCOUNT) == {
        "NUKO": InForce(pct=12.0, source="MINE"),
        "KO": EIGHT,
    }
    since = dict(_one(store, "SELECT symbol, since FROM trail_in_force"))
    _cycle(store, ["NUKO", "KO"], [MineRow(symbol="NUKO", value=12)])
    assert dict(_one(store, "SELECT symbol, since FROM trail_in_force")) == since


def test_a_change_is_recorded_with_its_stops_and_its_run(store: StateStore) -> None:
    _cycle(store, ["NUKO"], [])
    run, _, _ = _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value=12)])
    assert _one(store, "SELECT run_id, symbol, old_pct, new_pct, old_stop, new_stop FROM trail_changes") == [
        (run, "NUKO", 8.0, 12.0, 128.8, 123.2)
    ]
    [change] = store.recent_trail_changes(10)
    assert (change.old, change.new) == (EIGHT, InForce(pct=12.0, source="MINE"))


def test_a_position_sold_loses_its_percent_and_a_rebuy_starts_on_the_default(
    store: StateStore,
) -> None:
    _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value=20)])
    # Sold: Mine's row is now for no holding. One empty reading keeps the percent (ADR 0023); the
    # next, confirming it, lets it go.
    _cycle(store, [], [MineRow(symbol="NUKO", value=20)])
    assert store.percents_in_force(ACCOUNT) == {"NUKO": InForce(pct=20.0, source="MINE")}
    _cycle(store, [], [MineRow(symbol="NUKO", value=20)])
    assert store.percents_in_force(ACCOUNT) == {}
    # Bought again on a cycle when Mine cannot be read: the old 20% is not inherited.
    _, outcome, _ = _cycle(store, ["NUKO"], None)
    assert outcome.held[0].in_force == EIGHT


# --------------------------------------------------------------------------------- refusals


def test_a_refusal_is_returned_once_while_it_stays_in_the_cell(store: StateStore) -> None:
    _, _, first = _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value="abc")])
    _, _, second = _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value="abc")])
    _, _, other = _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value="xyz")])
    assert [r.value for r in first] == ["abc"] and second == [] and [r.value for r in other] == ["xyz"]


def test_a_cleared_cell_forgets_its_refusal_so_a_later_one_is_recorded_again(
    store: StateStore,
) -> None:
    _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value="abc")])
    _cycle(store, ["NUKO"], [])
    assert _one(store, "SELECT COUNT(*) FROM mine_refusals") == [(0,)]
    _, _, again = _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value="abc")])
    assert [r.value for r in again] == ["abc"]


def test_two_values_for_one_symbol_not_held_are_one_refusal_with_both(store: StateStore) -> None:
    rows = [MineRow(symbol="XYZ", value=5), MineRow(symbol="xyz", value=7)]
    _, _, first = _cycle(store, ["NUKO"], rows)
    assert [(r.symbol, r.value) for r in first] == [("XYZ", "5, 7")]


def test_the_same_value_refused_for_another_reason_is_new_again(store: StateStore) -> None:
    rows = [MineRow(symbol="KO", value=60)]
    _, _, before = _cycle(store, ["NUKO"], rows)  # not held yet
    _, _, after = _cycle(store, ["NUKO", "KO"], rows)  # bought: 60 is now above the bound
    assert [r.reason for r in before] == ["not_held"]
    assert [r.reason for r in after] == ["above_maximum"]


def test_a_refusal_for_a_symbol_not_held_is_kept_once_too(store: StateStore) -> None:
    rows = [MineRow(symbol="nvdaa", value=12)]  # a typo
    _, _, first = _cycle(store, ["NUKO"], rows)
    _, _, second = _cycle(store, ["NUKO"], rows)
    assert [(r.symbol, r.reason) for r in first] == [("nvdaa", "not_held")] and second == []


def test_when_mine_is_not_read_the_kept_refusals_stay_and_none_is_new(store: StateStore) -> None:
    _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value="abc")])
    _, _, unread = _cycle(store, ["NUKO"], None)
    assert unread == []
    assert _one(store, "SELECT symbol, value FROM mine_refusals") == [("NUKO", "not_a_number: abc")]


# --------------------------------------------------------------------- events, runs and tabs


def test_an_event_is_recorded_for_the_log_tab(store: StateStore) -> None:
    run = store.start_run()
    store.record_event(run, "mine_unread", "warning", "the Mine tab is missing", symbol=None)
    [event] = store.recent_events(10)
    assert (event.run_id, event.event, event.level, event.detail) == (
        run,
        "mine_unread",
        "warning",
        "the Mine tab is missing",
    )
    with pytest.raises(ValueError):
        store.record_event(run, "made_up", "info", "x")  # type: ignore[arg-type]


def test_a_partial_run_names_the_tab_it_did_not_write(store: StateStore) -> None:
    run = store.start_run()
    store.finish_run(
        run,
        "PARTIAL",
        tabs=[
            TabOutcome(tab="positions", written=True),
            TabOutcome(tab="calendar", written=False, reason="HTTP 503"),
        ],
    )
    [record] = store.recent_runs(5)
    assert (record.status, record.not_written) == ("PARTIAL", (("calendar", "HTTP 503"),))


def test_a_run_from_before_the_congress_tab_was_retired_still_reads(store: StateStore) -> None:
    # ADR 0019: `congress` is no Tab any more, so no new run records it — but the rows runs wrote
    # before stay, and the Log tab still words them, as text.
    run = store.start_run()
    store.finish_run(
        run, "PARTIAL", tabs=[TabOutcome(tab="positions", written=False, reason="HTTP 503")]
    )
    store.conn.execute(
        "INSERT INTO run_tabs (run_id, tab, outcome, reason) VALUES "
        "(?, 'congress', 'NOT_WRITTEN', 'no tab id in the settings: sheets.congress_tab_id')",
        (run,),
    )
    store.conn.commit()
    [record] = store.recent_runs(5)
    assert record.not_written == (
        ("congress", "no tab id in the settings: sheets.congress_tab_id"),
        ("positions", "HTTP 503"),
    )
    with pytest.raises(ValueError):
        TabOutcome(tab="congress", written=True)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("status", "tabs"),
    [
        ("PARTIAL", [TabOutcome(tab="positions", written=True)]),
        ("OK", [TabOutcome(tab="log", written=False, reason="timeout")]),
        ("FAILED", [TabOutcome(tab="log", written=True)]),
        ("RUNNING", []),
    ],
)
def test_a_run_ends_only_in_a_status_its_tabs_agree_with(
    store: StateStore, status: str, tabs: list[TabOutcome]
) -> None:
    run = store.start_run()
    with pytest.raises(ValueError):
        store.finish_run(run, status, tabs=tabs)  # type: ignore[arg-type]


def test_a_tab_written_says_nothing_and_a_tab_not_written_says_why() -> None:
    with pytest.raises(ValueError):
        TabOutcome(tab="log", written=False)
    with pytest.raises(ValueError):
        TabOutcome(tab="log", written=True, reason="x")


def test_repairs_are_read_newest_first(store: StateStore) -> None:
    store.apply_reading(
        ACCOUNT,
        [Holding(symbol="NUKO", quantity=1, average_cost=1, price=140.0)],
        run_id=store.start_run(),
    )
    store.repair_hwm(ACCOUNT, "NUKO", 100.0, expected_old=140.0, repaired_by="operator")
    [repair] = store.recent_repairs(5)
    assert (repair.symbol, repair.old_price, repair.new_price) == ("NUKO", 140.0, 100.0)


# ------------------------------------------------------ disclosures.db, as the cycle sees it


def test_a_missing_or_unmigrated_disclosures_file_is_said_so_not_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "disclosures.db"
    assert "nothing has been collected" in (unreadable_reason(db) or "")
    assert not db.exists()
    with monkeypatch.context() as m:
        m.setattr(migrations, "DISCLOSURES_SCHEMA_VERSION", 1)
        apply_disclosures_migrations(db)
    assert "next collection migrates it" in (unreadable_reason(db) or "")
    apply_disclosures_migrations(db)
    assert unreadable_reason(db) is None


def test_the_cycles_view_of_disclosures_cannot_write(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db, read_only=True) as ds, pytest.raises(sqlite3.OperationalError):
        ds.conn.execute("INSERT INTO collections (started_at, status) VALUES ('t', 'RUNNING')")


def test_the_cycle_reads_while_the_collection_holds_its_write_lock(tmp_path: Path) -> None:
    # IMMEDIATE takes the write lock without stopping readers; they see the last commit. A write
    # larger than SQLite's page cache takes the exclusive lock early and readers then wait, up to
    # the busy timeout: the cycle leaves those tabs as they were (data-model.md, t09).
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as writer, DisclosureStore(db, read_only=True) as reader:
        with writer.transaction():
            writer.conn.execute("INSERT INTO collections (started_at, status) VALUES ('t', 'RUNNING')")
            assert reader.conn.execute("SELECT COUNT(*) FROM collections").fetchone() == (0,)
        assert reader.conn.execute("SELECT COUNT(*) FROM collections").fetchone() == (1,)


def test_a_change_without_its_stops_is_refused_not_recorded_blank(store: StateStore) -> None:
    _cycle(store, ["NUKO"], [])
    run = store.start_run()
    outcome = resolve(["NUKO"], [MineRow(symbol="NUKO", value=12)], store.percents_in_force(ACCOUNT), 8.0)
    with pytest.raises(ValueError, match="no stops"):
        store.apply_percents(run, ACCOUNT, outcome, {})
    assert store.percents_in_force(ACCOUNT) == {"NUKO": EIGHT}  # nothing of it kept


def test_a_change_is_judged_against_the_store_not_the_callers_snapshot(store: StateStore) -> None:
    _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value=12)])
    run = store.start_run()
    # Resolved against an empty snapshot, the outcome claims no change; the store knows better.
    outcome = resolve(["NUKO"], [MineRow(symbol="NUKO", value=15)], {}, 8.0)
    store.apply_percents(run, ACCOUNT, outcome, {"NUKO": StopChange(old_stop=123.2, new_stop=119.0)})
    assert _one(store, "SELECT old_pct, new_pct FROM trail_changes ORDER BY id DESC LIMIT 1") == [
        (12.0, 15.0)
    ]


def test_a_reading_and_its_percents_survive_a_publishing_that_failed(store: StateStore) -> None:
    # sad.md §6: PARTIAL — the reading and the percents stored, a tab not written.
    run, _, _ = _cycle(store, ["NUKO"], [MineRow(symbol="NUKO", value=12)])
    store.finish_run(
        run,
        "PARTIAL",
        tabs=[
            TabOutcome(tab="positions", written=False, reason="HTTP 503"),
            TabOutcome(tab="log", written=True),
        ],
    )
    assert _one(store, "SELECT COUNT(*) FROM positions_history") == [(1,)]
    assert store.percents_in_force(ACCOUNT) == {"NUKO": InForce(pct=12.0, source="MINE")}
    assert store.recent_runs(1)[0].status == "PARTIAL"


def test_a_tab_is_recorded_once_per_run_and_the_run_still_ends(store: StateStore) -> None:
    run = store.start_run()
    with pytest.raises(ValueError, match="once per run"):
        store.finish_run(run, "OK", tabs=[TabOutcome(tab="log", written=True)] * 2)
    store.finish_run(run, "OK", tabs=[TabOutcome(tab="log", written=True)])
    assert store.recent_runs(1)[0].status == "OK"


def test_a_price_time_is_kept_in_utc_and_must_say_its_zone(store: StateStore) -> None:
    from datetime import timedelta

    new_york = timezone(timedelta(hours=-4))
    as_of = datetime(2026, 10, 16, 15, 59, tzinfo=new_york)
    store.apply_reading(
        ACCOUNT,
        [Holding(symbol="NUKO", quantity=1, average_cost=1, price=131.0, price_as_of=as_of)],
        run_id=store.start_run(),
    )
    assert _one(store, "SELECT price_as_of FROM positions_history") == [("2026-10-16T19:59:00+00:00",)]
    with pytest.raises(ValueError, match="time zone"):
        store.offer_price(ACCOUNT, "NUKO", 132.0, previous_price=131.0, as_of=datetime(2026, 10, 16))


def test_a_file_that_is_not_a_database_or_not_this_one_is_said_so(tmp_path: Path) -> None:
    garbage = tmp_path / "disclosures.db"
    garbage.write_bytes(b"not a database at all" * 100)
    assert "could not be read" in (unreadable_reason(garbage) or "")
    state = tmp_path / "state.db"
    apply_migrations(state)  # version 5, past what the cycle needs — but not a disclosures file
    assert "not a disclosures file" in (unreadable_reason(state) or "")


def test_recent_collections_carry_their_failed_checks_only(tmp_path: Path) -> None:
    from trading_agent.state.disclosure_store import Check

    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as ds:
        first = ds.start_collection()
        ds.record_check(first, Check(source="broker", outcome="FAILED", reason="timeout"))
        ds.record_check(first, Check(source="sec", outcome="OK", new_items=3))
        ds.record_check(first, Check(source="prices", outcome="OFF", reason="no key"))
        ds.finish_collection(first, "FAILED")
        second = ds.start_collection()
        newest, older = ds.recent_collections(10)
    assert (newest.id, newest.status, newest.finished_at, newest.failed) == (second, "RUNNING", None, ())
    assert newest.alive_at is not None
    assert (older.status, older.failed) == ("FAILED", (("broker", "timeout"),))
    with DisclosureStore(db, read_only=True) as reader:
        assert [c.id for c in reader.recent_collections(1)] == [second]


def test_recent_runs_count_the_tabs_each_wrote(store: StateStore) -> None:
    before = store.start_run()
    store.finish_run(before, "OK")  # a run from before the dashboard: no tab
    run = store.start_run()
    store.finish_run(run, "OK", tabs=[TabOutcome(tab="positions", written=True),
                                      TabOutcome(tab="log", written=True)])
    newest, older = store.recent_runs(2)
    assert (newest.tabs_written, older.tabs_written) == (2, 0)
