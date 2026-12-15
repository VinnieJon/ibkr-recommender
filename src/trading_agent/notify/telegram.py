"""Sending what waits in the outbox to the user's chat (iter7-notifications sad §4, §6 flows 1-2,
§8; ADR 0021; PRD AC-03, AC-15, AC-19, N1, N3, N5).

One method of the chat service is ever called, the one that sends: `sendMessage`, through
:mod:`trading_agent.fetch`, to the one chat the settings name. Nothing here asks the service for
anything it holds — no updates, no webhook — so nothing written to the bot can reach the agent
(AC-15); a test over the package holds that.

Each message goes as plain text, with no parse mode and link previews off (sad §8), oldest first
whichever process queued it, one a second (the fetcher's pace for the chat), within the run's budget.
It counts as delivered only when the service confirms it with the id it gave the message; a refusal,
a time-out or the end of the time it may use stops the send and leaves the rest for the next run, in
their order (AC-03). There are no retries: the next run is the retry (N3).

**Time.** A message starts only with its own pace and timeout left over and above the reserve the
run's report needs, so a long queue never costs the report: what fits goes, the rest waits, and the
run still reports (the review of PR #130). A request refused before it left — the budget, the chat's
limit, a refusal for rate earlier in the run — is not an attempt: the message is left as it was.

**Refused for good.** A refusal the next run would get again stays at the head of the line like any
other: the store neither skips nor marks it, every message after it waits, the run does not report
and the watcher alarms (sad §4, *How silence is caught*). Its log line says which kind it is, since
the remedies differ (t14's runbook): the chat refused *this message* (400) — remove its one row — or
it refused *the bot or the chat* (401, 403, 404, and a 400 that says the chat is not found) — put
the settings right, and everything waiting goes in order.
"""

from __future__ import annotations

import re
from typing import Final, Literal, Self

import structlog
from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.config import Settings
from trading_agent.fetch import (
    Budget,
    Fetched,
    Fetcher,
    FetchError,
    LimitReached,
    OverBudget,
    Refused,
)
from trading_agent.logging_setup import redact
from trading_agent.state.notification_store import Message, NotificationStore

log = structlog.get_logger(__name__)

# The one method called, and its address as the fetcher is given it: the bot's token goes into the
# path there, never here (fetch's `path_key`).
SEND_MESSAGE: Final = "https://api.telegram.org/sendMessage"
# The most one request to the chat or the watcher is given: both answer in well under a second.
REQUEST_TIMEOUT_S: Final = 2.0
# The chat's pace, one message a second (PRD N5): what a message may wait before it leaves.
PACE_S: Final = 1.0
# Kept back from the messages for the run's report: a look-up of the check, its timeout, its ping.
REPORT_RESERVE_S: Final = 3 * REQUEST_TIMEOUT_S

# Why a send stopped with messages waiting: the time ran out, or the chat did not take one.
Stop = Literal["time", "refused"]
# A refusal the next run would get again unless something changes: of this message, or of the
# bot's token or the chat itself. None for one that may pass.
Lasting = Literal["message", "setup"]
_SETUP_STATUSES: Final = frozenset({401, 403, 404})
_CHAT_NOT_FOUND: Final = re.compile(r"chat not found", re.IGNORECASE)


class Sent(BaseModel):
    """What one run's send did (N5: counted and logged with each run)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # False when the bot's credentials are missing: nothing was sent, nothing may be reported.
    on: bool
    delivered: int = 0
    # Why the send stopped with messages still waiting, and the reason in words (redacted); both
    # None when it left nothing waiting.
    stop: Stop | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _one_outcome(self) -> Self:
        if (self.stop is None) != (self.reason is None):
            raise ValueError("a send that stopped says why, and only then")
        if not self.on and (self.delivered or self.stop is not None):
            raise ValueError("a send with notifications off sent nothing")
        return self

    @property
    def emptied(self) -> bool:
        """Nothing was left waiting: every message queued before the send was confirmed."""
        return self.on and self.stop is None

    @property
    def may_report(self) -> bool:
        """The chat took every message it was given (sad §4): the outbox emptied, or the time kept
        for the report stopped the send. A message the chat did not take keeps the run silent."""
        return self.on and self.stop != "refused"


def send_waiting(
    store: NotificationStore,
    fetcher: Fetcher,
    settings: Settings,
    *,
    budget: Budget,
    reserve_s: float = 0.0,
) -> Sent:
    """Send the messages waiting in ``store``'s outbox, oldest first, until none waits, one is not
    confirmed, or ``budget`` has no more than ``reserve_s`` and one message's time left; mark each
    as the service answered it.

    Only a fetch failure is handled here: every one stops the send and is logged. An error of the
    store's own — the outbox locked past its 30-second wait — is raised, for the run to decide.
    """
    switch = settings.notifications
    chat = settings.secrets.telegram_chat_id
    if not switch.enabled or chat is None:
        log.info("notifications_off", reason=switch.reason, waiting=store.waiting_count())
        return Sent(on=False)
    chat_id = chat.get_secret_value()
    delivered = 0
    with store.sending(settings.secrets.ibkr_account_id) as outbox:
        while (message := outbox.next_waiting()) is not None:
            if budget.remaining() - reserve_s < PACE_S + REQUEST_TIMEOUT_S:
                reason = (
                    f"what is left of the {budget.seconds:g} s is kept for the report"
                    if reserve_s > 0
                    else f"the {budget.seconds:g} s given to the chat are spent"
                )
                _not_sent(message, reason, attempted=False)
                return Sent(on=True, delivered=delivered, stop="time", reason=reason)
            left = fetcher.sent()["telegram"]
            try:
                answer = fetcher.post(
                    SEND_MESSAGE,
                    _body(chat_id, message.text),
                    budget=fetcher.budget(PACE_S + REQUEST_TIMEOUT_S),
                )
                chat_message_id = _confirmed_id(answer)
            except FetchError as exc:
                attempted = fetcher.sent()["telegram"] > left
                if attempted:
                    outbox.refused(message.id, exc.reason)
                status = exc.status if isinstance(exc, Refused) and attempted else None
                _not_sent(
                    message,
                    exc.reason,
                    attempted=attempted,
                    status=status,
                    lasting=_lasting(status, exc.reason),
                )
                stop: Stop = "time" if isinstance(exc, (OverBudget, LimitReached)) else "refused"
                return Sent(on=True, delivered=delivered, stop=stop, reason=exc.reason)
            except _NotConfirmed as exc:
                # The service answered 2xx without confirming: it may have shown the message, so
                # the next run may repeat it — at least once, never lost (sad §8).
                reason = redact(f"the chat's answer did not confirm the message: {exc}")
                outbox.refused(message.id, reason)
                _not_sent(message, reason, attempted=True)
                return Sent(on=True, delivered=delivered, stop="refused", reason=reason)
            outbox.delivered(message.id)
            delivered += 1
            log.info(
                "notification_sent",
                message_id=message.id,
                chat_message_id=chat_message_id,
                kind=message.kind,
                queued_by=message.process,
                attempts=message.attempts + 1,
            )
    return Sent(on=True, delivered=delivered)


class _NotConfirmed(Exception):
    """A 2xx answer that does not confirm the message: no `ok`, or no id for it."""


def _body(chat_id: str, text: str) -> dict[str, object]:
    """The request: the one chat, the text as written, no parse mode, no link preview (sad §8)."""
    return {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}


def _confirmed_id(answer: Fetched) -> int:
    """The id the service gave the message, from `{"ok": true, "result": {"message_id": N}}`."""
    try:
        parsed = answer.parsed()
    except ValueError as exc:
        raise _NotConfirmed("not JSON") from exc
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        raise _NotConfirmed("no ok")
    result = parsed.get("result")
    message_id = result.get("message_id") if isinstance(result, dict) else None
    if not isinstance(message_id, int) or isinstance(message_id, bool):
        raise _NotConfirmed("no message id")
    return message_id


def _lasting(status: int | None, reason: str) -> Lasting | None:
    """Whether the next run would get this refusal again, and whose it is: the bot's token or the
    chat refused (401, 403, 404, or a 400 saying the chat is not found), or this message (any other
    400). Every other status — 408, 425, 429 — may pass."""
    if status in _SETUP_STATUSES or (status == 400 and _CHAT_NOT_FOUND.search(reason)):
        return "setup"
    if status == 400:
        return "message"
    return None


def _not_sent(
    message: Message,
    reason: str,
    *,
    attempted: bool,
    status: int | None = None,
    lasting: Lasting | None = None,
) -> None:
    log.warning(
        "notification_not_sent",
        message_id=message.id,
        kind=message.kind,
        queued_by=message.process,
        reason=redact(reason),
        status=status,
        attempted=attempted,
        attempts=message.attempts + (1 if attempted else 0),
        lasting=lasting,
    )
