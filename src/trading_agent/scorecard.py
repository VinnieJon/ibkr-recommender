"""The scorecard command: show the latest stored verdicts and the state of every source.

    make scorecard

It only reads (ADR 0014): ``disclosures.db`` is opened, never created or migrated, and nothing is
written to it. The report is the command's output, so it goes to standard output as text; the log
records only a failure. What it shows, in order (PRD AC-01, AC-02, AC-06, AC-12, AC-13):

- each source's "checked at [Kyiv time], N new since [previous check]" line first — for a failed
  latest check, when it last succeeded, never "nothing new"; for one switched off, since when and
  why;
- the pass/fail line and its history;
- the latest snapshot, on living companies only and then on all: the verdict in words, and for
  opportunistic and routine signals, overall and by size class, the sample and — only once a line
  exists — the average and its margin; from method version 2, the lead the verdict is judged on —
  opportunistic less routine within each month and size class, with the signals it compared (ADR
  0018); then the purchases counted but not scored.

Congressional trades are not shown since they were retired (ADR 0019): their rows stay in the file,
unread, and neither the House nor the Senate is a source any more.

Nothing here is a position: no flag of the hourly dashboard (OK, WATCH, STOP TRIGGERED, NEW) appears
in it (AC-13).
"""

from __future__ import annotations

import math
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Final, TextIO, get_args
from zoneinfo import ZoneInfo

import structlog
from pydantic import BaseModel, ConfigDict

from .config import Settings, load_settings, log_retired_keys
from .dashboard.lines import check_line
from .logging_setup import setup_logging
from .scoring.method import WINDOW_DAYS
from .state.disclosure_store import (
    DisclosureStore,
    LineRecord,
    Source,
    SourceState,
    VerdictKind,
    VerdictLead,
    VerdictRecord,
    VerdictStat,
)
from .state.schema import DISCLOSURES_SCHEMA_VERSION

log = structlog.get_logger(__name__)

EXIT_DONE = 0
EXIT_NOT_READY = 1  # no file yet, or one at another schema version: nothing to read yet
EXIT_FAILED = 3

# The owner reads every time in Kyiv (AC-13); the host runs Berlin, the market New York.
KYIV: Final = ZoneInfo("Europe/Kyiv")


_VERDICT_WORDS: Final[dict[VerdictKind, str]] = {
    "WORKS": "works",
    "DOES_NOT_WORK": "does not work",
    "CANNOT_TELL": "cannot tell yet",
    "MEASUREMENT_SUSPECT": "measurement suspect: the control group moved",
}

# Every reason a purchase is counted but not scored, in plain words, in the order shown. The two
# that PRD AC-04 counts under "likely company offering" are shown under that heading.
_OFFERING: Final = ("OFFERING_WORDS", "OUTSIDE_DAY_RANGE")
_REASONS: Final[dict[str, str]] = {
    "OFFERING_WORDS": "the notes describe the company's offering",
    "OUTSIDE_DAY_RANGE": "the price lies outside that day's trading range",
    "NOT_A_PRICE": "no usable price in the filing",
    "AMENDED": "reported in an amended filing",
    "COMPANY_PLAN": "bought under a stock plan or by dividend reinvestment",
    "NO_COMPANY": "no company to price it by",
    "DATED_AFTER_FILING": "dated after its own filing",
    "NOT_A_SESSION": "dated on a day with no trading session",
    "NO_SIZE_CLASS": "no share count filed before it, so no size class",
}


_LABEL_ROWS: Final = (("OPPORTUNISTIC", "Opportunistic"), ("ROUTINE", "Routine (the control)"))
_SIZE_ROWS: Final = (("ALL", "all"), ("LARGE", "large companies"), ("SMALL", "small companies"))
# Where a count's column starts in the "counted, not scored" rows.
_COUNT_LABEL: Final = 68


def in_kyiv(moment: datetime) -> str:
    """A moment as the owner reads it: ``2026-10-12 14:02 Kyiv``."""
    return moment.astimezone(KYIV).strftime("%Y-%m-%d %H:%M") + " Kyiv"


def percent(fraction: float) -> str:
    """A fraction as a signed percent with the digits it has — 0.0025 is ``+0.25%``, 0.00123456
    is ``+0.123456%`` — so the line confirmed and audited is the line stored. Rounded at the
    tenth decimal only to drop the float's own noise (0.0025 × 100 is 0.25000000000000006)."""
    value = round(fraction * 100, 10) + 0.0  # + 0.0 turns -0.0 into 0.0
    return f"{value:+.10f}".rstrip("0").rstrip(".") + "%"


class Scorecard(BaseModel):
    """Everything the scorecard shows, read from ``disclosures.db`` in one go."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sources: tuple[SourceState, ...]
    lines: tuple[LineRecord, ...]
    snapshot: tuple[VerdictRecord, ...]


def read(store: DisclosureStore) -> Scorecard:
    """Read what the scorecard shows, from one state of the file: a line recorded while it reads
    cannot leave the snapshot judged against it without its line. Reads only."""
    with store.reading():
        return _read(store)


def _read(store: DisclosureStore) -> Scorecard:
    return Scorecard(
        sources=tuple(store.source_state(source) for source in get_args(Source)),
        lines=tuple(store.lines()),
        snapshot=tuple(sorted(store.latest_snapshot(), key=lambda v: v.scope != "LIVING")),
    )


# ------------------------------------------------------------------------------- rendering
def render(card: Scorecard) -> str:
    """The scorecard as text for a terminal."""
    out: list[str] = [
        "Insider scorecard",
        "Read from disclosures.db; nothing is written. Every time is Kyiv time.",
        "",
        "Sources",
        *(f"  {check_line(s)}" for s in card.sources),
        "",
    ]
    out += _lines(card.lines)
    out += _snapshot(card.snapshot, card.lines)
    return "\n".join(out).rstrip("\n") + "\n"


def _line_text(line: LineRecord) -> str:
    return (
        f"{percent(line.threshold)} over {WINDOW_DAYS} days, recorded "
        f"{in_kyiv(line.recorded_at)} by {line.recorded_by}"
    )


def _lines(lines: Sequence[LineRecord]) -> list[str]:
    if not lines:
        return [
            "Pass/fail line",
            "  None recorded yet. Record it first, before any result is seen:",
            "  make set-line LINE=<percent over 30 days>, e.g. LINE=0.25 for +0.25%",
            "",
        ]
    out = ["Pass/fail line", f"  {_line_text(lines[-1])}"]
    out += [f"  replaced: {_line_text(old)}" for old in reversed(lines[:-1])]
    return [*out, ""]


def _snapshot(snapshot: Sequence[VerdictRecord], lines: Sequence[LineRecord]) -> list[str]:
    if not snapshot:
        return [
            "Verdict",
            "  None formed yet: the daily collection forms one, and so does make set-line.",
            "",
        ]
    first = snapshot[0]
    out = [f"Verdict — method version {first.method_version}, formed {in_kyiv(first.formed_at)}"]
    by_id = {line.id: line for line in lines}
    line = by_id.get(first.line_id) if first.line_id is not None else None
    if line is None:
        out.append(
            "  No pass/fail line was recorded when it was formed, so it shows counts only — no "
            "average, margin or verdict (PRD AC-02)."
        )
    else:
        out.append(f"  Judged against the line {_line_text(line)}.")
        if first.leads:
            out.append(
                "  What must clear it, margin included: how far opportunistic signals led routine "
                "ones of the same month and size class (ADR 0018)."
            )
        if lines and lines[-1].id != line.id:
            out.append(
                f"  That line has since been replaced by {percent(lines[-1].threshold)}; the next "
                "verdict is judged against it."
            )
    out.append("")
    for verdict in snapshot:
        out += _verdict(verdict, averaged=line is not None)
    return out


def _verdict(v: VerdictRecord, *, averaged: bool) -> list[str]:
    title = (
        "Living companies only"
        if v.scope == "LIVING"
        else "All companies, including those that no longer trade"
    )
    out = [title]
    overall = {s.label: s for s in v.stats if s.size_class == "ALL"}
    lead = next((lead for lead in v.leads if lead.size_class == "ALL"), None)
    if v.verdict is not None and lead is not None:
        # Method version 2: the verdict rests on the signals compared, not on every one scored.
        out.append(
            f"  Verdict: {_VERDICT_WORDS[v.verdict]} — opportunistic less routine, on "
            f"{lead.signals:,} opportunistic and {lead.control_signals:,} routine signals compared "
            f"in {lead.months:,} months"
            if lead.months
            else f"  Verdict: {_VERDICT_WORDS[v.verdict]} — no month had opportunistic and routine "
            "signals of one size class to compare"
        )
    elif v.verdict is not None:
        opportunistic = overall["OPPORTUNISTIC"]
        out.append(
            f"  Verdict: {_VERDICT_WORDS[v.verdict]} — on {opportunistic.signals:,} opportunistic "
            f"signals ({opportunistic.purchases:,} purchases) in {opportunistic.months:,} months"
        )
    header = f"    {'':<22}{'signals':>9}{'purchases':>11}{'months':>8}"
    if averaged:
        header += f"{'average':>10}  {'margin (95%)':<12}"
    out.append(header)
    for label, name in _LABEL_ROWS:
        out.append(f"    {name}")
        for size, size_name in _SIZE_ROWS:
            stat = next(s for s in v.stats if s.label == label and s.size_class == size)
            out.append(_stat_row(size_name, stat, averaged=averaged))
    if v.leads:
        out.append("    Opportunistic less routine, within each month and size — what is judged")
        lead_header = f"    {'':<22}{'opport.':>9}{'routine':>11}{'months':>8}"
        out.append(lead_header + (f"{'lead':>10}  {'margin (95%)':<12}" if averaged else ""))
        for size, size_name in _SIZE_ROWS:
            row = next(lead for lead in v.leads if lead.size_class == size)
            out.append(_lead_row(size_name, row, averaged=averaged))
    early = sum(s.early_exits for s in v.stats if s.size_class == "ALL")
    out.append(
        f"  Of the scored signals, {early:,} at an early exit: the company stopped trading inside "
        f"the {WINDOW_DAYS} days and was scored at its last close"
    )
    out += _left_out(v)
    return [*out, ""]


def _stat_row(name: str, s: VerdictStat, *, averaged: bool) -> str:
    row = f"      {name:<20}{s.signals:>9,}{s.purchases:>11,}{s.months:>8,}"
    return row + _average(s.mean, s.margin, "fewer than two months") if averaged else row


def _lead_row(name: str, lead: VerdictLead, *, averaged: bool) -> str:
    # The signals compared, of each label: those in months and sizes that had both.
    row = f"      {name:<20}{lead.signals:>9,}{lead.control_signals:>11,}{lead.months:>8,}"
    few = "fewer than two months with both labels"
    return row + _average(lead.mean, lead.margin, few) if averaged else row


def _average(mean: float | None, margin: float | None, few: str) -> str:
    if mean is None or margin is None:
        return f"{'—':>10}  —"
    shown = f"±∞ ({few})" if math.isinf(margin) else f"±{margin * 100:.2f}%"
    return f"{mean * 100:>+9.2f}%  {shown}"


def _count_row(indent: int, label: str, count: int) -> str:
    return f"{' ' * indent}{label:<{_COUNT_LABEL - indent}}{count:>9,}"


def _left_out(v: VerdictRecord) -> list[str]:
    counts: dict[str, int] = {e.reason: e.purchases for e in v.exclusions}
    offering = sum(counts.get(r, 0) for r in _OFFERING)
    unclassified = "unclassified: the insider missed a year of the three before"
    out = [
        "  Counted, not scored (purchases):",
        _count_row(4, unclassified, v.unclassified),
        _count_row(4, "no price at all", v.unpriced),
        _count_row(4, "excluded: likely company offering", offering),
        *(_count_row(6, _REASONS[r], counts.get(r, 0)) for r in _OFFERING),
    ]
    # Every other reason the snapshot counts — it holds each of its method version's, zeros
    # included — in the order above, and one this module has no words for under its own name.
    others = [r for r in _REASONS if r not in _OFFERING and r in counts]
    others += sorted(r for r in counts if r not in _REASONS and r != "NO_PRICE")
    out += [_count_row(4, f"excluded: {_REASONS.get(r, r)}", counts[r]) for r in others]
    return out


# The oldest disclosures.db the scorecard can read: everything it shows is there since version 1, so a
# file a deploy has not yet migrated — that is the next collection's work — still shows (the review
# of PR #81). Raised only when the scorecard starts reading something newer.
READS_FROM_VERSION: Final = 1


# --------------------------------------------------------------------------------- command
def run(settings: Settings, out: TextIO) -> int:
    """Write the scorecard to ``out``. Opens the file only if it exists, and never migrates it."""
    path = settings.paths.disclosures_db
    if not path.exists():
        out.write(
            f"No {path} yet: nothing has been collected. A collection makes it — make collect "
            "here, the trading-collect unit on the host.\n"
        )
        return EXIT_NOT_READY
    with DisclosureStore(path) as store:
        version = store.schema_version()
        if not READS_FROM_VERSION <= version <= DISCLOSURES_SCHEMA_VERSION:
            what_next = (
                "it was made by a newer version of the agent: update this checkout"
                if version > DISCLOSURES_SCHEMA_VERSION
                else "the next collection migrates it"
            )
            out.write(
                f"{path} is at schema version {version}, and this agent reads versions "
                f"{READS_FROM_VERSION} to {DISCLOSURES_SCHEMA_VERSION}: {what_next}.\n"
            )
            return EXIT_NOT_READY
        card = read(store)
    out.write(render(card))
    return EXIT_DONE


def main() -> int:
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, settings.secrets.log_level, "scorecard")
    log_retired_keys(settings)
    try:
        return run(settings, sys.stdout)
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
