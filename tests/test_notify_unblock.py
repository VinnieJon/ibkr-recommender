"""The unblock command (Iter 7 t14, the review of PR #134): one message the chat refused for good
set aside by hand, so every message behind it goes out — or why nothing was. Synthetic values only.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
import structlog
from structlog.testing import capture_logs

from trading_agent.config import Settings
from trading_agent.notify import unblock as command
from trading_agent.state.migrations import apply_notifications_migrations, connect
from trading_agent.state.notification_store import NotificationStore, Outgoing

ACCOUNT = "DU1000001"
AT = datetime(2026, 10, 26, 18, 45, tzinfo=timezone.utc)


@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path, env_file: Path) -> Settings:
    from trading_agent.config import build_settings

    s = build_settings(valid_yaml, env_file)
    paths = s.paths.model_copy(
        update={
            "state_db": tmp_path / "state.db",
            "notifications_db": tmp_path / "notifications.db",
            "logs_dir": tmp_path / "logs",
        }
    )
    return s.model_copy(update={"paths": paths})


def _outbox(settings: Settings, *texts: str) -> list[int]:
    """Queue ``texts``; the first is refused by the chat as if for good."""
    path = settings.paths.notifications_db
    apply_notifications_migrations(path)
    messages = [
        Outgoing(process="cycle", kind="PRICE_REFUSED", happened_at=AT, text=t) for t in texts
    ]
    with NotificationStore(path) as store:
        ids = [i for i in store.queue(messages) if i is not None]
        with store.sending(ACCOUNT) as outbox:
            head = outbox.next_waiting()
            assert head is not None
            outbox.refused(head.id, "Bad Request: message is too long")
    return ids


def _waiting(settings: Settings) -> list[int]:
    with NotificationStore(settings.paths.notifications_db) as store:
        return [m.id for m in store.waiting()]


def test_the_message_is_set_aside_and_the_rest_go_on(settings: Settings) -> None:
    stuck, behind = _outbox(settings, "refused for good", "behind it")

    with capture_logs() as logs:
        code = command.run([str(stuck)], settings=settings)

    assert code == command.EXIT_DONE
    (done,) = [e for e in logs if e["event"] == "message_set_aside"]
    assert done["log_level"] == "warning"
    assert (done["message_id"], done["kind"], done["queued_by"]) == (stuck, "PRICE_REFUSED", "cycle")
    assert done["last_error"] == "Bad Request: message is too long"
    assert done["attempts"] == 1 and done["still_waiting"] == 1
    assert _waiting(settings) == [behind]
    conn = connect(settings.paths.notifications_db)
    try:
        (why,) = conn.execute("SELECT set_aside_why FROM messages WHERE id = ?", (stuck,)).fetchone()
    finally:
        conn.close()
    assert why == command.WHY


@pytest.mark.parametrize("argv", [[], ["x"], ["0"], ["-3"], ["1", "2"], ["²"], ["1.5"]])
def test_an_id_that_is_not_a_message_number_is_refused(settings: Settings, argv: list[str]) -> None:
    with capture_logs() as logs:
        code = command.run(argv, settings=settings)
    assert code == command.EXIT_USAGE
    assert [(e["event"], e["reason"]) for e in logs] == [("message_set_aside_refused", "usage")]
    assert not settings.paths.notifications_db.exists()


def test_no_outbox_is_refused_and_never_made(settings: Settings) -> None:
    with capture_logs() as logs:
        code = command.run(["17"], settings=settings)
    assert code == command.EXIT_REFUSED
    assert logs[0]["reason"] == "no notifications.db: nothing waits"
    assert not settings.paths.notifications_db.exists()


def test_a_message_that_is_not_waiting_is_refused(settings: Settings) -> None:
    (stuck,) = _outbox(settings, "refused for good")
    assert command.run([str(stuck)], settings=settings) == command.EXIT_DONE

    with capture_logs() as logs:
        again = command.run([str(stuck)], settings=settings)
        unknown = command.run(["99"], settings=settings)

    assert (again, unknown) == (command.EXIT_REFUSED, command.EXIT_REFUSED)
    assert [e["reason"].split(",")[0] for e in logs] == [
        f"message {stuck} was set aside already",
        "no message 99 in the outbox",
    ]


def test_main_logs_a_crash_with_its_own_exit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(argv: object, *, settings: Settings) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "run", _boom)
    monkeypatch.setattr(command.sys, "argv", ["unblock"])
    try:
        assert command.main() == command.EXIT_FAILED
    finally:
        structlog.reset_defaults()


def test_main_runs_the_command_on_its_argument(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    (stuck,) = _outbox(settings, "refused for good")
    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command.sys, "argv", ["unblock", str(stuck)])
    try:
        assert command.main() == command.EXIT_DONE
    finally:
        structlog.reset_defaults()
    assert _waiting(settings) == []
    assert (settings.paths.logs_dir / "unblock.log").exists()


def test_the_make_target_runs_this_module() -> None:
    makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text(encoding="utf-8")
    assert "unblock-message:\n\t.venv/bin/python -m trading_agent.notify.unblock \"$(ID)\"" in makefile
