"""Portfolio progress's store (t04; data-model.md; PRD N4, AC-12, AC-14's mark). Synthetic values."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from trading_agent.progress.points import HeldAtClose, SessionPoint
from trading_agent.progress.sales import Fill, sales_of
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import Holding, StateStore

ACCOUNT = "U1"
NY = ZoneInfo("America/New_York")
SEEN = datetime(2026, 12, 4, 19, 45, tzinfo=UTC)
TODAY = date(2026, 12, 4)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StateStore]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def at(hh: int, mm: int, ss: int = 0, day: int = 4) -> datetime:
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=NY)


def sell(qty: float, price: float, when: datetime, key: str | None, **kw: object) -> Fill:
    base: dict[str, object] = {"commission": 1.0, "realized": -5.0, "symbol": "RUNE"}
    base.update(kw)
    return Fill(key=key, side="SELL", filled_at=when, quantity=qty, price=price, **base)  # type: ignore[arg-type]


def buy(qty: float, price: float, when: datetime, key: str | None, **kw: object) -> Fill:
    base: dict[str, object] = {"commission": 1.0, "symbol": "RUNE"}
    base.update(kw)
    return Fill(key=key, side="BUY", filled_at=when, quantity=qty, price=price, **base)  # type: ignore[arg-type]


def _reading(store: StateStore, holdings: list[Holding], at_utc: str) -> None:
    run = store.start_run()
    store.apply_reading(ACCOUNT, holdings, run_id=run)
    with store.conn:
        store.conn.execute(
            "UPDATE positions_history SET captured_at = ? WHERE captured_at = "
            "(SELECT MAX(captured_at) FROM positions_history)",
            (at_utc,),
        )


# ------------------------------------------------------------------------ fills
def test_a_days_fills_read_eight_times_are_stored_once(store: StateStore) -> None:
    progress = ProgressStore(store)
    fills = [sell(0.3, 207.0, at(14, 31), "e1"), sell(0.2, 207.05, at(14, 32), "e2")]
    assert progress.store_fills(ACCOUNT, fills, source="BROKER", seen_at=SEEN) == 2
    for _ in range(7):
        assert progress.store_fills(ACCOUNT, fills, source="BROKER", seen_at=SEEN) == 0
    assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (2,)


def test_a_fill_whose_report_is_not_in_waits(store: StateStore) -> None:
    progress = ProgressStore(store)
    waiting = [sell(0.5, 158.74, at(14, 31), "e1", commission=None, realized=None)]
    assert progress.store_fills(ACCOUNT, waiting, source="BROKER", seen_at=SEEN) == 0
    done = [sell(0.5, 158.74, at(14, 31), "e1")]
    assert progress.store_fills(ACCOUNT, done, source="BROKER", seen_at=SEEN) == 1


def test_the_statement_finds_the_brokers_fills_by_their_natural_keys(store: StateStore) -> None:
    progress = ProgressStore(store)
    # Two real fills in one second at one price, from the broker…
    broker = [sell(0.25, 158.74, at(14, 31, 7), "e1"), sell(0.25, 158.74, at(14, 31, 7), "e2")]
    assert progress.store_fills(ACCOUNT, broker, source="BROKER", seen_at=SEEN) == 2
    # …and the statement's rows of them and one more, an earlier sale the record no longer held.
    rows = [
        sell(0.2, 200.0, at(10, 0, day=3), None),
        sell(0.25, 158.74, at(14, 31, 7), None),
        sell(0.25, 158.74, at(14, 31, 7), None),
    ]
    assert progress.store_fills(ACCOUNT, rows, source="STATEMENT", seen_at=SEEN) == 1
    assert store.conn.execute(
        "SELECT source, COUNT(*) FROM fills GROUP BY source ORDER BY source"
    ).fetchall() == [("BROKER", 2), ("STATEMENT", 1)]


def test_a_sessions_flows_count_commissions_as_costs(store: StateStore) -> None:
    progress = ProgressStore(store)
    fills = [
        sell(1.0, 119.0, at(11, 0), "e1", symbol="CEZ", commission=1.0, realized=7.0),
        buy(2.0, 50.0, at(12, 0), "e2", symbol="XYZ", commission=1.0),
        buy(1.0, 60.0, at(12, 0, day=5), "e3", symbol="XYZ", commission=1.0),
    ]
    progress.store_fills(ACCOUNT, fills, source="BROKER", seen_at=SEEN)
    assert progress.session_flows(ACCOUNT, date(2026, 12, 4)) == pytest.approx((101.0, 118.0))
    assert progress.session_flows(ACCOUNT, date(2026, 12, 7)) == (0.0, 0.0)


# ------------------------------------------------------------------------ sales
def test_a_sale_decided_again_while_its_day_lasts(store: StateStore) -> None:
    progress = ProgressStore(store)
    _reading(
        store,
        [Holding(symbol="RUNE", quantity=4.0, average_cost=200.0, price=195.0)],
        "2026-12-04T14:45:00.000000+00:00",
    )
    progress.record_published_stops(ACCOUNT, {"RUNE": 190.0})
    first = [sell(1.0, 191.0, at(10, 5), "e1")]
    listing = progress.last_listing_before(ACCOUNT, "rune", at(10, 5))
    assert listing is not None
    assert (listing.quantity, listing.avg_cost, listing.rec_stop) == (4.0, 200.0, 190.0)
    progress.store_fills(ACCOUNT, first, source="BROKER", seen_at=SEEN)
    (part,) = sales_of(
        first, {"RUNE": listing}, {"RUNE": 3.0}, source="BROKER", stop_within_pct=1.0
    ).sales
    progress.save_sale(ACCOUNT, part, today=TODAY)
    both = [*first, sell(3.0, 190.5, at(10, 40), "e2")]
    progress.store_fills(ACCOUNT, both, source="BROKER", seen_at=SEEN)
    (full,) = sales_of(both, {"RUNE": listing}, {}, source="BROKER", stop_within_pct=1.0).sales
    progress.save_sale(ACCOUNT, full, today=TODAY)
    (stored,) = progress.sales(ACCOUNT, stop_within_pct=1.0)
    assert (stored.kind, stored.quantity, stored.held_before, stored.rec_stop) == (
        "FULL",
        4.0,
        4.0,
        190.0,
    )
    assert store.conn.execute(
        "SELECT fill_key, sold_on FROM fills ORDER BY fill_key"
    ).fetchall() == [("e1", "2026-12-04"), ("e2", "2026-12-04")]


def test_a_buy_back_is_stored_with_its_day(store: StateStore) -> None:
    progress = ProgressStore(store)
    fills = [
        sell(1.0, 119.0, at(11, 0), "e1", symbol="CEZ"),
        buy(1.0, 117.0, at(13, 0), "e2", symbol="CEZ"),
    ]
    (sale,) = sales_of(fills, {}, {"CEZ": 1.0}, source="BROKER", stop_within_pct=1.0).sales
    assert sale.kind == "BOUGHT_BACK"
    progress.store_fills(ACCOUNT, fills, source="BROKER", seen_at=SEEN)
    progress.save_sale(ACCOUNT, sale, today=TODAY)
    assert store.conn.execute("SELECT kind, rebuy_price, rebuy_on FROM sales").fetchone() == (
        "BOUGHT_BACK",
        118.0,
        "2026-12-04",
    )
    assert store.conn.execute(
        "SELECT fill_key FROM fills WHERE sold_on IS NOT NULL ORDER BY fill_key"
    ).fetchall() == [("e1",), ("e2",)]


def test_a_sale_with_its_verdict_fixed_is_not_rewritten(store: StateStore) -> None:
    progress = ProgressStore(store)
    fills = [sell(0.5, 158.74, at(14, 31), "e1")]
    (sale,) = sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0).sales
    progress.save_sale(ACCOUNT, sale, today=TODAY)
    with store.conn:
        store.conn.execute(
            "UPDATE sales SET verdict = 5, verdict_on = '2027-01-04', verdict_price = 195"
        )
    assert not progress.save_sale(ACCOUNT, sale.model_copy(update={"quantity": 9.0}), today=TODAY)
    assert store.conn.execute("SELECT quantity, verdict FROM sales").fetchone() == (0.5, 5.0)


def test_no_reading_before_the_sale_no_listing(store: StateStore) -> None:
    progress = ProgressStore(store)
    _reading(
        store,
        [Holding(symbol="RUNE", quantity=1.0, average_cost=200.0, price=195.0)],
        "2026-12-04T16:00:00.000000+00:00",
    )
    assert progress.last_listing_before(ACCOUNT, "RUNE", at(10, 0)) is None
    assert progress.last_listing_before(ACCOUNT, "CEZ", at(15, 0)) is None


# ------------------------------------------------------------------------ points
POINT = SessionPoint(
    session=date(2026, 12, 7),
    realized_total=1.49,
    held_profit=52.0,
    value_at_close=2500.0,
    flows_in=0.0,
    flows_out=0.0,
    benchmark_close=600.0,
)


def test_a_point_is_written_once(store: StateStore) -> None:
    progress = ProgressStore(store)
    assert progress.write_point(ACCOUNT, POINT) is True
    assert progress.write_point(ACCOUNT, POINT.model_copy(update={"held_profit": 99.0})) is False
    later = POINT.model_copy(update={"session": date(2026, 12, 8), "period_factor": 1.01})
    assert progress.write_point(ACCOUNT, later) is True
    assert progress.points(ACCOUNT) == [POINT, later]
    assert progress.points("U2") == []


HELD = [
    HeldAtClose(symbol="nuko", quantity=4.0, avg_cost=180.0, close=185.5),
    HeldAtClose(symbol="WEBO", quantity=1.0, avg_cost=100.0, close=98.0),
]


def test_a_point_keeps_the_holdings_it_was_made_from_once(store: StateStore) -> None:
    # t11: the table of each stock reads its last close there, and the next point compares its own.
    progress = ProgressStore(store)
    assert progress.has_point(ACCOUNT, POINT.session) is False
    assert progress.write_point(ACCOUNT, POINT, HELD) is True
    assert progress.has_point(ACCOUNT, POINT.session) is True
    assert progress.point_holdings(ACCOUNT, POINT.session) == [
        HELD[0].model_copy(update={"symbol": "NUKO"}),  # normalized, as Mine's are compared
        HELD[1],
    ]
    # A second point for the session writes neither it nor its holdings (AC-12).
    assert progress.write_point(ACCOUNT, POINT, HELD[:1]) is False
    assert len(progress.point_holdings(ACCOUNT, POINT.session)) == 2
    assert progress.point_holdings(ACCOUNT, date(2026, 12, 8)) == []
    assert progress.point_holdings("U2", POINT.session) == []


def test_a_point_filled_in_later_says_so(store: StateStore) -> None:
    progress = ProgressStore(store)
    filled = POINT.model_copy(update={"made_by": "FILLED"})
    assert progress.write_point(ACCOUNT, filled) is True
    assert progress.points(ACCOUNT) == [filled]


def test_a_missing_spy_close_is_filled_in_and_nothing_else_changes(store: StateStore) -> None:
    # 8 Dec 2026: the live gateway's history farm was down, and the point was stored without SPY.
    progress = ProgressStore(store)
    tuesday = POINT.model_copy(update={"session": date(2026, 12, 8), "benchmark_close": None})
    progress.write_point(ACCOUNT, POINT)  # Monday's, with its own close
    progress.write_point(ACCOUNT, tuesday)
    progress.write_point("U2", tuesday)
    since = date(2026, 11, 1)
    missing = progress.points_without_benchmark(ACCOUNT, since)
    assert missing == [date(2026, 12, 8)]
    assert progress.points_without_benchmark(ACCOUNT, date(2026, 12, 9)) == []  # given up on
    closes = {
        date(2026, 12, 7): 600.5,  # Monday's own close is never changed
        date(2026, 12, 8): 603.0,
        date(2026, 12, 9): 609.0,  # no point yet: nothing to fill
    }
    # Monday is not among the sessions missing a close: even asked, its own stands.
    assert progress.fill_benchmarks(ACCOUNT, [*missing, date(2026, 12, 7)], closes) == [
        date(2026, 12, 8)
    ]
    assert progress.points(ACCOUNT) == [POINT, tuesday.model_copy(update={"benchmark_close": 603.0})]
    assert progress.points_without_benchmark(ACCOUNT, since) == []
    assert progress.points_without_benchmark("U2", since) == [date(2026, 12, 8)]  # its own account
    assert progress.fill_benchmarks(ACCOUNT, missing, closes) == []  # once


@pytest.mark.parametrize("close", [None, 0.0, -1.0, float("nan"), float("inf")])
def test_no_spy_close_but_a_price_is_filled_in(store: StateStore, close: float | None) -> None:
    progress = ProgressStore(store)
    progress.write_point(ACCOUNT, POINT.model_copy(update={"benchmark_close": None}))
    assert progress.fill_benchmarks(ACCOUNT, [POINT.session], {POINT.session: close}) == []
    assert progress.fill_benchmarks(ACCOUNT, [POINT.session], {}) == []  # no bar for it at all
    assert progress.points_without_benchmark(ACCOUNT, POINT.session) == [POINT.session]


def test_the_realized_total_counts_every_sale_to_the_close(store: StateStore) -> None:
    progress = ProgressStore(store)
    assert progress.realized_through(ACCOUNT, date(2026, 12, 4)) == 0.0
    # Two days of sales: -5 on 3 Dec, and -5 - 5 on 4 Dec.
    fills = [
        sell(1.0, 158.74, at(10, 0, day=3), "e1"),
        sell(0.5, 158.74, at(10, 0), "e2"),
        sell(0.5, 207.04, at(10, 1), "e3"),
    ]
    for sale in sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0).sales:
        assert progress.save_sale(ACCOUNT, sale, today=TODAY)
    assert progress.realized_through(ACCOUNT, date(2026, 12, 2)) == 0.0
    assert progress.realized_through(ACCOUNT, date(2026, 12, 3)) == -5.0
    assert progress.realized_through(ACCOUNT, date(2026, 12, 4)) == -15.0
    assert progress.realized_through("U2", date(2026, 12, 4)) == 0.0


def test_the_first_trade_is_the_first_fill_of_either_source(store: StateStore) -> None:
    progress = ProgressStore(store)
    assert progress.first_trade_session(ACCOUNT) is None
    progress.store_fills(
        ACCOUNT, [sell(1.0, 158.74, at(10, 0), "e1")], source="BROKER", seen_at=SEEN
    )
    progress.store_fills(
        ACCOUNT,
        [buy(1.0, 190.0, datetime(2026, 6, 3, 10, 0, tzinfo=NY), None)],
        source="STATEMENT",
        seen_at=SEEN,
    )
    assert progress.first_trade_session(ACCOUNT) == date(2026, 6, 3)
    assert progress.first_trade_session("U2") is None


def test_a_sale_typed_without_fills_counts_as_a_trade(store: StateStore) -> None:
    from trading_agent.progress.sales import Listing, typed_sale

    progress = ProgressStore(store)
    listing = Listing(symbol="RUNE", listed_at=SEEN, quantity=1.0, avg_cost=200.0)
    sale = typed_sale("RUNE", date(2026, 5, 20), 210.0, listing, stop_within_pct=1.0)
    assert progress.save_sale(ACCOUNT, sale, today=TODAY)
    assert progress.first_trade_session(ACCOUNT) == date(2026, 5, 20)
    assert progress.sold_since(ACCOUNT, date(2026, 5, 20), date(2026, 5, 20)) == {"RUNE"}
    assert progress.sold_since(ACCOUNT, date(2026, 5, 21), TODAY) == set()


def test_the_holdings_of_the_last_reading_before_a_moment(store: StateStore) -> None:
    progress = ProgressStore(store)
    assert progress.held_before(ACCOUNT, SEEN) is None
    _reading(
        store,
        [Holding(symbol="RUNE", quantity=2.0, average_cost=200.0, price=195.0)],
        "2026-12-03T21:16:00.000000+00:00",
    )
    _reading(
        store,
        [Holding(symbol="CEZ", quantity=1.0, average_cost=80.0, price=90.0)],
        "2026-12-04T21:16:00.000000+00:00",
    )
    assert progress.held_before(ACCOUNT, SEEN) == (date(2026, 12, 3), {"RUNE": 2.0})
    later = datetime(2026, 12, 5, tzinfo=UTC)
    assert progress.held_before(ACCOUNT, later) == (date(2026, 12, 4), {"CEZ": 1.0})


def test_the_last_point_before_a_session(store: StateStore) -> None:
    progress = ProgressStore(store)
    assert progress.last_point_before(ACCOUNT, date(2026, 12, 8)) is None
    progress.write_point(ACCOUNT, POINT)
    assert progress.last_point_before(ACCOUNT, date(2026, 12, 7)) is None
    assert progress.last_point_before(ACCOUNT, date(2026, 12, 9)) == POINT


# ------------------------------------------------------------------------ the review of t04
def test_a_past_days_sale_is_stored_once_and_then_kept(store: StateStore) -> None:
    progress = ProgressStore(store)
    fills = [sell(0.5, 158.74, at(14, 31), "e1")]
    (sale,) = sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0).sales
    assert progress.save_sale(ACCOUNT, sale, today=date(2026, 12, 7)) is True
    again = sale.model_copy(update={"kind": "PART"})
    assert progress.save_sale(ACCOUNT, again, today=date(2026, 12, 7)) is False
    assert store.conn.execute("SELECT kind FROM sales").fetchone() == ("FULL",)


def test_a_later_source_without_a_reading_erases_nothing(store: StateStore) -> None:
    progress = ProgressStore(store)
    _reading(
        store,
        [Holding(symbol="RUNE", quantity=0.5, average_cost=180.46, price=210.0)],
        "2026-12-04T14:45:00.000000+00:00",
    )
    progress.record_published_stops(ACCOUNT, {"RUNE": 205.5})
    listing = progress.last_listing_before(ACCOUNT, "RUNE", at(14, 31))
    assert listing is not None
    fills = [sell(0.5, 158.74, at(14, 31), "e1")]
    (broker,) = sales_of(fills, {"RUNE": listing}, {}, source="BROKER", stop_within_pct=1.0).sales
    progress.save_sale(ACCOUNT, broker, today=TODAY)
    (statement,) = sales_of(
        [sell(0.5, 158.74, at(14, 31), None)], {}, {}, source="STATEMENT", stop_within_pct=1.0
    ).sales
    progress.save_sale(ACCOUNT, statement, today=TODAY)
    (stored,) = progress.sales(ACCOUNT, stop_within_pct=1.0)
    assert (stored.source, stored.avg_cost, stored.rec_stop, stored.stop_sale) == (
        "BROKER",
        180.46,
        205.5,
        True,
    )


def test_a_buy_back_undone_leaves_no_buy_pointing_at_the_sale(store: StateStore) -> None:
    progress = ProgressStore(store)
    first = [
        sell(1.0, 119.0, at(11, 0), "e1", symbol="CEZ"),
        buy(1.0, 117.0, at(13, 0), "e2", symbol="CEZ"),
    ]
    progress.store_fills(ACCOUNT, first, source="BROKER", seen_at=SEEN)
    (back,) = sales_of(first, {}, {"CEZ": 1.0}, source="BROKER", stop_within_pct=1.0).sales
    progress.save_sale(ACCOUNT, back, today=TODAY)
    both = [*first, sell(1.0, 118.0, at(14, 0), "e3", symbol="CEZ")]
    progress.store_fills(ACCOUNT, both, source="BROKER", seen_at=SEEN)
    (full,) = sales_of(both, {}, {}, source="BROKER", stop_within_pct=1.0).sales
    assert full.kind == "FULL"
    progress.save_sale(ACCOUNT, full, today=TODAY)
    assert store.conn.execute(
        "SELECT fill_key FROM fills WHERE sold_on IS NOT NULL ORDER BY fill_key"
    ).fetchall() == [("e1",), ("e3",)]


def test_a_fixed_verdict_keeps_its_fills_as_they_were(store: StateStore) -> None:
    progress = ProgressStore(store)
    fills = [sell(0.5, 158.74, at(14, 31), "e1")]
    progress.store_fills(ACCOUNT, fills, source="BROKER", seen_at=SEEN)
    (sale,) = sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0).sales
    progress.save_sale(ACCOUNT, sale, today=TODAY)
    with store.conn:
        store.conn.execute(
            "UPDATE sales SET verdict = 5, verdict_on = '2027-01-04', verdict_price = 195"
        )
        store.conn.execute("UPDATE fills SET sold_on = NULL")
    assert progress.save_sale(ACCOUNT, sale, today=TODAY) is False
    assert store.conn.execute("SELECT sold_on FROM fills").fetchone() == (None,)


def test_published_stops_land_on_the_latest_reading_only(store: StateStore) -> None:
    progress = ProgressStore(store)
    _reading(
        store,
        [Holding(symbol="WEBO", quantity=1.0, average_cost=90.0, price=95.0)],
        "2026-12-03T21:15:00.000000+00:00",
    )
    _reading(
        store,
        [Holding(symbol="BRK B", quantity=1.0, average_cost=400.0, price=410.0)],
        "2026-12-04T14:45:00.000000+00:00",
    )
    progress.record_published_stops(
        ACCOUNT, {"brk.b": 380.0, "WEBO": 85.0, "XYZ": 0.0, "CEZ": float("nan")}
    )
    assert store.conn.execute(
        "SELECT symbol, rec_stop FROM positions_history ORDER BY id"
    ).fetchall() == [("WEBO", None), ("BRK B", 380.0)]


def test_a_reading_with_no_cost_is_no_listing(store: StateStore) -> None:
    progress = ProgressStore(store)
    _reading(
        store,
        [Holding(symbol="GIFT", quantity=1.0, average_cost=0.0, price=10.0)],
        "2026-12-04T14:45:00.000000+00:00",
    )
    assert progress.last_listing_before(ACCOUNT, "GIFT", at(15, 0)) is None


def test_a_fills_time_is_kept_to_the_second(store: StateStore) -> None:
    progress = ProgressStore(store)
    when = datetime(2026, 12, 4, 19, 31, 7, 483_000, tzinfo=UTC)
    progress.store_fills(ACCOUNT, [sell(0.5, 158.74, when, "e1")], source="BROKER", seen_at=SEEN)
    assert store.conn.execute("SELECT filled_at FROM fills").fetchone() == (
        "2026-12-04T19:31:07.000000+00:00",
    )
