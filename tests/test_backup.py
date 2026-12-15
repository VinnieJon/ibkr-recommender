"""The databases' copies around a deploy (Iter 6 t10): one name, never overwritten, never empty."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import structlog
from structlog.testing import capture_logs

from trading_agent import backup as command
from trading_agent.config import Settings
from trading_agent.state import migrations
from trading_agent.state.backup import BackupRefused, restore, save, saved_path


def _db(path: Path, value: int) -> Path:
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS t (v INTEGER)")
        conn.execute("DELETE FROM t")
        conn.execute("INSERT INTO t VALUES (?)", (value,))
    conn.close()
    return path


def _value(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("SELECT v FROM t").fetchone()[0])
    finally:
        conn.close()


def test_a_copy_is_named_by_the_file_and_the_tag_beside_the_file(tmp_path: Path):
    assert saved_path(tmp_path / "state.db", "deploy-2026-10-22.2") == (
        tmp_path / "state.before-deploy-2026-10-22.2.db"
    )


def test_a_saved_copy_is_put_back_over_a_later_file(tmp_path: Path):
    db = _db(tmp_path / "disclosures.db", 1)

    copy = save(db, "deploy-2026-10-22")
    _db(db, 2)  # the newer code's writes
    restore(db, "deploy-2026-10-22")

    assert copy.exists() and _value(copy) == 1
    assert _value(db) == 1


def test_a_missing_file_is_refused_and_never_made_empty(tmp_path: Path):
    db = tmp_path / "state.db"

    with pytest.raises(BackupRefused, match="no state.db: nothing to save"):
        save(db, "deploy-2026-10-22")

    assert list(tmp_path.iterdir()) == []


def test_a_copy_is_never_overwritten(tmp_path: Path):
    db = _db(tmp_path / "state.db", 1)
    save(db, "deploy-2026-10-22")
    _db(db, 2)

    with pytest.raises(BackupRefused, match="there already"):
        save(db, "deploy-2026-10-22")

    assert _value(saved_path(db, "deploy-2026-10-22")) == 1


@pytest.mark.parametrize("label", ["", "../x", "a b", "-x", "x/y"])
def test_a_label_that_is_not_a_tag_is_refused(tmp_path: Path, label: str):
    db = _db(tmp_path / "state.db", 1)

    with pytest.raises(BackupRefused, match="not a label"):
        save(db, label)


def test_nothing_to_put_back_is_refused(tmp_path: Path):
    db = _db(tmp_path / "state.db", 1)

    with pytest.raises(BackupRefused, match="nothing to put back"):
        restore(db, "deploy-2026-10-22")

    assert _value(db) == 1


def test_a_file_a_process_holds_is_not_written_under(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db = _db(tmp_path / "state.db", 1)
    save(db, "deploy-2026-10-22")
    _db(db, 2)
    monkeypatch.setattr("trading_agent.state.backup.BUSY_TIMEOUT_S", 0.1)
    holder = sqlite3.connect(db)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            restore(db, "deploy-2026-10-22")
    finally:
        holder.rollback()
        holder.close()
    assert _value(db) == 2


@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path, env_file: Path) -> Settings:
    from trading_agent.config import build_settings

    s = build_settings(valid_yaml, env_file)
    paths = s.paths.model_copy(
        update={
            "state_db": tmp_path / "state.db",
            "disclosures_db": tmp_path / "disclosures.db",
            "candidates_db": tmp_path / "candidates.db",
            "notifications_db": tmp_path / "notifications.db",
            "logs_dir": tmp_path / "logs",
        }
    )
    return s.model_copy(update={"paths": paths})


def test_the_command_saves_and_logs_both_sizes(settings: Settings):
    _db(settings.paths.disclosures_db, 1)

    with capture_logs() as logs:
        code = command.run(["save", "disclosures", "deploy-2026-10-22"], settings=settings)

    assert code == command.EXIT_DONE
    (saved,) = [e for e in logs if e["event"] == "database_saved"]
    assert saved["size"] == saved["copy_size"] > 0
    assert saved["copy"].endswith("disclosures.before-deploy-2026-10-22.db")


def test_the_command_saves_and_restores_the_candidates_file(settings: Settings):
    # Candidates t15: the monthly selections, by the same command and the same copy.
    db = settings.paths.candidates_db
    _db(db, 1)
    assert command.run(["save", "candidates", "deploy-2026-11-01"], settings=settings) == 0
    assert (db.parent / "candidates.before-deploy-2026-11-01.db").exists()
    _db(db, 2)
    assert command.run(["restore", "candidates", "deploy-2026-11-01"], settings=settings) == 0
    assert _value(db) == 1


def test_the_command_saves_and_restores_the_outbox(settings: Settings):
    # Iter 7 t03: notifications.db, by the same command and the same copy (ADR 0022).
    db = settings.paths.notifications_db
    _db(db, 1)
    assert command.run(["save", "notifications", "deploy-2026-11-02"], settings=settings) == 0
    assert (db.parent / "notifications.before-deploy-2026-11-02.db").exists()
    _db(db, 2)
    assert command.run(["restore", "notifications", "deploy-2026-11-02"], settings=settings) == 0
    assert _value(db) == 1


def test_the_command_takes_all_four_files():
    assert command.DATABASES == ("state", "disclosures", "candidates", "notifications")


def test_the_command_restores_and_says_so(settings: Settings):
    _db(settings.paths.state_db, 1)
    command.run(["save", "state", "deploy-2026-10-22"], settings=settings)

    with capture_logs() as logs:
        code = command.run(["restore", "state", "deploy-2026-10-22"], settings=settings)

    assert code == command.EXIT_DONE
    assert [e["log_level"] for e in logs if e["event"] == "database_restored"] == ["warning"]


# ------------------------------------------------ migrate (candidates-additions t01, sad.md §7)
def _v1_candidates(db: Path) -> None:
    from trading_agent.state.schema import CANDIDATES_V1

    conn = sqlite3.connect(db)
    try:
        with conn:
            for stmt in CANDIDATES_V1:
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (1, 't')")
            conn.execute(
                "INSERT INTO selections (id, month, started_at, status, method) "
                "VALUES (1, '2026-11', 't', 'OK', '{}')"
            )
    finally:
        conn.close()


def test_the_command_brings_a_version_1_candidates_file_to_the_codes_version(settings: Settings):
    from trading_agent.state.schema import CANDIDATES_SCHEMA_VERSION

    db = settings.paths.candidates_db
    _v1_candidates(db)
    assert command.run(["save", "candidates", "deploy-2026-11-20"], settings=settings) == 0
    with capture_logs() as logs:
        code = command.run(["migrate", "candidates", "deploy-2026-11-20"], settings=settings)
    assert code == command.EXIT_DONE
    (migrated,) = [e for e in logs if e["event"] == "database_migrated"]
    assert migrated["version"] == CANDIDATES_SCHEMA_VERSION == 4
    assert migrated["copy"].endswith("candidates.before-deploy-2026-11-20.db")
    # The selection made before it is still there; the copy stays at version 1, the way back.
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT month FROM selections").fetchall() == [("2026-11",)]
    finally:
        conn.close()
    copy = sqlite3.connect(db.with_name("candidates.before-deploy-2026-11-20.db"))
    try:
        assert copy.execute("SELECT MAX(version) FROM schema_version").fetchone() == (1,)
    finally:
        copy.close()


@pytest.mark.parametrize("name", ["state", "disclosures", "notifications"])
def test_the_command_migrates_each_file_by_its_own_chain(settings: Settings, name: str):
    db = command._PATHS[name](settings)
    version = command._MIGRATIONS[name](db)  # a file as its own process leaves it
    command.run(["save", name, "deploy-2026-11-20"], settings=settings)
    with capture_logs() as logs:
        assert command.run(["migrate", name, "deploy-2026-11-20"], settings=settings) == 0
    assert [e["version"] for e in logs if e["event"] == "database_migrated"] == [version]


def test_every_file_the_command_takes_it_can_migrate():
    assert set(command._MIGRATIONS) == set(command._PATHS)


def test_a_file_not_there_is_refused_never_made(settings: Settings):
    with capture_logs() as logs:
        code = command.run(["migrate", "candidates", "deploy-2026-11-20"], settings=settings)
    assert code == command.EXIT_REFUSED
    assert logs[0]["reason"] == "no candidates.db: nothing to migrate"
    assert not settings.paths.candidates_db.exists()


def test_no_migration_before_its_backup(settings: Settings):
    _v1_candidates(settings.paths.candidates_db)
    with capture_logs() as logs:
        code = command.run(["migrate", "candidates", "deploy-2026-11-20"], settings=settings)
    assert code == command.EXIT_REFUSED
    assert logs[0]["reason"] == (
        "no copy candidates.before-deploy-2026-11-20.db: "
        "make backup DB=candidates TAG=deploy-2026-11-20 first"
    )
    conn = sqlite3.connect(settings.paths.candidates_db)
    try:  # untouched
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone() == (1,)
    finally:
        conn.close()


def test_a_newer_or_foreign_file_is_refused_with_its_reason(settings: Settings):
    from trading_agent.state.migrations import apply_migrations

    db = settings.paths.candidates_db
    apply_migrations(db)  # a state.db where candidates.db belongs
    command.run(["save", "candidates", "deploy-2026-11-20"], settings=settings)
    with capture_logs() as logs:
        code = command.run(["migrate", "candidates", "deploy-2026-11-20"], settings=settings)
    assert code == command.EXIT_REFUSED
    assert "is not a candidates.db" in logs[0]["reason"]


def test_a_file_a_run_holds_is_refused_as_busy(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    _v1_candidates(settings.paths.candidates_db)
    command.run(["save", "candidates", "deploy-2026-11-20"], settings=settings)

    def _busy(db: Path) -> int:
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorname = "SQLITE_BUSY"  # as SQLite's own carry it
        raise exc

    monkeypatch.setitem(command._MIGRATIONS, "candidates", _busy)
    with capture_logs() as logs:
        code = command.run(["migrate", "candidates", "deploy-2026-11-20"], settings=settings)
    assert code == command.EXIT_REFUSED
    assert logs[0]["reason"] == "candidates.db is busy: a run holds it"


def test_another_sqlite_error_is_not_dressed_as_busy(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    _v1_candidates(settings.paths.candidates_db)
    command.run(["save", "candidates", "deploy-2026-11-20"], settings=settings)

    def _broken(db: Path) -> int:
        exc = sqlite3.OperationalError("disk I/O error")
        exc.sqlite_errorname = "SQLITE_IOERR"
        raise exc

    monkeypatch.setitem(command._MIGRATIONS, "candidates", _broken)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        command.run(["migrate", "candidates", "deploy-2026-11-20"], settings=settings)


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["save", "state"],
        ["copy", "state", "t"],
        ["save", "other", "t"],
        ["save", "state", "t", "x"],
        ["migrate"],
        ["migrate", "state"],
        ["migrate", "other", "t"],
    ],
)
def test_the_command_refuses_what_it_does_not_take(settings: Settings, argv: list[str]):
    with capture_logs() as logs:
        assert command.run(argv, settings=settings) == command.EXIT_USAGE
    assert logs[0]["event"] == "backup_refused" and logs[0]["reason"] == "usage"


def test_the_command_says_why_it_refused(settings: Settings):
    with capture_logs() as logs:
        code = command.run(["save", "state", "deploy-2026-10-22"], settings=settings)

    assert code == command.EXIT_REFUSED
    assert logs[0]["reason"] == "no state.db: nothing to save"


def test_main_logs_a_crash_with_its_own_exit(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    def _boom(argv: object, *, settings: Settings) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "run", _boom)
    monkeypatch.setattr(command.sys, "argv", ["backup"])
    try:
        assert command.main() == command.EXIT_FAILED
    finally:
        structlog.reset_defaults()


def test_the_busy_wait_is_the_stores_own(tmp_path: Path):
    assert migrations.BUSY_TIMEOUT_S == 30.0  # restore waits as every connection does
