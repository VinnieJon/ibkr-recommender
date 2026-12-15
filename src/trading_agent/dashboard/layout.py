"""Where each tab's parts stand — contracts/sheets-template.md as code.

A test holds the two together: the header rows, the lines above them, the data rows and their limits.
The Congress tab is retired (ADR 0019): it has no layout, so the agent neither writes nor reads it.
Candidates and Findings came with Iter 5 (candidates t12) as new tabs, so no header row of an
existing tab changed then. `Mine` and `Rules` are the user's: they have no layout here, only the
headers or labels the client finds them by.

**A version cell per tab** (candidates-additions sad.md §8). Each header row closes with its own
tab's version, ``template v1`` until that tab's header changes: a tab whose header changed is a new
version of that tab alone, so the owner edits one header row, not every one. Candidates is at
version 2 from candidates-additions drop 1 (t04), its growth and dividend columns in place of
``Revenue 5y``, and at version 3 from drop 2 (t12), seven report columns after ``Summary``; every
other tab is at version 1. A copy whose Candidates header is an older version reads as a changed
layout, and that tab is not written into shifted columns (PRD AC-17).
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.state.store import Tab


def version_cell(version: int) -> str:
    """The cell closing a header row of that version: a template of another version shows as a
    different header (Iter 6 AC-23)."""
    return f"template v{version}"


class TabLayout(BaseModel):
    """One tab: its lines above the table, its header row, the agent's columns and row limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tab: Tab
    top_lines: int  # rows 1..n of column A: the freshness line, then any status lines
    header_row: int  # 1-based
    names: tuple[str, ...]  # the header row from A, as the template has it, before the version cell
    agent_columns: int  # how many columns from A the agent writes
    max_rows: int
    version: int = Field(default=1, ge=1)  # the tab's own template version

    @property
    def header(self) -> tuple[str, ...]:
        """The whole header row, from A to the version cell, as the client checks it."""
        return (*self.names, version_cell(self.version))

    @property
    def first_data_row(self) -> int:
        return self.header_row + 1  # nothing between the header and the data (the contract's rules)

    @property
    def last_data_row(self) -> int:
        return self.first_data_row + self.max_rows - 1

    @property
    def columns(self) -> tuple[str, ...]:
        return self.header[: self.agent_columns]


LAYOUTS: Final[dict[Tab, TabLayout]] = {
    "positions": TabLayout(
        tab="positions",
        top_lines=2,
        header_row=3,
        names=(
            "Symbol",
            "Flag",
            "Dist%",
            "Last",
            "Price at",
            "Rec Stop",
            "Peak",
            "Trail %",
            "Qty",
            "Earnings",
            "Price note",
            "Avg Cost",
            "P&L $",
            "P&L %",
            "Note",
        ),
        # Avg Cost (L) is the agent's from portfolio progress t08 (ADR 0027): the broker's, written
        # over the formula an older copy holds there. The header is unchanged, so is the version.
        agent_columns=12,
        max_rows=100,
    ),
    "scorecard": TabLayout(
        tab="scorecard",
        top_lines=2,
        header_row=3,
        names=("Scorecard",),
        agent_columns=1,
        max_rows=200,
    ),
    "log": TabLayout(
        tab="log",
        top_lines=1,
        header_row=2,
        names=("Time", "Process", "Level", "Event", "Detail"),
        agent_columns=5,
        max_rows=500,
    ),
    "calendar": TabLayout(
        tab="calendar",
        top_lines=4,
        header_row=5,
        names=("Symbol", "Next earnings", "Days", "Time"),
        agent_columns=4,
        max_rows=100,
    ),
    "candidates": TabLayout(
        tab="candidates",
        top_lines=6,
        header_row=7,
        names=(
            "Symbol",
            "Company",
            "Industry",
            "Market value",
            "P/E",
            "P/FCF",
            "Return on capital",
            "Margin",
            "Margin 5y avg",
            "Net debt / EBITDA",
            "FCF years",
            # Version 2 (candidates-additions drop 1): growth and the dividend for Revenue 5y.
            "Revenue 1y",
            "Revenue 3y/yr",
            "Growth",
            "Dividend",
            "Div yield",
            "Warning signs",
            "Insider buys 90d",
            "Next earnings",
            "Portfolio",
            "New",
            "10-K",
            "Newest filed",
            "Figures from",
            "Summary",
            # Version 3 (candidates-additions drop 2): the latest report's conclusion.
            "Report",
            "EPS vs estimate",
            "Revenue vs year ago",
            "Margin vs year ago",
            "Improved",
            "Report figures from",
            "Report link",
        ),
        agent_columns=32,
        max_rows=100,  # the settings' rows (T8) are at most 100
        version=3,
    ),
    "findings": TabLayout(
        tab="findings",
        top_lines=2,
        header_row=3,
        names=("Symbol", "Kind", "What", "Filing", "Filed", "Found", "Quote"),
        agent_columns=7,
        max_rows=200,
    ),
    # The post-sale watch (ADR 0024): a new tab, so at version 1.
    "sold": TabLayout(
        tab="sold",
        top_lines=2,
        header_row=3,
        names=(
            "Symbol",
            "Sold",
            "Sold at",
            "Avg Cost",
            "Profit/share",
            "Low",
            "Low on",
            "Re-entry",
            "To level %",
            "Last",
            "Price at",
            "Trail %",
            "Stop",
            "Own risk",
            "Status",
        ),
        agent_columns=15,
        max_rows=50,  # the settings' max_watches is at most 50
    ),
    # Portfolio progress (ADR 0027; PRD AC-11 - AC-16): a new tab, so at version 1. Three tables
    # side by side under one header row, a blank column between them — each stock, the verdict on
    # each full sale, each session for the template's two charts — so a phone shows the first from
    # the left. The sessions are the longest: about 250 a year.
    "progress": TabLayout(
        tab="progress",
        top_lines=4,
        header_row=5,
        names=(
            "Stock",
            "Realized $",
            "Held $",
            "Total $",
            "",
            "Sold",
            "Stock",
            "Qty",
            "Sold at",
            "Kind",
            "Compared with",
            "Verdict $",
            "Status",
            "",
            "Session",
            "Profit $",
            "Realized $",
            "Held $",
            "Return",
            "S&P 500",
        ),
        agent_columns=20,
        max_rows=1000,
    ),
}

# The contract's own version: the newest of its tabs' (contracts/sheets-template.md, front matter).
CONTRACT_VERSION: Final = max(layout.version for layout in LAYOUTS.values())
