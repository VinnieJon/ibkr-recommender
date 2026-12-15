"""What one tab is to show this cycle: its lines above the table and its rows, as cells."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.dashboard.cells import Cell
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.state.store import Tab


class TabContent(BaseModel):
    """A tab's whole content: written in one request, the rest of its range cleared (AC-12)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tab: Tab
    lines: tuple[str, ...]  # A1, A2, … — the freshness line first
    rows: tuple[tuple[Cell, ...], ...]

    @model_validator(mode="after")
    def _fits_its_layout(self) -> TabContent:
        layout = LAYOUTS[self.tab]
        if len(self.lines) != layout.top_lines:
            raise ValueError(f"{self.tab}: {layout.top_lines} lines above the table, not {len(self.lines)}")
        if len(self.rows) > layout.max_rows:
            raise ValueError(f"{self.tab}: at most {layout.max_rows} rows, not {len(self.rows)}")
        # Every row exactly as wide as the agent's columns: a narrower one would leave the cells
        # beyond it as the last cycle wrote them (the review of PR #85).
        uneven = [r for r in self.rows if len(r) != layout.agent_columns]
        if uneven:
            raise ValueError(f"{self.tab}: every row is {layout.agent_columns} cells wide")
        return self
