"""The notification store (Iter 7 t05; ADR 0022): the outbox, the Flags delivered and each
process's standing — the rules of data-model.md § Rules the stores keep that a schema cannot.

PRD AC-02 (a change is judged against what was delivered), AC-03 (none counts as delivered before
it was; what waits goes next, in order), AC-07 and AC-08 (one failure told, then one return), AC-18
(WATCH told once a New York day). Synthetic values only.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from trading_agent.notify.kinds import MAX_LENGTH, length
from trading_agent.state import migrations
from trading_agent.state.migrations import (
    apply_notifications_migrations,
    connect,
    utc_text,
    utcnow,
)
from trading_agent.state.notification_store import (
    DeliveredFlag,
    Message,
    NotificationStore,
    Outbox,
    Outgoing,
    SendInProgress,
    SetAsideRefused,
    Standing,
    Told,
    ToldFlag,
    carried,
)

ACCOUNT = "DU1000001"
OTHER = "DU1000002"
# 20:45 in New York on Monday 26 October — already Tuesday in UTC.
EVENING = datetime(2026, 10, 27, 0, 45, tzinfo=timezone.utc)
MORNING = datetime(2026, 10, 26, 13, 45, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "notifications.db"
    apply_notifications_migrations(path)
    return path


@pytest.fixture
def store(db: Path) -> Iterator[NotificationStore]:
    with NotificationStore(db) as s:
        yield s


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connections opened from here on give up on a lock at once, rather than after 30 seconds:
    whether a lock is held is then seen without waiting for it."""
    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.0)


def _msg(
    text: str = "a message",
    *,
    kind: str = "PRICE_REFUSED",
    process: str = "cycle",
    happened_at: datetime = MORNING,
    carries: object = None,
    once_key: str | None = None,
) -> Outgoing:
    return Outgoing.model_validate(
        {
            "process": process,
            "kind": kind,
            "happened_at": happened_at,
            "text": text,
            "carries": carries,
            "once_key": once_key,
        }
    )


def _fail(store: NotificationStore, message: Outgoing, *kinds: str) -> int | None:
    """``message`` as a failure's builder writes it, whatever the standing, of the classes ``kinds``."""
    return store.record_failure(message.process, lambda _standing: message, kinds)


def _flag(symbol: str, flag: str, at: datetime = MORNING) -> Outgoing:
    return _msg(f"{symbol} is {flag}", kind="FLAG", happened_at=at, carries={symbol: flag})


def _deliver_all(store: NotificationStore, account: str = ACCOUNT) -> list[int]:
    sent: list[int] = []
    with store.sending(account) as outbox:
        while (m := outbox.next_waiting()) is not None:
            sent.append(m.id)
            outbox.delivered(m.id)
    return sent


def _flags(store: NotificationStore, account: str = ACCOUNT) -> dict[str, str]:
    return {s: f.flag for s, f in store.flags_delivered(account).items()}


def _hold_a_read(db: Path) -> sqlite3.Connection:
    """Another process in the middle of a read: its shared lock lets a writer take the write lock
    but not commit."""
    reader = connect(db)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM messages").fetchone()
    return reader


def _trigger(db: Path, sql: str) -> None:
    conn = connect(db)
    try:
        with conn:
            conn.execute(sql)
    finally:
        conn.close()


# --------------------------------------------------------------------------- queueing
def test_queued_messages_wait_oldest_first_with_the_time_of_their_change(
    store: NotificationStore,
) -> None:
    ids = store.queue([_msg("first"), _msg("second", process="collection", happened_at=EVENING)])

    waiting = store.waiting()
    assert [m.id for m in waiting] == ids == sorted(ids)
    first, second = waiting
    assert (first.text, first.process, first.kind) == ("first", "cycle", "PRICE_REFUSED")
    assert second.happened_at == EVENING
    assert (first.delivered_at, first.attempts, first.last_error) == (None, 0, None)
    assert first.queued_at.tzinfo is not None


def test_a_change_from_another_zone_is_stored_in_utc_to_the_microsecond(
    store: NotificationStore, db: Path
) -> None:
    kyiv = timezone(timedelta(hours=2))
    store.queue([_msg(happened_at=datetime(2026, 10, 26, 15, 45, tzinfo=kyiv))])

    conn = connect(db)
    try:
        stored = conn.execute("SELECT happened_at FROM messages").fetchone()[0]
    finally:
        conn.close()
    assert stored == "2026-10-26T13:45:00.000000+00:00"


def test_one_time_format_for_every_moment() -> None:
    # Pinned to the microsecond, so a whole second still orders as text beside a fraction of one.
    assert utc_text(MORNING) == "2026-10-26T13:45:00.000000+00:00"
    assert utc_text(MORNING + timedelta(microseconds=5)) == "2026-10-26T13:45:00.000005+00:00"
    assert len(utcnow()) == len(utc_text(MORNING))
    with pytest.raises(ValueError, match="time zone"):
        utc_text(datetime(2026, 10, 26, 13, 45))


def test_a_once_only_key_queued_twice_stores_one_message(store: NotificationStore) -> None:
    key = "EARNINGS NUKO 2026-11-19"
    [first] = store.queue([_msg(kind="EARNINGS", once_key=key)])
    assert first is not None

    assert store.queue([_msg("again", kind="EARNINGS", once_key=key)]) == [None]
    # In one batch too, and from another process.
    second_key = "MINE NUKO 80 not a percent 2026-10-26T13:45:00+00:00"
    batch = store.queue(
        [
            _msg(kind="MINE_REFUSED", once_key=second_key),
            _msg(kind="MINE_REFUSED", once_key=second_key, process="collection"),
        ]
    )
    assert batch[0] is not None and batch[1] is None
    assert len(store.waiting()) == 2


def test_a_once_only_key_stays_told_after_delivery(store: NotificationStore) -> None:
    key = "EARNINGS NUKO 2026-11-19"
    store.queue([_msg(kind="EARNINGS", once_key=key)])
    _deliver_all(store)

    assert store.queue([_msg(kind="EARNINGS", once_key=key)]) == [None]
    # A moved date is a new episode, so a new key.
    assert store.queue([_msg(kind="EARNINGS", once_key="EARNINGS NUKO 2026-11-20")]) != [None]


def test_messages_without_a_key_are_each_queued(store: NotificationStore) -> None:
    ids = store.queue([_msg(), _msg()])
    assert None not in ids and len(set(ids)) == 2


def test_a_batch_is_queued_whole_or_not_at_all(store: NotificationStore, db: Path) -> None:
    _trigger(
        db,
        "CREATE TRIGGER refuse BEFORE INSERT ON messages WHEN NEW.text = 'second' "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END",
    )

    with pytest.raises(sqlite3.DatabaseError, match="refused"):
        store.queue([_msg("first"), _msg("second")])

    assert store.waiting() == []


def test_a_commit_that_fails_rolls_the_write_back(db: Path, impatient: None) -> None:
    with NotificationStore(db) as store:
        reader = _hold_a_read(db)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                store.queue([_msg("held back")])
        finally:
            reader.close()

        # Not left inside a transaction: the next write goes through.
        assert store.queue([_msg("next")]) != [None]
        assert [m.text for m in store.waiting()] == ["next"]


# ------------------------------------------------------------------ what can be queued
def test_the_limit_is_counted_as_the_chat_counts_it() -> None:
    emoji = "🔴"
    assert length(emoji) == 2
    _msg(emoji * (MAX_LENGTH // 2))
    # Within SQLite's cap in characters, beyond the chat's in UTF-16 units.
    with pytest.raises(ValidationError, match="UTF-16"):
        _msg(emoji * (MAX_LENGTH // 2 + 1))


@pytest.mark.parametrize(
    ("kind", "carries", "why"),
    [
        ("PRICE_REFUSED", {"NUKO": "OK"}, "delivers no Flag"),
        ("FLAG", None, "delivers the Flags it tells"),
        ("FLAG", {}, "at least one"),
        ("FLAG", {"NUKO": None}, "does not deliver None"),
        ("FLAG", {"NUKO": "NEW"}, "does not deliver NEW"),
        ("DAY_SUMMARY", {"NUKO": None}, "does not deliver None"),
        ("DAY_SUMMARY", {"NUKO": "NEW", "WEBO": "OK"}, "does not deliver NEW"),
        ("HOLDINGS", {"NUKO": "OK"}, "does not deliver OK"),
        ("HOLDINGS", {"NUKO": "WATCH", "WEBO": "STOP TRIGGERED"}, "STOP TRIGGERED, WATCH"),
        ("FLAG", (("NUKO", "OK"), ("NUKO", "WATCH")), "one Flag per holding"),
    ],
)
def test_each_kind_carries_only_its_own_flags(kind: str, carries: object, why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        _msg(kind=kind, carries=carries)


def test_what_a_holdings_message_and_a_summary_may_carry() -> None:
    _msg(kind="HOLDINGS")  # the empty reading: the holdings are kept, nothing delivered
    _msg(kind="HOLDINGS", carries={"WEBO": "NEW", "RUNE": None})
    _msg(kind="DAY_SUMMARY", carries={})  # a day with no holdings
    _msg(kind="DAY_SUMMARY", carries={"NUKO": "WATCH", "WEBO": "STOP TRIGGERED", "RUNE": "OK"})
    _msg(kind="DAY_SUMMARY")  # after a cycle that read no holdings: it delivers nothing (t12)


def test_what_a_message_carries_cannot_change_after_its_check() -> None:
    message = _msg(kind="HOLDINGS", carries={"WEBO": "NEW", "RUNE": None})

    assert message.carries == (("RUNE", None), ("WEBO", "NEW"))  # pairs, in symbol order
    assert isinstance(message.carries, tuple)
    with pytest.raises(ValidationError):
        message.carries = (("RUNE", "OK"),)  # type: ignore[misc]
    assert hash(message) == hash(_msg(kind="HOLDINGS", carries={"RUNE": None, "WEBO": "NEW"}))


@pytest.mark.parametrize(
    "change",
    [
        {"happened_at": datetime(2026, 10, 26, 13, 45)},  # no zone
        {"text": ""},
        {"text": " \n\t "},  # the chat refuses an empty text for good
        # Half a surrogate pair: pydantic refuses it, so SQLite never has to store it.
        {"text": "read /data/\udcff.db"},
        {"once_key": ""},
        {"carries": {"": "OK"}, "kind": "FLAG"},
        {"carries": {"NUKO": "SELL"}, "kind": "FLAG"},
        {"kind": "SELL"},
        {"process": "repair"},
    ],
)
def test_a_malformed_message_is_refused(change: dict[str, object]) -> None:
    fields: dict[str, object] = {
        "process": "cycle",
        "kind": "PRICE_REFUSED",
        "happened_at": MORNING,
        "text": "a message",
        **change,
    }
    with pytest.raises(ValidationError):
        Outgoing.model_validate(fields)


# ------------------------------------------------------- delivered means confirmed (AC-03)
def test_a_send_that_confirms_nothing_leaves_everything_waiting(store: NotificationStore) -> None:
    store.queue([_flag("NUKO", "STOP TRIGGERED")])

    with store.sending(ACCOUNT) as outbox:
        assert outbox.next_waiting() is not None

    [waiting] = store.waiting()
    assert waiting.delivered_at is None
    assert store.flags_delivered(ACCOUNT) == {}


def test_a_refusal_keeps_the_message_waiting_with_its_reason(store: NotificationStore) -> None:
    [mid] = store.queue([_flag("NUKO", "STOP TRIGGERED")])
    assert mid is not None

    with store.sending(ACCOUNT) as outbox:
        assert outbox.next_waiting() is not None
        outbox.refused(mid, "no answer within 10 s")
    with store.sending(ACCOUNT) as outbox:
        assert outbox.next_waiting() is not None
        outbox.refused(mid, "HTTP 502")

    [waiting] = store.waiting()
    assert (waiting.attempts, waiting.last_error, waiting.delivered_at) == (2, "HTTP 502", None)
    assert store.flags_delivered(ACCOUNT) == {}
    # The next run sends it, and the delivery counts as one more attempt.
    assert _deliver_all(store) == [mid]
    assert store.waiting() == []
    assert _flags(store) == {"NUKO": "STOP TRIGGERED"}


def test_an_error_during_the_send_marks_nothing_it_did_not_confirm(
    store: NotificationStore,
) -> None:
    first, second = store.queue([_flag("NUKO", "WATCH"), _flag("AAPL", "WATCH")])
    assert first is not None and second is not None

    with pytest.raises(TimeoutError), store.sending(ACCOUNT) as outbox:
        message = outbox.next_waiting()
        assert message is not None and message.id == first
        outbox.delivered(first)
        assert (nxt := outbox.next_waiting()) is not None and nxt.id == second
        raise TimeoutError("the chat did not answer")

    # What was confirmed stays confirmed; what was not waits, its Flag not delivered.
    assert [m.id for m in store.waiting()] == [second]
    assert _flags(store) == {"NUKO": "WATCH"}
    # And the lock went with the send.
    assert store.queue([_msg()]) != [None]


def test_delivery_applies_the_flags_it_carries(store: NotificationStore) -> None:
    [mid] = store.queue([_flag("NUKO", "STOP TRIGGERED")])
    _deliver_all(store)

    delivered = store.flags_delivered(ACCOUNT)
    assert list(delivered) == ["NUKO"]
    assert delivered["NUKO"].flag == "STOP TRIGGERED"
    assert delivered["NUKO"].message_id == mid
    assert store.waiting() == []


def test_the_flags_and_the_mark_are_one_transaction(store: NotificationStore, db: Path) -> None:
    [mid] = store.queue([_flag("NUKO", "STOP TRIGGERED")])
    assert mid is not None
    _trigger(
        db,
        "CREATE TRIGGER refuse BEFORE INSERT ON flags_delivered "
        "BEGIN SELECT RAISE(ABORT, 'the Flag could not be written'); END",
    )

    with store.sending(ACCOUNT) as outbox:
        assert outbox.next_waiting() is not None
        with pytest.raises(sqlite3.DatabaseError, match="could not be written"):
            outbox.delivered(mid)
        # Still waiting, inside the same send: the mark went back with the Flag.
        again = outbox.next_waiting()
        assert again is not None and again.id == mid and again.delivered_at is None

    assert [m.id for m in store.waiting()] == [mid]
    assert store.flags_delivered(ACCOUNT) == {}


def test_a_delivery_whose_commit_fails_stays_waiting(db: Path, impatient: None) -> None:
    with NotificationStore(db) as store:
        [mid] = store.queue([_flag("NUKO", "WATCH")])
        assert mid is not None
        with store.sending(ACCOUNT) as outbox:
            assert outbox.next_waiting() is not None
            reader = _hold_a_read(db)
            try:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    outbox.delivered(mid)
            finally:
                reader.close()
            # Sent but not marked: the next read hands it out again (at least once, sad §8).
            again = outbox.next_waiting()
            assert again is not None and again.id == mid
            outbox.delivered(mid)

        assert store.waiting() == []
        assert _flags(store) == {"NUKO": "WATCH"}


def test_a_refusal_whose_commit_fails_leaves_the_message_as_it_was(
    db: Path, impatient: None
) -> None:
    with NotificationStore(db) as store:
        [mid] = store.queue([_msg()])
        assert mid is not None
        with store.sending(ACCOUNT) as outbox:
            assert outbox.next_waiting() is not None
            reader = _hold_a_read(db)
            try:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    outbox.refused(mid, "HTTP 502")
            finally:
                reader.close()

        [waiting] = store.waiting()
        assert (waiting.attempts, waiting.last_error) == (0, None)


def test_a_message_is_marked_once_and_only_as_handed_out(store: NotificationStore) -> None:
    first, second = store.queue([_msg(), _msg()])
    assert first is not None and second is not None
    with store.sending(ACCOUNT) as outbox:
        with pytest.raises(RuntimeError, match="after next_waiting"):
            outbox.delivered(first)
        assert outbox.next_waiting() is not None
        with pytest.raises(ValueError, match="not the one handed out"):
            outbox.delivered(second)
        with pytest.raises(ValueError, match="its reason"):
            outbox.refused(first, "")
        outbox.delivered(first)
        with pytest.raises(RuntimeError, match="after next_waiting"):
            outbox.delivered(first)
        with pytest.raises(RuntimeError, match="after next_waiting"):
            outbox.refused(first, "late")

    assert [m.id for m in store.waiting()] == [second]


def test_the_outbox_comes_only_from_a_send_and_works_only_inside_it(
    store: NotificationStore,
) -> None:
    with store.sending(ACCOUNT) as outbox:
        pass
    with pytest.raises(RuntimeError, match="only inside its send"):
        outbox.next_waiting()
    with pytest.raises(RuntimeError, match="only inside its send"):
        outbox.delivered(1)
    with pytest.raises(TypeError, match="only from NotificationStore.sending"):
        Outbox(store.conn, ACCOUNT)
    with pytest.raises(ValueError, match="an account"):
        with store.sending(""):
            pass
    # Refused before anything was held: the store writes on.
    assert store.queue([_msg()]) != [None]


def test_the_store_writes_nothing_while_its_send_is_open(store: NotificationStore) -> None:
    [mid] = store.queue([_msg()])
    with store.sending(ACCOUNT) as outbox:
        message = outbox.next_waiting()
        writers = [
            lambda: store.queue([_msg("more")]),
            lambda: _fail(store, _msg(kind="RUN_FAILED"), "broker"),
            lambda: store.record_return(_msg(kind="RUN_BACK")),
            lambda: store.remember_check("cycle", "5f1c-check"),
            lambda: store.record_report(
                "cycle", reported_at=MORNING, deadline=MORNING + timedelta(hours=2)
            ),
        ]
        for write in writers:
            with pytest.raises(SendInProgress, match="queue before it"):
                write()
        with pytest.raises(SendInProgress, match="already open"):
            with store.sending(ACCOUNT):
                pass
        # The send itself goes on.
        assert message is not None and message.id == mid
        outbox.delivered(mid)

    assert store.waiting() == []
    assert store.standing("cycle") == Standing(process="cycle")
    # Closed, the store writes again.
    assert store.queue([_msg()]) != [None]


# --------------------------------------------------------- the Flags delivered (AC-02)
def test_a_holdings_message_delivers_new_holdings_and_removes_gone_ones(
    store: NotificationStore,
) -> None:
    store.queue([_flag("RUNE", "OK"), _flag("WEBO", "WATCH")])
    _deliver_all(store)

    store.queue([_msg(kind="HOLDINGS", carries={"NUKO": "NEW", "RUNE": None})])
    _deliver_all(store)

    assert _flags(store) == {"NUKO": "NEW", "WEBO": "WATCH"}


def test_the_empty_reading_delivers_nothing(store: NotificationStore) -> None:
    store.queue([_flag("RUNE", "OK")])
    _deliver_all(store)

    store.queue([_msg("the broker listed none", kind="HOLDINGS")])
    _deliver_all(store)

    assert _flags(store) == {"RUNE": "OK"}


def test_a_day_summary_delivers_every_flag_as_it_stands(store: NotificationStore) -> None:
    store.queue([_flag("NUKO", "WATCH"), _flag("WEBO", "STOP TRIGGERED")])
    _deliver_all(store)

    # NUKO went back to OK, untold on its own (AC-18); the summary delivers it.
    store.queue(
        [_msg("the day", kind="DAY_SUMMARY", carries={"NUKO": "OK", "WEBO": "STOP TRIGGERED"})]
    )
    _deliver_all(store)

    assert _flags(store) == {"NUKO": "OK", "WEBO": "STOP TRIGGERED"}


def test_a_watch_delivered_records_its_new_york_day_and_keeps_it(
    store: NotificationStore,
) -> None:
    # Monday 20:45 in New York is Tuesday in UTC: the day is New York's (AC-18).
    store.queue([_flag("NUKO", "WATCH", at=EVENING)])
    _deliver_all(store)
    assert store.flags_delivered(ACCOUNT)["NUKO"].watch_told_on == date(2026, 10, 26)

    # Any other Flag delivered keeps the day WATCH was last told.
    store.queue([_flag("NUKO", "STOP TRIGGERED", at=EVENING + timedelta(hours=13))])
    store.queue([_msg(kind="DAY_SUMMARY", carries={"NUKO": "OK"})])
    _deliver_all(store)
    kept = store.flags_delivered(ACCOUNT)["NUKO"]
    assert (kept.flag, kept.watch_told_on) == ("OK", date(2026, 10, 26))

    store.queue([_flag("NUKO", "WATCH", at=EVENING + timedelta(days=1))])
    _deliver_all(store)
    assert store.flags_delivered(ACCOUNT)["NUKO"].watch_told_on == date(2026, 10, 27)


def test_a_new_holding_has_no_watch_day(store: NotificationStore) -> None:
    store.queue([_msg(kind="HOLDINGS", carries={"NUKO": "NEW"})])
    _deliver_all(store)
    flag = store.flags_delivered(ACCOUNT)["NUKO"]
    assert isinstance(flag, DeliveredFlag)
    assert (flag.flag, flag.watch_told_on) == ("NEW", None)


def test_flags_are_delivered_per_account(store: NotificationStore) -> None:
    store.queue([_flag("NUKO", "WATCH")])
    _deliver_all(store, OTHER)

    assert store.flags_delivered(ACCOUNT) == {}
    assert _flags(store, OTHER) == {"NUKO": "WATCH"}


# ------------------------------------------------------------- what was told (Iter 7 t09)
def test_told_is_the_flags_delivered_with_what_waits_on_top(store: NotificationStore) -> None:
    store.queue([_flag("NUKO", "OK"), _msg(kind="HOLDINGS", carries={"WEBO": "NEW"})])
    _deliver_all(store)
    store.queue(
        [
            _flag("NUKO", "WATCH", at=EVENING),
            _msg(kind="HOLDINGS", carries={"WEBO": None, "RUNE": "NEW"}),
            _msg("a refusal"),  # carries nothing: no part of what was told
        ]
    )

    assert store.told(ACCOUNT) == Told(
        flags={
            "NUKO": ToldFlag(flag="WATCH", watch_told_on=date(2026, 10, 26)),
            "RUNE": ToldFlag(flag="NEW"),
        },
        started=True,
    )
    assert _flags(store) == {"NUKO": "OK", "WEBO": "NEW"}  # still delivered only on confirmation
    assert not store.conn.in_transaction


def test_nothing_is_told_before_the_first_message_carrying_flags(store: NotificationStore) -> None:
    assert store.told(ACCOUNT) == Told(flags={}, started=False)
    store.queue([_msg("a refusal")])
    assert not store.told(ACCOUNT).started
    store.queue([_msg(kind="DAY_SUMMARY")])  # after a cycle that read nothing: nothing told
    assert not store.told(ACCOUNT).started
    store.queue([_msg(kind="DAY_SUMMARY", carries={})])  # an empty account's summary
    assert store.told(ACCOUNT) == Told(flags={}, started=True)


def test_told_is_read_before_a_send_not_inside_it(store: NotificationStore) -> None:
    with store.sending(ACCOUNT), pytest.raises(SendInProgress, match="before the send"):
        store.told(ACCOUNT)


def test_carried_is_the_one_rule_of_a_delivery() -> None:
    watched = ToldFlag(flag="WATCH", watch_told_on=date(2026, 10, 23))
    assert carried(watched, None, MORNING) is None
    assert carried(None, "WATCH", EVENING) == ToldFlag(
        flag="WATCH", watch_told_on=date(2026, 10, 26)
    )
    assert carried(watched, "OK", MORNING) == ToldFlag(
        flag="OK", watch_told_on=date(2026, 10, 23)
    )
    assert carried(None, "NEW", MORNING) == ToldFlag(flag="NEW")


# ------------------------------------------------- two processes sending at once (sad §4)
def test_the_lock_is_held_from_a_read_to_its_mark(db: Path, impatient: None) -> None:
    with NotificationStore(db) as sender, NotificationStore(db) as other:
        first, second, _ = sender.queue([_msg("1"), _msg("2"), _msg("3")])
        assert first is not None and second is not None
        with sender.sending(ACCOUNT) as outbox:
            # Nothing held before the first read: another process queues.
            assert other.queue([_msg("4")]) != [None]

            assert (message := outbox.next_waiting()) is not None and message.id == first
            # Read and not yet marked: another process can neither send nor queue.
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                with other.sending(ACCOUNT) as theirs:
                    theirs.next_waiting()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.queue([_msg("5")])

            outbox.delivered(first)
            # Marked: free until the next read, and whoever reads next reads the next oldest.
            with other.sending(ACCOUNT) as theirs:
                assert (taken := theirs.next_waiting()) is not None and taken.id == second
                theirs.delivered(second)
            assert (nxt := outbox.next_waiting()) is not None and nxt.text == "3"

    with NotificationStore(db) as s:
        assert [m.text for m in s.waiting()] == ["3", "4"]


def test_two_processes_draining_at_once_never_send_one_message_twice(db: Path) -> None:
    with NotificationStore(db) as s:
        ids = s.queue([_msg(str(n)) for n in range(40)])
    sent: list[tuple[str, int]] = []
    errors: list[BaseException] = []

    def drain(name: str) -> None:
        try:
            with NotificationStore(db) as s, s.sending(ACCOUNT) as outbox:
                while (message := outbox.next_waiting()) is not None:
                    sent.append((name, message.id))  # under the lock, so in the order sent
                    outbox.delivered(message.id)
        except BaseException as exc:  # handed to the main thread, which fails the test
            errors.append(exc)
            raise

    threads = [threading.Thread(target=drain, args=(n,)) for n in ("cycle", "collection")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert not errors
    order = [mid for _, mid in sent]
    assert order == ids  # each exactly once, oldest first across both
    with NotificationStore(db) as s:
        assert s.waiting() == []


# --------------------------------------------------- failing and back (AC-07, AC-08)
def test_a_process_never_seen_is_well(store: NotificationStore) -> None:
    assert store.standing("cycle") == Standing(process="cycle")
    assert not store.standing("cycle").failing


def test_the_first_failure_is_told_and_later_ones_only_count(store: NotificationStore) -> None:
    failed = _msg("broker unreachable", kind="RUN_FAILED", happened_at=MORNING)
    first = _fail(store, failed, "broker")
    assert first is not None

    later = MORNING + timedelta(hours=1)
    assert (
        _fail(store, _msg("again", kind="RUN_FAILED", happened_at=later), "broker") is None
    )
    assert (
        _fail(store, _msg("again", kind="RUN_FAILED", happened_at=later), "broker") is None
    )

    standing = store.standing("cycle")
    assert standing.failing and standing.failing_since == MORNING
    assert standing.failed_runs == 3
    assert [m.id for m in store.waiting()] == [first]


def test_the_first_good_run_after_failures_is_told_and_clears_them(
    store: NotificationStore,
) -> None:
    _fail(store, _msg(kind="RUN_FAILED"), "broker")
    _fail(store, _msg(kind="RUN_FAILED"), "broker")

    back = store.record_return(_msg("back; 2 cycles lost", kind="RUN_BACK"))

    assert back is not None
    assert store.standing("cycle") == Standing(process="cycle")
    assert [m.kind for m in store.waiting()] == ["RUN_FAILED", "RUN_BACK"]
    # Well already: a good run tells nothing.
    assert store.record_return(_msg(kind="RUN_BACK")) is None
    # And a new failure starts a new episode.
    assert _fail(store, _msg(kind="RUN_FAILED"), "broker") is not None


def test_a_class_not_told_in_the_row_is_told_once_more(store: NotificationStore) -> None:
    # AC-07, the owner, 2026-10-26: the tabs, then the broker, then each again, and both at once.
    first = _fail(store, _msg("tabs", kind="RUN_FAILED"), "tabs")
    later = MORNING + timedelta(hours=1)
    broker = _fail(store, _msg("broker", kind="RUN_FAILED", happened_at=later), "broker")
    for again in ("tabs", "broker", "tabs"):
        assert _fail(store, _msg(again, kind="RUN_FAILED", happened_at=later), again) is None

    assert first is not None and broker is not None
    assert [m.text for m in store.waiting()] == ["tabs", "broker"]
    standing = store.standing("cycle")
    # The row goes on: its start is the first failure's, its count every one of them.
    assert (standing.failing_since, standing.failed_runs, standing.failing_kinds) == (
        MORNING,
        5,
        ("broker", "tabs"),
    )
    # The good run tells the whole row once, and clears the classes with it.
    assert store.record_return(_msg("back", kind="RUN_BACK")) is not None
    assert store.standing("cycle") == Standing(process="cycle")
    assert [m.kind for m in store.waiting()] == ["RUN_FAILED", "RUN_FAILED", "RUN_BACK"]


def test_a_failure_of_several_classes_is_told_when_any_is_new(store: NotificationStore) -> None:
    # The collection: the SEC, then the SEC and earnings, then the SEC, then earnings alone.
    told = [
        _fail(store, _msg(f"night {n}", kind="RUN_FAILED", process="collection"), *classes)
        for n, classes in enumerate(
            (("check:sec",), ("check:sec", "check:earnings"), ("check:sec",), ("check:earnings",))
        )
    ]
    assert [t is not None for t in told] == [True, True, False, False]
    assert store.standing("collection").failing_kinds == ("check:earnings", "check:sec")


def test_the_builder_sees_the_standing_read_inside_the_write(store: NotificationStore) -> None:
    # The message says what the store decides: well for the first, failing since when after it.
    seen: list[Standing] = []

    def build(standing: Standing) -> Outgoing:
        seen.append(standing)
        return _msg(f"seen {len(seen)}", kind="RUN_FAILED")

    store.record_failure("cycle", build, {"tabs"})
    store.record_failure("cycle", build, {"tabs"})  # counted: the builder is not called
    store.record_failure("cycle", build, {"broker"})
    assert [s.failing for s in seen] == [False, True]
    assert (seen[1].failing_since, seen[1].failed_runs, seen[1].failing_kinds) == (
        MORNING,
        2,
        ("tabs",),
    )


def test_a_failure_has_named_classes_and_its_own_process(store: NotificationStore) -> None:
    with pytest.raises(ValueError, match="has a class"):
        _fail(store, _msg(kind="RUN_FAILED"))
    with pytest.raises(ValueError, match="each is named"):
        _fail(store, _msg(kind="RUN_FAILED"), "")
    with pytest.raises(ValueError, match="a collection failure, not cycle's"):
        store.record_failure("collection", lambda _s: _msg(kind="RUN_FAILED"), {"crash"})
    assert not store.standing("cycle").failing and not store.standing("collection").failing


def test_each_process_has_its_own_standing(store: NotificationStore) -> None:
    _fail(store, _msg(kind="RUN_FAILED", process="collection"), "broker")

    assert store.standing("collection").failing
    assert not store.standing("cycle").failing
    assert store.record_return(_msg(kind="RUN_BACK", process="selection")) is None
    assert store.standing("collection").failed_runs == 1


def test_failure_and_return_take_their_own_kinds_and_no_key(store: NotificationStore) -> None:
    with pytest.raises(ValueError, match="RUN_FAILED"):
        _fail(store, _msg(kind="RUN_BACK"), "broker")
    with pytest.raises(ValueError, match="RUN_BACK"):
        store.record_return(_msg(kind="RUN_FAILED"))
    # A key queued before would change the standing with no message told.
    with pytest.raises(ValueError, match="once-only key"):
        _fail(store, _msg(kind="RUN_FAILED", once_key="cycle failed"), "broker")
    _fail(store, _msg(kind="RUN_FAILED"), "broker")
    with pytest.raises(ValueError, match="once-only key"):
        store.record_return(_msg(kind="RUN_BACK", once_key="cycle back"))

    assert store.standing("cycle").failed_runs == 1
    assert [m.kind for m in store.waiting()] == ["RUN_FAILED"]


def test_a_failed_selection_is_not_told_by_the_standing(store: NotificationStore) -> None:
    # Its attempts are a day apart, each with its own next try: each is queued with its own key
    # (data-model.md § Failing and back), never through the standing.
    with pytest.raises(ValueError, match="RUN_FAILED message, not SELECTION"):
        _fail(store, _msg(kind="SELECTION", process="selection"), "broker")
    assert not store.standing("selection").failing


def test_the_keys_queued_before_are_found_delivered_or_not(store: NotificationStore) -> None:
    store.queue([_msg("one", once_key="TRAIL NUKO 1"), _msg("two", once_key="TRAIL KO 2")])
    with store.sending(ACCOUNT) as outbox:
        first = outbox.next_waiting()
        assert first is not None
        outbox.delivered(first.id)
    many = [f"TRAIL X {i}" for i in range(1_200)]  # past one read's parameters
    found = store.queued_keys(["TRAIL NUKO 1", "TRAIL KO 2", "TRAIL TSM 3", *many])
    assert found == {"TRAIL NUKO 1", "TRAIL KO 2"}
    assert store.queued_keys([]) == frozenset()


# ----------------------------------------------------------------------- reports (AC-06)
def test_a_report_records_its_time_and_deadline_and_keeps_the_check(
    store: NotificationStore,
) -> None:
    store.remember_check("collection", "5f1c-check")
    deadline = MORNING + timedelta(hours=25)
    store.record_report("collection", reported_at=MORNING, deadline=deadline)

    standing = store.standing("collection")
    assert standing.check_uuid == "5f1c-check"
    assert (standing.reported_at, standing.deadline) == (MORNING, deadline)

    later = MORNING + timedelta(days=1)
    store.record_report("collection", reported_at=later, deadline=later + timedelta(hours=25))
    assert store.standing("collection").check_uuid == "5f1c-check"
    assert store.standing("collection").reported_at == later


def test_a_report_on_a_failing_process_keeps_its_failure(store: NotificationStore) -> None:
    _fail(store, _msg(kind="RUN_FAILED", process="collection"), "broker")
    store.record_report("collection", reported_at=MORNING, deadline=MORNING + timedelta(hours=1))
    assert store.standing("collection").failed_runs == 1


def test_a_report_s_deadline_follows_it_and_a_check_has_an_id(store: NotificationStore) -> None:
    with pytest.raises(ValueError, match="deadline"):
        store.record_report("cycle", reported_at=MORNING, deadline=MORNING)
    with pytest.raises(ValueError, match="time zone"):
        store.record_report(
            "cycle",
            reported_at=datetime(2026, 10, 26, 13, 45),
            deadline=datetime(2026, 10, 26, 15, 45),
        )
    with pytest.raises(ValueError, match="not empty"):
        store.remember_check("cycle", "")
    assert store.standing("cycle") == Standing(process="cycle")


def test_a_report_whose_deadline_is_not_known_stores_none(store: NotificationStore) -> None:
    # The ping landed, the new timeout did not, and the one in force was not read (t11's review):
    # an unknown deadline, never the one intended.
    store.record_report("cycle", reported_at=MORNING, deadline=MORNING + timedelta(hours=2))
    store.record_report("cycle", reported_at=MORNING + timedelta(hours=1), deadline=None)
    standing = store.standing("cycle")
    assert (standing.reported_at, standing.deadline) == (MORNING + timedelta(hours=1), None)


def test_a_forgotten_check_is_looked_up_again(store: NotificationStore) -> None:
    store.remember_check("cycle", "5f1c-check")
    store.record_report("cycle", reported_at=MORNING, deadline=MORNING + timedelta(hours=2))
    store.forget_check("cycle")
    standing = store.standing("cycle")
    assert standing.check_uuid is None
    assert standing.reported_at == MORNING  # the report stands
    store.forget_check("selection")  # a process never seen: nothing to forget
    assert store.standing("selection") == Standing(process="selection")


def test_the_waiting_are_counted(store: NotificationStore) -> None:
    assert store.waiting_count() == 0
    store.queue([_msg("one"), _msg("two")])
    _deliver_all(store)
    store.queue([_msg("three")])
    assert store.waiting_count() == len(store.waiting()) == 1


def test_a_stored_message_reads_back_as_queued(store: NotificationStore) -> None:
    store.queue([_msg(kind="HOLDINGS", carries={"WEBO": "NEW", "RUNE": None}, once_key="k")])
    [message] = store.waiting()
    assert isinstance(message, Message)
    assert message.carries == (("RUNE", None), ("WEBO", "NEW"))
    assert message.once_key == "k"


# ------------------------------------------------------- set aside by hand (version 2, t14)
def test_a_message_set_aside_leaves_the_line_and_is_never_sent(store: NotificationStore) -> None:
    # The chat refused the head for good; every later message waited behind it (t11).
    stuck, behind = store.queue([_msg("refused for good"), _msg("behind it")])
    assert stuck is not None and behind is not None
    with store.sending(ACCOUNT) as outbox:
        head = outbox.next_waiting()
        assert head is not None and head.id == stuck
        outbox.refused(stuck, "Bad Request: message text is empty")

    set_aside = store.set_aside(stuck, "set aside by hand")
    assert set_aside.id == stuck and set_aside.last_error == "Bad Request: message text is empty"
    assert [m.id for m in store.waiting()] == [behind]
    assert store.waiting_count() == 1
    oldest = store.oldest_waiting()
    assert oldest is not None and oldest.id == behind
    assert _deliver_all(store) == [behind]
    assert store.waiting_count() == 0


def test_a_flag_set_aside_is_not_told_so_the_change_is_judged_again(
    store: NotificationStore,
) -> None:
    store.queue([_flag("NUKO", "OK")])
    _deliver_all(store)
    (stop,) = store.queue([_flag("NUKO", "STOP TRIGGERED", at=EVENING)])
    assert stop is not None
    assert store.told(ACCOUNT).flags["NUKO"].flag == "STOP TRIGGERED"  # waiting counts as told

    store.set_aside(stop, "set aside by hand")
    # Its carries are never applied: what was told is OK again, so the next cycle tells the stop
    # afresh, in a message of its own; nothing was delivered meanwhile.
    assert store.told(ACCOUNT).flags["NUKO"].flag == "OK"
    assert _flags(store) == {"NUKO": "OK"}
    assert _deliver_all(store) == []
    assert _flags(store) == {"NUKO": "OK"}


def test_a_start_set_aside_is_no_start(store: NotificationStore) -> None:
    (start,) = store.queue([_msg(kind="HOLDINGS", carries={"WEBO": "NEW"})])
    assert start is not None and store.told(ACCOUNT).started
    store.set_aside(start, "set aside by hand")
    assert store.told(ACCOUNT) == Told(flags={}, started=False)


def test_a_message_set_aside_keeps_its_once_only_key(store: NotificationStore) -> None:
    (earnings,) = store.queue([_msg(kind="EARNINGS", once_key="EARNINGS NUKO 2026-11-19")])
    assert earnings is not None
    store.set_aside(earnings, "set aside by hand")
    assert store.queue([_msg(kind="EARNINGS", once_key="EARNINGS NUKO 2026-11-19")]) == [None]
    assert store.queued_keys(["EARNINGS NUKO 2026-11-19"]) == {"EARNINGS NUKO 2026-11-19"}


def test_setting_aside_refuses_what_is_not_waiting(store: NotificationStore, db: Path) -> None:
    delivered, waiting = store.queue([_msg("delivered"), _msg("waiting")])
    assert delivered is not None and waiting is not None
    with store.sending(ACCOUNT) as outbox:
        head = outbox.next_waiting()
        assert head is not None
        outbox.delivered(head.id)
    store.set_aside(waiting, "set aside by hand")

    with pytest.raises(SetAsideRefused, match=r"no message 99 in the outbox"):
        store.set_aside(99, "set aside by hand")
    with pytest.raises(SetAsideRefused, match=rf"message {delivered} was delivered on "):
        store.set_aside(delivered, "set aside by hand")
    with pytest.raises(SetAsideRefused, match=rf"message {waiting} was set aside already, on "):
        store.set_aside(waiting, "again")
    with pytest.raises(ValueError, match="the reason why"):
        store.set_aside(waiting, "  ")
    conn = connect(db)
    try:
        rows = conn.execute("SELECT id, set_aside_why FROM messages ORDER BY id").fetchall()
    finally:
        conn.close()
    assert rows == [(delivered, None), (waiting, "set aside by hand")]


def test_nothing_is_set_aside_while_the_send_is_open(store: NotificationStore) -> None:
    (one,) = store.queue([_msg()])
    assert one is not None
    with store.sending(ACCOUNT), pytest.raises(SendInProgress):
        store.set_aside(one, "set aside by hand")
