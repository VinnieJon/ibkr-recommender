"""The Scorecard tab (Iter 6 t15; PRD AC-18): what `make scorecard` prints, one line a row."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from trading_agent import scorecard
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.scorecard_tab import scorecard_tab
from trading_agent.state.disclosure_store import Check, DisclosureStore
from trading_agent.state.migrations import apply_disclosures_migrations

NOW = datetime(2026, 10, 19, 14, 46, tzinfo=timezone.utc)


def test_the_scorecard_tab_is_the_commands_text_line_for_line(tmp_path: Path) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as store:
        collection = store.start_collection()
        store.record_check(collection, Check(source="sec", outcome="OK", new_items=0))
        store.record_check(collection, Check(source="broker", outcome="FAILED", reason="timeout"))
        store.record_check(collection, Check(source="prices", outcome="OFF", reason="no key"))
        text = scorecard.render(scorecard.read(store))
    tab = scorecard_tab(text, NOW, collection="Collection finished …")
    assert [r[0] for r in tab.rows] == text.rstrip("\n").splitlines()
    assert "  Broker: never succeeded; latest failed at " in text  # the tabs' words (AC-17)
    assert "Congress" not in text  # retired with congressional trades (ADR 0019)
    assert tab.lines[1] == "Collection finished …"


def test_a_scorecard_longer_than_the_tab_says_where_the_rest_is() -> None:
    text = "\n".join(f"line {i}" for i in range(250))
    tab = scorecard_tab(text, NOW, collection="…")
    assert len(tab.rows) == LAYOUTS["scorecard"].max_rows
    assert tab.rows[-2][0] == "line 198"
    assert tab.rows[-1][0] == "… 51 more lines: make scorecard"
