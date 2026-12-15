"""Reporting a run to the outside watcher, and the run's last step: send, then report
(iter7-notifications sad §4, §6 flows 1-3, §8; ADR 0021; PRD AC-06, N2, N3, N5).

A process reports to its own check — the cycle's, the collection's or the selection's — when the
chat took every message it was given: the send left nothing waiting, or stopped only to keep the
time the report needs (:data:`telegram.REPORT_RESERVE_S`), and the rest wait for the next run. A
run whose message the chat did not take stays silent, and the watcher alarms when the deadline in
force passes (AC-06). A run that failed but told the user reports like any other (owner,
2026-10-25).

**The order: ping, then the timeout** (the review of PR #130). The watcher alarms `timeout` +
`grace` after a check's last ping, and counts a new timeout from the ping already there. So the
ping lands first, then "now" is read, and the timeout set is the process's next start by its timer
plus its usual run time, counted from that now, with the settings' grace: the deadline stored is
built from the same pieces, so it is the one the watcher holds.

**Three outcomes.** The ping not landing is *not reported*: nothing changed at the watcher. The
ping landing and the timeout not — refused, unanswered, the check not found — is reported with the
*deadline not set*: the watcher keeps the timeout it had, now counted from this ping, and the
deadline stored is that one when this run read it, or unknown. Both landing is *reported*.

The check's id is looked up by its slug the first time and kept. A kept id the watcher refuses
(401, 403, 404), or that answers as another check, is dropped and looked up again, once.

Through :mod:`trading_agent.fetch`, within the run's budget, never retried: the next run is the
retry (N3). The ping address carries the project's ping key and the API its key in a header; both
are the fetcher's to add and mask (AC-16).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final, Literal
from urllib.parse import quote

import structlog
from pydantic import BaseModel, ConfigDict

from trading_agent.config import NotifyConfig, NotifyProcess, Settings
from trading_agent.fetch import Budget, Fetcher, FetchError, Refused
from trading_agent.notify import schedule
from trading_agent.notify.telegram import REPORT_RESERVE_S, Sent, send_waiting
from trading_agent.state.notification_store import NotificationStore

log = structlog.get_logger(__name__)

# The watcher's API, and its pings by slug: the fetcher puts the ping key before the slug.
_API: Final = "https://healthchecks.io/api/v3/checks/"
_PING: Final = "https://hc-ping.com/"
# The watcher's bounds on a check's timeout and grace, in seconds: a minute to a year.
_MIN_S: Final = 60
_MAX_S: Final = 365 * 24 * 3600
# A kept check id answered so is looked up again: the key cannot reach it, or it is gone.
_STALE: Final = frozenset({401, 403, 404})

Outcome = Literal["reported", "deadline_not_set", "not_reported", "off"]


class Reported(BaseModel):
    """What a run's report did, and the deadline the watcher now holds for the next one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Outcome
    # The deadline in force at the watcher, when it is known: set by this report, or the one the
    # watcher kept and this run read. None otherwise.
    deadline: datetime | None = None
    reason: str | None = None

    @property
    def reported(self) -> bool:
        """The ping landed: the watcher has heard from this run."""
        return self.outcome in ("reported", "deadline_not_set")


class Notified(BaseModel):
    """A run's last step, both halves: what was sent and whether the run reported."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sent: Sent
    reported: Reported


class _NoCheck(Exception):
    """The watcher's answer names no check to report to, or not the one configured."""


class _Found(BaseModel):
    """A check as the look-up answered it: its id, and the timeout and grace it had then."""

    uuid: str
    timeout: int | None = None
    grace: int | None = None

    def held(self, pinged: datetime) -> datetime | None:
        """The deadline the watcher holds after a ping at ``pinged`` with this timeout unchanged."""
        if self.timeout is None or self.grace is None:
            return None
        return pinged + timedelta(seconds=self.timeout + self.grace)


class _NotSet(Exception):
    """The timeout was not set; ``held`` is the deadline in force when this run read it."""

    def __init__(self, reason: str, held: datetime | None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.held = held


def _utc_now() -> datetime:
    return datetime.now(UTC)


def send_and_report(
    process: NotifyProcess,
    store: NotificationStore,
    fetcher: Fetcher,
    settings: Settings,
    *,
    now: Callable[[], datetime] = _utc_now,
) -> Notified:
    """A run's last step: send what waits, keeping the report's time when ``process`` reports, then
    report it — both within one budget of the run's (N3). ``now`` is the wall clock, read once the
    ping has landed.

    Every fetch failure is caught and logged; the run's status is never changed by it. An error of
    the store's own is raised, for the run to decide.
    """
    budget = fetcher.budget()
    reserve = REPORT_RESERVE_S if settings.watcher_check(process) is not None else 0.0
    sent = send_waiting(store, fetcher, settings, budget=budget, reserve_s=reserve)
    reported = report(process, sent, store, fetcher, settings, budget=budget, now=now)
    return Notified(sent=sent, reported=reported)


def report(
    process: NotifyProcess,
    sent: Sent,
    store: NotificationStore,
    fetcher: Fetcher,
    settings: Settings,
    *,
    budget: Budget,
    now: Callable[[], datetime] = _utc_now,
) -> Reported:
    """Report ``process`` to its check — ping it, then set its timeout — when ``sent`` allows and
    the settings name its check (sad §4). What is stored is what the watcher accepted."""
    if not sent.on:
        # Notifications off: a run that cannot tell the user has not told them (sad §8). Already
        # logged as `notifications_off`, which says so.
        return Reported(outcome="off", reason=settings.notifications.reason)
    slug = settings.watcher_check(process)
    if slug is None:
        # Switched off, as a source is: the Mac's settings name no check (PRD N6), a host without the
        # watcher's keys says which is missing. Not a failure of the run's.
        switch = settings.reports
        reason = switch.reason if not switch.enabled else f"no check named for the {process}"
        log.info("reports_off", process=process, reason=reason)
        return Reported(outcome="off", reason=reason)
    if not sent.may_report:
        return _not_reported(process, f"a message was not delivered: {sent.reason}")
    try:
        fetcher.post(_PING + quote(slug, safe=""), budget=budget)
    except FetchError as exc:
        return _not_reported(process, exc.reason)
    pinged = now()
    try:
        deadline = _set_timeout(process, slug, store, fetcher, budget, pinged, settings.notify)
    except _NotSet as exc:
        store.record_report(process, reported_at=pinged, deadline=exc.held)
        log.warning(
            "deadline_not_set",
            process=process,
            check=slug,
            reason=exc.reason,
            deadline=None if exc.held is None else exc.held.isoformat(),
        )
        return Reported(outcome="deadline_not_set", deadline=exc.held, reason=exc.reason)
    store.record_report(process, reported_at=pinged, deadline=deadline)
    log.info("run_reported", process=process, check=slug, deadline=deadline.isoformat())
    return Reported(outcome="reported", deadline=deadline)


def _set_timeout(
    process: NotifyProcess,
    slug: str,
    store: NotificationStore,
    fetcher: Fetcher,
    budget: Budget,
    pinged: datetime,
    notify: NotifyConfig,
) -> datetime:
    """Set the check's timeout to the next start and the usual run time, counted from ``pinged``,
    and its grace to the settings'; the deadline that gives. Raises :class:`_NotSet`."""
    due = schedule.next_start(process, pinged) + timedelta(minutes=notify.usual_minutes.of(process))
    timeout = _seconds(due - pinged)
    grace = _seconds(timedelta(minutes=notify.grace_minutes.of(process)))
    body: dict[str, object] = {"timeout": timeout, "grace": grace}
    found: _Found | None = None
    try:
        kept = store.standing(process).check_uuid
        if kept is None:
            found = _look_up(process, slug, store, fetcher, budget)
            uuid = found.uuid
        else:
            uuid = kept
        try:
            named = _update(fetcher, uuid, body, budget)
        except Refused as exc:
            if found is not None or exc.status not in _STALE:
                raise
            named = None
        else:
            if named in (None, slug):
                return pinged + timedelta(seconds=timeout + grace)
            if found is not None:
                raise _NoCheck(f"the check looked up as {slug!r} answers as {named!r}")
        # A kept id the watcher no longer knows as this check: dropped, looked up again, once.
        store.forget_check(process)
        found = _look_up(process, slug, store, fetcher, budget)
        named = _update(fetcher, found.uuid, body, budget)
        if named not in (None, slug):
            raise _NoCheck(f"the check looked up as {slug!r} answers as {named!r}")
    except FetchError as exc:
        raise _NotSet(exc.reason, found.held(pinged) if found else None) from exc
    except _NoCheck as exc:
        raise _NotSet(str(exc), found.held(pinged) if found else None) from exc
    return pinged + timedelta(seconds=timeout + grace)


def _update(fetcher: Fetcher, uuid: str, body: dict[str, object], budget: Budget) -> str | None:
    """Set the check's timeout and grace; the slug the watcher's answer names, when it names one."""
    answer = fetcher.post(_API + quote(uuid, safe=""), body, budget=budget)
    try:
        parsed = answer.parsed()
    except ValueError:
        return None
    named = parsed.get("slug") if isinstance(parsed, dict) else None
    return named if isinstance(named, str) else None


def _look_up(
    process: NotifyProcess, slug: str, store: NotificationStore, fetcher: Fetcher, budget: Budget
) -> _Found:
    """The one check named ``slug``, its id kept in the store for the next run."""
    answer = fetcher.get(f"{_API}?slug={quote(slug, safe='')}", budget=budget)
    try:
        parsed = answer.parsed()
    except ValueError as exc:
        raise _NoCheck("the watcher's answer to a check's look-up was not JSON") from exc
    checks = parsed.get("checks") if isinstance(parsed, dict) else None
    if not isinstance(checks, list):
        raise _NoCheck("the watcher's answer to a check's look-up lists no checks")
    named = [c for c in checks if isinstance(c, dict) and c.get("slug") == slug]
    if len(named) != 1:
        raise _NoCheck(f"the watcher has {len(named)} checks named {slug!r}, not one")
    check = named[0]
    uuid = check.get("uuid")
    if not isinstance(uuid, str) or not uuid:
        # A read-only key is answered with a check's `unique_key` instead: it cannot set deadlines.
        raise _NoCheck(f"the watcher gave no id for {slug!r}: is HEALTHCHECKS_API_KEY read-only?")
    store.remember_check(process, uuid)
    return _Found(uuid=uuid, timeout=_whole(check.get("timeout")), grace=_whole(check.get("grace")))


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _seconds(span: timedelta) -> int:
    """``span`` in whole seconds, within the watcher's bounds."""
    return min(max(_MIN_S, int(span.total_seconds())), _MAX_S)


def _not_reported(process: NotifyProcess, reason: str | None) -> Reported:
    log.warning("run_not_reported", process=process, reason=reason)
    return Reported(outcome="not_reported", reason=reason)
