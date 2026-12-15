"""The Log tab (PRD AC-16; contracts/sheets-template.md § Log): the agent's pulse, newest first.

Built from records, not log files (sad.md §8): the cycle's runs and events, the percents it changed,
the repairs, the daily collections with the sources that failed, and from Iter 5 the changes,
refusals and unread reads of the user's portfolio rules (candidates AC-19) and the monthly
selections, each failed one with its reason (candidates AC-10), worded as the collections are
(candidates t11). Each row's event is a
name from the log event catalogue (ARCHITECTURE.md §11 R5), at the level the catalogue gives it, and
means what the catalogue says it means; a test holds the names to the catalogue.

The tabs a run passed over for want of an id (candidates t12) are said on that run's own row, not
on a row of their own: production has no such tab until the owner adds it, and a row every cycle
would push the others off the tab.

From Iter 7 (t12) the notifications, read from the outbox as it stood at the cycle's start, before
that cycle's own send: the messages still waiting for the chat — how many, the oldest, and why the
head of the line was not delivered — and, without the bot's credentials, that notifications are off
and why (iter7 PRD AC-03, AC-19). One row each, pinned at the top: the outbox's state, not a
history.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.candidates.rules import RULE_LABELS, RULES
from trading_agent.dashboard.candidates import month_words
from trading_agent.dashboard.cells import Cell, in_kyiv, serial
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.lines import collection_state
from trading_agent.state.candidate_store import STOPPED, Attempt
from trading_agent.state.disclosure_store import CollectionRecord
from trading_agent.state.notification_store import Message
from trading_agent.state.store import (
    CycleEvent,
    EventRecord,
    Level,
    RepairRecord,
    Rule,
    RuleLogRecord,
    RunRecord,
    TrailChangeRecord,
)

Process = Literal["cycle", "collection", "selection", "repair"]
# The names the Log tab shows of its own, beside the cycle events the store records.
LogOnlyEvent = Literal[
    "cycle_finished",
    "cycle_partial",
    "run_failed",
    "run_unfinished",
    "collection_finished",
    "collection_stopped",
    "collection_unfinished",
    "selection_finished",
    "selection_failed",
    "selection_stopped",
    "selection_unfinished",
    "source_failed",
    "trail_pct_changed",
    "hwm_repaired",
    "rules_changed",
    "rules_value_refused",
    "rules_unread",
    "notifications_waiting",
    "notifications_off",
]
LogEvent = LogOnlyEvent | CycleEvent
LOG_EVENTS: Final = frozenset(get_args(LogOnlyEvent)) | frozenset(get_args(CycleEvent))
# A run is let go as dead when it has run past any cycle's limit (PRD AC-13); a collection by the
# rule the tabs' collection line uses (lines.collection_state).
CYCLE_DEAD_AFTER: Final = timedelta(minutes=15)
# A selection is let go as dead an hour past its unit's two hours (candidates sad §7): it marks no
# sign of life as a collection does, and its own handler records a stop, so one still `RUNNING`
# then was killed without it — an oom-kill.
SELECTION_DEAD_AFTER: Final = timedelta(hours=3)


class LogEntry(BaseModel):
    """One row of the Log tab."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    process: Process
    level: Level
    event: LogEvent
    detail: str


class Notices(BaseModel):
    """What the Log tab says of the notifications (iter7 AC-03, AC-19), as of the cycle's start:
    off and why; how many messages wait in the outbox and the oldest, the head of the line every
    other waits behind; or why the outbox could not be read this cycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    off: str | None = None
    waiting: int = Field(default=0, ge=0)
    head: Message | None = None
    unread: str | None = None


def _pct(value: float) -> str:
    return f"{value:g}%"


def _stop(value: float | None) -> str:
    return "none" if value is None else f"{value:.2f}"


def tabs_not_written(not_written: Sequence[tuple[str, str]]) -> str:
    """The tabs a run did not write, each reason said once — `calendar, log: HTTP 503; positions:
    …` — in the order the run recorded them: a cycle that stopped leaves every tab after it with
    the same reason. The Log tab's row and the cycle's failure message share it."""
    by_reason: dict[str, list[str]] = {}
    for tab, why in not_written:
        by_reason.setdefault(why, []).append(tab)
    return "; ".join(f"{', '.join(tabs)}: {why}" for why, tabs in by_reason.items())


def from_run(run: RunRecord, now: datetime, skipped: str | None = None) -> LogEntry | None:
    """A run's row; ``skipped`` is its `tabs_skipped` event's detail, said on the same row."""
    at = run.finished_at or run.started_at
    passed_over = "" if skipped is None else f" · {skipped}"
    if run.status == "OK":
        took = (run.finished_at - run.started_at).total_seconds() if run.finished_at else 0
        what = "every tab written" if run.tabs_written else "the broker read and stored"
        return LogEntry(at=at, process="cycle", level="info", event="cycle_finished",
                        detail=f"{what}, in {took:.0f} s{passed_over}")
    if run.status == "PARTIAL":
        tabs = tabs_not_written(run.not_written)
        return LogEntry(at=at, process="cycle", level="warning", event="cycle_partial",
                        detail=f"stored, but not written — {tabs}{passed_over}")
    if run.status == "FAILED":
        return LogEntry(at=at, process="cycle", level="critical", event="run_failed",
                        detail=run.error or "failed")
    if now - run.started_at > CYCLE_DEAD_AFTER:  # RUNNING, and past any cycle's time
        return LogEntry(at=run.started_at, process="cycle", level="critical",
                        event="run_unfinished", detail="stopped without recording how it ended")
    return None  # the cycle writing this very tab


def from_collection(c: CollectionRecord, now: datetime) -> list[LogEntry]:
    at = c.finished_at or c.started_at
    state = collection_state(c, now)
    if state == "finished":
        return [LogEntry(at=at, process="collection", level="info", event="collection_finished",
                         detail="every source that is on succeeded")]
    if state == "stopped":
        return [LogEntry(at=at, process="collection", level="warning",
                         event="collection_stopped", detail="stopped before it finished")]
    if state == "failed":
        sources = ", ".join(source for source, _ in c.failed)
        return [LogEntry(at=at, process="collection", level="info", event="collection_finished",
                         detail=f"failed: {sources}")] + [
            LogEntry(at=at, process="collection", level="error", event="source_failed",
                     detail=f"{source}: {why}")
            for source, why in c.failed
        ]
    if state == "unfinished":
        seen = c.alive_at or c.started_at
        return [LogEntry(at=seen, process="collection", level="error",
                         event="collection_unfinished",
                         detail=f"did not finish: started {in_kyiv(c.started_at)}, "
                                f"last sign of life {in_kyiv(seen)}")]
    return []  # still at work: the tabs that read it say "collection running since"


def from_selection(a: Attempt, now: datetime) -> LogEntry | None:
    """A monthly selection's row (candidates AC-10), as a collection's is worded: made, failed with
    its reason, stopped, or killed without recording how it ended."""
    which = f"the {month_words(a.month)} selection"
    if a.status == "OK":
        return LogEntry(at=a.finished_at or a.started_at, process="selection", level="info",
                        event="selection_finished", detail=f"{which} made")
    if a.status == "FAILED" and (a.reason or "").startswith(STOPPED):
        # A stop, by hand or the unit's two hours, as a collection's stop is worded: no failure.
        return LogEntry(at=a.finished_at or a.started_at, process="selection", level="warning",
                        event="selection_stopped", detail=f"{which} {a.reason}")
    if a.status == "FAILED":
        return LogEntry(at=a.finished_at or a.started_at, process="selection", level="error",
                        event="selection_failed", detail=f"{which} failed: {a.reason}")
    if now - a.started_at > SELECTION_DEAD_AFTER:
        return LogEntry(at=a.started_at, process="selection", level="error",
                        event="selection_unfinished",
                        detail=f"{which} did not finish: started {in_kyiv(a.started_at)}")
    return None  # still at work


def from_event(e: EventRecord) -> LogEntry:
    return LogEntry(at=e.at, process="cycle", level=e.level, event=e.event, detail=e.detail)


def from_trail_change(c: TrailChangeRecord) -> LogEntry:
    return LogEntry(
        at=c.at, process="cycle", level="info", event="trail_pct_changed",
        detail=(f"{c.symbol}: trail {_pct(c.old.pct)} → {_pct(c.new.pct)} "
                f"({c.new.source.lower()}), stop {_stop(c.old_stop)} → {_stop(c.new_stop)}"),
    )


def rule_name(rule: Rule) -> str:
    """`Max per company`: the rule's label on `Rules`, without its " %"."""
    return RULE_LABELS[rule].removesuffix(" %")


def _rule_pct(value: float | None) -> str:
    return "not set" if value is None else _pct(value)


def from_rule_events(records: Sequence[RuleLogRecord]) -> list[LogEntry]:
    """The rules' changes, refusals and unread reads (candidates AC-19). A run that read neither
    cell, for one reason, is one row: the tab was not read."""
    entries = []
    unread: dict[tuple[int, str], list[RuleLogRecord]] = {}
    for r in records:
        e = r.event
        if e.kind == "CHANGED":
            new = _rule_pct(e.new_pct) + (" (cell cleared)" if e.new_pct is None else "")
            entries.append(LogEntry(at=r.at, process="cycle", level="info", event="rules_changed",
                                    detail=f"{rule_name(e.rule)}: {_rule_pct(e.old_pct)} → {new}"))
        elif e.kind == "REFUSED":
            entries.append(LogEntry(
                at=r.at, process="cycle", level="warning", event="rules_value_refused",
                detail=f'{rule_name(e.rule)}: "{e.value}" — {e.reason}; the rule in force stays',
            ))
        else:
            unread.setdefault((e.run_id, e.reason or ""), []).append(r)
    for (_, reason), group in unread.items():
        rules = {r.event.rule for r in group}
        if rules == set(RULES):
            detail = f"Rules not read: {reason}; the rules last read stay in force"
        else:
            (rule,) = rules
            detail = f"{rule_name(rule)}: not read — {reason}; the rule last read stays in force"
        entries.append(LogEntry(at=group[0].at, process="cycle", level="warning",
                                event="rules_unread", detail=detail))
    return entries


def from_notices(notices: Notices, now: datetime) -> list[LogEntry]:
    """The notifications as they stood at the cycle's start, before its own send: off and why
    (AC-19), and what waits for the chat — the head of the line, and why it was not delivered when a
    cause is recorded (AC-03). A refusal shows here at the next cycle; the watcher's alarm comes
    from the run not reporting (t11)."""
    entries = []
    if notices.off is not None:
        entries.append(LogEntry(at=now, process="cycle", level="info", event="notifications_off",
                                detail=f"notifications off: {notices.off}"))
    if notices.unread is not None:
        entries.append(LogEntry(at=now, process="cycle", level="warning",
                                event="notifications_waiting",
                                detail=f"the messages waiting were not read: {notices.unread}"))
    elif notices.waiting and notices.head is not None:
        head = notices.head
        what = "1 message waits" if notices.waiting == 1 else f"{notices.waiting} messages wait"
        detail = (f"as of this cycle's start, {what} for the chat, the oldest of "
                  f"{in_kyiv(head.happened_at)}")
        if head.attempts == 0:
            detail += "; not sent yet"
        else:
            tries = "1 attempt" if head.attempts == 1 else f"{head.attempts} attempts"
            detail += f"; not delivered after {tries}"
            if head.last_error:
                detail += f": {head.last_error}"
        entries.append(LogEntry(at=now, process="cycle", level="warning",
                                event="notifications_waiting", detail=detail))
    return entries


def from_repair(r: RepairRecord) -> LogEntry:
    return LogEntry(
        at=r.at, process="repair", level="critical", event="hwm_repaired",
        detail=f"{r.symbol}: peak {r.old_price:.2f} → {r.new_price:.2f}, by {r.repaired_by}",
    )


def log_tab(
    now: datetime,
    *,
    runs: Sequence[RunRecord],
    events: Sequence[EventRecord],
    trail_changes: Sequence[TrailChangeRecord],
    repairs: Sequence[RepairRecord],
    collections: Sequence[CollectionRecord],
    rule_events: Sequence[RuleLogRecord] = (),
    selections: Sequence[Attempt] = (),
    notices: Notices | None = None,
) -> TabContent:
    """Every entry, newest first, as many as the tab holds — below the notifications' rows, which
    are pinned at the top whatever the times of the rest."""
    skipped = {e.run_id: e.detail for e in events if e.event == "tabs_skipped"}
    entries = [e for r in runs if (e := from_run(r, now, skipped.get(r.id))) is not None]
    entries += [e for c in collections for e in from_collection(c, now)]
    entries += [e for a in selections if (e := from_selection(a, now)) is not None]
    entries += [from_event(e) for e in events if e.event != "tabs_skipped"]
    entries += [from_trail_change(c) for c in trail_changes]
    entries += [from_repair(r) for r in repairs]
    entries += from_rule_events(rule_events)
    entries.sort(key=lambda e: e.at, reverse=True)
    if notices is not None:
        entries = from_notices(notices, now) + entries
    rows: tuple[tuple[Cell, ...], ...] = tuple(
        (serial(e.at), e.process, e.level, e.event, e.detail)
        for e in entries[: LAYOUTS["log"].max_rows]
    )
    return TabContent(tab="log", lines=(freshness_line(now),), rows=rows)
