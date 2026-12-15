"""state.db version 8 and notifications.db version 4 (post-sale watch t01; data-model.md, ADR 0024):
the contract's statements, the rows they refuse, and files of the previous versions carried over
with their rows intact. Synthetic values only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.contract import contract_sql, normalised
from trading_agent.state import migrations
from trading_agent.state.migrations import (
    apply_migrations,
    apply_notifications_migrations,
    connect,
)
from trading_agent.state.schema import NOTIFICATIONS_V4, SCHEMA_V8

CONTRACT = (
    Path(__file__).resolve().parents[1] / "docs" / "modules" / "stops" / "features" / "post-sale-watch" / "data-model.md"
)


# ------------------------------------------------------------------------ the contract
def test_state_version_8_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`state.db` version 8"))
    assert [s for stmt in SCHEMA_V8 for s in normalised(stmt)] == expected
    # One statement per entry: the runner executes them one by one.
    assert all(len(normalised(stmt)) == 1 for stmt in SCHEMA_V8)


def test_notifications_version_4_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`notifications.db` version 4"))
    assert [s for stmt in NOTIFICATIONS_V4 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in NOTIFICATIONS_V4)


# ------------------------------------------------------------------------ state.db version 8
def test_a_version_7_file_moves_to_8_with_its_readings_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 7)
        assert apply_migrations(db) == 7
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, "
                "avg_cost, last_price) VALUES ('2026-11-16T18:45:00Z', 'DU1', 'RUNE', 0.5, 205, 225)"
            )
    finally:
        conn.close()

    # The current version, which carries version 8's tables (version 9 rebuilds sold_watches).
    assert apply_migrations(db) == migrations.CURRENT_SCHEMA_VERSION

    conn = connect(db)
    try:
        # A reading before version 8 has no broker id: a quote of it is asked for by a history.
        assert conn.execute(
            "SELECT symbol, last_price, instrument_id FROM positions_history"
        ).fetchall() == [("RUNE", 225.0, None)]
        assert conn.execute("SELECT COUNT(*) FROM sold_watches").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM sold_refusals").fetchone() == (0,)
    finally:
        conn.close()


@pytest.fixture
def state(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        yield conn
    finally:
        conn.close()


WATCH: dict[str, Any] = {
    "account_id": "DU1",
    "symbol": "RUNE",
    "sold_on": "2026-11-16",
    "sale_price": 225.0,
    "avg_cost": 205.0,
    "started_at": "2026-11-17T15:45:00Z",
}


def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    with conn:
        conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))


REFUSED_WATCHES: list[tuple[dict[str, Any], str]] = [
    ({"sale_price": 0}, "a sale at no price"),
    ({"avg_cost": -1}, "a negative cost"),
    ({"split_ratio": 0}, "a split ratio of nothing"),
    ({"history_low": 0}, "a session low of nothing"),
    ({"quote_low": -2}, "a negative quote low"),
    ({"last_price": 0}, "a last price of nothing"),
    ({"ended_at": "t"}, "ended, no reason"),
    ({"ended_why": "CLEARED"}, "a reason, not ended"),
    ({"ended_at": "t", "ended_why": "SOLD"}, "a reason the contract does not name"),
]


@pytest.mark.parametrize(("change", "case"), REFUSED_WATCHES, ids=[r[1] for r in REFUSED_WATCHES])
def test_a_watch_the_schema_refuses(
    state: sqlite3.Connection, change: dict[str, Any], case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(state, "sold_watches", {**WATCH, **change})


def test_a_new_watch_starts_unsplit_and_open(state: sqlite3.Connection) -> None:
    _insert(state, "sold_watches", WATCH)
    assert state.execute(
        "SELECT split_ratio, ended_at, ended_why, signalled_low FROM sold_watches"
    ).fetchone() == (1.0, None, None, None)


def test_one_open_watch_a_symbol_and_the_ended_ones_kept(state: sqlite3.Connection) -> None:
    _insert(state, "sold_watches", {**WATCH, "ended_at": "t", "ended_why": "HELD_AGAIN"})
    _insert(state, "sold_watches", {**WATCH, "sold_on": "2026-12-01", "sale_price": 231.0})
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "sold_watches", {**WATCH, "sold_on": "2026-12-02"})
    # The same symbol in another account is another watch.
    _insert(state, "sold_watches", {**WATCH, "account_id": "DU2"})


def test_one_refusal_a_symbol(state: sqlite3.Connection) -> None:
    row = {"account_id": "DU1", "symbol": "RUNE", "value": "not_a_number: abc", "since": "t"}
    _insert(state, "sold_refusals", row)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "sold_refusals", {**row, "value": "still_held: 225"})


# ------------------------------------------------------------------------ notifications.db v4
def _version_3_file(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(migrations, "NOTIFICATIONS_SCHEMA_VERSION", 3)
        assert apply_notifications_migrations(db) == 3
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO messages (id, process, kind, happened_at, queued_at, text, carries, "
                "once_key, delivered_at, attempts) VALUES (7, 'cycle', 'FLAG', 'h', 'q', 'RUNE stop', "
                "'{\"RUNE\": \"STOP TRIGGERED\"}', NULL, 'd', 1)"
            )
            conn.execute(
                "INSERT INTO messages (id, process, kind, happened_at, queued_at, text, once_key, "
                "attempts, last_error, set_aside_at, set_aside_why) VALUES (9, 'cycle', "
                "'MINE_REFUSED', 'h', 'q', 'refused', 'MINE RUNE x', 3, 'refused for good', 's', "
                "'by hand')"
            )
            conn.execute(
                "INSERT INTO flags_delivered (account_id, symbol, flag, delivered_at, message_id, "
                "watch_told_on) VALUES ('DU1', 'RUNE', 'STOP TRIGGERED', 'd', 7, '2026-11-16')"
            )
    finally:
        conn.close()


def test_a_version_3_file_moves_to_4_with_every_row_and_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "notifications.db"
    _version_3_file(db, monkeypatch)

    assert apply_notifications_migrations(db) == migrations.NOTIFICATIONS_SCHEMA_VERSION == 4

    conn = connect(db)
    try:
        assert conn.execute(
            "SELECT id, kind, carries, once_key, delivered_at, attempts, last_error, "
            "set_aside_at, set_aside_why FROM messages ORDER BY id"
        ).fetchall() == [
            (7, "FLAG", '{"RUNE": "STOP TRIGGERED"}', None, "d", 1, None, None, None),
            (9, "MINE_REFUSED", None, "MINE RUNE x", None, 3, "refused for good", "s", "by hand"),
        ]
        assert conn.execute("SELECT * FROM flags_delivered").fetchall() == [
            ("DU1", "RUNE", "STOP TRIGGERED", "d", 7, "2026-11-16")
        ]
        # The copies took the tables' names: nothing is left under the version-4 names.
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert "messages_v4" not in names and "flags_delivered_v4" not in names
        assert "messages_waiting" in names
        # The rebuilt child still points at the rebuilt parent.
        assert conn.execute("PRAGMA foreign_key_list(flags_delivered)").fetchone()[2] == "messages"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), conn:
            conn.execute(
                "INSERT INTO flags_delivered (account_id, symbol, flag, delivered_at, message_id) "
                "VALUES ('DU1', 'WEBO', 'OK', 'd', 99)"
            )
    finally:
        conn.close()


@pytest.fixture
def notes(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = tmp_path / "notifications.db"
    apply_notifications_migrations(db)
    conn = connect(db)
    try:
        yield conn
    finally:
        conn.close()


MESSAGE: dict[str, Any] = {
    "process": "cycle",
    "kind": "REENTRY",
    "happened_at": "2026-11-20T15:45:00Z",
    "queued_at": "2026-11-20T15:45:10Z",
    "text": "RUNE: up 8% from its low",
}


@pytest.mark.parametrize("kind", ["REENTRY", "SOLD_WATCH"])
def test_the_two_new_kinds_are_accepted(notes: sqlite3.Connection, kind: str) -> None:
    _insert(notes, "messages", {**MESSAGE, "kind": kind})


def test_every_earlier_kind_is_still_accepted(notes: sqlite3.Connection) -> None:
    kinds = (
        "FLAG", "HOLDINGS", "PRICE_REFUSED", "MINE_REFUSED", "TRAIL_CHANGED", "EARNINGS",
        "RUN_FAILED", "RUN_BACK", "SELECTION", "DAY_SUMMARY",
    )  # fmt: skip
    for kind in kinds:
        _insert(notes, "messages", {**MESSAGE, "kind": kind})
    assert notes.execute("SELECT COUNT(DISTINCT kind) FROM messages").fetchone() == (len(kinds),)


REFUSED_MESSAGES: list[tuple[dict[str, Any], str]] = [
    ({"kind": "BUY"}, "a kind the contract does not name"),
    ({"carries": "{}"}, "a signal carrying Flags"),
    ({"text": ""}, "no text"),
    ({"set_aside_at": "s"}, "set aside, no reason"),
    ({"set_aside_at": "s", "set_aside_why": "x", "delivered_at": "d"}, "set aside once delivered"),
]


@pytest.mark.parametrize(
    ("change", "case"), REFUSED_MESSAGES, ids=[r[1] for r in REFUSED_MESSAGES]
)
def test_version_4_keeps_every_check(
    notes: sqlite3.Connection, change: dict[str, Any], case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(notes, "messages", {**MESSAGE, **change})


def test_a_once_key_is_still_unique(notes: sqlite3.Connection) -> None:
    _insert(notes, "messages", {**MESSAGE, "once_key": "REENTRY RUNE 2026-11-16 210.00"})
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(notes, "messages", {**MESSAGE, "once_key": "REENTRY RUNE 2026-11-16 210.00"})
