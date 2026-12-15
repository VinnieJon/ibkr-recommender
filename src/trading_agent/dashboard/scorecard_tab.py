"""The Scorecard tab (PRD AC-18): what `make scorecard` prints, one line per row."""

from __future__ import annotations

from datetime import datetime

from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS


def scorecard_tab(text: str, now: datetime, *, collection: str) -> TabContent:
    """``text`` as `scorecard.render` gives it — the same words the command shows, so the two never
    disagree — cut at the tab's limit with a last line saying so."""
    lines = text.rstrip("\n").splitlines()
    limit = LAYOUTS["scorecard"].max_rows
    if len(lines) > limit:
        lines = [*lines[: limit - 1], f"… {len(lines) - limit + 1} more lines: make scorecard"]
    return TabContent(
        tab="scorecard",
        lines=(freshness_line(now), collection),
        rows=tuple((line,) for line in lines),
    )
