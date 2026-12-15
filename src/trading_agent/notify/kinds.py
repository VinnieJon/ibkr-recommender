"""What a notification is before it is worded or stored: the kinds `notifications.db` keeps and the
chat service's limit on one message's length (data-model.md § notifications.db version 1; sad §8).

A leaf: it imports nothing of the agent's, so the catalogue (:mod:`.messages`) and the outbox's store
(``state.notification_store``) share one list and one count without either loading the other — the
collection and the selection never load the cycle's store (PRD N7).
"""

from __future__ import annotations

from typing import Final, Literal

# The kinds `notifications.db` stores, each a message the PRD names; the schema's CHECK lists the
# same ones.
MessageKind = Literal[
    "FLAG",
    "HOLDINGS",
    "PRICE_REFUSED",
    "MINE_REFUSED",
    "TRAIL_CHANGED",
    "EARNINGS",
    "RUN_FAILED",
    "RUN_BACK",
    "SELECTION",
    "DAY_SUMMARY",
    "REENTRY",  # the post-sale watch: a re-entry level reached (AC-02 - AC-04)
    "SOLD_WATCH",  # the post-sale watch: begun, waiting, a split, unpriced
]

# The chat service's limit for one message, counted as it counts: in UTF-16 code units, so an emoji
# or any other character beyond the basic plane counts as two. SQLite's own length() counts
# characters, so the schema's cap is the looser one and this is the one that holds.
MAX_LENGTH: Final = 4096


def length(text: str) -> int:
    """``text``'s length as the chat service counts it: UTF-16 code units. A lone surrogate counts
    as one rather than failing the message that carries it."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# The classes of a run's failure (AC-07, AC-08; the owner, 2026-10-26): within a row of failures each
# class is told once, the first failure's with it; never a failure's words, which carry times and
# numbers. Coarse on purpose: a Sheets outage that leaves different tabs from one cycle to the next
# is one class, `tabs`.
# The cycle's: no fresh reading because the broker failed; stopped by any other error before the
# reading was stored; the reading stored and some tab not written, a stop after it included.
CycleFailure = Literal["broker", "crash", "tabs"]
BROKER: Final[CycleFailure] = "broker"
CRASH: Final[CycleFailure] = "crash"  # the cycle's, the collection's and the selection's alike
TABS: Final[CycleFailure] = "tabs"


def check_failed(source: str) -> str:
    """The collection's class for one source whose check failed — ``check:sec`` — one per source, so
    a night that fails on more sources than told before is told again."""
    if not source:
        raise ValueError("a check's source is named")
    return f"check:{source}"
