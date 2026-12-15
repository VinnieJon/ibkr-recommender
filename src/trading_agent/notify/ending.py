"""A run's last step, one frame for the cycle, the collection and the selection (iter7-notifications
sad §4 *Failure handling*, §6; ADR 0021, 0022; PRD AC-19, N3).

:func:`finish` is the frame. With notifications off it only says so: nothing is queued and
``notifications.db`` is not opened (AC-19). Otherwise it opens ``notifications.db``, migrated first,
hands it and the moment it writes at to the run's own ``queue`` step — what the run has to say, read
back from the run's own records — then sends what waits, whichever process queued it, and reports
the run to its check (:func:`~trading_agent.notify.watcher.send_and_report`). What a run says is the
run's; the frame decides nothing.

**A notification never fails a run** (sad §4). Whatever is raised inside the frame — the run's
read-back of its own records, ``notifications.db`` that cannot be opened or written, the outbox held
past its wait, a message its model refuses — is caught here, logged as ``notifications_failed``,
and the run's outcome and exit code stand. What was queued before the error waits for the next run;
with no report, the watcher alarms when the deadline in force passes. A stop — ``SystemExit``,
``KeyboardInterrupt`` — is not caught: the process is going, and the deadline catches it too.

The one module of the package that opens a database, ``notifications.db``, for the run that calls it
(the review of PR #132): the frame was the same in each command.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Final

import structlog

from trading_agent.config import NotifyProcess, Settings
from trading_agent.fetch import Fetcher
from trading_agent.notify.messages import Written
from trading_agent.notify.watcher import Notified, send_and_report
from trading_agent.state.migrations import apply_notifications_migrations
from trading_agent.state.notification_store import NotificationStore

log = structlog.get_logger(__name__)

# A run's own step: what it has to say, queued in the store it is handed, written at the moment.
Queue = Callable[[NotificationStore, Written], None]

# What a recorded reason starts with when an exception's text was kept with its class, the way
# `sec.filing.why` keeps it — "FetchError: …", "an unexpected error: RuntimeError: …" — and the
# address a fetch failure ends with, "(https://…)": a log line and a tab keep both, a message
# neither.
_CLASS_FIRST: Final = re.compile(r"^(an unexpected error: )?[A-Z]\w*: ")
_ADDRESS_LAST: Final = re.compile(r"\s*\((?:https?://)[^()\s]*\)$")


def utc_now() -> datetime:
    """The wall clock, as every run's last step reads it unless given another."""
    return datetime.now(UTC)


def finish(
    process: NotifyProcess,
    settings: Settings,
    queue: Queue,
    *,
    fetcher: Fetcher | None = None,
    now: Callable[[], datetime] = utc_now,
) -> Notified | None:
    """The run's last step: ``queue`` what ``process`` has to say, send what waits and report the
    run — or, with notifications off, only say so. What was sent and reported; None when off or
    when the step failed. ``fetcher`` is the step's own — one is made when none is given, never the
    run's: the collection's marks the collection alive at each request — and ``now`` the wall
    clock."""
    switch = settings.notifications
    if not switch.enabled:
        log.info("notifications_off", process=process, reason=switch.reason)
        return None
    try:
        path = settings.paths.notifications_db
        apply_notifications_migrations(path)
        with NotificationStore(path) as store, ExitStack() as stack:
            queue(store, Written(now=now(), notify=settings.notify))
            # Opened only for the send, once the queueing is done (the review of PR #133).
            sender = fetcher if fetcher is not None else stack.enter_context(Fetcher(settings))
            return send_and_report(process, store, sender, settings, now=now)
    # The notification step's guard, beside each command's top-level one: whatever fails here,
    # the run's outcome and exit code stand (sad §4).
    except Exception as exc:  # noqa: BLE001
        log.error("notifications_failed", process=process, error=f"{type(exc).__name__}: {exc}")
        return None


def crashed(exc: BaseException) -> str:
    """A run's crash in a message's words — ``an unexpected error: database is locked`` — the same
    for every run. No exception class: the run's ``fatal`` line keeps it."""
    first = next(iter(str(exc).splitlines()), "").strip()
    return f"an unexpected error: {first}" if first else "an unexpected error"


def in_words(reason: str) -> str:
    """A reason a run recorded, as a message says it: without the exception's class it may start
    with and the address in brackets a fetch failure ends with — ``FetchError: sec: refused with
    HTTP 503 (https://…)`` reads ``sec: refused with HTTP 503``. Secrets and links are the
    message's to break (``messages.plain``)."""
    return _ADDRESS_LAST.sub("", _CLASS_FIRST.sub(r"\1", reason, count=1))
