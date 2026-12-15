"""state.db version 5 and disclosures.db version 2 (Iter 6 t03; data-model.md)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.contract import contract_sql, normalised
from trading_agent.state import migrations
from trading_agent.state.migrations import (
    BUSY_TIMEOUT_S,
    apply_disclosures_migrations,
    apply_migrations,
    connect,
)
from trading_agent.state.schema import DISCLOSURES_V2, SCHEMA_V5

CONTRACT = Path(__file__).resolve().parents[1] / "docs" / "modules" / "dashboard" / "features" / "iter6-dashboard" / "data-model.md"


@pytest.mark.parametrize(
    ("heading", "statements"),
    [("`state.db` version 5", SCHEMA_V5), ("`disclosures.db` version 2", DISCLOSURES_V2)],
)
def test_every_statement_matches_the_contract(heading: str, statements: tuple[str, ...]) -> None:
    expected = normalised(contract_sql(CONTRACT, heading))
    assert [s for stmt in statements for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in statements)


# ------------------------------------------------------------------ state.db, forward with its rows


def _state_at_4(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 4)
        assert apply_migrations(db) == 4
    conn = connect(db)
    try:
        _rows_at_4(conn)
    finally:
        conn.close()


def _rows_at_4(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("INSERT INTO runs (started_at, status) VALUES ('2026-10-16T13:45:00Z', 'OK')")
        conn.execute(
            "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, avg_cost,"
            " last_price) VALUES ('2026-10-16T13:45:02Z', 'DU1000001', 'NUKO', 10, 120, 131)"
        )
        conn.execute(
            "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at, last_accepted_price,"
            " last_accepted_at) VALUES ('DU1000001', 'NUKO', 140, 't', 131, 't')"
        )


def test_a_version_4_file_moves_to_5_with_its_rows_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    _state_at_4(db, monkeypatch)
    with monkeypatch.context() as m:  # this version's step alone; 6 has its own test (Iter 5)
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 5)
        assert apply_migrations(db) == 5
    conn = connect(db)
    try:
        assert conn.execute("SELECT symbol, last_price, price_as_of FROM positions_history").fetchall() == [
            ("NUKO", 131.0, None)
        ]
        assert conn.execute(
            "SELECT hwm_price, last_accepted_price, last_accepted_as_of FROM hwm"
        ).fetchall() == [(140.0, 131.0, None)]
        assert conn.execute("SELECT status FROM runs").fetchall() == [("OK",)]
    finally:
        conn.close()


@pytest.fixture
def state(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        with conn:
            conn.execute("INSERT INTO runs (id, started_at, status) VALUES (1, 't', 'RUNNING')")
        yield conn
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("pct", "source"),
    [(0.4, "DEFAULT"), (50.5, "MINE"), (0.12, "MINE"), (8.0, "SETTINGS"), (-1.0, "MINE")],
)
def test_a_percent_in_force_is_a_percent_from_a_known_place(
    state: sqlite3.Connection, pct: float, source: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(
            "INSERT INTO trail_in_force (account_id, symbol, pct, source, since)"
            " VALUES ('DU1', 'NUKO', ?, ?, 't')",
            (pct, source),
        )


@pytest.mark.parametrize("pct", [0.5, 50.0])
def test_the_settings_bounds_are_percents_in_force(state: sqlite3.Connection, pct: float) -> None:
    state.execute(
        "INSERT INTO trail_in_force (account_id, symbol, pct, source, since)"
        " VALUES ('DU1', 'NUKO', ?, 'MINE', 't')",
        (pct,),
    )


def test_a_refused_value_is_kept_once_per_symbol_held_or_not(state: sqlite3.Connection) -> None:
    insert = "INSERT INTO mine_refusals (account_id, symbol, value, since) VALUES ('DU1', ?, ?, 't')"
    state.execute(insert, ("NVDAA", "12"))  # a typo: no position, still kept
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(insert, ("NVDAA", "13"))


def test_a_change_must_change_something(state: sqlite3.Connection) -> None:
    insert = (
        "INSERT INTO trail_changes (changed_at, run_id, account_id, symbol, old_pct, old_source,"
        " new_pct, new_source, old_stop, new_stop) VALUES ('t', 1, 'DU1', 'NUKO', ?, ?, ?, ?, ?, ?)"
    )
    state.execute(insert, (8.0, "DEFAULT", 12.0, "MINE", 128.8, 123.2))
    state.execute(insert, (8.0, "MINE", 8.0, "DEFAULT", 128.8, 128.8))  # cleared: same percent
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(insert, (8.0, "MINE", 8.0, "MINE", 128.8, 128.8))
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(insert, (8.0, "MINE", 0.12, "MINE", 128.8, 139.8))  # a fraction, not 12%


def test_a_change_belongs_to_a_run(state: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(
            "INSERT INTO trail_changes (changed_at, run_id, account_id, symbol, old_pct,"
            " old_source, new_pct, new_source) VALUES ('t', 99, 'DU1', 'NUKO', 8, 'DEFAULT', 12, 'MINE')"
        )


def test_a_tab_not_written_says_why_and_a_tab_written_says_nothing(state: sqlite3.Connection) -> None:
    insert = "INSERT INTO run_tabs (run_id, tab, outcome, reason) VALUES (1, ?, ?, ?)"
    state.execute(insert, ("positions", "WRITTEN", None))
    state.execute(insert, ("calendar", "NOT_WRITTEN", "HTTP 503"))
    for row in (("log", "NOT_WRITTEN", None), ("congress", "WRITTEN", "why"), ("x", "SKIPPED", None)):
        with pytest.raises(sqlite3.IntegrityError):
            state.execute(insert, row)


def test_an_event_has_a_level_the_log_knows(state: sqlite3.Connection) -> None:
    insert = "INSERT INTO cycle_events (run_id, at, event, level, detail) VALUES (1, 't', 'e', ?, 'd')"
    state.execute(insert, ("warning",))
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(insert, ("WARN",))


def test_a_price_time_comes_only_with_a_price(state: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(
            "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at, last_accepted_as_of)"
            " VALUES ('DU1', 'NUKO', 140, 't', '2026-10-16T19:59:00Z')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        state.execute(
            "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, avg_cost,"
            " last_price, price_as_of) VALUES ('t', 'DU1', 'NUKO', 10, 120, NULL, '2026-10-16')"
        )


# ---------------------------------------------------------------- disclosures.db, and waiting


def test_a_version_1_file_moves_to_2_with_its_rows_and_keeps_its_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "disclosures.db"
    with monkeypatch.context() as m:
        m.setattr(migrations, "DISCLOSURES_SCHEMA_VERSION", 1)
        assert apply_disclosures_migrations(db) == 1
    conn = connect(db)
    try:
        with conn:
            conn.execute("INSERT INTO collections (started_at, status) VALUES ('t', 'RUNNING')")
    finally:
        conn.close()
    with monkeypatch.context() as m:
        m.setattr(migrations, "DISCLOSURES_SCHEMA_VERSION", 2)
        assert apply_disclosures_migrations(db) == 2
    conn = connect(db)
    try:
        assert conn.execute("SELECT status, alive_at FROM collections").fetchall() == [
            ("RUNNING", None)
        ]
        assert conn.execute("SELECT COUNT(*) FROM earnings_calendar").fetchone() == (0,)
        # The default journal: the rollback plan copies and backs up the file alone (data-model.md).
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    finally:
        conn.close()


def test_one_row_per_symbol_and_date_in_the_calendar(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    conn = connect(db)
    try:
        insert = "INSERT INTO earnings_calendar (symbol, report_date, read_on) VALUES (?, ?, 'r')"
        conn.execute(insert, ("NUKO", "2026-11-19"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("NUKO", "2026-11-19"))
    finally:
        conn.close()


def test_a_writer_waits_for_a_reader_rather_than_failing(tmp_path: Path) -> None:
    # The cycle may read while the collection commits: every connection waits for a lock, longer
    # than a read lasts, instead of failing at once (data-model.md § Readers and writers).
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    assert BUSY_TIMEOUT_S >= 30
    conn = connect(db)
    try:
        assert conn.execute("PRAGMA busy_timeout").fetchone() == (int(BUSY_TIMEOUT_S * 1000),)
    finally:
        conn.close()
