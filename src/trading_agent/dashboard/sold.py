"""The Sold tab (post-sale watch PRD AC-01, AC-12, AC-14; ADR 0024; contracts/sheets-template.md
§ Sold).

One row per stock watched after a sale, the nearest its re-entry level first, one not priced yet
last. Every price is on the watch's current basis, a split allowed for (AC-08). The suggested
percent and its stop are worked out at the level, as the signal's are; the agent never says how many
shares (ADR 0024).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final

from trading_agent.dashboard.cells import KYIV, Cell, aware, in_kyiv, serial, serial_date
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.ibkr.models import broker_exchange
from trading_agent.reentry import distance_pct, level, profit_per_share, suggest
from trading_agent.reentry.state import WatchState

NONE_WATCHED: Final = "No stock watched: a stock sold in full is watched from the broker's sale"


def watching_line(count: int, rebound_pct: float) -> str:
    return (
        f"{count} watched · re-entry at the low since the sale + {rebound_pct:g}% · "
        "suggestions, never orders"
    )


def _split_words(ratio: float) -> str:
    """2 → "2-for-1", 0.1 → "1-for-10", 1.5 → "1.5-for-1"."""
    if ratio >= 1:
        return f"{ratio:g}-for-1"
    return f"1-for-{1 / ratio:g}"


def _low_on(w: WatchState) -> date:
    """The day the low since the sale fell on: a session, a quote's Kyiv day, or the sale's."""
    low = w.low
    if w.quote_low is not None and w.quote_low == low and w.quote_low_at is not None:
        return aware(w.quote_low_at).astimezone(KYIV).date()
    if w.history_low is not None and w.history_low == low and w.history_low_on is not None:
        return w.history_low_on
    return w.sold_on


def status(w: WatchState) -> str:
    """What the row says of the watch, in words."""
    said: list[str] = []
    if w.unpriced_since is not None:
        said.append(f"no price since {in_kyiv(w.unpriced_since)}")
    elif w.last_price is None:
        said.append("priced from the next cycle")
    elif w.signalled_low is not None and w.signalled_low <= w.low:
        said.append("level reached: told")
    else:
        said.append("watching")
    if w.split_ratio != 1:
        said.append(f"a {_split_words(w.split_ratio)} split allowed for")
    if broker_exchange(w.exchange) is None:  # none, or one the broker is not asked on
        said.append("hourly prices only")
    return " · ".join(said)


def _row(w: WatchState, rebound_pct: float, floor_pct: float) -> tuple[Cell, ...]:
    low = w.low
    at_level = level(low, rebound_pct)
    profit = profit_per_share(w.typed, w.split_ratio)
    s = suggest(profit, at_level, rebound_pct, floor_pct)
    to_level = None if w.last_price is None else distance_pct(w.last_price, at_level) / 100
    return (
        w.symbol,
        serial_date(w.sold_on),
        w.current_sale_price,
        w.current_avg_cost,
        profit,
        low,
        serial_date(_low_on(w)),
        at_level,
        to_level,
        w.last_price,
        serial(w.last_price_at) if w.last_price_at is not None else None,
        s.pct / 100,
        s.stop,
        s.own if s.own > 0 else None,
        status(w),
    )


def sold_tab(
    watches: Sequence[WatchState],
    now: datetime,
    *,
    rebound_pct: float,
    floor_pct: float,
) -> TabContent:
    """The nearest the level first — a stock past it leads — and one not priced yet last."""
    rows = [_row(w, rebound_pct, floor_pct) for w in watches]
    rows.sort(key=lambda r: (r[8] is None, r[8] if isinstance(r[8], float) else 0.0, str(r[0])))
    limit = LAYOUTS["sold"].max_rows
    line = watching_line(len(rows), rebound_pct) if rows else NONE_WATCHED
    return TabContent(
        tab="sold",
        lines=(freshness_line(now, prices=True), line),
        rows=tuple(rows[:limit]),
    )
