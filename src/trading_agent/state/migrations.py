"""Schema migrations for the agent's SQLite files.

Each file has its own chain of versions and its own ``schema_version`` table (ADR 0013): a version
number means something only within its chain. Versions are keyed by target version: ``state.db``'s
in :data:`MIGRATIONS`, ``disclosures.db``'s in :data:`DISCLOSURES_MIGRATIONS`, ``candidates.db``'s in
:data:`CANDIDATES_MIGRATIONS`, ``notifications.db``'s in :data:`NOTIFICATIONS_MIGRATIONS`.
Applying a chain is idempotent: a second run against an up-to-date file is a no-op.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .schema import (
    CANDIDATES_SCHEMA_VERSION,
    CANDIDATES_V1,
    CANDIDATES_V2,
    CANDIDATES_V3,
    CANDIDATES_V4,
    CURRENT_SCHEMA_VERSION,
    DISCLOSURES_SCHEMA_VERSION,
    DISCLOSURES_V1,
    DISCLOSURES_V2,
    DISCLOSURES_V3,
    NOTIFICATIONS_SCHEMA_VERSION,
    NOTIFICATIONS_V1,
    NOTIFICATIONS_V2,
    NOTIFICATIONS_V3,
    NOTIFICATIONS_V4,
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_V3,
    SCHEMA_V4,
    SCHEMA_V5,
    SCHEMA_V6,
    SCHEMA_V7,
    SCHEMA_V8,
    SCHEMA_V9,
)


class SchemaVersionError(Exception):
    """Raised when a file's schema is newer than this agent supports, or another chain's."""


# Maps target version -> tuple of DDL statements that bring the DB to that version.
MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: SCHEMA_V1,
    2: SCHEMA_V2,
    3: SCHEMA_V3,
    4: SCHEMA_V4,
    5: SCHEMA_V5,
    6: SCHEMA_V6,
    7: SCHEMA_V7,
    8: SCHEMA_V8,  # the post-sale watch (ADR 0024)
    9: SCHEMA_V9,  # portfolio progress (ADR 0027)
}

# disclosures.db, ADR 0013: its own numbering, starting again at 1.
DISCLOSURES_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: DISCLOSURES_V1,
    2: DISCLOSURES_V2,
    3: DISCLOSURES_V3,
}

# candidates.db (candidates sad §4): its own numbering too, written by the monthly selection only.
CANDIDATES_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: CANDIDATES_V1,
    2: CANDIDATES_V2,
    3: CANDIDATES_V3,
    4: CANDIDATES_V4,  # the report conclusion (candidates-additions drop 2)
}

# notifications.db (ADR 0022): its own numbering, written by the cycle, the collection and the
# selection alike.
NOTIFICATIONS_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: NOTIFICATIONS_V1,
    2: NOTIFICATIONS_V2,  # a message set aside by hand (t14, the review of PR #134)
    3: NOTIFICATIONS_V3,  # the class of a failing streak's reason (AC-07, owner 2026-10-26)
    4: NOTIFICATIONS_V4,  # REENTRY and SOLD_WATCH (the post-sale watch)
}


@dataclass(frozen=True)
class Chain:
    """The versions of one file's schema, and the newest one this agent supports.

    Version 1 of every chain creates that file's ``schema_version`` table, which the runner writes
    each applied version into, and ``marker``: a table only this chain's files have. A version
    number alone cannot tell two files apart — both start at 1 — so the marker is what stops one
    file's chain from running on the other's, a path swapped in the settings say.

    ``versions`` may run past ``current``: that is an older agent, which applies what it knows.
    """

    name: str
    versions: Mapping[int, tuple[str, ...]]
    current: int
    marker: str

    def __post_init__(self) -> None:
        missing = sorted(set(range(1, self.current + 1)) - set(self.versions))
        if missing:
            raise ValueError(f"{self.name}: no statements for version(s) {missing}")


def utc_text(moment: datetime) -> str:
    """``moment`` as the one format every ``*_at`` column uses: ISO 8601 in UTC, always to the
    microsecond, so two moments compare as text in time order. A moment without a time zone is
    refused rather than read as the machine's own."""
    if moment.tzinfo is None:
        raise ValueError(f"a moment carries its time zone: {moment!r}")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def utcnow() -> str:
    """The current time as an ISO 8601 UTC string — the one format every ``*_at`` column uses."""
    return utc_text(datetime.now(timezone.utc))


# How long a connection waits for another's lock before giving up (data-model.md, Iter 6 § Readers
# and writers). The cycle reads disclosures.db while the collection may be writing it: each side
# holds its lock for seconds at most, so thirty is room to spare, where the default five was not.
BUSY_TIMEOUT_S = 30.0


def connect(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a connection with foreign-key enforcement enabled.

    ``read_only`` opens the file as SQLite's ``mode=ro``: every write is refused by SQLite itself,
    and a missing file is an error rather than a new empty one — the hourly cycle's view of
    ``disclosures.db``, which only the daily collection writes (Iter 6 sad.md §8).
    """
    if read_only:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S)
    else:
        conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_S)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def read_version(conn: sqlite3.Connection) -> int:
    """The version a file was migrated to; 0 for one never migrated. Reads only."""
    if not _has_table(conn, "schema_version"):
        return 0
    result = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return int(result[0]) if result and result[0] is not None else 0


def _apply_version(conn: sqlite3.Connection, version: int, statements: tuple[str, ...]) -> None:
    """Apply one version atomically: all of its statements and its version row, or none.

    Not ``executescript``, which commits before running: a failure half-way would then leave the
    database between versions, still marked at the old one. Harmless for ``CREATE ... IF NOT
    EXISTS``; fatal for ``ADD COLUMN``, which fails when repeated, so every later start would fail.

    ``IMMEDIATE`` takes the write lock before reading the version, so a second process migrating at
    the same moment — a cycle and the repair command — waits, then finds the work done and skips
    it, instead of repeating an ``ADD COLUMN``.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        if read_version(conn) >= version:
            conn.execute("COMMIT")
            return
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
            (version, utcnow()),
        )
    except BaseException:
        # SQLite rolls some failures back by itself (a full disk, an I/O error); a second ROLLBACK
        # would then raise and hide the real error behind "no transaction is active".
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def apply_chain(db_path: Path, chain: Chain) -> int:
    """Apply ``chain``'s pending versions to the file at ``db_path`` and return its final version."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        current = read_version(conn)
        # Before the version comparison: another chain's file at a higher number would otherwise be
        # reported as "newer", and one at a lower number would have this chain's versions run on it.
        if current > 0 and not _has_table(conn, chain.marker):
            raise SchemaVersionError(
                f"{db_path} is not a {chain.name}: at version {current} but no {chain.marker} table"
            )
        if current > chain.current:
            raise SchemaVersionError(
                f"{chain.name} was created by a newer version of the agent "
                f"(db version {current} > supported {chain.current})"
            )
        for version in range(current + 1, chain.current + 1):
            _apply_version(conn, version, chain.versions[version])
        return read_version(conn)
    finally:
        conn.close()


def apply_migrations(db_path: Path) -> int:
    """Bring ``state.db`` — positions, peaks and runs — to its current version."""
    # Read at each call, so MIGRATIONS and CURRENT_SCHEMA_VERSION stay the one definition of this
    # chain — and replacing them is how the tests stand in an older agent.
    return apply_chain(db_path, Chain("state.db", MIGRATIONS, CURRENT_SCHEMA_VERSION, marker="hwm"))


def apply_disclosures_migrations(db_path: Path) -> int:
    """Bring ``disclosures.db`` — filings, prices, congressional trades, verdicts — to its current
    version."""
    # Read at each call, as for state.db.
    return apply_chain(
        db_path,
        Chain(
            "disclosures.db",
            DISCLOSURES_MIGRATIONS,
            DISCLOSURES_SCHEMA_VERSION,
            marker="collections",
        ),
    )


def apply_candidates_migrations(db_path: Path) -> int:
    """Bring ``candidates.db`` — the monthly selections, their companies, candidates and findings —
    to its current version. The selection calls it, and a deploy's ``make migrate`` after its
    backup; the cycle never does, reading the file as it finds it."""
    # Read at each call, as for state.db.
    return apply_chain(
        db_path,
        Chain(
            "candidates.db",
            CANDIDATES_MIGRATIONS,
            CANDIDATES_SCHEMA_VERSION,
            marker="selections",
        ),
    )


def apply_notifications_migrations(db_path: Path) -> int:
    """Bring ``notifications.db`` — the outbox, the Flags delivered, each process's standing —
    to its current version. The first run that needs it creates it: the cycle, the collection or the
    selection, whichever sends first (ADR 0022)."""
    # Read at each call, as for state.db.
    return apply_chain(
        db_path,
        Chain(
            "notifications.db",
            NOTIFICATIONS_MIGRATIONS,
            NOTIFICATIONS_SCHEMA_VERSION,
            marker="messages",
        ),
    )
