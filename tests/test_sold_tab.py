"""The Sold tab (post-sale watch t05; PRD AC-01, AC-12, AC-14; contracts/sheets-template.md § Sold)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.dashboard.sold import NONE_WATCHED, sold_tab, status, watching_line
from trading_agent.reentry.state import WatchState

NOW = datetime(2026, 11, 20, 15, 46, tzinfo=UTC)  # Friday 17:46 Kyiv
SOLD_ON = date(2026, 11, 16)


def _watch(**change: Any) -> WatchState:
    base: dict[str, Any] = {
        "symbol": "RUNE",
        "sold_on": SOLD_ON,
        "sale_price": 225.0,
        "avg_cost": 205.0,
        "instrument_id": 10079,
        "exchange": "NASDAQ",
        "started_at": NOW - timedelta(days=3),
    }
    return WatchState(**{**base, **change})


def _row(**change: Any) -> dict[str, Any]:
    content = sold_tab([_watch(**change)], NOW, rebound_pct=8.0, floor_pct=4.0)
    (row,) = content.rows
    return dict(zip(LAYOUTS["sold"].columns, row, strict=True))


def test_a_priced_watch_shows_the_sale_the_low_the_level_and_the_suggestion() -> None:
    row = _row(
        history_low=210.0,
        history_low_on=date(2026, 11, 18),
        last_price=218.0,
        last_price_at=NOW,
        quote_low=215.0,
        quote_low_at=NOW,
    )
    assert row["Symbol"] == "RUNE"
    assert (row["Sold at"], row["Avg Cost"], row["Profit/share"]) == (225.0, 205.0, 20.0)
    assert (row["Low"], row["Re-entry"]) == (210.0, pytest.approx(226.80))
    assert row["To level %"] == pytest.approx((226.80 - 218.0) / 218.0)
    assert row["Last"] == 218.0 and row["Price at"] is not None
    # +20 at 226.80 is 8.8%: the default 8% is suggested, the stop 208.66, no own money at risk.
    assert row["Trail %"] == pytest.approx(0.08)
    assert row["Stop"] == pytest.approx(208.656)
    assert row["Own risk"] is None
    assert row["Status"] == "watching"
    assert row["Low on"] == (date(2026, 11, 18) - date(1899, 12, 30)).days  # a serial date


def test_too_little_profit_shows_the_own_money_at_risk() -> None:
    row = _row(avg_cost=220.0, quote_low=210.0, last_price=212.0, last_price_at=NOW)
    assert row["Trail %"] == pytest.approx(0.08)
    assert row["Own risk"] == pytest.approx(18.144 - 5.0)


def test_a_watch_not_yet_priced_says_so_and_dates_its_low_by_the_sale() -> None:
    row = _row()
    assert row["Status"] == "priced from the next cycle"
    assert (row["Last"], row["To level %"], row["Price at"]) == (None, None, None)
    assert row["Low"] == 225.0
    assert row["Low on"] == (SOLD_ON - date(1899, 12, 30)).days


def test_a_quotes_low_is_dated_in_kyiv() -> None:
    # 23:30 UTC on the 19th is the 20th in Kyiv.
    at = datetime(2026, 11, 19, 23, 30, tzinfo=UTC)
    row = _row(quote_low=209.0, quote_low_at=at, last_price=209.0, last_price_at=at)
    assert row["Low on"] == (date(2026, 11, 20) - date(1899, 12, 30)).days


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"last_price": 228.0, "signalled_low": 210.0, "quote_low": 210.0}, "level reached: told"),
        ({"last_price": 220.0, "signalled_low": 215.0, "quote_low": 210.0}, "watching"),
        (
            {"unpriced_since": datetime(2026, 11, 19, 14, 45, tzinfo=UTC)},
            "no price since Thu 19 Nov 16:45 Kyiv",
        ),
        ({"last_price": 110.0, "split_ratio": 2.0}, "watching · a 2-for-1 split allowed for"),
        ({"last_price": 2200.0, "split_ratio": 0.1}, "watching · a 1-for-10 split allowed for"),
        ({"last_price": 220.0, "exchange": None}, "watching · hourly prices only"),
        # An exchange the broker is not asked on: no daily history either.
        ({"last_price": 220.0, "exchange": "OTC"}, "watching · hourly prices only"),
        # A watch begun before 17 Nov holds the SEC's spelling: still a daily history.
        ({"last_price": 220.0, "exchange": "Nasdaq"}, "watching"),
    ],
)
def test_the_status_says_what_holds(change: dict[str, Any], said: str) -> None:
    assert status(_watch(**change)) == said


def test_after_a_split_the_typed_values_are_shown_on_the_new_basis() -> None:
    row = _row(split_ratio=2.0, last_price=110.0, last_price_at=NOW)
    assert (row["Sold at"], row["Avg Cost"], row["Profit/share"], row["Low"]) == (
        112.5, 102.5, 10.0, 112.5,
    )  # fmt: skip


def test_the_nearest_the_level_first_and_the_unpriced_last() -> None:
    watches = [
        _watch(symbol="AMD", sale_price=150.0, avg_cost=120.0),  # not priced yet
        # Its level 151.20 is 8.8% above 139.
        _watch(symbol="NUKO", sale_price=140.0, avg_cost=100.0, last_price=139.0),
        _watch(symbol="RUNE", last_price=230.0, quote_low=212.0),  # past its level of 228.96
        # Its level 140.40 is 12.3% above 125.
        _watch(symbol="WEBO", sale_price=130.0, avg_cost=120.0, last_price=125.0),
    ]
    content = sold_tab(watches, NOW, rebound_pct=8.0, floor_pct=4.0)
    assert [r[0] for r in content.rows] == ["RUNE", "NUKO", "WEBO", "AMD"]
    assert content.lines[1] == watching_line(4, 8.0)
    assert content.lines[1] == (
        "4 watched · re-entry at the low since the sale + 8% · suggestions, never orders"
    )
    assert content.lines[0].endswith("prices delayed about 15 minutes")


def test_with_nothing_watched_the_tab_says_how_to_begin() -> None:
    content = sold_tab([], NOW, rebound_pct=8.0, floor_pct=4.0)
    assert (content.rows, content.lines[1]) == ((), NONE_WATCHED)
