"""The unblock command: set aside one message the chat refused for good (t14, the review of PR #134).

    make unblock-message ID=17

A message the chat refuses as such — `notification_not_sent` with ``lasting=message`` — holds every
later one, and no run reports while it does, so the watcher alarms (t11). ``ID`` is the
``message_id`` that line names. The message is kept, never sent, and its Flags never recorded as
delivered: a change it told is told again by the next cycle, in a message of its own; a run's failure
or return it told is not (runbook § A message refused for good). Run by hand, between two runs, after
`make backup DB=notifications`; never inside a run.

Orchestration only; the rule is the store's (:meth:`NotificationStore.set_aside`). Its answers are
log lines, as the other operator commands' are.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from typing import Final

import structlog

from ..config import Settings, load_settings, log_retired_keys
from ..logging_setup import operator_level, setup_logging
from ..state.migrations import apply_notifications_migrations
from ..state.notification_store import NotificationStore, SetAsideRefused

log = structlog.get_logger(__name__)

EXIT_DONE: Final = 0
EXIT_REFUSED: Final = 1  # nothing set aside: no outbox, no such message, delivered, or set aside
EXIT_USAGE: Final = 2
EXIT_FAILED: Final = 3  # something broke; the outbox is as it was
WHY: Final = "set aside by hand: the chat refused it for good (make unblock-message)"


def run(argv: Sequence[str], *, settings: Settings) -> int:
    """Set aside the message named by ``argv``'s one argument, its id."""
    text = argv[0].strip() if len(argv) == 1 else ""
    if re.fullmatch(r"[0-9]{1,18}", text) is None or int(text) < 1:
        log.warning(
            "message_set_aside_refused",
            reason="usage",
            expected="ID, the message_id of the journal's notification_not_sent line",
        )
        return EXIT_USAGE
    message_id = int(text)
    path = settings.paths.notifications_db
    if not path.exists():
        # Never an empty outbox made in its place: there is nothing in one to set aside.
        log.warning(
            "message_set_aside_refused", reason=f"no {path.name}: nothing waits", db=str(path)
        )
        return EXIT_REFUSED
    apply_notifications_migrations(path)
    with NotificationStore(path) as store:
        try:
            message = store.set_aside(message_id, WHY)
        except SetAsideRefused as refused:
            log.warning("message_set_aside_refused", reason=str(refused), message_id=message_id)
            return EXIT_REFUSED
        waiting = store.waiting_count()
    log.warning(
        "message_set_aside",
        message_id=message.id,
        kind=message.kind,
        queued_by=message.process,
        happened_at=message.happened_at.isoformat(),
        attempts=message.attempts,
        last_error=message.last_error,
        still_waiting=waiting,
    )
    return EXIT_DONE


def main() -> int:
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "unblock")
    log_retired_keys(settings)
    try:
        return run(sys.argv[1:], settings=settings)
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
