"""A context-managed connection to one SQLite file: the base the stores share."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Self

from .migrations import connect


class Handle:
    """A context-managed connection to one SQLite file."""

    def __init__(self, db_path: Path, *, read_only: bool = False) -> None:
        self._db_path = db_path
        self._read_only = read_only
        self._conn: sqlite3.Connection | None = None

    def __enter__(self) -> Self:
        self._conn = connect(self._db_path, read_only=self._read_only)
        return self

    def __exit__(self, *args: object) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError(f"{type(self).__name__} used outside of a context manager")
        return self._conn

    @contextmanager
    def read_transaction(self) -> Iterator[None]:
        """Several reads as one snapshot: a writer elsewhere commits before them or after them,
        never between two of them. Takes the shared lock at the first read and keeps it until the
        end, so a writer waits for at most the reads. Reads only: it ends in a rollback, which
        keeps nothing and, unlike a commit, cannot fail on a lock."""
        self.conn.execute("BEGIN")
        try:
            yield
        finally:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")

    @contextmanager
    def write_transaction(self) -> Iterator[None]:
        """Read-decide-write as one unit, kept whole or not at all. ``IMMEDIATE`` takes the write
        lock before the first read, so a concurrent writer — a second cycle, the repair command,
        another process sending — waits instead of acting on what is about to change."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            # Inside the try: a COMMIT that fails — the file locked by a reader, a full disk — must
            # roll back too, or the connection would stay inside a transaction no one commits.
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
