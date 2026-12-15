"""Tests for schema migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from trading_agent.state import migrations
from trading_agent.state.migrations import (
    Chain,
    SchemaVersionError,
    apply_chain,
    apply_migrations,
    connect,
)
from trading_agent.state.schema import CURRENT_SCHEMA_VERSION

_EXPECTED_TABLES = {
    "schema_version",
    "runs",
    "positions_history",
    "hwm",
    "recommendations",
    "hwm_repairs",
    "trail_in_force",
    "trail_changes",
    "cycle_events",
    "run_tabs",
    "rules_in_force",  # version 6, Iter 5 (candidates)
    "rules_events",
}

# Every column state-schema-v2.md names, by table. The contract's checker, layer two.
_V2_COLUMNS = {
    "hwm": {
        "account_id",
        "symbol",
        "hwm_price",
        "hwm_set_at",
        "position_opened_at",
        "last_accepted_price",
        "last_accepted_at",
        "hwm_origin",
        "position_closed_at",  # version 3
    },
    "hwm_repairs": {
        "id",
        "repaired_at",
        "account_id",
        "symbol",
        "old_price",
        "new_price",
        "repaired_by",
    },
    "positions_history": {
        "captured_at",
        "account_id",
        "symbol",
        "quantity",
        "avg_cost",
        "last_price",
    },
}


def _tables(db_path: Path) -> set[str]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def test_fresh_db_reaches_current_version(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    version = apply_migrations(db)
    assert version == CURRENT_SCHEMA_VERSION == 9
    assert _EXPECTED_TABLES.issubset(_tables(db))


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    first = apply_migrations(db)
    second = apply_migrations(db)
    assert first == second == CURRENT_SCHEMA_VERSION
    conn = connect(db)
    try:
        count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
    finally:
        conn.close()
    assert count == CURRENT_SCHEMA_VERSION


def test_newer_db_raises(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (99, 'x')"
            )
    finally:
        conn.close()
    with pytest.raises(SchemaVersionError):
        apply_migrations(db)


def test_foreign_keys_enforced(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert enabled == 1
        with pytest.raises(sqlite3.IntegrityError):
            with conn:
                conn.execute(
                    "INSERT INTO recommendations "
                    "(issued_at, rec_type, symbol, payload_json, run_id) "
                    "VALUES ('t', 'CT_SIGNAL', 'RUNE', '{}', 12345)"
                )
    finally:
        conn.close()


def _columns(db_path: Path, table: str) -> set[str]:
    conn = connect(db_path)
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    finally:
        conn.close()
    return {r[1] for r in rows}


def _version_1_db(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database exactly as an Iter 1 agent left it."""
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 1)
        assert apply_migrations(db_path) == 1


def test_every_contract_column_exists(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    for table, expected in _V2_COLUMNS.items():
        missing = expected - _columns(db, table)
        assert not missing, f"{table}: {sorted(missing)}"


def test_version_1_migrates_without_data_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    _version_1_db(db, monkeypatch)
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at) "
                "VALUES ('DU0000000', 'XYZ', 123.45, '2026-07-12T15:00:00+00:00')"
            )
            conn.execute("INSERT INTO runs (started_at, status) VALUES ('t', 'OK')")
    finally:
        conn.close()

    assert apply_migrations(db) == CURRENT_SCHEMA_VERSION

    conn = connect(db)
    try:
        row = conn.execute(
            "SELECT hwm_price, hwm_set_at, hwm_origin, last_accepted_price, last_accepted_at "
            "FROM hwm WHERE account_id = 'DU0000000' AND symbol = 'XYZ'"
        ).fetchone()
        runs = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    finally:
        conn.close()
    # The peak and its time survive; an Iter 1 peak was observed; no last price is invented.
    assert row == (123.45, "2026-07-12T15:00:00+00:00", "OBSERVED", None, None)
    assert runs == 1


@pytest.mark.parametrize("older_agent", range(1, CURRENT_SCHEMA_VERSION))
def test_a_newer_database_is_refused_by_every_older_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older_agent: int
) -> None:
    # Forward only (ADR 0004): an agent that does not know a column must not open the database.
    db = tmp_path / "state.db"
    assert apply_migrations(db) == CURRENT_SCHEMA_VERSION
    monkeypatch.setattr(migrations, "CURRENT_SCHEMA_VERSION", older_agent)
    with pytest.raises(SchemaVersionError):
        apply_migrations(db)


def test_an_iter_1_peak_survives_the_upgrade_and_the_first_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Why version 3 exists: a pre-v2 peak has position_opened_at empty, and must not be taken for
    # a closed position when the first reading after the upgrade reports it held.
    from trading_agent.state.store import StateStore

    db = tmp_path / "state.db"
    _version_1_db(db, monkeypatch)
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at) "
                "VALUES ('DU0000000', 'XYZ', 123.45, 't')"
            )
    finally:
        conn.close()
    apply_migrations(db)
    with StateStore(db) as store:
        assert store.reconcile_holdings("DU0000000", {"XYZ"}) == []
        assert store.get_hwm("DU0000000", "XYZ") == 123.45


def test_a_failed_version_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    _version_1_db(db, monkeypatch)
    broken = (migrations.MIGRATIONS[2][0], "ALTER TABLE no_such_table ADD COLUMN x REAL")
    with monkeypatch.context() as m:
        m.setitem(migrations.MIGRATIONS, 2, broken)
        with pytest.raises(sqlite3.OperationalError):
            apply_migrations(db)
    # Still exactly version 1: the first statement's column was rolled back with the rest...
    assert "last_accepted_price" not in _columns(db, "hwm")
    conn = connect(db)
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 1
    finally:
        conn.close()
    # ...so the real migration still applies cleanly, instead of failing on a duplicate column.
    assert apply_migrations(db) == CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize(
    ("old_price", "new_price"),
    [(100.0, 100.0), (100.0, 120.0), (100.0, 0.0), (100.0, -1.0)],
)
def test_a_repair_row_can_only_lower(
    tmp_path: Path, old_price: float, new_price: float
) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute(
                "INSERT INTO hwm_repairs "
                "(repaired_at, account_id, symbol, old_price, new_price, repaired_by) "
                "VALUES ('t', 'DU0000000', 'XYZ', ?, ?, 'owner')",
                (old_price, new_price),
            )
        with conn:
            conn.execute(
                "INSERT INTO hwm_repairs "
                "(repaired_at, account_id, symbol, old_price, new_price, repaired_by) "
                "VALUES ('t', 'DU0000000', 'XYZ', 100.0, 50.0, 'owner')"
            )
    finally:
        conn.close()


def test_peak_origin_is_constrained(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at, hwm_origin) "
                "VALUES ('DU0000000', 'XYZ', 1.0, 't', 'GUESSED')"
            )
    finally:
        conn.close()


def test_a_version_already_applied_is_skipped_inside_the_transaction(tmp_path: Path) -> None:
    # What a second process sees after waiting for the first one's lock: the version row is
    # there, so it must not repeat ADD COLUMN.
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        migrations._apply_version(conn, 2, migrations.MIGRATIONS[2])
        count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
    finally:
        conn.close()
    assert count == CURRENT_SCHEMA_VERSION


def test_the_real_error_survives_a_transaction_sqlite_already_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Stands in for a full disk or an I/O error, after which SQLite rolls back by itself: an
    # unconditional ROLLBACK would then raise "no transaction is active" over the real error.
    db = tmp_path / "state.db"
    _version_1_db(db, monkeypatch)
    ended = ("ROLLBACK", "ALTER TABLE no_such_table ADD COLUMN x REAL")
    with monkeypatch.context() as m:
        m.setitem(migrations.MIGRATIONS, 2, ended)
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            apply_migrations(db)


@pytest.mark.parametrize(
    ("price", "at"),
    [(0.0, "t"), (-1.0, "t"), (10.0, None), (None, "t")],
)
def test_last_accepted_price_is_positive_and_timed(
    tmp_path: Path, price: float | None, at: str | None
) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at, "
                "last_accepted_price, last_accepted_at) VALUES ('DU0000000', 'XYZ', 1.0, 't', ?, ?)",
                (price, at),
            )
        with conn:
            conn.execute(
                "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at, "
                "last_accepted_price, last_accepted_at) VALUES ('DU0000000', 'XYZ', 1.0, 't', 1.0, 't')"
            )
    finally:
        conn.close()


def _indexes(db_path: Path) -> set[str]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def test_every_version_up_to_the_current_one_is_defined() -> None:
    assert set(migrations.MIGRATIONS) == set(range(1, CURRENT_SCHEMA_VERSION + 1))


def test_version_4_drops_the_congressional_table_and_its_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 3)
        assert apply_migrations(db) == 3
    assert "ct_signals" in _tables(db)
    assert {"idx_ct_symbol", "idx_ct_trade_date"} <= _indexes(db)

    assert apply_migrations(db) == CURRENT_SCHEMA_VERSION
    assert "ct_signals" not in _tables(db)
    assert not {"idx_ct_symbol", "idx_ct_trade_date"} & _indexes(db)

    # A second start is a no-op: no error on the missing table, no second version row.
    assert apply_migrations(db) == CURRENT_SCHEMA_VERSION
    conn = connect(db)
    try:
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY 1")]
    finally:
        conn.close()
    assert versions == list(range(1, CURRENT_SCHEMA_VERSION + 1))


# A second file's chain, as disclosures.db will have (ADR 0013). Synthetic: what is under test here
# is the runner, not that file's schema.
_OTHER = Chain(
    "other.db",
    {
        1: (
            "CREATE TABLE IF NOT EXISTS schema_version "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS things (id INTEGER PRIMARY KEY)",
        ),
    },
    1,
    marker="things",
)


def _stamp(db_path: Path, version: int) -> None:
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (?, 't')", (version,)
            )
    finally:
        conn.close()


def test_each_file_keeps_its_own_version(tmp_path: Path) -> None:
    state, other = tmp_path / "state.db", tmp_path / "other.db"
    assert apply_migrations(state) == CURRENT_SCHEMA_VERSION
    assert apply_chain(other, _OTHER) == 1
    assert "things" in _tables(other) and "hwm" not in _tables(other)
    assert "things" not in _tables(state)
    # Re-running either chain is a no-op, whatever the other file's version.
    assert apply_chain(other, _OTHER) == 1
    assert apply_migrations(state) == CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize("newer", ["state", "other"])
def test_a_newer_file_is_refused_by_its_own_chain_only(tmp_path: Path, newer: str) -> None:
    state, other = tmp_path / "state.db", tmp_path / "other.db"
    apply_migrations(state)
    apply_chain(other, _OTHER)

    if newer == "state":
        _stamp(state, CURRENT_SCHEMA_VERSION + 1)
        with pytest.raises(
            SchemaVersionError, match=rf"^state\.db .*> supported {CURRENT_SCHEMA_VERSION}\)$"
        ):
            apply_migrations(state)
        assert apply_chain(other, _OTHER) == 1
    else:
        _stamp(other, 2)
        with pytest.raises(SchemaVersionError, match=r"^other\.db .*db version 2 > supported 1"):
            apply_chain(other, _OTHER)
        assert apply_migrations(state) == CURRENT_SCHEMA_VERSION


def test_one_files_chain_is_refused_on_the_other_file(tmp_path: Path) -> None:
    # Two paths swapped in the settings: neither chain may touch the other's file. Without the
    # marker, the state chain would run its version 2 on other.db, and the other chain would call
    # state.db "newer".
    state, other = tmp_path / "state.db", tmp_path / "other.db"
    apply_migrations(state)
    apply_chain(other, _OTHER)
    with pytest.raises(SchemaVersionError, match=r"is not a state\.db: .* no hwm table"):
        apply_migrations(other)
    with pytest.raises(SchemaVersionError, match=r"is not a other\.db: .* no things table"):
        apply_chain(state, _OTHER)
    assert "hwm" not in _tables(other)
    assert "things" not in _tables(state)


def test_a_chain_without_every_version_up_to_its_current_one_is_refused() -> None:
    with pytest.raises(ValueError, match=r"version\(s\) \[2\]"):
        Chain("other.db", {1: (), 3: ()}, 3, marker="things")
    # Versions beyond current are an older agent, which applies only what it knows.
    assert Chain("other.db", {1: (), 2: ()}, 1, marker="things").current == 1
