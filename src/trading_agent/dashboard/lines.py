"""The lines above a table: how the collection and each source fared (PRD AC-10, AC-17).

In the words AC-17 gives — "checked at [time], N new since [previous check]", N even when 0; after a
failure "last succeeded at [time]; latest failed at [time]: [reason]", never "0 new"; a source
switched off "not collected since [date]: [reason]" — and, for the collection, whether it finished,
was stopped, is still at work, or died without saying so (sad.md §8). Kyiv time, in words.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final, Literal

from trading_agent.dashboard.cells import dated_in_kyiv, in_kyiv
from trading_agent.state.disclosure_store import CollectionRecord, Source, SourceState

# A collection is let go as dead when it has shown no sign of life for this long (t13) — or, written
# before it showed any, past its unit's twenty-hour limit (ADR 0011).
COLLECTION_SILENT_AFTER: Final = timedelta(minutes=15)
COLLECTION_LIMIT: Final = timedelta(hours=20)

SOURCE_NAMES: Final[dict[Source, str]] = {
    "sec": "SEC",
    "broker": "Broker",
    "prices": "Prices",
    "earnings": "Earnings",
}


def check_line(s: SourceState) -> str:
    """One source, in AC-17's words. A failure dates both its moments with their year: the last
    success may lie months back."""
    name = SOURCE_NAMES[s.source]
    latest = s.latest
    if latest is None:
        return f"{name}: never checked"
    if latest.outcome == "OFF":
        off_since = s.off.since if s.off is not None else latest.checked_at
        reason = s.off.reason if s.off is not None else latest.reason
        return f"{name}: not collected since {dated_in_kyiv(off_since, with_time=False)}: {reason}"
    if latest.outcome == "FAILED":
        last = s.last_success
        succeeded = (
            "never succeeded"
            if last is None
            else f"last succeeded at {dated_in_kyiv(last.checked_at)}"
        )
        return (
            f"{name}: {succeeded}; latest failed at {dated_in_kyiv(latest.checked_at)}: "
            f"{latest.reason}"
        )
    previous = s.previous_success
    since = "the first check" if previous is None else in_kyiv(previous.checked_at)
    return f"{name}: checked at {in_kyiv(latest.checked_at)}, {latest.new_items:,} new since {since}"


CollectionState = Literal["finished", "failed", "stopped", "running", "unfinished"]


def collection_state(c: CollectionRecord, now: datetime) -> CollectionState:
    """How a collection ended, or whether it is at work or died without recording it — the one
    rule the tabs' collection line and the Log tab share."""
    if c.status == "OK":
        return "finished"
    if c.status == "FAILED":
        # Failed with no failed check: it was stopped — systemctl stop, its time limit, a crash —
        # and recorded as failed on the way out (collect.collect). A stop after a source had failed
        # reads as "failed": the record does not tell the two apart.
        return "failed" if c.failed else "stopped"
    if c.alive_at is not None:
        return "unfinished" if now - c.alive_at > COLLECTION_SILENT_AFTER else "running"
    return "unfinished" if now - c.started_at > COLLECTION_LIMIT else "running"


def collection_line(latest: CollectionRecord | None, now: datetime, unreadable: str | None) -> str:
    """The `A2` line of the tabs that read the collection (contracts/sheets-template.md)."""
    if unreadable is not None:
        return f"Disclosures not available yet: {unreadable}"
    if latest is None:
        return "No collection yet"
    started = in_kyiv(latest.started_at)
    ended = latest.finished_at or latest.started_at
    state = collection_state(latest, now)
    if state == "running":
        return f"Collection running since {started}: this tab shows what is stored so far"
    if state == "unfinished":
        seen = latest.alive_at or latest.started_at
        return f"Last collection did not finish: started {started}, last sign of life {in_kyiv(seen)}"
    if state == "stopped":
        return f"Last collection was stopped before it finished: started {started}, stopped {in_kyiv(ended)}"
    failed = " — a source failed" if state == "failed" else ""
    return f"Collection finished {in_kyiv(ended)}{failed}"
