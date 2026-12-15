"""A database's copy before a deploy, and its return on a rollback (Iter 6 t10).

SQLite's own backup, never ``cp``: after a writer was killed mid-transaction, the half-written pages
are undone only through the journal beside the file, which a plain copy would leave behind. One
name for a copy, ``<file>.before-<label>.db`` beside the file — the label the deploy tag it was
taken for — so the runbook's step that makes it and the rollback plan's that puts it back cannot
name two different files. Migrations run forward only (ADR 0004): such a copy is the only way back.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Final

from .migrations import BUSY_TIMEOUT_S, connect

# A deploy tag's letters: deploy-2026-10-22, deploy-2026-10-22.2.
_LABEL: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class BackupRefused(Exception):
    """Nothing was copied, and why."""


def saved_path(db: Path, label: str) -> Path:
    """Where ``db``'s copy for ``label`` lives: ``state.before-deploy-2026-10-22.db``."""
    return db.with_name(f"{db.stem}.before-{label}.db")


def copy_path(db: Path, label: str) -> Path:
    """Where ``db``'s copy for ``label`` lives, refused for a label that is not a deploy tag: what a
    command that needs the copy first, as the re-key does (ADR 0026), checks for."""
    return _target(db, label)


def save(db: Path, label: str) -> Path:
    """Copy ``db`` beside itself for ``label``. Refused when there is no file — never an empty one
    made in its place — or when that copy exists already: a second deploy under one label would
    otherwise overwrite the only copy from before the first."""
    target = _target(db, label)
    if not db.exists():
        raise BackupRefused(f"no {db.name}: nothing to save")
    if target.exists():
        raise BackupRefused(f"{target.name} is there already: a copy is never overwritten")
    _copy(db, target)
    return target


def restore(db: Path, label: str) -> Path:
    """Put ``label``'s copy back over ``db``. It waits, as every connection does, for a process that
    holds ``db``, and is refused past the wait — so a cycle or a collection still running is never
    written under."""
    source = _target(db, label)
    if not source.exists():
        raise BackupRefused(f"no {source.name}: nothing to put back")
    _copy(source, db)
    return source


def _target(db: Path, label: str) -> Path:
    if not _LABEL.fullmatch(label):
        raise BackupRefused(f"{label!r} is not a label: a deploy tag, as deploy-2026-10-22")
    return saved_path(db, label)


def _copy(source: Path, target: Path) -> None:
    # SQLite's backup retries a busy file for ever, a sleep apart; this stops it at the wait every
    # connection has, as a locked file would anywhere else.
    deadline = time.monotonic() + BUSY_TIMEOUT_S

    def give_up_when_held(status: int, remaining: int, total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > deadline:
            raise sqlite3.OperationalError("database is locked")

    src = connect(source, read_only=True)
    try:
        dst = sqlite3.connect(target, timeout=BUSY_TIMEOUT_S)
        try:
            src.backup(dst, progress=give_up_when_held, sleep=0.05)
        finally:
            dst.close()
    finally:
        src.close()
