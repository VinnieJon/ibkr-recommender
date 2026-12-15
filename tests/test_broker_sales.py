"""The day's fills stored each cycle and the sales they make (portfolio progress t05; ADR 0027;
PRD AC-02 - AC-05, N2, N4, N6). Synthetic fills, no real figures."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from trading_agent import broker_sales
from trading_agent.broker_sales import record_sales, sale_detail
from trading_agent.config import Settings, build_settings
from trading_agent.ibkr.models import BrokerFill, FillsRecord
from trading_agent.progress.sales import Sale
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import Holding, StateStore

LIVE = "U7654321"
NY = ZoneInfo("America/New_York")
DAY = date(2026, 12, 11)
LISTED = datetime(2026, 12, 11, 10, 46, tzinfo=NY)
NOW = datetime(2026, 12, 11, 11, 46, tzinfo=NY)


@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path) -> Settings:
    env = tmp_path / "live.env"
    env.write_text(f"IBKR_ACCOUNT_ID={LIVE}\nIBKR_GATEWAY_PORT=4001\n", encoding="utf-8")
    s = build_settings(valid_yaml, env)
    db = tmp_path / "state.db"
    apply_migrations(db)
    paths = s.paths.model_copy(update={"state_db": db, "logs_dir": tmp_path / "logs"})
    return s.model_copy(update={"paths": paths})


@pytest.fixture
def store(settings: Settings) -> Iterator[StateStore]:
    with StateStore(settings.paths.state_db) as s:
        yield s


def _held(symbol: str, quantity: float, cost: float = 120.00) -> Holding:
    return Holding(symbol=symbol, quantity=quantity, average_cost=cost, price=100.0)


def _listed(store: StateStore, holdings: list[Holding], stops: dict[str, float]) -> None:
    """A reading before the sale, at ``LISTED``, with the stops it published."""
    run = store.start_run()
    store.apply_reading(LIVE, holdings, run_id=run)
    with store.conn:
        store.conn.execute("UPDATE positions_history SET captured_at = ?", (LISTED.isoformat(),))
    ProgressStore(store).record_published_stops(LIVE, stops)


def _fill(
    execution_id: str,
    symbol: str = "CEZ",
    side: str = "SELL",
    quantity: float = 10.0,
    price: float = 95.0,
    *,
    at: datetime = datetime(2026, 12, 11, 11, 12, 3, tzinfo=NY),
    commission: float | None = 1.0,
    realized: float | None = -264.1,
) -> BrokerFill:
    return BrokerFill(
        execution_id=execution_id,
        symbol=symbol,
        side=side,  # type: ignore[arg-type]
        filled_at=at,
        quantity=quantity,
        price=price,
        commission=commission,
        realized=realized if side == "SELL" else None,
    )


def _events(store: StateStore) -> list[tuple[str, str, str]]:
    rows = store.conn.execute("SELECT event, level, detail FROM cycle_events ORDER BY id").fetchall()
    return [(e, lv, d) for e, lv, d in rows]


def _record(
    store: StateStore,
    settings: Settings,
    fills: list[BrokerFill] | FillsRecord,
    holdings: list[Holding],
    *,
    kept: bool = False,
    now: datetime = NOW,
) -> tuple[Sale, ...]:
    record = fills if isinstance(fills, FillsRecord) else FillsRecord(fills=tuple(fills))
    return record_sales(
        store, store.start_run(), settings, fills=record, holdings=holdings, kept=kept, now=now
    )


def test_a_sale_found_is_recorded_with_the_brokers_figures(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10), _held("WEBO", 1, 118.00)], {"CEZ": 112.0, "WEBO": 122.7})
    (told,) = _record(store, settings, [_fill("0001.01")], [_held("WEBO", 1, 118.00)])
    (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    # The stored sale's fills are in `fills`, not on it.
    assert sale == told.model_copy(update={"fill_keys": ()})
    assert told.fill_keys == ("CEZ|2026-12-11T16:12:03Z|10|95|#1",)
    assert (sale.symbol, sale.sold_on, sale.source, sale.kind) == ("CEZ", DAY, "BROKER", "FULL")
    # The price net of commission; the broker's realized profit as it gave it (N2).
    assert (sale.quantity, sale.net_price, sale.commission, sale.realized) == (
        10.0,
        94.9,
        1.0,
        -264.1,
    )
    # Set against the reading before the sell: its shares, the broker's cost and the stop shown.
    assert (sale.held_before, sale.avg_cost, sale.rec_stop, sale.stop_sale) == (
        10.0,
        120.00,
        112.0,
        True,
    )
    assert _events(store)[-1] == (
        "sale_recorded",
        "info",
        "CEZ sold in full on Fri 11 Dec 2026: 10 at 94.90 net of 1.00 commission · realized "
        "-264.10 $, the broker's · at its stop",
    )
    stored = store.conn.execute("SELECT fill_key, source, sold_on FROM fills").fetchall()
    assert stored == [("0001.01", "BROKER", DAY.isoformat())]


def test_one_record_read_by_every_cycle_is_one_sale_told_once(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    told = [
        _record(store, settings, [_fill("0001.01")], [], now=NOW.replace(hour=11 + n))
        for n in range(5)
    ]
    assert [len(t) for t in told] == [1, 0, 0, 0, 0]
    assert len(ProgressStore(store).sales(LIVE, stop_within_pct=1.0)) == 1
    assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (1,)
    assert [e for e, _, _ in _events(store)] == ["sale_recorded"]


def test_parts_sold_across_cycles_are_one_sale_told_as_it_grows(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    first = _fill("0001.01", quantity=4, realized=-105.64)
    later = _fill(
        "0002.02",
        quantity=6,
        price=96.0,
        at=datetime(2026, 12, 11, 12, 30, tzinfo=NY),
        realized=-152.46,
    )
    (part,) = _record(store, settings, [first], [_held("CEZ", 6)])
    (full,) = _record(store, settings, [first, later], [], now=NOW.replace(hour=12, minute=46))
    assert (part.kind, part.quantity) == ("PART", 4.0)
    assert (full.kind, full.quantity, full.commission) == ("FULL", 10.0, 2.0)
    assert full.realized == pytest.approx(-258.1)
    # The quantity-weighted price less both commissions.
    assert full.net_price == pytest.approx((4 * 95.0 + 6 * 96.0 - 2.0) / 10)
    (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    assert sale.kind == "FULL"
    assert [e for e, _, _ in _events(store)] == ["sale_recorded", "sale_recorded"]


def test_a_sale_waits_for_its_reports(store: StateStore, settings: Settings) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    waiting = _fill("0001.01", commission=None, realized=None)
    assert _record(store, settings, [waiting], []) == ()
    assert ProgressStore(store).sales(LIVE, stop_within_pct=1.0) == []
    assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (0,)
    (sale,) = _record(store, settings, [_fill("0001.01")], [])
    assert sale.realized == -264.1


def test_a_record_not_read_concludes_nothing(store: StateStore, settings: Settings) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    assert _record(store, settings, FillsRecord(unread="no answer in 7 s"), []) == ()
    assert ProgressStore(store).sales(LIVE, stop_within_pct=1.0) == []
    assert _events(store) == [
        (
            "fills_unread",
            "warning",
            "the broker's record of today's fills was not read (no answer in 7 s): nothing is "
            "concluded from it, and the next cycle reads it again",
        )
    ]


def test_an_empty_reading_kept_stores_the_fills_and_decides_no_sale(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    assert _record(store, settings, [_fill("0001.01")], [_held("CEZ", 10)], kept=True) == ()
    assert ProgressStore(store).sales(LIVE, stop_within_pct=1.0) == []
    assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (1,)
    # The next reading the broker confirms decides it; the fill is not stored twice.
    (sale,) = _record(store, settings, [_fill("0001.01")], [])
    assert sale.kind == "FULL"
    assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (1,)


def test_buys_alone_are_stored_and_make_no_sale(store: StateStore, settings: Settings) -> None:
    buy = _fill("0001.01", "NUKO", "BUY", 1, 127.4, commission=0.35)
    assert _record(store, settings, [buy], [_held("NUKO", 1, 127.75)]) == ()
    assert store.conn.execute("SELECT side, commission, realized FROM fills").fetchall() == [
        ("BUY", 0.35, None)
    ]
    assert _events(store) == []


def test_a_sale_that_makes_no_sense_is_told_not_stored(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    eaten = _fill("0001.01", quantity=1, price=0.5, commission=1.0, realized=-121.81)
    assert _record(store, settings, [eaten], [_held("CEZ", 9)]) == ()
    assert _events(store) == [
        (
            "sale_not_recorded",
            "warning",
            "CEZ's sale of Fri 11 Dec 2026 not recorded: the commissions are at least what the sale "
            "brought",
        )
    ]


def test_a_store_that_fails_fails_nothing(
    store: StateStore, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*args: object, **kwargs: object) -> int:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(broker_sales.ProgressStore, "store_fills", busy)
    assert _record(store, settings, [_fill("0001.01")], []) == ()
    assert _events(store) == [
        (
            "progress_step_failed",
            "error",
            "the day's fills and sales not stored: OperationalError: database is locked; the next "
            "cycle reads them again",
        )
    ]


def test_a_sale_bought_back_says_at_what() -> None:
    sale = Sale(
        symbol="RUNE",
        sold_on=date(2026, 12, 3),
        source="BROKER",
        kind="BOUGHT_BACK",
        quantity=2.5,
        net_price=156.74,
        commission=1.0,
        realized=-59.3,
        rebuy_price=206.1,
    )
    assert sale_detail(sale) == (
        "RUNE sold and bought back at 206.10 on Thu 3 Dec 2026: 2.5 at 156.74 net of 1.00 "
        "commission · realized -59.30 $, the broker's"
    )


def test_the_fills_day_is_new_yorks_whatever_the_zone_given(
    store: StateStore, settings: Settings
) -> None:
    # 00:30 in Berlin on 12 Dec is still 11 Dec in New York, the day the sale belongs to.
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    late = _fill("0001.01", at=datetime(2026, 12, 11, 23, 30, tzinfo=UTC))
    (sale,) = _record(store, settings, [late], [], now=datetime(2026, 12, 11, 23, 45, tzinfo=UTC))
    assert sale.sold_on == DAY


def test_a_stock_with_a_fill_unread_has_no_sale_decided_from_the_rest(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10), _held("WEBO", 2, 118.00)], {"CEZ": 112.0, "WEBO": 110.0})
    # One of CEZ's two sells could not be read: the other alone would make a sale of half of it.
    record = FillsRecord(
        fills=(
            _fill("0001.01", quantity=5, realized=-125.0),
            _fill("0002.02", "WEBO", quantity=2, price=124.0, realized=11.0),
        ),
        unreadable=("CEZ",),
    )
    (told,) = _record(store, settings, record, [])
    assert told.symbol == "WEBO"
    assert [s.symbol for s in ProgressStore(store).sales(LIVE, stop_within_pct=1.0)] == ["WEBO"]
    assert store.conn.execute("SELECT symbol FROM fills").fetchall() == [("WEBO",)]
    assert _events(store)[0] == (
        "sale_not_recorded",
        "warning",
        "CEZ: a fill of it in the broker's record could not be read, so its sale is not decided "
        "from the rest; the next cycle reads the record again",
    )


def test_a_corrected_fill_is_stored_as_corrected_and_its_sale_told_again(
    store: StateStore, settings: Settings
) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    (first,) = _record(store, settings, [_fill("0001")], [])
    # The broker corrects the price: the same execution, read by the next cycle.
    corrected = _fill("0001", price=95.5, realized=-259.1)
    (again,) = _record(store, settings, [corrected], [], now=NOW.replace(hour=12))
    assert (first.net_price, again.net_price) == (94.9, 95.4)
    rows = store.conn.execute("SELECT fill_key, price, realized FROM fills").fetchall()
    assert rows == [("0001", 95.5, -259.1)]
    (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    assert (sale.net_price, sale.realized) == (95.4, -259.1)


def test_a_re_buy_price_that_moves_is_told_again(store: StateStore, settings: Settings) -> None:
    _listed(store, [_held("CEZ", 10)], {"CEZ": 112.0})
    sell = _fill("0001")
    buy = _fill("0002", side="BUY", price=96.0, at=datetime(2026, 12, 11, 11, 30, tzinfo=NY))
    more = _fill(
        "0003", side="BUY", quantity=0.0001, price=200.0, at=datetime(2026, 12, 11, 12, 30, tzinfo=NY)
    )
    (back,) = _record(store, settings, [sell, buy], [_held("CEZ", 10)])
    (moved,) = _record(
        store, settings, [sell, buy, more], [_held("CEZ", 10.0001)], now=NOW.replace(hour=12)
    )
    assert (back.kind, moved.kind) == ("BOUGHT_BACK", "BOUGHT_BACK")
    assert back.rebuy_price != moved.rebuy_price
    assert [e for e, _, _ in _events(store)] == ["sale_recorded", "sale_recorded"]
