"""The switch's one-time move of every row from the paper account to the live one (ADR 0026).

    make rekey-account FROM=DU1234567 TO=U7654321 TAG=deploy-2026-12-06

Run by hand, once, **with the timers stopped**, as a deploy stops them: after the settings name the
live account, and after ``make backup DB=state TAG=…`` and ``make backup DB=notifications TAG=…``
made the copies it refuses without — the way back is ``make restore`` with the same tag. ``TO``
must be the account the settings name, so a mistyped one is refused rather than given every peak. A
cycle run between the settings' change and the move would write the live account's first rows
beside the paper account's; the move then refuses, and the copies are the way back.

Every file is checked before any is touched — a ``FROM`` with no rows anywhere, or none in a file
that holds another account's, is refused as mistyped, and so is a copy older than its file's last
write — and each then moves in a transaction of its own. A second run after a first that stopped
between the files moves what is left: a file with nothing of ``FROM``'s says what ``TO`` already
has. The account ids are never written whole into a line, as no other line of the agent carries
them.

Orchestration only; the SQL is ``state.rekey``'s. Its answers are log lines, as the other operator
commands' are.
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import structlog

from .config import Settings, load_settings, log_retired_keys
from .logging_setup import operator_level, setup_logging
from .state.backup import BackupRefused, copy_path
from .state.disclosure_store import is_busy
from .state.rekey import RekeyRefused, accounts_held, rekey

log = structlog.get_logger(__name__)

EXIT_DONE: Final = 0
EXIT_REFUSED: Final = 1
EXIT_USAGE: Final = 2
EXIT_FAILED: Final = 3  # something broke; a file is as it was, or moved whole


def masked(account: str) -> str:
    """An account id as a line may show it: its letters and its last three digits."""
    letters = account[:2] if account.startswith("DU") else account[:1]
    return f"{letters}…{account[-3:]}" if len(account) > len(letters) + 3 else f"{letters}…"


def _files(settings: Settings) -> tuple[tuple[str, Path], ...]:
    # The two files with rows by account: the readings, peaks and watches, and what was told.
    return (("state", settings.paths.state_db), ("notifications", settings.paths.notifications_db))


class _Refusal(Exception):
    """Why nothing is moved, for the one refusal line."""

    def __init__(self, reason: str, db: Path | None = None, code: int = EXIT_REFUSED) -> None:
        super().__init__(reason)
        self.db = db
        self.code = code


def _checked(
    files: Sequence[tuple[str, Path]], source: str, target: str, label: str
) -> dict[str, dict[str, int]]:
    """Each file's accounts, once every file passed the checks before a move (module docstring)."""
    held: dict[str, dict[str, int]] = {}
    for name, db in files:
        try:
            held[name] = accounts_held(db)
        except sqlite3.OperationalError as exc:
            if not is_busy(exc):
                raise
            raise _Refusal(f"{db.name} is busy: a run holds it", db) from exc
    if not any(source in h or target in h for h in held.values()):
        raise _Refusal("neither FROM nor TO has a row in any file: check FROM")
    for name, db in files:
        h = held[name]
        others = sorted(masked(a) for a in h if a not in (source, target))
        if source not in h and others:
            raise _Refusal(
                f"{db.name} has no row of FROM but rows of {', '.join(others)}: check FROM", db
            )
        if source in h and target in h:
            raise _Refusal(
                f"{db.name} has rows of both accounts: a cycle ran under TO before the move. Put "
                f"the copies back (make restore DB={name} TAG={label}), stop the timers, run again",
                db,
            )
        if source not in h:
            continue  # nothing to move here: no copy needed
        try:
            copy = copy_path(db, label)
        except BackupRefused as refused:
            raise _Refusal(str(refused), db, EXIT_USAGE) from refused
        if not copy.exists():
            raise _Refusal(f"no copy {copy.name}: make backup DB={name} TAG={label} first", db)
        if copy.stat().st_mtime_ns < db.stat().st_mtime_ns:
            raise _Refusal(
                f"{copy.name} is older than {db.name}'s last write: make a fresh copy under a new "
                "tag first",
                db,
            )
    return held


def run(argv: Sequence[str], *, settings: Settings) -> int:
    """``FROM TO TAG``: every row of ``FROM`` given to ``TO`` in each file, once every file passed
    the checks."""
    if len(argv) != 3 or not all(a.strip() for a in argv):
        log.warning("rekey_refused", reason="usage", expected="FROM TO TAG")
        return EXIT_USAGE
    source, target, label = (a.strip() for a in argv)
    if target != settings.secrets.ibkr_account_id:
        log.warning(
            "rekey_refused",
            reason="TO is not the account the settings name: edit the secrets first, or retype TO",
            to=masked(target),
        )
        return EXIT_REFUSED
    if source == target:
        log.warning("rekey_refused", reason="FROM and TO are the same account")
        return EXIT_REFUSED
    files = [(name, db) for name, db in _files(settings) if db.exists()]
    for name, db in _files(settings):
        if not db.exists():
            log.info("rekey_passed_over", db=str(db), reason=f"no {db.name}: nothing to move")
    try:
        _checked(files, source, target, label)
    except _Refusal as refused:
        log.warning("rekey_refused", reason=str(refused), db=str(refused.db or ""))
        return refused.code
    for name, db in files:
        try:
            result = rekey(db, source, target)
        except RekeyRefused as refused:  # a run wrote between the checks and the move
            log.warning("rekey_refused", reason=str(refused), db=str(db))
            return EXIT_REFUSED
        except sqlite3.OperationalError as exc:
            if not is_busy(exc):
                raise
            log.warning("rekey_refused", reason=f"{db.name} is busy: a run holds it", db=str(db))
            return EXIT_REFUSED
        for table, rows in result.moved.items():
            log.info("rows_rekeyed", db=name, table=table, rows=rows)
        if result.moved:
            log.info(
                "account_rekeyed",
                db=name,
                rows=sum(result.moved.values()),
                tables=len(result.moved),
                source=masked(source),
                target=masked(target),
            )
        else:
            log.info(
                "nothing_to_rekey",
                db=name,
                source=masked(source),
                target_rows=sum(result.already.values()),
            )
    return EXIT_DONE


def main() -> int:
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "rekey")
    log_retired_keys(settings)
    try:
        return run(sys.argv[1:], settings=settings)
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
