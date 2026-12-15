"""The databases' copies around a deploy (Iter 6 t10): one before the new code touches them, put
back on a rollback — and, once that copy is made, the new code's schema applied at once, when a
deploy cannot wait for the process that would apply it (candidates-additions sad.md §7).

    make backup DB=disclosures TAG=deploy-2026-10-22
    make restore DB=state TAG=deploy-2026-10-22
    make migrate DB=candidates TAG=deploy-2026-11-20

``DB`` is ``state``, ``disclosures``, from Iter 5 ``candidates`` or, from Iter 7,
``notifications``.

Orchestration only; the copy is ``state.backup``'s. The runbook's *Moving to a newer version* and
the rollback plan's 4g both name the copy by the tag it was taken for, through this one command.
Its answers are log lines, as the other operator commands' are.
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

import structlog

from .config import Settings, load_settings, log_retired_keys
from .logging_setup import operator_level, setup_logging
from .state.backup import BackupRefused, restore, save, saved_path
from .state.disclosure_store import is_busy
from .state.migrations import (
    SchemaVersionError,
    apply_candidates_migrations,
    apply_disclosures_migrations,
    apply_migrations,
    apply_notifications_migrations,
)

log = structlog.get_logger(__name__)

EXIT_DONE: Final = 0
EXIT_REFUSED: Final = 1
EXIT_USAGE: Final = 2
EXIT_FAILED: Final = 3  # something broke; the file is as it was, or the copy is unfinished
# Each database the command takes, by name, and where the settings keep its file.
_PATHS: Final[dict[str, Callable[[Settings], Path]]] = {
    "state": lambda s: s.paths.state_db,
    "disclosures": lambda s: s.paths.disclosures_db,
    # The monthly selections (candidates t15): only the selection writes it.
    "candidates": lambda s: s.paths.candidates_db,
    # The outbox (Iter 7 t03, ADR 0022): the cycle, the collection and the selection write it.
    "notifications": lambda s: s.paths.notifications_db,
}
DATABASES: Final = tuple(_PATHS)
# Each database's chain of versions, applied by `migrate`: what its own process would apply on its
# next run. Only candidates.db needs it today — the cycle waits for the selection to migrate it.
_MIGRATIONS: Final[dict[str, Callable[[Path], int]]] = {
    "state": apply_migrations,
    "disclosures": apply_disclosures_migrations,
    "candidates": apply_candidates_migrations,
    "notifications": apply_notifications_migrations,
}


def run(argv: Sequence[str], *, settings: Settings) -> int:
    """``save``, ``restore`` or ``migrate``, a database by name, and the deploy tag."""
    if len(argv) != 3 or argv[0] not in ("save", "restore", "migrate") or argv[1] not in DATABASES:
        log.warning(
            "backup_refused",
            reason="usage",
            expected=f"save|restore|migrate {'|'.join(DATABASES)} TAG",
        )
        return EXIT_USAGE
    action, name, label = argv
    db = _PATHS[name](settings)
    if action == "migrate":
        return _migrate(name, db, label)
    try:
        if action == "save":
            copy = save(db, label)
            log.info(
                "database_saved",
                db=str(db),
                copy=str(copy),
                size=db.stat().st_size,
                copy_size=copy.stat().st_size,
            )
        else:
            copy = restore(db, label)
            log.warning("database_restored", db=str(db), copy=str(copy), size=db.stat().st_size)
    except BackupRefused as refused:
        log.warning("backup_refused", reason=str(refused), db=str(db))
        return EXIT_REFUSED
    return EXIT_DONE


def _migrate(name: str, db: Path, label: str) -> int:
    """The file brought to the code's version, only once its copy for ``label`` is there: files
    migrate forward only (ADR 0004), so that copy is the one way back. A file not there is refused,
    never made: before the first selection there is no candidates.db, and the cycle says so."""
    if not db.exists():
        log.warning("backup_refused", reason=f"no {db.name}: nothing to migrate", db=str(db))
        return EXIT_REFUSED
    copy = saved_path(db, label)
    if not copy.exists():
        log.warning(
            "backup_refused",
            reason=f"no copy {copy.name}: make backup DB={name} TAG={label} first",
            db=str(db),
        )
        return EXIT_REFUSED
    try:
        version = _MIGRATIONS[name](db)
    except SchemaVersionError as exc:  # newer than this code, or another chain's file
        log.warning("backup_refused", reason=str(exc), db=str(db))
        return EXIT_REFUSED
    except sqlite3.OperationalError as exc:
        if not is_busy(exc):
            raise
        log.warning("backup_refused", reason=f"{db.name} is busy: a run holds it", db=str(db))
        return EXIT_REFUSED
    log.info("database_migrated", db=str(db), copy=str(copy), version=version)
    return EXIT_DONE


def main() -> int:
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "backup")
    log_retired_keys(settings)
    try:
        return run(sys.argv[1:], settings=settings)
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
