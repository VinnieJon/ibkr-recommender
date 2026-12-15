"""state.db version 7 (Iter 7 t04; data-model.md, ADR 0023): how many positions each run read."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.contract import contract_sql, normalised
from trading_agent.state import migrations
from trading_agent.state.migrations import apply_migrations, connect
from trading_agent.state.schema import SCHEMA_V7

CONTRACT = (
    Path(__file__).resolve().parents[1] / "docs" / "modules" / "dashboard" / "features" / "iter7-notifications" / "data-model.md"
)


def test_every_statement_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`state.db` version 7"))
    assert [s for stmt in SCHEMA_V7 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in SCHEMA_V7)


def test_a_version_6_file_moves_to_7_with_its_runs_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 6)
        assert apply_migrations(db) == 6
    conn = connect(db)
    try:
        with conn:
            conn.execute("INSERT INTO runs (started_at, status) VALUES ('2026-10-23T13:45:00Z', 'OK')")
    finally:
        conn.close()

    # Version 7 itself: a later version is its own test's (test_schema_post_sale.py).
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 7)
        assert apply_migrations(db) == 7

    conn = connect(db)
    try:
        # A run before version 7 has no count: the next reading passes over it (ADR 0023).
        assert conn.execute("SELECT status, positions_read FROM runs").fetchall() == [("OK", None)]
    finally:
        conn.close()


def test_a_count_is_never_negative(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute(
                "INSERT INTO runs (started_at, status, positions_read) VALUES ('t', 'OK', -1)"
            )
        with conn:
            conn.execute("INSERT INTO runs (started_at, status, positions_read) VALUES ('t', 'OK', 0)")
    finally:
        conn.close()
