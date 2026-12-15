"""The collection and the selection notify (Iter 7 t13; iter7-notifications sad §6 flow 5, §4;
PRD AC-08, AC-14, AC-16, AC-19; Iter 4 PRD N7).

Each daily run ends in the frame every run ends with (``notify.ending.finish``): what it has to say,
read back from its own records, queued in ``notifications.db`` — never ``state.db`` — what waits
sent, and the run reported to its own check. Recorded answers and a fake clock: no network.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.candidates_data import write_selection
from tests.test_fetch import FakeClock
from tests.test_notify_send import PING_KEY, PINGED, SEND, UUID, _checks, _confirmed, _json, _settings
from trading_agent import collect as collect_module
from trading_agent import selection as select_module
from trading_agent.config import PathsConfig, Settings, build_settings
from trading_agent.fetch import Fetcher, Recorded, Replay
from trading_agent.notify import ending
from trading_agent.state.candidate_store import CandidateStore
from trading_agent.state.disclosure_store import Check, DisclosureStore, Source
from trading_agent.state.migrations import (
    apply_candidates_migrations,
    apply_disclosures_migrations,
    apply_notifications_migrations,
)
from trading_agent.state.notification_store import NotificationStore, Outgoing

ROOT = Path(__file__).resolve().parents[1]

PING_COLLECT = "https://hc-ping.com/***/trading-collect"
LOOK_UP_COLLECT = "https://healthchecks.io/api/v3/checks/?slug=trading-collect"
PING_SELECT = "https://hc-ping.com/***/trading-select"
LOOK_UP_SELECT = "https://healthchecks.io/api/v3/checks/?slug=trading-select"
UPDATE = f"https://healthchecks.io/api/v3/checks/{UUID}"

# Monday 26 October 2026: the collection starts at 03:30 Berlin (CET since the 25th), 04:30 Kyiv,
# and its last step runs ten minutes later.
STARTED = datetime(2026, 10, 26, 2, 30, tzinfo=UTC)
AT = STARTED + timedelta(minutes=10)
# Its next start is Tuesday's 03:30 Berlin; the deadline adds its usual two hours (t14, after the
# review of PR #134) and 15 of grace.
NEXT_COLLECTION = datetime(2026, 10, 27, 2, 30, tzinfo=UTC)
COLLECTION_DEADLINE = NEXT_COLLECTION + timedelta(minutes=2 * 60 + 15)
# A check's reason as the collection records it (`sec.filing.why`), and its words in a message.
SEC_REFUSED = "FetchError: sec: refused with HTTP 503 (https://www.sec.gov/Archives/edgar/daily-index/)"
SEC_WORDS = "SEC refused with HTTP 503"
NOVEMBER = "2026-11"
SATURDAY = date(2026, 11, 7)  # November's first Saturday: its selection is due
WHY_SELECTION = "the SEC: refused with HTTP 503 (https://www.sec.gov/files/companyfacts.zip)"
SELECTION_WORDS = "the SEC: refused with HTTP 503"

Routes = dict[str, Recorded | Sequence[Recorded]]


def _check(slug: str) -> dict[str, object]:
    return {"name": slug, "slug": slug, "uuid": UUID, "timeout": 3600, "grace": 900}


def _reports(process: str) -> Routes:
    """The whole report of a process whose check is not looked up yet."""
    slug, ping, look_up = {
        "collection": ("trading-collect", PING_COLLECT, LOOK_UP_COLLECT),
        "selection": ("trading-select", PING_SELECT, LOOK_UP_SELECT),
    }[process]
    return {ping: PINGED, look_up: _checks(_check(slug)), UPDATE: _json(_check(slug))}


def kyiv(day: date, hour: int = 10, minute: int = 0) -> datetime:
    """``day`` at ``hour`` in Kyiv (EET from 25 October), in UTC."""
    return datetime(day.year, day.month, day.day, hour - 2, minute, tzinfo=UTC)


@pytest.fixture
def quiet(valid_yaml: Path, env_file: Path, tmp_path: Path) -> Settings:
    """As shipped, notifications off: no bot token, no chat id (AC-19)."""
    base = build_settings(valid_yaml, env_file)
    data = tmp_path / "data"
    data.mkdir()
    paths = PathsConfig(
        state_db=data / "state.db",
        disclosures_db=data / "disclosures.db",
        candidates_db=data / "candidates.db",
        notifications_db=data / "notifications.db",
        logs_dir=tmp_path / "logs",
    )
    return base.model_copy(update={"paths": paths})


@pytest.fixture
def settings(quiet: Settings) -> Settings:
    """The host's: the bot, the chat, and the watcher's two keys."""
    return _settings(quiet)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def fetcher_for(settings: Settings, clock: FakeClock) -> Callable[[Routes], tuple[Fetcher, Replay]]:
    def _make(routes: Routes) -> tuple[Fetcher, Replay]:
        replay = Replay(routes)
        return Fetcher(settings, replay=replay, clock=clock, sleep=clock.sleep), replay

    return _make


@pytest.fixture
def outbox(settings: Settings) -> Iterator[NotificationStore]:
    apply_notifications_migrations(settings.paths.notifications_db)
    with NotificationStore(settings.paths.notifications_db) as store:
        yield store


@pytest.fixture
def disclosures(settings: Settings) -> Iterator[DisclosureStore]:
    apply_disclosures_migrations(settings.paths.disclosures_db)
    with DisclosureStore(settings.paths.disclosures_db) as store:
        yield store


@pytest.fixture
def candidates(settings: Settings) -> Iterator[CandidateStore]:
    apply_candidates_migrations(settings.paths.candidates_db)
    with CandidateStore(settings.paths.candidates_db) as store:
        yield store


def _sent(replay: Replay) -> list[str]:
    return [json.loads(s.content)["text"] for s in replay.seen if s.url == SEND]


def _events(logs: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e for e in logs if e["event"] == name]


def _at(moment: datetime) -> Callable[[], datetime]:
    return lambda: moment


# ------------------------------------------------------------------------------ the collection


def _collection(store: DisclosureStore, started: datetime, *failed: str) -> None:
    """A collection begun at ``started``: the SEC's check failed with each of ``failed``, or OK."""
    collection_id = store.start_collection()
    store.conn.execute(
        "UPDATE collections SET started_at = ? WHERE id = ?", (started.isoformat(), collection_id)
    )
    store.conn.commit()
    for reason in failed:
        store.record_check(collection_id, Check(source="sec", outcome="FAILED", reason=reason))
    if not failed:
        store.record_check(collection_id, Check(source="sec", outcome="OK", new_items=0))
    store.finish_collection(collection_id, "FAILED" if failed else "OK")


def _collection_of(
    store: DisclosureStore, started: datetime, failed: Sequence[tuple[Source, str]]
) -> None:
    """A collection begun at ``started`` whose checks failed as ``failed`` says, or one all OK."""
    collection_id = store.start_collection()
    store.conn.execute(
        "UPDATE collections SET started_at = ? WHERE id = ?", (started.isoformat(), collection_id)
    )
    store.conn.commit()
    for source, reason in failed:
        store.record_check(collection_id, Check(source=source, outcome="FAILED", reason=reason))
    if not failed:
        store.record_check(collection_id, Check(source="sec", outcome="OK", new_items=0))
    store.finish_collection(collection_id, "FAILED" if failed else "OK")


def _tell_collection(
    settings: Settings,
    store: DisclosureStore | None,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
    started: datetime,
    *,
    crash: str | None = None,
) -> list[str]:
    fetcher, replay = fetcher_for({SEND: _confirmed(), **_reports("collection")})
    collect_module.tell(
        settings,
        store,
        started=started,
        crash=crash,
        fetcher=fetcher,
        now=_at(started + timedelta(minutes=10)),
    )
    # Every run reports: a failed collection that told the user is no silence (sad §6).
    assert PING_COLLECT in [s.url for s in replay.seen]
    return _sent(replay)


def test_a_failed_collection_queues_one_message_and_delivered_reports(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    _collection(disclosures, STARTED, SEC_REFUSED)
    with capture_logs() as logs:
        [text] = _tell_collection(settings, disclosures, fetcher_for, STARTED)
    # What failed and why, in plain words — one name for the source, no exception's class, no
    # address — and when it is next tried (AC-08).
    assert text.splitlines()[:2] == [
        f"⚠️ The nightly collection of Mon 26 Oct 04:30 Kyiv failed: {SEC_WORDS}",
        "next try Tue 27 Oct 04:30 Kyiv",
    ]
    # Delivered, so the run reports, and the deadline is tomorrow's start, its hour and its grace.
    assert outbox.waiting() == []
    [reported] = _events(logs, "run_reported")
    assert reported["process"] == "collection"
    standing = outbox.standing("collection")
    assert standing.deadline == COLLECTION_DEADLINE
    assert (standing.failing_since, standing.failed_runs) == (STARTED, 1)


def test_later_failures_only_count_and_the_first_good_collection_says_how_many(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    told: list[list[str]] = []
    for n, failed in enumerate(((SEC_REFUSED,), (SEC_REFUSED,), ())):
        day = STARTED + timedelta(days=n)
        _collection(disclosures, day, *failed)
        told.append(_tell_collection(settings, disclosures, fetcher_for, day))
    assert told[0][0].startswith("⚠️ The nightly collection of Mon 26 Oct 04:30 Kyiv failed")
    assert told[1] == []  # the second failure in a row is counted, not told
    assert told[2][0].startswith(
        "✅ The nightly collection is back after 2 failed runs since Mon 26 Oct 04:30 Kyiv"
    )
    assert not outbox.standing("collection").failing


def test_a_source_not_told_in_the_row_is_told_once_and_the_return_counts_the_row(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # AC-08 with the owner's AC-07 amendment of 2026-10-26: the SEC down; the SEC and the earnings;
    # the SEC; the earnings alone; then a good night. Each source is told once in the row.
    earnings = "FetchError: earnings: refused with HTTP 429"
    nights: tuple[tuple[tuple[Source, str], ...], ...] = (
        (("sec", SEC_REFUSED),),
        (("sec", SEC_REFUSED), ("earnings", earnings)),
        (("sec", SEC_REFUSED),),
        (("earnings", earnings),),
        (),
    )
    told: list[list[str]] = []
    for n, failed in enumerate(nights):
        day = STARTED + timedelta(days=n)
        _collection_of(disclosures, day, failed)
        told.append(_tell_collection(settings, disclosures, fetcher_for, day))
    assert told[0][0].startswith(
        f"⚠️ The nightly collection of Mon 26 Oct 04:30 Kyiv failed: {SEC_WORDS}"
    )
    assert told[1][0].splitlines()[:2] == [
        "⚠️ The nightly collection of Tue 27 Oct 04:30 Kyiv failed for another reason: "
        f"{SEC_WORDS}; Earnings refused with HTTP 429",
        "failing since Mon 26 Oct 04:30 Kyiv",
    ]
    assert told[2] == [] and told[3] == []  # nothing the row has not told
    assert told[4][0].startswith(
        "✅ The nightly collection is back after 4 failed runs since Mon 26 Oct 04:30 Kyiv"
    )


def test_a_crash_within_a_row_of_failed_checks_is_told(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    _collection(disclosures, STARTED, SEC_REFUSED)
    _tell_collection(settings, disclosures, fetcher_for, STARTED)
    night = STARTED + timedelta(days=1)
    _collection(disclosures, night, SEC_REFUSED)
    [text] = _tell_collection(
        settings, disclosures, fetcher_for, night, crash="an unexpected error: ValueError: x"
    )
    assert "failed for another reason" in text.splitlines()[0]
    assert outbox.standing("collection").failing_kinds == ("check:sec", "crash")


@pytest.mark.parametrize(
    ("failed", "crash", "classes"),
    [
        ((("sec", "x"),), None, {"check:sec"}),
        ((("sec", "x"), ("prices", "y"), ("sec", "z")), None, {"check:prices", "check:sec"}),
        ((("sec", "x"),), "an unexpected error: ValueError", {"check:sec", "crash"}),
        ((), "an unexpected error: ValueError", {"crash"}),
    ],
)
def test_a_collections_classes_are_its_failed_sources_and_a_crash_never_their_words(
    failed: tuple[tuple[str, str], ...], crash: str | None, classes: set[str]
) -> None:
    assert collect_module.failure_kinds(failed, crash) == classes


def test_a_good_collection_after_good_ones_tells_nothing_and_reports(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    _collection(disclosures, STARTED)
    assert _tell_collection(settings, disclosures, fetcher_for, STARTED) == []
    assert outbox.standing("collection").deadline == COLLECTION_DEADLINE


def test_the_collection_sends_what_the_cycle_left_waiting(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # One outbox for the three processes: a cycle's message the chat did not take goes now.
    left = Outgoing(
        process="cycle",
        kind="PRICE_REFUSED",
        happened_at=STARTED - timedelta(hours=6),
        text="🔴 a cycle's message",
    )
    outbox.queue([left])
    _collection(disclosures, STARTED)
    assert _tell_collection(settings, disclosures, fetcher_for, STARTED) == ["🔴 a cycle's message"]
    assert outbox.waiting() == []


def test_a_crash_after_failed_checks_names_them_and_the_crash(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    _collection(disclosures, STARTED, SEC_REFUSED)
    crash = "an unexpected error: database is locked"
    [text] = _tell_collection(settings, disclosures, fetcher_for, STARTED, crash=crash)
    assert f"failed: {SEC_WORDS}; {crash}" in text


def test_a_crash_before_the_collection_began_is_told_alone(
    settings: Settings,
    outbox: NotificationStore,
    disclosures: DisclosureStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # Yesterday's collection failed; today's run crashed before it began one: only the crash.
    _collection(disclosures, STARTED - timedelta(days=1), SEC_REFUSED)
    crash = "an unexpected error: disk I/O error"
    [text] = _tell_collection(settings, disclosures, fetcher_for, STARTED, crash=crash)
    assert f"failed: {crash}\n" in text and "SEC" not in text


def test_a_crash_before_disclosures_db_was_opened_is_told_alone(
    settings: Settings,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    crash = "an unexpected error: no such file"
    [text] = _tell_collection(settings, None, fetcher_for, STARTED, crash=crash)
    assert f"failed: {crash}\n" in text


def test_a_secret_in_a_reason_never_reaches_the_chat(
    settings: Settings,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # The watcher's ping key — registered as a secret by the fetcher — inside a crash's text.
    crash = ending.crashed(RuntimeError(f"no check for https://hc-ping.com/{PING_KEY}/x"))
    [text] = _tell_collection(settings, None, fetcher_for, STARTED, crash=crash)
    assert PING_KEY not in text and "***" in text
    assert PING_KEY not in outbox.conn.execute("SELECT group_concat(text) FROM messages").fetchone()[0]


def test_with_notifications_off_nothing_is_queued_and_the_file_is_not_opened(
    quiet: Settings,
) -> None:
    with capture_logs() as logs:
        collect_module.tell(quiet, None, started=STARTED, crash="x", now=_at(AT))
        select_module.tell(quiet, None, started=STARTED, now=_at(AT))
    assert not quiet.paths.notifications_db.exists()
    assert [(e["event"], e["process"]) for e in logs] == [
        ("notifications_off", "collection"),
        ("notifications_off", "selection"),
    ]
    assert all("TELEGRAM_BOT_TOKEN" in e["reason"] for e in logs)


def test_words_drop_the_class_and_the_address_and_keep_the_rest() -> None:
    assert ending.in_words(SEC_REFUSED) == "sec: refused with HTTP 503"
    assert ending.in_words("an unexpected error: RuntimeError: boom") == "an unexpected error: boom"
    assert ending.in_words("DayUnreadable: 580 of the 580 Form 4s") == "580 of the 580 Form 4s"
    assert ending.in_words(WHY_SELECTION) == SELECTION_WORDS  # the selection's own words stay
    assert ending.crashed(RuntimeError("first line\nsecond")) == "an unexpected error: first line"
    assert ending.crashed(RuntimeError()) == "an unexpected error"
    assert collect_module.failure_of([("broker", "BrokerUnreachable: no gateway")], None) == (
        "Broker: no gateway"
    )
    assert collect_module.failure_of([], None) is None


# ------------------------------------------------------------------ the collection's command


def _collection_main(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    *,
    failed: str | None = None,
    raises: Exception | None = None,
    routes: Routes | None = None,
) -> Replay:
    """``main`` with the settings, a collection that records the SEC's check — failed with
    ``failed``, or OK — and then raises ``raises`` if given; the last step's chat and watcher
    answer ``routes``."""
    replay = Replay(routes or {})
    clock = FakeClock()
    monkeypatch.setattr(collect_module, "load_settings", lambda: settings)
    monkeypatch.setattr(collect_module, "setup_logging", lambda *a: None)
    monkeypatch.setattr(
        ending, "Fetcher", lambda s: Fetcher(s, replay=replay, clock=clock, sleep=clock.sleep)
    )

    def recorded(settings: Settings, store: DisclosureStore, *, fetcher: Fetcher) -> bool:
        collection_id = store.start_collection()
        if failed is not None:
            store.record_check(collection_id, Check(source="sec", outcome="FAILED", reason=failed))
        store.finish_collection(collection_id, "FAILED" if failed or raises else "OK")
        if raises is not None:
            raise raises
        return failed is None

    monkeypatch.setattr(collect_module, "collect", recorded)
    return replay


def test_main_tells_a_failed_collection_and_never_opens_state_db(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {SEND: _confirmed(), **_reports("collection")}
    replay = _collection_main(monkeypatch, settings, failed=SEC_REFUSED, routes=routes)
    with capture_logs() as logs:
        assert collect_module.main() == collect_module.EXIT_SOURCE_FAILED
    [text] = _sent(replay)
    assert f"failed: {SEC_WORDS}\n" in text
    assert _events(logs, "run_reported")
    # notifications.db and its own file, never the position state (PRD N7).
    assert settings.paths.notifications_db.exists()
    assert not settings.paths.state_db.exists()


def test_main_logs_a_crash_first_and_tells_it_in_plain_words(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {SEND: _confirmed(), **_reports("collection")}
    replay = _collection_main(
        monkeypatch, settings, failed=SEC_REFUSED, raises=RuntimeError("a fault"), routes=routes
    )
    with capture_logs() as logs:
        assert collect_module.main() == collect_module.EXIT_FATAL
    [fatal, *_] = logs
    assert (fatal["event"], fatal["error"]) == ("fatal", "RuntimeError: a fault")
    [text] = _sent(replay)
    assert f"failed: {SEC_WORDS}; an unexpected error: a fault\n" in text


@pytest.mark.parametrize(
    ("failed", "code"),
    [(None, collect_module.EXIT_OK), (SEC_REFUSED, collect_module.EXIT_SOURCE_FAILED)],
    ids=["collection-ok", "collection-failed"],
)
@pytest.mark.parametrize("breaks", ["unwritable", "read-back"])
def test_a_notification_that_fails_never_changes_the_collections_exit(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    failed: str | None,
    code: int,
    breaks: str,
) -> None:
    _collection_main(monkeypatch, settings, failed=failed)
    if breaks == "unwritable":
        settings.paths.notifications_db.mkdir()  # a directory: notifications.db cannot be made
    else:

        def unreadable(self: DisclosureStore, limit: int) -> list[Any]:
            raise OSError("disclosures.db: disk I/O error")

        monkeypatch.setattr(DisclosureStore, "recent_collections", unreadable)
    with capture_logs() as logs:
        assert collect_module.main() == code
    [failed_step] = _events(logs, "notifications_failed")
    assert (failed_step["process"], failed_step["log_level"]) == ("collection", "error")
    assert not _events(logs, "fatal")


def test_neither_process_loads_the_position_state() -> None:
    # In a fresh interpreter, as the timers start them: importing either command loads no module
    # that reads or writes state.db (PRD N7; ADR 0022).
    probe = (
        "import sys; import trading_agent.collect, trading_agent.selection; "
        "print(sorted(m for m in ('trading_agent.state.store', 'trading_agent.publish', "
        "'trading_agent.main') if m in sys.modules))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONPATH": str(ROOT / "src"), "PATH": ""},
    )
    assert done.stdout.strip() == "[]"


# ------------------------------------------------------------------------------- the selection


def _attempt(store: CandidateStore, settings: Settings, day: date, reason: str | None) -> int:
    """One try of November's selection begun at 10:00 Kyiv on ``day``: failed with ``reason``, or
    still RUNNING with None."""
    selection_id = store.start_selection(NOVEMBER, settings.candidates)
    store.conn.execute(
        "UPDATE selections SET started_at = ? WHERE id = ?", (kyiv(day).isoformat(), selection_id)
    )
    store.conn.commit()
    if reason is not None:
        store.fail_selection(selection_id, reason)
    return selection_id


def _made(settings: Settings, store: CandidateStore, day: date, numbers: tuple[int, ...]) -> int:
    selection_id = write_selection(settings.paths.candidates_db, numbers, month=NOVEMBER)
    store.conn.execute(
        "UPDATE selections SET started_at = ? WHERE id = ?", (kyiv(day).isoformat(), selection_id)
    )
    store.conn.commit()
    return selection_id


def _tell_selection(
    settings: Settings,
    store: CandidateStore | None,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
    day: date,
    *,
    began: Sequence[int] = (),
    crash: str | None = None,
) -> list[str]:
    fetcher, replay = fetcher_for({SEND: _confirmed(), **_reports("selection")})
    select_module.tell(
        settings,
        store,
        started=kyiv(day),
        began=began,
        crash=crash,
        fetcher=fetcher,
        now=_at(kyiv(day, 10, 30)),
    )
    assert PING_SELECT in [s.url for s in replay.seen]
    return _sent(replay)


def _heads(texts: list[str], lines: int = 2) -> list[list[str]]:
    return [t.splitlines()[:lines] for t in texts]


def test_each_failed_try_is_told_once_with_why_and_the_day_it_is_tried_again(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    sunday = SATURDAY + timedelta(days=1)
    _attempt(candidates, settings, SATURDAY, WHY_SELECTION)
    saturday = _tell_selection(settings, candidates, fetcher_for, SATURDAY)
    _attempt(candidates, settings, sunday, WHY_SELECTION)
    sundays = _tell_selection(settings, candidates, fetcher_for, sunday)
    # Sunday's run reads Saturday's try again and tells only its own: each try once, by its key.
    assert _heads(saturday) == [
        [f"⚠️ The Nov 2026 selection failed: {SELECTION_WORDS}", "tried again Sun 8 Nov 10:00 Kyiv"]
    ]
    assert _heads(sundays) == [
        [f"⚠️ The Nov 2026 selection failed: {SELECTION_WORDS}", "tried again Mon 9 Nov 10:00 Kyiv"]
    ]
    # Each try is its own news: none goes through the selection's standing.
    assert not outbox.standing("selection").failing


def test_the_last_retry_says_the_retries_are_spent(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    last_day = SATURDAY + timedelta(days=6)  # Friday 13 November, the sixth day after
    _attempt(candidates, settings, last_day, WHY_SELECTION)
    [text] = _tell_selection(settings, candidates, fetcher_for, last_day)
    assert (
        "not tried again: its retries are spent; the Dec 2026 selection Sat 5 Dec 10:00 Kyiv"
        in text
    )


def test_tries_whose_messages_were_lost_are_told_by_the_next_run_and_the_success_counts_them(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # Saturday's and Sunday's last steps never ran (stopped, or their step failed); Monday's tells
    # what candidates.db holds: both tries, then the selection made, which counts them (AC-14).
    _attempt(candidates, settings, SATURDAY, WHY_SELECTION)
    _attempt(candidates, settings, SATURDAY + timedelta(days=1), WHY_SELECTION)
    monday = SATURDAY + timedelta(days=2)
    _made(settings, candidates, monday, (1, 2, 3))
    told = _tell_selection(settings, candidates, fetcher_for, monday)
    assert [t.splitlines()[0] for t in told] == [
        f"⚠️ The Nov 2026 selection failed: {SELECTION_WORDS}",
        f"⚠️ The Nov 2026 selection failed: {SELECTION_WORDS}",
        "🗂 The Nov 2026 selection is ready: 3 candidates on the Candidates tab",
    ]
    assert told[2].splitlines()[1] == "after 2 failed tries"
    # Read again — the watch on Tuesday, a hand run beside the timer's — nothing is told twice.
    assert _tell_selection(settings, candidates, fetcher_for, monday + timedelta(days=1)) == []
    assert not outbox.standing("selection").failing  # no RUN_BACK for the selection


def test_a_hand_run_that_fails_after_the_months_success_says_the_next_is_next_months(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    _made(settings, candidates, SATURDAY, (1,))
    sunday = SATURDAY + timedelta(days=1)
    _attempt(candidates, settings, sunday, WHY_SELECTION)  # make select NOW=1
    ready, failed = _tell_selection(settings, candidates, fetcher_for, sunday)
    assert ready.startswith("🗂 The Nov 2026 selection is ready: 1 candidate on the Candidates tab\n")
    assert (
        "not tried again: the month's selection was made before it; the Dec 2026 selection "
        "Sat 5 Dec 10:00 Kyiv"
    ) in failed


def test_a_watch_that_crashed_goes_through_the_standing_and_the_next_good_run_is_back(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    tuesday = date(2026, 11, 17)
    crash = "an unexpected error: a fault of the code"
    [failed] = _tell_selection(settings, candidates, fetcher_for, tuesday, crash=crash)
    assert _heads([failed]) == [
        [f"⚠️ The selection of Tue 17 Nov 10:00 Kyiv failed: {crash}",
         "next try Wed 18 Nov 10:00 Kyiv"]
    ]
    wednesday = tuesday + timedelta(days=1)
    [back] = _tell_selection(settings, candidates, fetcher_for, wednesday)
    assert back.startswith("✅ The selection is back after 1 failed run since Tue 17 Nov 10:00 Kyiv")
    assert not outbox.standing("selection").failing


def test_a_crash_inside_this_runs_selection_is_told_as_its_try_not_the_standings(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # As `select` records it: the try failed with the error, then raised again to `main`.
    began = _attempt(candidates, settings, SATURDAY, "an unexpected error: RuntimeError: boom")
    crash = "an unexpected error: boom"
    [text] = _tell_selection(
        settings, candidates, fetcher_for, SATURDAY, began=[began], crash=crash
    )
    assert text.startswith(f"⚠️ The Nov 2026 selection failed: {crash}\n")
    assert not outbox.standing("selection").failing


def test_a_crash_whose_try_could_not_be_recorded_goes_through_the_standing(
    settings: Settings,
    candidates: CandidateStore,
    outbox: NotificationStore,
    fetcher_for: Callable[[Routes], tuple[Fetcher, Replay]],
) -> None:
    # Begun and still RUNNING: even its failure could not be written. The crash is the run's.
    began = _attempt(candidates, settings, SATURDAY, None)
    crash = "an unexpected error: disk I/O error"
    [text] = _tell_selection(
        settings, candidates, fetcher_for, SATURDAY, began=[began], crash=crash
    )
    assert text.startswith(f"⚠️ The selection of Sat 7 Nov 10:00 Kyiv failed: {crash}\n")
    assert outbox.standing("selection").failed_runs == 1


# ---------------------------------------------------------------- the selection's command


def _selection_main(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    run: Callable[..., bool],
    routes: Routes | None = None,
) -> Replay:
    replay = Replay(routes or {})
    clock = FakeClock()
    monkeypatch.setattr(select_module, "load_settings", lambda: settings)
    monkeypatch.setattr(select_module, "setup_logging", lambda *a: None)
    monkeypatch.setattr(
        ending, "Fetcher", lambda s: Fetcher(s, replay=replay, clock=clock, sleep=clock.sleep)
    )
    monkeypatch.setattr(select_module, "run", run)
    return replay


def _this_month() -> str:
    return select_module.month_of(datetime.now(UTC).astimezone(select_module.KYIV).date())


def _a_try(failure: str | None, raises: Exception | None = None) -> Callable[..., bool]:
    """A day's run as `select` makes it: one try of this month's selection, failed with
    ``failure`` and returning False, or a watch with None; raising ``raises`` after, if given."""

    def run(settings: Settings, store: CandidateStore, *, began: list[int], **_: object) -> bool:
        if failure is not None:
            selection_id = store.start_selection(_this_month(), settings.candidates)
            began.append(selection_id)
            store.fail_selection(selection_id, failure)
        if raises is not None:
            raise raises
        return failure is None

    return run


def test_main_tells_a_failed_try_and_never_opens_state_db(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {SEND: _confirmed(), **_reports("selection")}
    replay = _selection_main(monkeypatch, settings, _a_try(WHY_SELECTION), routes)
    with capture_logs() as logs:
        assert select_module.main([]) == select_module.EXIT_FAILED
    [text] = _sent(replay)
    assert f"selection failed: {SELECTION_WORDS}\n" in text
    assert _events(logs, "run_reported")
    assert not settings.paths.state_db.exists()


def test_main_tells_a_crash_inside_a_selection_as_its_failed_try(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {SEND: _confirmed(), **_reports("selection")}
    run = _a_try("an unexpected error: RuntimeError: boom", raises=RuntimeError("boom"))
    replay = _selection_main(monkeypatch, settings, run, routes)
    with capture_logs() as logs:
        assert select_module.main([]) == select_module.EXIT_FATAL
    assert logs[0]["event"] == "fatal"
    [text] = _sent(replay)
    assert "selection failed: an unexpected error: boom\n" in text
    with NotificationStore(settings.paths.notifications_db) as outbox:
        assert not outbox.standing("selection").failing  # a try, not the standing's failure


def test_main_tells_a_crash_before_any_selection_through_the_standing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {SEND: _confirmed(), **_reports("selection")}
    replay = _selection_main(
        monkeypatch, settings, _a_try(None, raises=RuntimeError("a fault")), routes
    )
    with capture_logs():
        assert select_module.main([]) == select_module.EXIT_FATAL
    [text] = _sent(replay)
    assert "failed: an unexpected error: a fault\n" in text
    with NotificationStore(settings.paths.notifications_db) as outbox:
        assert outbox.standing("selection").failed_runs == 1


@pytest.mark.parametrize(
    ("failure", "code"),
    [(None, select_module.EXIT_OK), (WHY_SELECTION, select_module.EXIT_FAILED)],
    ids=["watch-ok", "try-failed"],
)
@pytest.mark.parametrize("breaks", ["unwritable", "read-back"])
def test_a_notification_that_fails_never_changes_the_selections_exit(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    failure: str | None,
    code: int,
    breaks: str,
) -> None:
    _selection_main(monkeypatch, settings, _a_try(failure))
    if breaks == "unwritable":
        settings.paths.notifications_db.mkdir()  # a directory: notifications.db cannot be made
    else:

        def unreadable(self: CandidateStore, month: str) -> list[Any]:
            raise OSError("candidates.db: disk I/O error")

        monkeypatch.setattr(CandidateStore, "month_attempts", unreadable)
    with capture_logs() as logs:
        assert select_module.main([]) == code
    [failed_step] = _events(logs, "notifications_failed")
    assert (failed_step["process"], failed_step["log_level"]) == ("selection", "error")
    assert not _events(logs, "fatal")
