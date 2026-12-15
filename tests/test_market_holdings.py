"""The market reading of each holding at a stop Flag (market-or-stock t04; PRD AC-01 - AC-09)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from trading_agent.config import MarketConfig
from trading_agent.dashboard.view import PositionView
from trading_agent.market.holdings import NO_CLOSE, NO_PRICE, new_york_midnight, read_holdings
from trading_agent.market.log import record_left_out
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.store import StateStore

RULE = MarketConfig()
AS_OF = datetime(2026, 12, 11, 15, 30, tzinfo=UTC)
FRI = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)  # 11:00 New York


def _view(symbol: str, flag: str, last: float | None = 107.03, **kw: object) -> PositionView:
    values: dict[str, object] = {
        "symbol": symbol,
        "flag": flag,
        "dist": -0.01,
        "last": last,
        "last_as_of": AS_OF if last is not None else None,
        "stop": 108.0,
        "peak": 117.4,
        "pct": 8.0,
        "qty": 1,
    }
    values.update(kw)
    return PositionView.model_validate(values)


def test_holdings_at_a_stop_flag_are_read_and_the_rest_are_not() -> None:
    views = [
        _view("CEZ", "STOP TRIGGERED"),
        _view("ILKA", "WATCH", last=97.98),
        _view("WEBO", "OK", last=124.17),
        _view("AOX", "NEW", last=121.68),
    ]
    closes = {"CEZ": 115.57, "ILKA": 104.74, "WEBO": 124.37, "AOX": 120.0}
    got = read_holdings(views, closes, set(closes), 705.29, 703.50, RULE)
    assert set(got.readings) == {"CEZ", "ILKA"}
    assert got.left_out == {}
    cez = got.readings["CEZ"]
    assert (cez.holding, cez.market, cez.reading) == (Decimal("-7.4"), Decimal("0.3"), "own")


def test_without_a_holding_at_a_stop_flag_the_fund_is_not_even_judged() -> None:
    assert read_holdings([_view("WEBO", "OK")], {}, set(), None, None, RULE) == read_holdings(
        [], {}, set(), 1.0, 1.0, RULE
    )


@pytest.mark.parametrize(
    ("price", "close", "why"),
    [
        (None, 703.5, "no price for the QQQ fund this cycle"),
        (705.29, None, "no previous close for the QQQ fund this cycle"),
        (-1.0, 703.5, "the QQQ fund's prices could not be read"),
    ],
)
def test_a_fund_that_cannot_be_read_is_named_as_the_reason_for_every_holding(
    price: float | None, close: float | None, why: str
) -> None:
    views = [_view("CEZ", "STOP TRIGGERED"), _view("ILKA", "WATCH")]
    closes = {"CEZ": 115.57, "ILKA": 104.74}
    got = read_holdings(views, closes, set(closes), price, close, RULE, "QQQ")
    assert got.readings == {}
    assert set(got.left_out) == {"CEZ", "ILKA"}
    assert all(reason.startswith(why) for reason in got.left_out.values())


def test_a_price_the_gate_did_not_take_or_a_missing_close_leaves_the_holding_out() -> None:
    views = [
        _view("CEZ", "STOP TRIGGERED"),  # the gate refused this cycle's price: a kept one shows
        _view("ILKA", "WATCH", last=None),
        _view("WEBO", "WATCH", last=124.17),
    ]
    closes = {"CEZ": 115.57, "ILKA": 104.74, "WEBO": None}
    got = read_holdings(views, closes, {"ILKA", "WEBO"}, 705.29, 703.5, RULE)
    assert got.readings == {}
    assert got.left_out == {"CEZ": NO_PRICE, "ILKA": NO_PRICE, "WEBO": NO_CLOSE}


def test_a_price_taken_without_the_brokers_time_is_still_read() -> None:
    # Review of #213: a price note about a missing time is no reason to drop the reading.
    views = [_view("CEZ", "STOP TRIGGERED", last_as_of=None, price_note="no broker time")]
    got = read_holdings(views, {"CEZ": 115.57}, {"CEZ"}, 705.29, 703.5, RULE)
    assert set(got.readings) == {"CEZ"}


def test_a_close_the_rule_cannot_read_leaves_the_holding_out_with_why() -> None:
    got = read_holdings([_view("CEZ", "WATCH")], {"CEZ": 0.0}, {"CEZ"}, 705.29, 703.5, RULE)
    assert got.readings == {}
    assert got.left_out["CEZ"].startswith("its prices could not be read")


def test_the_new_york_day_starts_at_its_midnight() -> None:
    # 01:30 UTC on 12 Dec is still the evening of 11 Dec in New York.
    start = new_york_midnight(datetime(2026, 12, 12, 1, 30, tzinfo=UTC))
    assert start.isoformat() == "2026-12-11T00:00:00-05:00"


@pytest.fixture
def store(tmp_path: Path) -> StateStore:
    db = tmp_path / "state.db"
    apply_migrations(db)
    s = StateStore(db)
    s.__enter__()
    return s


def _left_out_rows(store: StateStore) -> list[tuple[str | None, str]]:
    return [(e.symbol, e.detail) for e in store.recent_events(50) if e.event == "reading_left_out"]


def test_a_reading_left_out_is_told_with_the_stock_once_a_new_york_day(store: StateStore) -> None:
    run = store.start_run()
    left = {"CEZ": "no price for the S&P 500 fund this cycle", "ILKA": NO_CLOSE}
    record_left_out(store, run, left, FRI)
    record_left_out(store, run, left, FRI + timedelta(hours=1))  # the same day: told already
    assert sorted(_left_out_rows(store)) == [
        ("CEZ", "CEZ: no price for the S&P 500 fund this cycle"),
        ("ILKA", f"ILKA: {NO_CLOSE}"),
    ]
    record_left_out(store, run, left, FRI + timedelta(days=3))  # Monday: told again
    assert len(_left_out_rows(store)) == 4


def test_a_store_that_fails_costs_nothing_but_the_record(store: StateStore) -> None:
    # Review of #213, N2: a side record never stops the cycle.
    run = store.start_run()
    store.conn.execute("DROP TABLE cycle_events")
    with capture_logs() as logs:
        record_left_out(store, run, {"CEZ": NO_CLOSE}, FRI)
    assert [e["event"] for e in logs] == ["reading_left_out_unrecorded"]
