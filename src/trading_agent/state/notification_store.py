"""The store for ``notifications.db`` (ADR 0022): the outbox, the Flag last delivered for each
holding, and each process's standing with the user and the watcher. The cycle, the collection and
the selection all write it; raw SQL lives only in the ``state`` package.

It keeps the rules a schema cannot (iter7-notifications data-model.md § Rules the stores keep):

- **Delivered means confirmed.** A message is marked delivered only by :meth:`Outbox.delivered`,
  called on the chat service's confirmation, and its ``carries`` are applied to the Flags delivered
  in the same transaction (PRD AC-02, AC-03).
- **Oldest first, across processes.** Inside :meth:`NotificationStore.sending`, each message is read
  as the oldest still waiting under the outbox's write lock and marked under the same lock, so no
  two processes send one message (sad §4).
- **Told once.** A message with a ``once_key`` is queued only if that key was never queued.
- **Failing and back.** A process's first failed run queues its ``RUN_FAILED`` and keeps the
  classes of its failure as told; a later one only counts, unless it brings a class not told yet,
  when it is queued too and its classes join the told (the owner, 2026-10-26). Its first good run
  after them queues ``RUN_BACK`` and clears all three (AC-07, AC-08). The message is built by the
  caller's function from the standing read inside the write, so it says what the store decides. The
  month's selection is not told this way: its attempts are a day apart, each with its own next try,
  so each failed one is queued with a once-only key of its own, and the success after them is one
  ``SELECTION`` message (AC-14); the selection's standing is left to its other failures.
- **Reports.** The last report and the deadline it set change only when the watcher accepted it.
- **Set aside by hand.** A message the chat refuses for good is taken out of the line by
  :meth:`NotificationStore.set_aside` (``make unblock-message``): kept with its key, never sent,
  its ``carries`` never applied; never a delivered one (notifications.db version 2).

What a message says, and when there is something to say, is the ``notify`` package's: this module
stores and never decides.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from typing import Annotated, Any, Final, Self
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from trading_agent.config import CYCLE_ZONE, NotifyProcess
from trading_agent.notify.kinds import MAX_LENGTH, MessageKind, length
from trading_agent.trailing import Flag

from .handle import Handle
from .migrations import utc_text, utcnow

# What each kind may deliver (data-model.md § What counts as a change). A FLAG message delivers the
# Flag it tells — without it a change told would be told again at every cycle (AC-02) — and a day
# summary every holding's Flag as it then stands (AC-18), or nothing at all after a cycle that read
# no holdings (t12): neither ever says NEW or gone. A holdings message delivers only those: a new
# holding's NEW, a gone one's absence (None), or nothing at all — the empty reading, whose holdings
# are kept (ADR 0023).
_MUST_CARRY: Final = frozenset({"FLAG"})
_CARRIES: Final[dict[str, frozenset[Flag | None]]] = {
    "FLAG": frozenset({"OK", "WATCH", "STOP TRIGGERED"}),
    "DAY_SUMMARY": frozenset({"OK", "WATCH", "STOP TRIGGERED"}),
    "HOLDINGS": frozenset({"NEW", None}),
}
# WATCH is told once a New York day (AC-18): the day of the change a delivered WATCH reports.
_NEW_YORK: Final = ZoneInfo(CYCLE_ZONE)

Symbol = Annotated[str, Field(min_length=1)]
Text = Annotated[str, Field(min_length=1)]
_RECORD = ConfigDict(frozen=True, extra="forbid")


def _as_pairs(value: object) -> object:
    """A mapping, as a caller writes ``carries``, becomes its pairs in symbol order: read-only, so a
    validated message cannot be changed after the check, and hashable."""
    if isinstance(value, Mapping):
        return tuple(sorted(value.items(), key=lambda pair: str(pair[0])))
    return value


# ``carries``: each symbol with the Flag its delivery records, or None for a holding gone.
Carries = Annotated[tuple[tuple[Symbol, Flag | None], ...], BeforeValidator(_as_pairs)]


class SendInProgress(RuntimeError):
    """A store's writer, or a second send, called while the store's own send holds the outbox."""


class SetAsideRefused(ValueError):
    """:meth:`NotificationStore.set_aside` changed nothing: no such message, or one delivered or
    already set aside. Says which."""


class Outgoing(BaseModel):
    """A message a run queues: who queues it, what kind, the time of the change it reports (AC-03),
    the text as sent, the Flags it delivers and, for what is told once, its key."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    process: NotifyProcess
    kind: MessageKind
    happened_at: AwareDatetime
    text: Text
    carries: Carries | None = None
    # The key carries its episode — a refusal's first time, an earnings date — so a new episode is
    # a new key (data-model.md § Told once).
    once_key: Text | None = None

    @model_validator(mode="after")
    def _a_message_the_outbox_keeps(self) -> Self:
        # The chat refuses an empty text for good: at the head of the line it would hold back every
        # message after it (the review of PR #128).
        if not self.text.strip():
            raise ValueError("a message has words, not only spaces")
        if length(self.text) > MAX_LENGTH:
            raise ValueError(f"a message is at most {MAX_LENGTH} UTF-16 code units")
        if self.carries is None:
            if self.kind in _MUST_CARRY:
                raise ValueError(f"a {self.kind} message delivers the Flags it tells")
            return self
        allowed = _CARRIES.get(self.kind)
        if allowed is None:
            raise ValueError(f"a {self.kind} message delivers no Flag")
        if self.kind == "FLAG" and not self.carries:
            raise ValueError("a FLAG message delivers at least one holding's Flag")
        symbols = [symbol for symbol, _ in self.carries]
        if len(set(symbols)) != len(symbols):
            raise ValueError(f"a message delivers one Flag per holding: {symbols}")
        refused = sorted({str(flag) for _, flag in self.carries if flag not in allowed})
        if refused:
            raise ValueError(f"a {self.kind} message does not deliver {', '.join(refused)}")
        return self


class Message(BaseModel):
    """A message as the outbox holds it."""

    model_config = _RECORD

    id: int
    process: NotifyProcess
    kind: MessageKind
    happened_at: datetime
    queued_at: datetime
    text: str
    carries: Carries | None
    once_key: str | None
    delivered_at: datetime | None
    attempts: int
    last_error: str | None


class DeliveredFlag(BaseModel):
    """The Flag last delivered for one holding: what a change is judged against (AC-02)."""

    model_config = _RECORD

    flag: Flag
    delivered_at: datetime
    message_id: int
    # The New York date WATCH was last told (AC-18); None until it is.
    watch_told_on: date | None


class ToldFlag(BaseModel):
    """What the user was told of one holding, or will have been once what waits is delivered."""

    model_config = _RECORD

    flag: Flag
    # The New York day WATCH was last told (AC-18); None until it is.
    watch_told_on: date | None = None


class Told(BaseModel):
    """What the user was told of an account's holdings, by symbol — the Flags delivered with what
    the waiting messages carry on top (:meth:`NotificationStore.told`) — and whether the outbox has
    ever held a message carrying Flags: before the first, nothing has been told at all."""

    model_config = _RECORD

    flags: dict[str, ToldFlag]
    started: bool


def carried(before: ToldFlag | None, flag: Flag | None, happened_at: datetime) -> ToldFlag | None:
    """One holding after a message carrying ``flag`` for it is delivered — the one rule both the
    delivery (:meth:`Outbox.delivered`) and :meth:`NotificationStore.told` apply: None forgets the
    holding; a WATCH records the New York day of the change it reports (AC-18); any other Flag keeps
    the day WATCH was last told."""
    if flag is None:
        return None
    if flag == "WATCH":
        return ToldFlag(flag=flag, watch_told_on=happened_at.astimezone(_NEW_YORK).date())
    return ToldFlag(flag=flag, watch_told_on=before.watch_told_on if before is not None else None)


class Standing(BaseModel):
    """One process's standing with the user and the watcher. A process never seen is well and has
    never reported."""

    model_config = _RECORD

    process: NotifyProcess
    # The first failed run told, and how many have failed since, that one included (AC-07).
    failing_since: datetime | None = None
    failed_runs: int = 0
    # The classes of failure told while it fails, sorted — one not among them is told too (AC-07,
    # the owner, 2026-10-26); None exactly when well.
    failing_kinds: tuple[str, ...] | None = None
    check_uuid: str | None = None
    reported_at: datetime | None = None
    deadline: datetime | None = None

    @property
    def failing(self) -> bool:
        return self.failing_since is not None


_MESSAGE_COLUMNS: Final = (
    "id, process, kind, happened_at, queued_at, text, carries, once_key, delivered_at, attempts, "
    "last_error"
)
# What waits for the chat: neither delivered nor set aside by hand (version 2). Every read of the
# line uses it, the send's and the Log tab's alike.
_WAITING: Final = "delivered_at IS NULL AND set_aside_at IS NULL"
# Only :meth:`NotificationStore.sending` makes an :class:`Outbox`.
_FROM_SENDING: Final = object()
# SQLite's default limit on a statement's parameters is 999 before version 3.32.
_KEYS_PER_READ: Final = 500


class NotificationStore(Handle):
    """Context-managed handle to ``notifications.db``."""

    _outbox: Outbox | None = None

    # ---------------------------------------------------------------- the outbox
    def queue(self, messages: Sequence[Outgoing]) -> list[int | None]:
        """Queue ``messages`` in one transaction, in their order; each one's id, or None for one
        whose ``once_key`` was queued before — by any process, delivered or not."""
        with self._writing():
            queued_at = utcnow()
            return [_insert(self.conn, m, queued_at) for m in messages]

    def waiting(self) -> list[Message]:
        """What waits, oldest first — a read, without the lock: the Log tab's view (AC-03). A
        message set aside by hand waits for nothing."""
        rows = self.conn.execute(
            f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE {_WAITING} ORDER BY id"
        ).fetchall()
        return [_message(r) for r in rows]

    def oldest_waiting(self) -> Message | None:
        """The head of the line — the oldest message waiting, the one every other waits behind — or
        None; a read, without the lock, for the Log tab (AC-03)."""
        row = self.conn.execute(
            f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE {_WAITING} ORDER BY id LIMIT 1"
        ).fetchone()
        return None if row is None else _message(row)

    def last_happened(self, kind: str) -> datetime | None:
        """The moment the latest message of ``kind`` was written at — its cycle's, before it read
        what it tells — leaving out one set aside by hand, which never reached the user; None before
        the first: the day summary names what was told on Findings since the one before it
        (candidates-additions AC-10). Its moment, not its queueing, so a line written while it was
        being queued is named the next day rather than never."""
        row = self.conn.execute(
            "SELECT MAX(happened_at) FROM messages WHERE kind = ? AND set_aside_at IS NULL", (kind,)
        ).fetchone()
        return None if row is None or row[0] is None else datetime.fromisoformat(row[0])

    def waiting_count(self) -> int:
        """How many messages wait — a read, without the lock, for a log line."""
        row = self.conn.execute(f"SELECT COUNT(*) FROM messages WHERE {_WAITING}").fetchone()
        count: int = row[0]
        return count

    def set_aside(self, message_id: int, why: str) -> Message:
        """Take ``message_id`` out of the line, by hand: the chat refused it for good and every
        later message waits behind it (t11; runbook § A message refused for good). It stays in the
        outbox with ``why``, and its once-only key with it, so it is never queued again; it is never
        sent, and its ``carries`` are never applied — a Flag change it told is judged again at the
        next cycle and told in a message of its own (data-model.md § Set aside by hand). A run's
        failure or return set aside is not told again: the standing it reported has moved on.

        Refuses, changing nothing, a message that is not there, or delivered, or set aside already
        (:class:`SetAsideRefused`). Returns the message as it was."""
        if not why.strip():
            raise ValueError("a message is set aside with the reason why")
        with self._writing():
            row = self.conn.execute(
                f"SELECT {_MESSAGE_COLUMNS}, set_aside_at FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                raise SetAsideRefused(f"no message {message_id} in the outbox")
            message = _message(row)
            if message.delivered_at is not None:
                raise SetAsideRefused(
                    f"message {message_id} was delivered on {utc_text(message.delivered_at)}: "
                    "nothing to set aside"
                )
            if row[-1] is not None:
                raise SetAsideRefused(f"message {message_id} was set aside already, on {row[-1]}")
            self.conn.execute(
                "UPDATE messages SET set_aside_at = ?, set_aside_why = ? WHERE id = ?",
                (utcnow(), why.strip(), message_id),
            )
        return message

    def queued_keys(self, keys: Iterable[str]) -> frozenset[str]:
        """Which of ``keys`` were queued before, delivered or not — what a run asks before it
        judges what is news, as :meth:`queue` would refuse them anyway (data-model.md § Told
        once)."""
        wanted = sorted(set(keys))
        found: set[str] = set()
        for start in range(0, len(wanted), _KEYS_PER_READ):
            chunk = wanted[start : start + _KEYS_PER_READ]
            marks = ", ".join("?" * len(chunk))
            rows = self.conn.execute(
                f"SELECT once_key FROM messages WHERE once_key IN ({marks})", chunk
            ).fetchall()
            found.update(row[0] for row in rows)
        return frozenset(found)

    @contextmanager
    def sending(self, account_id: str) -> Iterator[Outbox]:
        """One run's send: the :class:`Outbox` that hands out the waiting messages, oldest first,
        and marks each one. ``account_id`` is the account whose Flags the deliveries record.

        :meth:`Outbox.next_waiting` takes the outbox's write lock and keeps it until that message is
        marked — delivered or refused — and the mark is committed; the next read takes it again. A
        writer waiting meanwhile — another process sending or queueing — gets the lock in a gap
        between a mark and the next read, or after the send: SQLite's wait polls, so a send with no
        pause of its own between messages usually keeps it for the whole drain. Either way the
        drain is held to the run's 15-second budget (sad §8), well inside the 30 seconds every
        connection waits for a lock (``migrations.BUSY_TIMEOUT_S``), so the writer is delayed, never
        refused. Whoever holds the lock reads the oldest message still waiting, so the order holds
        across processes, and a message is read and marked under one lock, so none is sent twice.

        The store's own writers, and a second send, refuse to run inside it
        (:class:`SendInProgress`): the send's lock is the only write transaction the connection may
        hold.
        """
        if self._outbox is not None:
            raise SendInProgress("a send is already open on this store")
        outbox = Outbox(self.conn, account_id, _FROM_SENDING)
        self._outbox = outbox
        try:
            yield outbox
        finally:
            outbox.close()
            self._outbox = None
            # Each mark committed itself: what is left is a read and its lock, released here.
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")

    # ---------------------------------------------------------- the Flags delivered
    def flags_delivered(self, account_id: str) -> dict[str, DeliveredFlag]:
        """The Flag last delivered for each of the account's holdings, by symbol."""
        rows = self.conn.execute(
            "SELECT symbol, flag, delivered_at, message_id, watch_told_on FROM flags_delivered "
            "WHERE account_id = ? ORDER BY symbol",
            (account_id,),
        ).fetchall()
        return {
            r[0]: DeliveredFlag(flag=r[1], delivered_at=r[2], message_id=r[3], watch_told_on=r[4])
            for r in rows
        }

    def told(self, account_id: str) -> Told:
        """What the user was told of each of the account's holdings, or will have been once every
        waiting message is delivered: the Flags delivered, then each waiting message's ``carries``
        in the outbox's order, by :func:`carried` — read as one snapshot (data-model.md § What
        counts as a change). A change is judged against this, so one waiting for the chat is not
        queued again at every cycle; it still counts as delivered only when the chat confirms it."""
        if self._outbox is not None:
            raise SendInProgress("what was told is read before the send, not inside it")
        with self.read_transaction():
            flags: dict[str, ToldFlag] = {
                symbol: ToldFlag(flag=row.flag, watch_told_on=row.watch_told_on)
                for symbol, row in self.flags_delivered(account_id).items()
            }
            waiting = self.waiting()
            # A message set aside told nothing: a start set aside is a start still to make.
            started = self.conn.execute(
                "SELECT EXISTS (SELECT 1 FROM messages "
                "WHERE carries IS NOT NULL AND set_aside_at IS NULL)"
            ).fetchone()[0]
        for message in waiting:
            for symbol, flag in message.carries or ():
                after = carried(flags.get(symbol), flag, message.happened_at)
                if after is None:
                    flags.pop(symbol, None)
                else:
                    flags[symbol] = after
        return Told(flags=flags, started=bool(started))

    # ------------------------------------------------------------- the processes
    def standing(self, process: NotifyProcess) -> Standing:
        """``process``'s standing: failing or well, and its last report."""
        row = self.conn.execute(
            "SELECT failing_since, failed_runs, check_uuid, reported_at, deadline, failing_kinds "
            "FROM processes WHERE process = ?",
            (process,),
        ).fetchone()
        if row is None:
            return Standing(process=process)
        return Standing(
            process=process,
            failing_since=row[0],
            failed_runs=row[1],
            check_uuid=row[2],
            reported_at=row[3],
            deadline=row[4],
            failing_kinds=None if row[5] is None else tuple(json.loads(row[5])),
        )

    def record_failure(
        self,
        process: NotifyProcess,
        build: Callable[[Standing], Outgoing],
        kinds: Collection[str],
    ) -> int | None:
        """A failed run of ``process``, its failure of the classes ``kinds`` (AC-07, AC-08; the
        owner, 2026-10-26): the first since the process was well is queued and starts the failing
        standing at the time it reports, its classes told; a later one bringing a class not told yet
        is queued too, its classes joining the told, the row's start and count going on; any other
        only counts.
        ``build`` writes the ``RUN_FAILED`` from the process's standing as read inside this write —
        well, or failing since when — so what it says is what the store decides; it is called only
        when a message is queued. The message's id, or None when nothing was queued."""
        classes = frozenset(kinds)
        if not classes or not all(classes):
            raise ValueError("a failure has a class, and each is named")
        with self._writing():
            standing = self.standing(process)
            told = frozenset(standing.failing_kinds or ())
            if standing.failing and classes <= told:
                self.conn.execute(
                    "UPDATE processes SET failed_runs = failed_runs + 1 WHERE process = ?",
                    (process,),
                )
                return None
            message = build(standing)
            _told_by_the_standing(message, "RUN_FAILED")
            if message.process != process:
                raise ValueError(f"a {process} failure, not {message.process}'s")
            now_told = json.dumps(sorted(told | classes))
            if standing.failing:
                self.conn.execute(
                    "UPDATE processes SET failed_runs = failed_runs + 1, failing_kinds = ? "
                    "WHERE process = ?",
                    (now_told, process),
                )
            else:
                self.conn.execute(
                    "INSERT INTO processes (process, failing_since, failed_runs, failing_kinds) "
                    "VALUES (?, ?, 1, ?) ON CONFLICT(process) DO UPDATE SET "
                    "failing_since = excluded.failing_since, failed_runs = 1, "
                    "failing_kinds = excluded.failing_kinds",
                    (process, utc_text(message.happened_at), now_told),
                )
            return _insert(self.conn, message, utcnow())

    def record_return(self, message: Outgoing) -> int | None:
        """A good run of ``message.process``: the first after failures queues ``message`` — its
        ``RUN_BACK``, written from :meth:`standing` — and clears the failing standing (AC-07,
        AC-08). A process already well queues nothing. The message's id, or None."""
        _told_by_the_standing(message, "RUN_BACK")
        with self._writing():
            if not self._failing(message.process):
                return None
            self.conn.execute(
                "UPDATE processes SET failing_since = NULL, failed_runs = 0, failing_kinds = NULL "
                "WHERE process = ?",
                (message.process,),
            )
            return _insert(self.conn, message, utcnow())

    def remember_check(self, process: NotifyProcess, check_uuid: str) -> None:
        """The watcher's id for ``process``'s check, looked up by its slug once and kept."""
        if not check_uuid:
            raise ValueError("a check's id is not empty")
        with self._writing():
            self.conn.execute(
                "INSERT INTO processes (process, check_uuid) VALUES (?, ?) "
                "ON CONFLICT(process) DO UPDATE SET check_uuid = excluded.check_uuid",
                (process, check_uuid),
            )

    def forget_check(self, process: NotifyProcess) -> None:
        """Drop the kept id of ``process``'s check — the watcher no longer knows it, or knows it as
        another check — so the next report looks it up again by its slug."""
        with self._writing():
            self.conn.execute(
                "UPDATE processes SET check_uuid = NULL WHERE process = ?", (process,)
            )

    def record_report(
        self, process: NotifyProcess, *, reported_at: datetime, deadline: datetime | None
    ) -> None:
        """A report the watcher accepted, and the deadline it now holds for the next one (AC-06):
        None when that is not known — the ping landed but the new timeout did not, and the one in
        force was not read. Called only on its acceptance: a report refused leaves the last one
        standing."""
        at = utc_text(reported_at)
        due = None if deadline is None else utc_text(deadline)
        if deadline is not None and deadline <= reported_at:
            raise ValueError(
                f"a deadline follows its report: {deadline} is not after {reported_at}"
            )
        with self._writing():
            self.conn.execute(
                "INSERT INTO processes (process, reported_at, deadline) VALUES (?, ?, ?) "
                "ON CONFLICT(process) DO UPDATE SET "
                "reported_at = excluded.reported_at, deadline = excluded.deadline",
                (process, at, due),
            )

    # ----------------------------------------------------------------- internals
    def _failing(self, process: NotifyProcess) -> bool:
        row = self.conn.execute(
            "SELECT failing_since FROM processes WHERE process = ?", (process,)
        ).fetchone()
        return row is not None and row[0] is not None

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """A write transaction (:meth:`Handle.write_transaction`), refused while this store's send
        is open: its lock is the connection's one transaction."""
        if self._outbox is not None:
            raise SendInProgress("the store writes nothing while its send is open; queue before it")
        with self.write_transaction():
            yield


class Outbox:
    """One run's send: had only from :meth:`NotificationStore.sending`, and usable only inside it.

    Each message goes through :meth:`next_waiting`, which takes the lock, then exactly one of
    :meth:`delivered` and :meth:`refused`, which commit the mark and release it.
    """

    def __init__(self, conn: sqlite3.Connection, account_id: str, key: object = None) -> None:
        if key is not _FROM_SENDING:
            raise TypeError("an Outbox is had only from NotificationStore.sending()")
        if not account_id:
            raise ValueError("deliveries record the Flags of an account")
        self._conn = conn
        self._account_id = account_id
        self._open = True
        # The message handed out under the lock held now; None between a mark and the next read.
        self._current: Message | None = None

    def close(self) -> None:
        self._open = False
        self._current = None

    def next_waiting(self) -> Message | None:
        """The oldest message still waiting, whichever process queued it; None when none waits. Takes
        the outbox's write lock, held until the message is marked."""
        if not self._open:
            raise RuntimeError("the outbox is used only inside its send")
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN IMMEDIATE")
        row = self._conn.execute(
            f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE {_WAITING} ORDER BY id LIMIT 1"
        ).fetchone()
        self._current = None if row is None else _message(row)
        return self._current

    def delivered(self, message_id: int) -> None:
        """The chat service confirmed ``message_id``: mark it delivered and apply its ``carries`` to
        the Flags delivered, both or neither, and commit (AC-02, AC-03). A failure — the commit
        included — leaves it waiting, and the next read hands it out again."""
        message = self._handed_out(message_id)
        now = utcnow()
        try:
            self._conn.execute(
                "UPDATE messages SET delivered_at = ?, attempts = attempts + 1 WHERE id = ?",
                (now, message_id),
            )
            if message.carries is not None:
                self._apply(message, now)
            self._conn.execute("COMMIT")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        finally:
            self._current = None

    def refused(self, message_id: int, error: str) -> None:
        """The chat service refused ``message_id``, or did not answer: it stays waiting, with one
        more attempt and the reason — redacted by the caller (sad §8) — and the mark is committed."""
        if not error:
            raise ValueError("a refusal has its reason")
        self._handed_out(message_id)
        try:
            self._conn.execute(
                "UPDATE messages SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                (error, message_id),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        finally:
            self._current = None

    def _handed_out(self, message_id: int) -> Message:
        """The message :meth:`next_waiting` handed out, still under the lock it took."""
        if not self._open:
            raise RuntimeError("the outbox is used only inside its send")
        current = self._current
        if current is None or not self._conn.in_transaction:
            raise RuntimeError("a message is marked only after next_waiting() hands it out")
        if message_id != current.id:
            raise ValueError(f"message {message_id} is not the one handed out ({current.id})")
        return current

    def _apply(self, message: Message, now: str) -> None:
        assert message.carries is not None
        for symbol, flag in message.carries:
            row = self._conn.execute(
                "SELECT flag, watch_told_on FROM flags_delivered "
                "WHERE account_id = ? AND symbol = ?",
                (self._account_id, symbol),
            ).fetchone()
            before = None if row is None else ToldFlag(flag=row[0], watch_told_on=row[1])
            after = carried(before, flag, message.happened_at)
            if after is None:
                self._conn.execute(
                    "DELETE FROM flags_delivered WHERE account_id = ? AND symbol = ?",
                    (self._account_id, symbol),
                )
                continue
            told_on = None if after.watch_told_on is None else after.watch_told_on.isoformat()
            self._conn.execute(
                "INSERT INTO flags_delivered "
                "(account_id, symbol, flag, delivered_at, message_id, watch_told_on) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(account_id, symbol) DO UPDATE SET "
                "flag = excluded.flag, delivered_at = excluded.delivered_at, "
                "message_id = excluded.message_id, watch_told_on = excluded.watch_told_on",
                (self._account_id, symbol, after.flag, now, message.id, told_on),
            )


def _told_by_the_standing(message: Outgoing, kind: MessageKind) -> None:
    """A run's failure and return are told by the process's standing, never by a key: a key queued
    before would leave the standing changed with no message queued."""
    if message.kind != kind:
        raise ValueError(f"this records a {kind} message, not {message.kind}")
    if message.once_key is not None:
        raise ValueError(f"a {kind} message is told by the standing, without a once-only key")


def _insert(conn: sqlite3.Connection, message: Outgoing, queued_at: str) -> int | None:
    carries = None if message.carries is None else json.dumps(dict(message.carries), sort_keys=True)
    cur = conn.execute(
        "INSERT INTO messages (process, kind, happened_at, queued_at, text, carries, once_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(once_key) DO NOTHING",
        (
            message.process,
            message.kind,
            utc_text(message.happened_at),
            queued_at,
            message.text,
            carries,
            message.once_key,
        ),
    )
    if cur.rowcount == 0:
        return None
    assert cur.lastrowid is not None
    return cur.lastrowid


def _message(row: Sequence[Any]) -> Message:
    carries = row[6]
    return Message(
        id=row[0],
        process=row[1],
        kind=row[2],
        happened_at=row[3],
        queued_at=row[4],
        text=row[5],
        carries=None if carries is None else json.loads(carries),
        once_key=row[7],
        delivered_at=row[8],
        attempts=row[9],
        last_error=row[10],
    )
