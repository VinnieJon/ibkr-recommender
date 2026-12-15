"""Sending and reporting (Iter 7 t11; ADR 0021; sad §4, §6 flows 1-3, §8): ``notify.telegram`` sends
what waits, ``notify.watcher`` reports the run when the chat took every message it was given.

PRD AC-03 (the chat down: nothing delivered, the rest in order next run), AC-06 (a report only when
the chat took the run's messages, with the next deadline), AC-15 (nothing read from the chat), AC-16
(no secret in a log line), AC-19 (no credentials: nothing sent, nothing reported), N3 (within the
budget, the report's time kept), N5 (one a second). Recorded answers and a fake clock: no network, no
real waiting.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError
from structlog.testing import capture_logs

from tests.test_fetch import FakeClock
from trading_agent.config import Settings, build_settings
from trading_agent.fetch import Fetcher, OverBudget, Recorded, Replay
from trading_agent.notify import telegram, watcher
from trading_agent.notify.telegram import (
    PACE_S,
    REPORT_RESERVE_S,
    REQUEST_TIMEOUT_S,
    Sent,
    send_waiting,
)
from trading_agent.notify.watcher import Reported, send_and_report
from trading_agent.state.migrations import apply_notifications_migrations
from trading_agent.state.notification_store import NotificationStore, Outgoing

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "trading_agent"

TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
CHAT = "424242"
PING_KEY = "pk_0123456789abcdefABCD"
API_KEY = "hcw_0123456789abcdef0123456789ab"
ACCOUNT = "DU1000001"
UUID = "5b0f2a8e-1c3d-4e5f-8a9b-0c1d2e3f4a5b"
NEW_UUID = "9d8c7b6a-5f4e-4d3c-9b2a-1f0e9d8c7b6a"

SEND = "https://api.telegram.org/bot***/sendMessage"
PING = "https://hc-ping.com/***/trading-cycle"
PING_COLLECT = "https://hc-ping.com/***/trading-collect"
LOOK_UP = "https://healthchecks.io/api/v3/checks/?slug=trading-cycle"
LOOK_UP_COLLECT = "https://healthchecks.io/api/v3/checks/?slug=trading-collect"
UPDATE = f"https://healthchecks.io/api/v3/checks/{UUID}"
UPDATE_NEW = f"https://healthchecks.io/api/v3/checks/{NEW_UUID}"

# Monday 26 October 2026, 10:50 in New York (UTC-4 until 1 November): the 10:45 cycle's ping lands.
AT = datetime(2026, 10, 26, 14, 50, tzinfo=timezone.utc)
HAPPENED = datetime(2026, 10, 26, 14, 46, tzinfo=timezone.utc)
# Its next start is 11:45 New York, 15:45 UTC: the timeout runs to it and its usual 5 minutes.
NEXT_CYCLE = datetime(2026, 10, 26, 15, 45, tzinfo=timezone.utc)
TIMEOUT = int((NEXT_CYCLE + timedelta(minutes=5) - AT).total_seconds())
GRACE = 75 * 60
DEADLINE = AT + timedelta(seconds=TIMEOUT + GRACE)


def _at() -> datetime:
    return AT


def _json(body: object, status: int = 200) -> Recorded:
    return Recorded(
        status=status, body=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )


def _confirmed(message_id: int = 7) -> Recorded:
    return _json({"ok": True, "result": {"message_id": message_id, "chat": {"id": 424242}}})


def _refused(status: int, description: str) -> Recorded:
    return _json({"ok": False, "error_code": status, "description": description}, status)


def _checks(*checks: dict[str, object]) -> Recorded:
    return _json({"checks": list(checks)})


# As the watcher lists a check: its slug, id, and the timeout and grace in force.
CHECK = {
    "name": "trading-cycle",
    "slug": "trading-cycle",
    "uuid": UUID,
    "timeout": 3600,
    "grace": 900,
}
PINGED = Recorded(body=b"OK")
UPDATED = _json(CHECK)
# The whole report, for a check not yet looked up.
REPORTS = {PING: PINGED, LOOK_UP: _checks(CHECK), UPDATE: UPDATED}


def _settings(base: Settings, **secrets: str | None) -> Settings:
    given: dict[str, SecretStr | None] = {
        "telegram_bot_token": SecretStr(TOKEN),
        "telegram_chat_id": SecretStr(CHAT),
        "healthchecks_ping_key": SecretStr(PING_KEY),
        "healthchecks_api_key": SecretStr(API_KEY),
    }
    for name, value in secrets.items():
        given[name] = None if value is None else SecretStr(value)
    return base.model_copy(update={"secrets": base.secrets.model_copy(update=given)})


def _without_checks(settings: Settings, *processes: str) -> Settings:
    checks = settings.notify.checks.model_copy(update=dict.fromkeys(processes))
    return settings.model_copy(
        update={"notify": settings.notify.model_copy(update={"checks": checks})}
    )


@pytest.fixture
def base(valid_yaml: Path, env_file: Path) -> Settings:
    return build_settings(valid_yaml, env_file)


@pytest.fixture
def settings(base: Settings) -> Settings:
    return _settings(base)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NotificationStore]:
    path = tmp_path / "notifications.db"
    apply_notifications_migrations(path)
    with NotificationStore(path) as s:
        yield s


Routes = dict[str, Recorded | Sequence[Recorded]]


@pytest.fixture
def fetcher_for(settings: Settings, clock: FakeClock) -> Callable[..., tuple[Fetcher, Replay]]:
    def _make(routes: Routes, use: Settings | None = None) -> tuple[Fetcher, Replay]:
        replay = Replay(routes)
        return Fetcher(use or settings, replay=replay, clock=clock, sleep=clock.sleep), replay

    return _make


def _queue(store: NotificationStore, *texts: str, process: str = "cycle") -> list[int]:
    ids = store.queue(
        [
            Outgoing.model_validate(
                {"process": process, "kind": "PRICE_REFUSED", "happened_at": HAPPENED, "text": t}
            )
            for t in texts
        ]
    )
    assert all(i is not None for i in ids)
    return [i for i in ids if i is not None]


def _flag(store: NotificationStore, symbol: str, flag: str) -> int:
    (queued,) = store.queue(
        [
            Outgoing.model_validate(
                {
                    "process": "cycle",
                    "kind": "FLAG",
                    "happened_at": HAPPENED,
                    "text": f"{symbol} is {flag}",
                    "carries": {symbol: flag},
                }
            )
        ]
    )
    assert queued is not None
    return queued


def _sent_texts(replay: Replay) -> list[str]:
    return [json.loads(s.content)["text"] for s in replay.seen if s.url == SEND]


def _events(logs: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e for e in logs if e["event"] == name]


def _send(store: NotificationStore, fetcher: Fetcher, settings: Settings) -> Sent:
    return send_waiting(store, fetcher, settings, budget=fetcher.budget())


# --- sending ------------------------------------------------------------------------------------


def test_a_message_goes_as_plain_text_to_the_one_chat_and_counts_once_confirmed(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    message_id = _flag(store, "NUKO", "STOP TRIGGERED")
    fetcher, replay = fetcher_for({SEND: _confirmed(4711)})
    with capture_logs() as logs:
        sent = _send(store, fetcher, settings)
    assert sent == Sent(on=True, delivered=1)
    assert sent.emptied and sent.may_report
    (seen,) = replay.seen
    assert seen.method == "POST"
    # The one chat, the text as written, no parse mode, no preview of any link (sad §8).
    assert json.loads(seen.content) == {
        "chat_id": CHAT,
        "text": "NUKO is STOP TRIGGERED",
        "link_preview_options": {"is_disabled": True},
    }
    assert store.waiting() == []
    assert store.flags_delivered(ACCOUNT)["NUKO"].flag == "STOP TRIGGERED"
    (event,) = _events(logs, "notification_sent")
    assert (event["message_id"], event["chat_message_id"]) == (message_id, 4711)
    assert (event["kind"], event["queued_by"], event["attempts"]) == ("FLAG", "cycle", 1)


def test_what_waits_goes_oldest_first_whichever_process_queued_it_one_a_second(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    _queue(store, "the collection failed", process="collection")
    _queue(store, "first of the cycle", "second of the cycle")
    fetcher, replay = fetcher_for({SEND: _confirmed()})
    sent = _send(store, fetcher, settings)
    assert sent.delivered == 3
    assert _sent_texts(replay) == [
        "the collection failed",
        "first of the cycle",
        "second of the cycle",
    ]
    times = [s.at for s in replay.seen]
    assert all(later - earlier >= PACE_S for earlier, later in zip(times, times[1:]))
    # Each message has its own full timeout, whatever its pace took (the review of PR #130).
    assert all(
        s.read_timeout is not None and s.read_timeout >= REQUEST_TIMEOUT_S for s in replay.seen
    )


def test_the_chat_down_delivers_nothing_reports_nothing_and_keeps_to_the_budget(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    clock: FakeClock,
) -> None:
    first, second = _queue(store, "one", "two")
    fetcher, replay = fetcher_for({SEND: Recorded(fails="timeout")})
    started = clock.now
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, settings, now=_at)
    # One try, no retry, cut off at its own timeout; the next run is the retry (N3).
    (seen,) = replay.seen
    assert seen.read_timeout is not None and seen.read_timeout <= PACE_S + REQUEST_TIMEOUT_S
    assert clock.now - started <= 15
    assert (done.sent.delivered, done.sent.stop) == (0, "refused")
    assert done.reported == Reported(outcome="not_reported", reason=done.reported.reason)
    waiting = store.waiting()
    assert [m.id for m in waiting] == [first, second]
    assert (waiting[0].attempts, waiting[1].attempts) == (1, 0)
    assert waiting[0].last_error is not None and "no answer" in waiting[0].last_error
    assert store.standing("cycle").reported_at is None
    (not_sent,) = _events(logs, "notification_not_sent")
    assert not_sent["attempted"] and not_sent["lasting"] is None
    (not_reported,) = _events(logs, "run_not_reported")
    assert "a message was not delivered" in not_reported["reason"]


def test_what_waited_goes_next_run_in_its_order(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    _queue(store, "one", "two")
    down, _ = fetcher_for({SEND: Recorded(fails="network")})
    _send(store, down, settings)
    _queue(store, "three")
    up, replay = fetcher_for({SEND: _confirmed()})
    sent = _send(store, up, settings)
    assert _sent_texts(replay) == ["one", "two", "three"]
    assert sent.emptied and store.waiting() == []


@pytest.mark.parametrize(
    ("status", "description", "lasting"),
    [
        (400, "Bad Request: message text is empty", "message"),
        (400, "Bad Request: chat not found", "setup"),
        (401, "Unauthorized", "setup"),
        (403, "Forbidden: bot was blocked by the user", "setup"),
        (404, "Not Found", "setup"),
        (408, "Request Timeout", None),
        (425, "Too Early", None),
        (429, "Too Many Requests: retry after 3", None),
    ],
)
def test_a_refusal_holds_the_line_and_says_whose_it_is(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    status: int,
    description: str,
    lasting: str | None,
) -> None:
    first, _ = _queue(store, "one", "two")
    fetcher, replay = fetcher_for({SEND: _refused(status, description)})
    with capture_logs() as logs:
        sent = _send(store, fetcher, settings)
    # Neither skipped nor marked: the second is not tried, and the next run meets the first again.
    assert len(replay.seen) == 1
    assert sent.stop == "refused" and not sent.may_report
    head = store.waiting()[0]
    assert head.id == first and head.attempts == 1
    assert head.last_error is not None and description in head.last_error
    (event,) = _events(logs, "notification_not_sent")
    assert (event["status"], event["lasting"], event["attempted"]) == (status, lasting, True)
    assert event["reason"] == head.last_error


def test_a_request_refused_before_it_left_is_not_an_attempt(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    first, _ = _queue(store, "one", "two")
    fetcher, replay = fetcher_for({SEND: _refused(429, "Too Many Requests: retry after 3")})
    _send(store, fetcher, settings)
    before = store.waiting()[0]
    # The same run's fetcher keeps the chat closed after its refusal for rate: nothing leaves.
    with capture_logs() as logs:
        sent = _send(store, fetcher, settings)
    assert len(replay.seen) == 1
    assert sent.stop == "refused"
    after = store.waiting()[0]
    assert after.id == first
    assert (after.attempts, after.last_error) == (before.attempts, before.last_error)
    (event,) = _events(logs, "notification_not_sent")
    assert (event["attempted"], event["status"], event["attempts"]) == (False, None, 1)


@pytest.mark.parametrize(
    "answer",
    [
        _json({"ok": False}),
        _json({"ok": True, "result": {}}),
        _json({"ok": True, "result": {"message_id": True}}),
        _json(["ok"]),
        Recorded(body=b"<html>gateway</html>"),
    ],
)
def test_an_answer_that_does_not_confirm_the_message_leaves_it_waiting(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    answer: Recorded,
) -> None:
    _flag(store, "NUKO", "WATCH")
    fetcher, _ = fetcher_for({SEND: answer})
    sent = _send(store, fetcher, settings)
    assert sent.delivered == 0 and sent.stop == "refused"
    (waiting,) = store.waiting()
    assert waiting.last_error is not None and "did not confirm" in waiting.last_error
    # Not delivered, so not what a change is judged against (AC-02).
    assert store.flags_delivered(ACCOUNT) == {}


def test_a_long_queue_sends_what_fits_and_the_report_still_lands(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    clock: FakeClock,
) -> None:
    _queue(store, *(f"message {n}" for n in range(15)))
    fetcher, replay = fetcher_for({SEND: _confirmed(), **REPORTS})
    started = clock.now
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, settings, now=_at)
    # A message starts only with its pace and timeout left over the report's reserve: in 15 s at
    # one a second, the first 8 (15 - 6 >= 1 + 2 until the 9th); the rest wait, never attempted.
    assert done.sent.delivered == 8 and done.sent.stop == "time"
    left = store.waiting()
    assert len(left) == 7 and all(m.attempts == 0 for m in left)
    (event,) = _events(logs, "notification_not_sent")
    assert not event["attempted"] and "kept for the report" in event["reason"]
    # The chat took every message it was given, so the run reports, within the budget.
    assert done.reported.outcome == "reported"
    assert [s.url for s in replay.seen[8:]] == [PING, LOOK_UP, UPDATE]
    assert clock.now - started <= 15
    assert (clock.now - started) + REPORT_RESERVE_S <= 15


def test_a_process_that_does_not_report_keeps_no_reserve(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    mac = _without_checks(settings, "cycle", "collection", "selection")
    _queue(store, *(f"message {n}" for n in range(15)))
    fetcher, _ = fetcher_for({SEND: _confirmed()}, mac)
    done = send_and_report("cycle", store, fetcher, mac, now=_at)
    assert done.sent.delivered == 14 and done.sent.stop == "time"
    assert "given to the chat are spent" in str(done.sent.reason)


def test_a_budget_spent_inside_the_fetcher_stops_for_time_without_an_attempt(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _queue(store, "one")
    fetcher, _ = fetcher_for({})

    def spent(url: str, *_: object, **__: object) -> None:
        raise OverBudget("telegram", url, "the 15 s given to the chat and the watcher are spent")

    monkeypatch.setattr(fetcher, "post", spent)
    sent = _send(store, fetcher, settings)
    assert sent.stop == "time" and sent.may_report
    assert store.waiting()[0].attempts == 0


def test_a_send_says_one_outcome() -> None:
    with pytest.raises(ValidationError, match="says why"):
        Sent(on=True, stop="time")
    with pytest.raises(ValidationError, match="says why"):
        Sent(on=True, reason="no stop")
    with pytest.raises(ValidationError, match="sent nothing"):
        Sent(on=False, delivered=1)
    off = Sent(on=False)
    assert not off.emptied and not off.may_report


# --- reporting ----------------------------------------------------------------------------------


def test_a_run_pings_then_sets_its_timeout_from_now(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    _queue(store, "one")
    fetcher, replay = fetcher_for({SEND: _confirmed(), **REPORTS})
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, settings, now=_at)
    # Sent first; the ping lands; then the check looked up and its timeout set (the review of PR
    # #130): the watcher counts the new timeout from the ping already there.
    assert [(s.method, s.url) for s in replay.seen] == [
        ("POST", SEND),
        ("POST", PING),
        ("GET", LOOK_UP),
        ("POST", UPDATE),
    ]
    assert done.reported == Reported(outcome="reported", deadline=DEADLINE)
    assert done.reported.reported
    # timeout = the next start + its usual 5 minutes − now; grace the cycle's 75 (ADR 0021).
    assert json.loads(replay.seen[3].content) == {"timeout": TIMEOUT, "grace": GRACE}
    assert DEADLINE == NEXT_CYCLE + timedelta(minutes=5 + 75)
    standing = store.standing("cycle")
    assert (standing.check_uuid, standing.reported_at, standing.deadline) == (UUID, AT, DEADLINE)
    (event,) = _events(logs, "run_reported")
    assert (event["process"], event["check"]) == ("cycle", "trading-cycle")


def test_now_is_read_once_the_ping_has_landed(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for(REPORTS)
    read: list[int] = []

    def now() -> datetime:
        read.append(len(replay.seen))
        return AT

    send_and_report("cycle", store, fetcher, settings, now=now)
    assert read == [1]  # after the ping, before the look-up and the timeout


def test_a_quiet_run_reports_too(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for(REPORTS)
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.sent == Sent(on=True) and done.sent.emptied
    assert done.reported.reported
    assert SEND not in {s.url for s in replay.seen}


def test_the_collection_reports_to_its_own_check_with_its_own_grace(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    check = {"slug": "trading-collect", "uuid": UUID}
    fetcher, replay = fetcher_for(
        {PING_COLLECT: PINGED, LOOK_UP_COLLECT: _checks(check), UPDATE: _json(check)}
    )
    # 04:45 Berlin on Monday 26 October; the next collection is Tuesday's 03:30 Berlin, 02:30 UTC.
    at = datetime(2026, 10, 26, 3, 45, tzinfo=timezone.utc)
    done = send_and_report("collection", store, fetcher, settings, now=lambda: at)
    next_start = datetime(2026, 10, 27, 2, 30, tzinfo=timezone.utc)
    # Its usual two hours (t14, after the review of PR #134), then 15 of grace.
    assert done.reported.deadline == next_start + timedelta(minutes=2 * 60 + 15)
    assert json.loads(replay.seen[-1].content)["grace"] == 15 * 60
    assert replay.seen[0].url == PING_COLLECT


def test_the_checks_id_is_looked_up_once_and_kept(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, _ = fetcher_for(REPORTS)
    send_and_report("cycle", store, fetcher, settings, now=_at)
    again, replay = fetcher_for({PING: PINGED, UPDATE: UPDATED})
    done = send_and_report("cycle", store, again, settings, now=lambda: AT + timedelta(hours=1))
    assert done.reported.outcome == "reported"
    assert [s.url for s in replay.seen] == [PING, UPDATE]


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_kept_id_the_watcher_refuses_is_looked_up_afresh(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    status: int,
) -> None:
    store.remember_check("cycle", UUID)
    fetcher, replay = fetcher_for(
        {
            PING: PINGED,
            UPDATE: _json({"error": "no such check"}, status),
            LOOK_UP: _checks({"slug": "trading-cycle", "uuid": NEW_UUID}),
            UPDATE_NEW: UPDATED,
        }
    )
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported.outcome == "reported"
    assert [s.url for s in replay.seen] == [PING, UPDATE, LOOK_UP, UPDATE_NEW]
    assert store.standing("cycle").check_uuid == NEW_UUID


def test_a_kept_id_that_answers_as_another_check_is_dropped_and_looked_up_again(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    store.remember_check("cycle", UUID)
    fetcher, replay = fetcher_for(
        {
            PING: PINGED,
            UPDATE: _json({"slug": "trading-collect", "uuid": UUID}),
            LOOK_UP: _checks({"slug": "trading-cycle", "uuid": NEW_UUID}),
            UPDATE_NEW: _json({"slug": "trading-cycle", "uuid": NEW_UUID}),
        }
    )
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported == Reported(outcome="reported", deadline=DEADLINE)
    assert [s.url for s in replay.seen] == [PING, UPDATE, LOOK_UP, UPDATE_NEW]
    assert store.standing("cycle").check_uuid == NEW_UUID


def test_a_kept_id_dropped_whose_look_up_fails_is_not_kept(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    store.remember_check("cycle", UUID)
    fetcher, _ = fetcher_for(
        {PING: PINGED, UPDATE: _json({"error": "gone"}, 404), LOOK_UP: _checks()}
    )
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported.outcome == "deadline_not_set"
    assert store.standing("cycle").check_uuid is None


@pytest.mark.parametrize(
    ("routes", "said"),
    [
        ({PING: Recorded(status=404)}, "HTTP 404"),
        ({PING: Recorded(fails="timeout")}, "no answer"),
    ],
)
def test_a_ping_that_does_not_land_changes_nothing_at_the_watcher(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    routes: Routes,
    said: str,
) -> None:
    fetcher, replay = fetcher_for(routes)
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported.outcome == "not_reported" and not done.reported.reported
    assert done.reported.reason is not None and said in done.reported.reason
    # Nothing asked of the watcher's API: the timeout in force is untouched.
    assert [s.url for s in replay.seen] == [PING]
    assert store.standing("cycle").reported_at is None
    (event,) = _events(logs, "run_not_reported")
    assert said in event["reason"]


@pytest.mark.parametrize(
    ("routes", "said", "held"),
    [
        # The look-up read the timeout and grace in force: the deadline is theirs, from this ping.
        (
            {LOOK_UP: _checks(CHECK), UPDATE: _json({"error": "timeout is too small"}, 400)},
            "timeout is too small",
            AT + timedelta(seconds=3600 + 900),
        ),
        (
            {LOOK_UP: _checks(CHECK), UPDATE: Recorded(fails="timeout")},
            "no answer",
            AT + timedelta(seconds=3600 + 900),
        ),
        (
            {LOOK_UP: _checks(CHECK), UPDATE: _json({"slug": "trading-collect"})},
            "answers as 'trading-collect'",
            AT + timedelta(seconds=3600 + 900),
        ),
        # Read in no form the deadline can be taken from: unknown, never the one intended.
        (
            {
                LOOK_UP: _checks({"slug": "trading-cycle", "uuid": UUID}),
                UPDATE: Recorded(status=400),
            },
            "HTTP 400",
            None,
        ),
        ({LOOK_UP: _checks()}, "0 checks named 'trading-cycle'", None),
        ({LOOK_UP: _checks(CHECK, CHECK)}, "2 checks named", None),
        # A read-only key is answered with `unique_key` in place of the id.
        ({LOOK_UP: _checks({"slug": "trading-cycle", "unique_key": "abc"})}, "read-only", None),
        ({LOOK_UP: _json({"nothing": []})}, "lists no checks", None),
        ({LOOK_UP: Recorded(body=b"not json")}, "not JSON", None),
        ({LOOK_UP: _json({"error": "wrong api key"}, 401)}, "wrong api key", None),
    ],
)
def test_a_ping_that_lands_without_its_timeout_reports_with_the_deadline_in_force(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    routes: Routes,
    said: str,
    held: datetime | None,
) -> None:
    fetcher, _ = fetcher_for({PING: PINGED, **routes})
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported.outcome == "deadline_not_set" and done.reported.reported
    assert done.reported.reason is not None and said in done.reported.reason
    assert done.reported.deadline == held
    standing = store.standing("cycle")
    assert (standing.reported_at, standing.deadline) == (AT, held)
    (event,) = _events(logs, "deadline_not_set")
    assert said in event["reason"]
    assert event["deadline"] == (None if held is None else held.isoformat())
    assert _events(logs, "run_reported") == [] and _events(logs, "run_not_reported") == []


def test_a_kept_id_refused_otherwise_is_not_looked_up_again(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    store.remember_check("cycle", UUID)
    fetcher, replay = fetcher_for({PING: PINGED, UPDATE: Recorded(status=400)})
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported == Reported(
        outcome="deadline_not_set", reason=done.reported.reason, deadline=None
    )
    assert [s.url for s in replay.seen] == [PING, UPDATE]
    assert store.standing("cycle").check_uuid == UUID


def test_a_kept_id_whose_fresh_look_up_answers_as_another_check_sets_no_deadline(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    store.remember_check("cycle", UUID)
    fetcher, replay = fetcher_for(
        {
            PING: PINGED,
            UPDATE: _json({"error": "gone"}, 404),
            LOOK_UP: _checks({**CHECK, "uuid": NEW_UUID}),
            UPDATE_NEW: _json({"slug": "trading-select"}),
        }
    )
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported.outcome == "deadline_not_set"
    assert "answers as 'trading-select'" in str(done.reported.reason)
    assert done.reported.deadline == AT + timedelta(seconds=3600 + 900)
    assert [s.url for s in replay.seen] == [PING, UPDATE, LOOK_UP, UPDATE_NEW]


def test_an_update_answered_without_json_is_taken_as_set(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, _ = fetcher_for({**REPORTS, UPDATE: Recorded(body=b"OK")})
    done = send_and_report("cycle", store, fetcher, settings, now=_at)
    assert done.reported == Reported(outcome="reported", deadline=DEADLINE)


def test_the_report_reads_the_wall_clock_by_default(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, _ = fetcher_for(REPORTS)
    before = datetime.now(timezone.utc)
    send_and_report("cycle", store, fetcher, settings)
    reported_at = store.standing("cycle").reported_at
    assert reported_at is not None and before <= reported_at <= datetime.now(timezone.utc)


# --- switched off ---------------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["telegram_bot_token", "telegram_chat_id"])
def test_no_credentials_no_sending_and_no_report(
    store: NotificationStore,
    base: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    missing: str,
) -> None:
    _queue(store, "one")
    use = _settings(base, **{missing: None})
    fetcher, replay = fetcher_for({}, use)
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, use, now=_at)
    assert replay.seen == []
    assert done.sent == Sent(on=False)
    assert done.reported == Reported(outcome="off", reason=use.notifications.reason)
    (event,) = _events(logs, "notifications_off")
    assert (event["reason"], event["waiting"]) == (use.notifications.reason, 1)
    assert _events(logs, "run_not_reported") == []
    assert store.waiting_count() == 1


def test_the_macs_settings_send_but_never_report(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    mac = _without_checks(settings, "cycle", "collection", "selection")
    _queue(store, "one")
    fetcher, replay = fetcher_for({SEND: _confirmed()}, mac)
    with capture_logs() as logs:
        done = send_and_report("cycle", store, fetcher, mac, now=_at)
    assert done.sent.delivered == 1
    assert done.reported.outcome == "off"
    assert [s.url for s in replay.seen] == [SEND]
    (event,) = _events(logs, "reports_off")
    assert event["reason"] == mac.reports.reason
    assert _events(logs, "run_not_reported") == []


def test_a_process_with_no_check_of_its_own_does_not_report(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    use = _without_checks(settings, "selection")
    fetcher, replay = fetcher_for({}, use)
    with capture_logs() as logs:
        done = send_and_report("selection", store, fetcher, use, now=_at)
    assert replay.seen == [] and not done.reported.reported
    (event,) = _events(logs, "reports_off")
    assert event["reason"] == "no check named for the selection"


def test_a_host_without_the_watchers_keys_sends_and_says_why_it_does_not_report(
    store: NotificationStore,
    base: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    use = _settings(base, healthchecks_api_key=None)
    fetcher, _ = fetcher_for({}, use)
    with capture_logs() as logs:
        send_and_report("cycle", store, fetcher, use, now=_at)
    (event,) = _events(logs, "reports_off")
    assert "HEALTHCHECKS_API_KEY" in event["reason"]


# --- nothing read, nothing told -------------------------------------------------------------------


def test_no_secret_reaches_a_log_line(
    store: NotificationStore,
    settings: Settings,
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    _queue(store, "one", "two")
    fetcher, _ = fetcher_for(
        {
            SEND: [_confirmed(), _refused(401, f"Unauthorized: bot{TOKEN} is not known")],
            LOOK_UP: _checks(CHECK),
        }
    )
    with capture_logs() as logs:
        send_and_report("cycle", store, fetcher, settings, now=_at)
    text = repr(logs) + repr([m.last_error for m in store.waiting()])
    for secret in (TOKEN, PING_KEY, API_KEY):
        assert secret not in text
    assert "chat_id" not in text


def _string_constants(path: Path) -> list[str]:
    tree = ast.parse(path.read_text("utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_the_agent_can_only_send_to_the_chat_never_read_from_it() -> None:
    # AC-15: the one Telegram method anywhere in the agent is the one that sends; nothing asks the
    # service for updates, a webhook or anything else it holds.
    # The Bot API's methods are named in camelCase: every one that reads starts `get`, and a webhook
    # is how a bot would be told of updates.
    reads = re.compile(r"\b(get[A-Z]\w*|setWebhook|deleteWebhook)\b")
    methods: set[str] = set()
    for path in sorted(SRC.rglob("*.py")):
        for text in _string_constants(path):
            methods.update(re.findall(r"api\.telegram\.org/(\w*)", text))
    assert methods == {"sendMessage"}
    for path in sorted([*(SRC / "notify").rglob("*.py"), *(SRC / "fetch").rglob("*.py")]):
        for text in _string_constants(path):
            assert not reads.search(text), f"{path.name}: {reads.search(text)}"
    assert telegram.SEND_MESSAGE == "https://api.telegram.org/sendMessage"


def test_the_sender_only_posts() -> None:
    # A read would be a `get` on the fetcher; the chat is only ever posted to.
    tree = ast.parse(Path(telegram.__file__).read_text("utf-8"))
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "fetcher"
    }
    assert calls == {"post", "budget", "sent"}


def test_the_watcher_reads_only_its_own_api() -> None:
    # The watcher's module may read — the check's id, by slug — but only from the watcher's API.
    urls = [t for t in _string_constants(Path(watcher.__file__)) if t.startswith("https://")]
    assert urls and all(
        u.startswith(("https://healthchecks.io/api/", "https://hc-ping.com/")) for u in urls
    )
