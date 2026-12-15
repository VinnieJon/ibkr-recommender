"""notifications.db version 1 (Iter 7 t03; ADR 0022): the contract's statements, the rows they
refuse, and the file kept apart from the other three.

The contract is ``docs/modules/dashboard/features/iter7-notifications/data-model.md``. Migrations run forward only
(ADR 0004), so a shape that drifts from what was reviewed cannot be rolled back afterwards.
Synthetic values only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.contract import contract_sql, normalised
from trading_agent.state import migrations
from trading_agent.state.migrations import (
    SchemaVersionError,
    apply_candidates_migrations,
    apply_disclosures_migrations,
    apply_migrations,
    apply_notifications_migrations,
    connect,
)
from trading_agent.state.schema import (
    NOTIFICATIONS_SCHEMA_VERSION,
    NOTIFICATIONS_V1,
    NOTIFICATIONS_V2,
    NOTIFICATIONS_V3,
)

CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "modules"
    / "dashboard"
    / "features"
    / "iter7-notifications"
    / "data-model.md"
)

TABLES = {"schema_version", "messages", "flags_delivered", "processes"}


# ------------------------------------------------------------------------ the contract
def test_every_statement_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`notifications.db` version 1"))
    assert [s for stmt in NOTIFICATIONS_V1 for s in normalised(stmt)] == expected
    # One statement per entry: the runner executes them one by one.
    assert all(len(normalised(stmt)) == 1 for stmt in NOTIFICATIONS_V1)


def test_version_2_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`notifications.db` version 2"))
    assert [s for stmt in NOTIFICATIONS_V2 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in NOTIFICATIONS_V2)


def test_version_3_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`notifications.db` version 3"))
    assert [s for stmt in NOTIFICATIONS_V3 for s in normalised(stmt)] == expected
    assert all(len(normalised(stmt)) == 1 for stmt in NOTIFICATIONS_V3)


def test_a_version_2_file_moves_to_3_and_a_failing_streak_tells_its_next_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No version-2 streak was ever released; one met here keeps its start and count and takes an
    # empty set of classes told, so its next failure is told (AC-07, the owner, 2026-10-26).
    db = tmp_path / "notifications.db"
    conn = connect(db)
    try:
        migrations._apply_version(conn, 1, NOTIFICATIONS_V1)
        migrations._apply_version(conn, 2, NOTIFICATIONS_V2)
        with conn:
            conn.execute(
                "INSERT INTO processes (process, failing_since, failed_runs, check_uuid) "
                "VALUES ('cycle', '2026-10-26T14:45:00.000000+00:00', 2, 'u')"
            )
            conn.execute("INSERT INTO processes (process, deadline) VALUES ('collection', 'd')")
    finally:
        conn.close()
    # Version 3 itself: version 4 is the post-sale watch's test.
    monkeypatch.setattr(migrations, "NOTIFICATIONS_SCHEMA_VERSION", 3)
    assert apply_notifications_migrations(db) == 3
    conn = connect(db)
    try:
        rows = conn.execute(
            "SELECT process, failing_since, failed_runs, failing_kinds, check_uuid, deadline "
            "FROM processes ORDER BY process"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [
        ("collection", None, 0, None, None, "d"),
        ("cycle", "2026-10-26T14:45:00.000000+00:00", 2, "[]", "u", None),
    ]


def test_a_version_1_file_moves_to_2_keeping_its_messages(tmp_path: Path) -> None:
    # Version 1 is merged: a file made by it — with a message waiting — gains the two columns empty.
    db = tmp_path / "notifications.db"
    conn = connect(db)
    try:
        migrations._apply_version(conn, 1, NOTIFICATIONS_V1)
        _insert(conn, "messages", GOOD["messages"])
    finally:
        conn.close()
    assert apply_notifications_migrations(db) == NOTIFICATIONS_SCHEMA_VERSION
    conn = connect(db)
    try:
        row = conn.execute("SELECT text, set_aside_at, set_aside_why FROM messages").fetchone()
    finally:
        conn.close()
    assert row == (GOOD["messages"]["text"], None, None)


# ----------------------------------------------------------------------- the file itself
def _names(db: Path, kind: str) -> set[str]:
    conn = connect(db)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (kind,)
        ).fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def _dump(db: Path) -> list[tuple[str, ...]]:
    conn = connect(db)
    try:
        rows = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        versions = conn.execute("SELECT version FROM schema_version").fetchall()
    finally:
        conn.close()
    return [*rows, *(("version", str(v[0]), "") for v in versions)]


def test_a_fresh_file_is_created_at_its_version_with_every_table(tmp_path: Path) -> None:
    # Created on first need: the directory too, as the first run on a host would find it.
    db = tmp_path / "data" / "notifications.db"
    assert apply_notifications_migrations(db) == NOTIFICATIONS_SCHEMA_VERSION == 4
    assert _names(db, "table") == TABLES
    assert _names(db, "index") == {"messages_waiting"}


def test_the_waiting_index_covers_only_what_waits(tmp_path: Path) -> None:
    db = tmp_path / "notifications.db"
    apply_notifications_migrations(db)
    conn = connect(db)
    try:
        (sql,) = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'messages_waiting'"
        ).fetchone()
        plan = " ".join(
            str(r[-1])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM messages WHERE delivered_at IS NULL ORDER BY id"
            )
        )
    finally:
        conn.close()
    assert "WHERE delivered_at IS NULL" in sql
    assert "messages_waiting" in plan


def test_applying_twice_changes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "notifications.db"
    apply_notifications_migrations(db)
    before = _dump(db)
    assert apply_notifications_migrations(db) == NOTIFICATIONS_SCHEMA_VERSION
    assert _dump(db) == before


def test_every_version_up_to_the_current_one_is_defined() -> None:
    assert set(migrations.NOTIFICATIONS_MIGRATIONS) == set(
        range(1, NOTIFICATIONS_SCHEMA_VERSION + 1)
    )


def test_the_four_files_are_never_confused(tmp_path: Path) -> None:
    # A path swapped in the settings is refused, every way round (ADR 0013's markers).
    state, disclosures, candidates, notifications = (
        tmp_path / f"{n}.db" for n in ("s", "d", "c", "n")
    )
    apply_migrations(state)
    apply_disclosures_migrations(disclosures)
    apply_candidates_migrations(candidates)
    apply_notifications_migrations(notifications)
    for other in (state, disclosures, candidates):
        with pytest.raises(SchemaVersionError, match=r"is not a notifications\.db"):
            apply_notifications_migrations(other)
    with pytest.raises(SchemaVersionError, match=r"is not a state\.db"):
        apply_migrations(notifications)
    with pytest.raises(SchemaVersionError, match=r"is not a disclosures\.db"):
        apply_disclosures_migrations(notifications)
    with pytest.raises(SchemaVersionError, match=r"is not a candidates\.db"):
        apply_candidates_migrations(notifications)


def test_a_newer_file_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "notifications.db"
    apply_notifications_migrations(db)
    conn = connect(db)
    try:
        with conn:
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (5, 't')")
    finally:
        conn.close()
    with pytest.raises(SchemaVersionError, match=r"^notifications\.db .*5 > supported 4"):
        apply_notifications_migrations(db)


# ---------------------------------------------------------------- what the schema refuses
def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with conn:
        conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))


# One row each table accepts; every case below changes it in one way only.
GOOD: dict[str, dict[str, Any]] = {
    "messages": {
        "process": "cycle",
        "kind": "FLAG",
        "happened_at": "2026-10-26T18:45:00+00:00",
        "queued_at": "2026-10-26T18:46:00+00:00",
        "text": "STOP NUKO 118.20 <= 119.10",
        "carries": '{"NUKO": "STOP TRIGGERED"}',
    },
    "flags_delivered": {
        "account_id": "DU0000000",
        "symbol": "AMD",
        "flag": "WATCH",
        "delivered_at": "2026-10-26T18:46:01+00:00",
        "message_id": 1,
        "watch_told_on": "2026-10-26",
    },
    "processes": {"process": "collection"},
}


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """A version-1 file with one message, one Flag delivered and the cycle's standing."""
    db = tmp_path / "notifications.db"
    apply_notifications_migrations(db)
    c = connect(db)
    _insert(c, "messages", {**GOOD["messages"], "id": 1, "once_key": "EARNINGS NUKO 2026-11-19"})
    _insert(c, "flags_delivered", {**GOOD["flags_delivered"], "symbol": "NUKO"})
    _insert(c, "processes", {"process": "cycle"})
    yield c
    c.close()


FK = "FOREIGN KEY constraint failed"
CHECK = "CHECK constraint failed"
UNIQUE = "UNIQUE constraint failed"
REFUSED: list[tuple[str, dict[str, Any], str, str]] = [
    ("messages", {"process": "backup"}, CHECK, "a process that sends nothing"),
    ("messages", {"kind": "NEWS"}, CHECK, "a kind of message the PRD does not name"),
    ("messages", {"text": ""}, CHECK, "an empty message"),
    ("messages", {"text": "x" * 4097}, CHECK, "a message longer than the chat takes"),
    ("messages", {"text": None}, "NOT NULL", "a message without its text"),
    ("messages", {"happened_at": None}, "NOT NULL", "a message without the time of its change"),
    ("messages", {"attempts": -1}, CHECK, "a negative count of attempts"),
    ("messages", {"carries": "{not json"}, CHECK, "carries that are not JSON"),
    (
        "messages",
        {"kind": "RUN_FAILED", "process": "collection"},
        CHECK,
        "a run's failure carrying a Flag",
    ),
    ("messages", {"kind": "EARNINGS"}, CHECK, "earnings carrying a Flag"),
    ("messages", {"once_key": "EARNINGS NUKO 2026-11-19"}, UNIQUE, "a once-only message twice"),
    (
        "messages",
        {"delivered_at": "t", "set_aside_at": "t", "set_aside_why": "by hand"},
        CHECK,
        "a delivered message set aside",
    ),
    ("messages", {"set_aside_at": "t"}, CHECK, "set aside without why"),
    ("messages", {"set_aside_why": "by hand"}, CHECK, "a why with no time set aside"),
    ("messages", {"set_aside_at": "t", "set_aside_why": ""}, CHECK, "set aside for no reason"),
    ("flags_delivered", {"flag": "SELL"}, CHECK, "a Flag CONTEXT.md does not define"),
    ("flags_delivered", {"message_id": 9}, FK, "delivered by an unknown message"),
    ("flags_delivered", {"symbol": "NUKO"}, UNIQUE, "one holding's Flag twice"),
    ("flags_delivered", {"delivered_at": None}, "NOT NULL", "a Flag delivered at no time"),
    ("processes", {"process": "repair"}, CHECK, "a process the watcher does not watch"),
    ("processes", {"process": "cycle"}, UNIQUE, "one process's standing twice"),
    ("processes", {"failing_since": "t", "failing_kinds": "[]"}, CHECK, "failing, none counted"),
    ("processes", {"failed_runs": 2}, CHECK, "failed runs counted while well"),
    (
        "processes",
        {"failing_since": "t", "failed_runs": -1, "failing_kinds": "[]"},
        CHECK,
        "a negative count of failures",
    ),
    # Version 3: the classes told, there exactly while failing, and an array.
    ("processes", {"failing_since": "t", "failed_runs": 1}, CHECK, "failing, no classes kept"),
    ("processes", {"failing_kinds": '["broker"]'}, CHECK, "classes kept while well"),
    (
        "processes",
        {"failing_since": "t", "failed_runs": 1, "failing_kinds": '"broker"'},
        CHECK,
        "classes not an array",
    ),
    (
        "processes",
        {"failing_since": "t", "failed_runs": 1, "failing_kinds": "broker"},
        CHECK,
        "classes not JSON",
    ),
]


@pytest.mark.parametrize(("table", "change", "error", "case"), REFUSED, ids=[r[3] for r in REFUSED])
def test_the_schema_refuses(
    conn: sqlite3.Connection, table: str, change: dict[str, Any], error: str, case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match=error):
        _insert(conn, table, {**GOOD[table], **change})


ACCEPTED: list[tuple[str, dict[str, Any], str]] = [
    ("messages", {"text": "x" * 4096, "kind": "SELECTION", "carries": None}, "the longest"),
    ("messages", {"delivered_at": "2026-10-26T18:46:00+00:00"}, "delivered as it was queued"),
    (
        "messages",
        {"delivered_at": "2026-10-26T18:45:59+00:00"},
        "delivered by a clock stepped back",
    ),
    ("messages", {"kind": "HOLDINGS", "carries": '{"AMD": "NEW"}'}, "a new holding's NEW"),
    ("messages", {"kind": "DAY_SUMMARY", "carries": "{}"}, "a summary of no holdings"),
    ("messages", {"set_aside_at": "t", "set_aside_why": "by hand"}, "set aside by hand, waiting"),
    (
        "messages",
        {"carries": None, "kind": "RUN_FAILED", "process": "collection"},
        "carrying no Flag",
    ),
    ("flags_delivered", {"flag": "STOP TRIGGERED", "watch_told_on": None}, "a stop, no WATCH told"),
    ("flags_delivered", {"flag": "NEW"}, "a new holding's NEW"),
    (
        "processes",
        {"failing_since": "t", "failed_runs": 3, "failing_kinds": '["broker", "tabs"]'},
        "failing for three runs, two classes told",
    ),
    ("processes", {"process": "selection", "check_uuid": "u", "deadline": "t"}, "reporting"),
]


@pytest.mark.parametrize(("table", "change", "case"), ACCEPTED, ids=[a[2] for a in ACCEPTED])
def test_the_schema_accepts(
    conn: sqlite3.Connection, table: str, change: dict[str, Any], case: str
) -> None:
    _insert(conn, table, {**GOOD[table], **change})


def test_every_kind_the_contract_names_is_accepted(conn: sqlite3.Connection) -> None:
    kinds = (
        "FLAG", "HOLDINGS", "PRICE_REFUSED", "MINE_REFUSED", "TRAIL_CHANGED", "EARNINGS",
        "RUN_FAILED", "RUN_BACK", "SELECTION", "DAY_SUMMARY",
    )  # fmt: skip
    for kind in kinds:
        _insert(conn, "messages", {**GOOD["messages"], "kind": kind, "carries": None})
    assert conn.execute("SELECT COUNT(DISTINCT kind) FROM messages").fetchone() == (len(kinds),)


def test_many_messages_carry_no_once_key(conn: sqlite3.Connection) -> None:
    # UNIQUE holds only between keys: a NULL is never equal to another (data-model.md, Told once).
    for _ in range(3):
        _insert(conn, "messages", {**GOOD["messages"], "once_key": None})
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE once_key IS NULL").fetchone() == (3,)


def test_a_new_message_starts_untried_and_waiting(conn: sqlite3.Connection) -> None:
    _insert(conn, "messages", {**GOOD["messages"], "id": 2})
    assert conn.execute(
        "SELECT attempts, delivered_at, last_error FROM messages WHERE id = 2"
    ).fetchone() == (0, None, None)


def test_a_process_starts_well(conn: sqlite3.Connection) -> None:
    assert conn.execute(
        "SELECT failing_since, failed_runs, check_uuid, reported_at, deadline, failing_kinds "
        "FROM processes"
    ).fetchone() == (None, 0, None, None, None, None)


def test_the_json_check_is_in_this_sqlite(conn: sqlite3.Connection) -> None:
    # json_valid() is in the SQLite Python bundles; the CHECK above depends on it.
    assert conn.execute("SELECT json_valid('{}'), json_valid('x')").fetchone() == (1, 0)


def test_the_file_keeps_the_default_journal_and_the_long_wait(tmp_path: Path) -> None:
    # Three processes write it and take turns; the 30-second wait every connection has covers a
    # send's 15 seconds. No write-ahead log: the rollback plan copies the file alone (data model).
    db = tmp_path / "notifications.db"
    apply_notifications_migrations(db)
    conn = connect(db)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert conn.execute("PRAGMA busy_timeout").fetchone() == (
            int(migrations.BUSY_TIMEOUT_S * 1000),
        )
    finally:
        conn.close()
    assert not (tmp_path / "notifications.db-wal").exists()

