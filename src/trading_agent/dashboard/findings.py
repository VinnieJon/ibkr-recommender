"""The Findings tab (candidates PRD AC-05, AC-11, AC-14; contracts/sheets-template.md § Findings):
what was found on the latest selection's candidates after it was made, the newest first — a warning
sign in a later filing, each with the filing that shows it, and from step 2 Claude's notes with the
quote each stands on (AC-15, AC-16).

Pure: the cycle hands in what it read of ``candidates.db`` (publish.py).
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from trading_agent.dashboard.candidates import NO_SELECTION, SelectionRead
from trading_agent.dashboard.cells import KYIV, Cell, aware, in_words, serial, serial_date
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.state.candidate_store import FindingKind, FindingRecord

KIND_WORDS: Final[dict[FindingKind, str]] = {
    "WARNING": "warning sign",
    "NOTE": "note",
    "REPORT": "report",  # a report conclusion that is news (candidates-additions AC-15)
}


def findings_tab(read: SelectionRead, now: datetime) -> TabContent:
    """One row per finding on the selection shown, the newest found first, up to the tab's limit."""
    selection = read.selection
    if selection is None:
        return TabContent(tab="findings", lines=(freshness_line(now), NO_SELECTION), rows=())
    made = in_words(aware(selection.finished_at).astimezone(KYIV).date())
    tickers = {c.cik: c.ticker for c in read.companies}
    tickers.update({c.cik: c.ticker for c in selection.candidates})
    found = sorted(selection.findings, key=lambda f: (f.found_at, f.id), reverse=True)
    limit = LAYOUTS["findings"].max_rows
    if not found:
        line = f"Nothing found since the selection of {made}"
    elif len(found) > limit:
        line = (
            f"Found since the selection of {made}, the newest first: {limit} shown of "
            f"{len(found)}"
        )
    else:
        line = f"Found since the selection of {made}, the newest first"
    rows = tuple(_row(f, tickers) for f in found[:limit])
    return TabContent(tab="findings", lines=(freshness_line(now), line), rows=rows)


def _row(finding: FindingRecord, tickers: dict[str, str]) -> tuple[Cell, ...]:
    return (
        tickers.get(finding.cik, finding.cik),
        KIND_WORDS[finding.kind],
        finding.what,
        finding.filing_url,
        serial_date(finding.filed),
        serial(finding.found_at),
        finding.quote,
    )
