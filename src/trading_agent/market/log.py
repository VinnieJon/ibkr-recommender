"""Telling the Log tab of a market reading left out (market-or-stock AC-09, N2): once a New York day
for each stock and reason, so a fund that cannot be priced is not told eight times a day.

A side record: a store that fails here is logged and passed over, never allowed to cost the cycle its
tabs or a stop its message (N2), as the cycle's other side records are (portfolio progress N6).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime

import structlog

from trading_agent.market.holdings import new_york_midnight
from trading_agent.state.store import StateStore

log = structlog.get_logger(__name__)


def record_left_out(
    store: StateStore, run_id: int, left_out: Mapping[str, str], now: datetime
) -> None:
    """Each holding at a stop Flag without its reading, on the Log tab with the stock and why,
    unless the same was told since ``now``'s New York midnight."""
    if not left_out:
        return
    try:
        said = store.events_since("reading_left_out", new_york_midnight(now))
        for symbol, why in sorted(left_out.items()):
            detail = f"{symbol}: {why}"
            if (symbol, detail) in said:
                continue
            log.warning("reading_left_out", symbol=symbol, reason=why)
            store.record_event(run_id, "reading_left_out", "warning", detail, symbol=symbol, at=now)
    except sqlite3.Error as exc:
        log.warning("reading_left_out_unrecorded", error=f"{type(exc).__name__}: {exc}")
