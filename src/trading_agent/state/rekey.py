"""Every row of one account given to another, in one file (ADR 0026): the switch from the paper
account to the live one keeps the peaks, the percents in force, the watches after a sale, the
readings behind them and what the user was told, so that no stop falls back to a first price.

The tables are found in the file itself, as every table with an ``account_id`` column, rather than
listed here: a version that adds one is moved with the rest, and a file a version behind loses
nothing. The history moves with what it explains — the readings, the repairs, the changes of a
percent — and the switch itself is recorded by the command's own lines and ADR 0026.

One transaction per file, taken before anything is counted, so no run writes between the count and
the move. Raw SQL lives only in the ``state`` package.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from .migrations import connect


class RekeyRefused(Exception):
    """Nothing was moved in the file, and why."""


class Moved(BaseModel):
    """What one file holds of the two accounts, and what was moved: rows by table."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Rows moved, by table; empty when nothing was.
    moved: dict[str, int]
    # Rows the target account already held, by table, when the file had nothing of the source's:
    # a file moved by an earlier run of the command.
    already: dict[str, int]


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def account_tables(conn: sqlite3.Connection) -> tuple[str, ...]:
    """Every table of the file with an ``account_id`` column, by name."""
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    return tuple(
        name
        for name in names
        if any(c[1] == "account_id" for c in conn.execute(f"PRAGMA table_info({_quoted(name)})"))
    )


def _counts(conn: sqlite3.Connection, tables: tuple[str, ...], account: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for table in tables:
        (count,) = conn.execute(
            f"SELECT COUNT(*) FROM {_quoted(table)} WHERE account_id = ?", (account,)
        ).fetchone()
        if count:
            found[table] = int(count)
    return found


def accounts_held(db: Path) -> dict[str, int]:
    """Every account with rows in ``db``, and how many rows it has across the file's tables: what a
    move is checked against before it starts. Read only."""
    conn = connect(db, read_only=True)
    try:
        found: dict[str, int] = {}
        for table in account_tables(conn):
            for account, count in conn.execute(
                f"SELECT account_id, COUNT(*) FROM {_quoted(table)} GROUP BY account_id"
            ):
                found[account] = found.get(account, 0) + int(count)
        return found
    finally:
        conn.close()


def rekey(db: Path, source: str, target: str) -> Moved:
    """Give ``target`` every row ``source`` has in ``db``, in one transaction. Refused when both
    accounts have rows — two histories are never merged — and when the accounts are the same. A file
    with nothing of ``source``'s is left as it is, and says what ``target`` already has."""
    if not source or not target:
        raise RekeyRefused("both accounts must be named")
    if source == target:
        raise RekeyRefused("the two accounts are the same: nothing to move")
    conn = connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")  # the write lock first: no run writes between count and move
        try:
            tables = account_tables(conn)
            have = _counts(conn, tables, source)
            already = _counts(conn, tables, target)
            if have and already:
                raise RekeyRefused(
                    f"{db.name} has rows of both accounts ({', '.join(sorted(already))} of the "
                    "target's): two histories are never merged"
                )
            for table in have:
                conn.execute(
                    f"UPDATE {_quoted(table)} SET account_id = ? WHERE account_id = ?",
                    (target, source),
                )
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
    finally:
        conn.close()
    return Moved(moved=have, already={} if have else already)
