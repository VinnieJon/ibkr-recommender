"""state.db version 9 (portfolio-progress t01; data-model.md, ADR 0027): the contract's statements,
the rows they refuse, and a version-8 file carried over with its readings and watches intact.
Synthetic values only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.contract import contract_sql, normalised
from trading_agent.state import migrations
from trading_agent.state.migrations import apply_migrations, connect
from trading_agent.state.schema import SCHEMA_V9

CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "modules"
    / "dashboard"
    / "features"
    / "portfolio-progress"
    / "data-model.md"
)


def test_state_version_9_matches_the_contract() -> None:
    expected = normalised(contract_sql(CONTRACT, "`state.db` version 9"))
    assert [s for stmt in SCHEMA_V9 for s in normalised(stmt)] == expected
    # One statement per entry: the runner executes them one by one.
    assert all(len(normalised(stmt)) == 1 for stmt in SCHEMA_V9)


def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    with conn:
        conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))


WATCH: dict[str, Any] = {
    "account_id": "U1",
    "symbol": "RUNE",
    "sold_on": "2026-12-04",
    "sale_price": 156.74,
    "avg_cost": 180.46,
    "started_at": "2026-12-07T21:45:00Z",
}


def test_a_version_8_file_moves_to_9_with_its_rows_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "state.db"
    with monkeypatch.context() as m:
        m.setattr(migrations, "CURRENT_SCHEMA_VERSION", 8)
        assert apply_migrations(db) == 8
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, "
                "avg_cost, last_price, instrument_id) "
                "VALUES ('2026-12-04T21:15:00Z', 'U1', 'RUNE', 0.5, 180.46, 206, 7)"
            )
        _insert(
            conn,
            "sold_watches",
            {**WATCH, "sold_on": "2026-11-16", "ended_at": "t", "ended_why": "HELD_AGAIN"},
        )
        _insert(conn, "sold_watches", {**WATCH, "history_low": 204.5, "signalled_low": 210.0})
        _insert(
            conn,
            "sold_refusals",
            {"account_id": "U1", "symbol": "WEBO", "value": "x: y", "since": "t"},
        )
    finally:
        conn.close()

    assert apply_migrations(db) == migrations.CURRENT_SCHEMA_VERSION == 9

    conn = connect(db)
    try:
        # A reading before version 9 published no stop with it.
        assert conn.execute(
            "SELECT symbol, instrument_id, rec_stop FROM positions_history"
        ).fetchall() == [("RUNE", 7, None)]
        assert conn.execute(
            "SELECT sold_on, sale_price, avg_cost, history_low, signalled_low, ended_why "
            "FROM sold_watches ORDER BY sold_on"
        ).fetchall() == [
            ("2026-11-16", 156.74, 180.46, None, None, "HELD_AGAIN"),
            ("2026-12-04", 156.74, 180.46, 204.5, 210.0, None),
        ]
        assert conn.execute("SELECT symbol FROM sold_refusals").fetchall() == [("WEBO",)]
        # The open-watch index survives the rebuild.
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'sold_watches' "
            "AND name = 'sold_watches_open'"
        ).fetchone() == ("sold_watches_open",)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name = 'sold_watches_v9'").fetchone()
            is None
        )
    finally:
        conn.close()


@pytest.fixture
def state(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    conn = connect(db)
    try:
        yield conn
    finally:
        conn.close()


# ------------------------------------------------------------------------ sold_watches
def test_a_watch_may_end_switched_off(state: sqlite3.Connection) -> None:
    _insert(state, "sold_watches", {**WATCH, "ended_at": "t", "ended_why": "SWITCHED_OFF"})
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(
            state,
            "sold_watches",
            {**WATCH, "sold_on": "2026-12-05", "ended_at": "t", "ended_why": "SOLD"},
        )
    _insert(state, "sold_watches", {**WATCH, "sold_on": "2026-12-06"})
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "sold_watches", {**WATCH, "sold_on": "2026-12-07"})


# ------------------------------------------------------------------------ fills
FILL: dict[str, Any] = {
    "account_id": "U1",
    "fill_key": "0000e0d5.6571b0f8.01.01",
    "natural_key": "RUNE|2026-12-04T19:31:07Z|0.5|158.74|#1",
    "symbol": "RUNE",
    "side": "SELL",
    "filled_at": "2026-12-04T19:31:07Z",
    "session": "2026-12-04",
    "quantity": 0.5,
    "price": 158.74,
    "commission": 1.0,
    "realized": -11.86,
    "source": "BROKER",
    "sold_on": "2026-12-04",
    "seen_at": "2026-12-04T19:45:00Z",
}

REFUSED_FILLS: list[tuple[dict[str, Any], str]] = [
    ({"side": "SHORT"}, "a side the contract does not name"),
    ({"quantity": 0}, "no shares"),
    ({"price": -1}, "a negative price"),
    ({"commission": -1.0}, "a commission given as a credit"),
    ({"source": "TYPED"}, "a fill typed by hand"),
]


@pytest.mark.parametrize(("change", "case"), REFUSED_FILLS, ids=[r[1] for r in REFUSED_FILLS])
def test_a_fill_the_schema_refuses(
    state: sqlite3.Connection, change: dict[str, Any], case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(state, "fills", {**FILL, **change})


def test_a_fill_is_stored_once_by_either_key(state: sqlite3.Connection) -> None:
    _insert(state, "fills", FILL)
    # The same execution read again by a later cycle.
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "fills", FILL)
    # The same fill from the statement, which has no execution id: its natural key finds it.
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(
            state,
            "fills",
            {**FILL, "fill_key": FILL["natural_key"], "source": "STATEMENT"},
        )
    # A buy has no realized profit; another account's fill is its own.
    _insert(
        state,
        "fills",
        {
            **FILL,
            "fill_key": "buy-1",
            "natural_key": "RUNE|2026-12-04T19:40:00Z|0.5|206|#1",
            "side": "BUY",
            "realized": None,
        },
    )
    _insert(state, "fills", {**FILL, "account_id": "U2"})
    # Two real fills in the same second at the same price: their places tell them apart.
    _insert(
        state,
        "fills",
        {
            **FILL,
            "fill_key": "0000e0d5.6571b0f8.01.02",
            "natural_key": "RUNE|2026-12-04T19:31:07Z|0.5|158.74|#2",
        },
    )


# ------------------------------------------------------------------------ sales
SALE: dict[str, Any] = {
    "account_id": "U1",
    "symbol": "RUNE",
    "sold_on": "2026-12-04",
    "source": "BROKER",
    "kind": "FULL",
    "quantity": 0.5,
    "net_price": 156.74,
    "commission": 1.0,
    "realized": -11.86,
    "first_seen_at": "2026-12-04T19:45:00Z",
}

REFUSED_SALES: list[tuple[dict[str, Any], str]] = [
    ({"source": "GUESS"}, "a source the contract does not name"),
    ({"kind": "WHOLE"}, "a kind the contract does not name"),
    ({"quantity": 0}, "no shares"),
    ({"net_price": 0}, "a sale at no price"),
    ({"commission": -1}, "a negative commission"),
    ({"avg_cost": 0}, "a cost of nothing"),
    ({"rec_stop": -1}, "a negative stop"),
    ({"split_ratio": 0}, "a split ratio of nothing"),
    ({"verdict": 5.0}, "a verdict with no day or price"),
    ({"verdict": 5.0, "verdict_on": "2027-01-04"}, "a verdict with no price"),
    ({"rebuy_price": 200.0}, "a re-buy with no day"),
    ({"kind": "BOUGHT_BACK"}, "bought back with no re-buy"),
    ({"kind": "PART", "rebuy_price": 200.0, "rebuy_on": "2026-12-04"}, "a part sale bought back"),
    ({"pending_close": 210.0}, "a pending close with no day"),
    ({"pending_on": "2026-12-07"}, "a pending day with no close"),
]


@pytest.mark.parametrize(("change", "case"), REFUSED_SALES, ids=[r[1] for r in REFUSED_SALES])
def test_a_sale_the_schema_refuses(
    state: sqlite3.Connection, change: dict[str, Any], case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(state, "sales", {**SALE, **change})


def test_one_sale_a_stock_a_day_and_its_verdict_whole(state: sqlite3.Connection) -> None:
    _insert(
        state,
        "sales",
        {**SALE, "verdict": 5.01, "verdict_on": "2027-01-04", "verdict_price": 195.0},
    )
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "sales", {**SALE, "kind": "PART"})
    _insert(state, "sales", {**SALE, "sold_on": "2026-11-16", "source": "STATEMENT"})
    assert state.execute(
        "SELECT split_ratio, rebuy_price, pending_close FROM sales WHERE sold_on = '2026-11-16'"
    ).fetchone() == (1.0, None, None)


# ------------------------------------------------------------------------ session_points
POINT: dict[str, Any] = {
    "account_id": "U1",
    "session": "2026-12-07",
    "realized_total": 1.49,
    "held_profit": 52.0,
    "value_at_close": 2500.0,
    "flows_in": 0.0,
    "flows_out": 0.0,
    "written_at": "2026-12-07T21:20:00Z",
}

REFUSED_POINTS: list[tuple[dict[str, Any], str]] = [
    ({"value_at_close": -1}, "a negative value"),
    ({"flows_in": -1}, "a negative buy flow"),
    ({"flows_out": -1}, "a negative sell flow"),
    ({"period_factor": 0}, "a factor of nothing"),
    ({"benchmark_close": 0}, "a benchmark close of nothing"),
    ({"made_by": "HAND"}, "a maker it does not know"),
]


@pytest.mark.parametrize(("change", "case"), REFUSED_POINTS, ids=[r[1] for r in REFUSED_POINTS])
def test_a_point_the_schema_refuses(
    state: sqlite3.Connection, change: dict[str, Any], case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(state, "session_points", {**POINT, **change})


def test_one_point_a_session_its_factor_unknown_allowed(state: sqlite3.Connection) -> None:
    _insert(state, "session_points", POINT)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "session_points", POINT)
    _insert(state, "session_points", {**POINT, "session": "2026-12-08", "period_factor": None})
    # Made by the session's last cycle unless said otherwise (t15 fills the others in).
    assert state.execute(
        "SELECT made_by FROM session_points WHERE session = '2026-12-07'"
    ).fetchone() == ("CYCLE",)


# ------------------------------------------------------------------------ point_holdings
HELD: dict[str, Any] = {
    "account_id": "U1",
    "session": "2026-12-07",
    "symbol": "NUKO",
    "quantity": 4.0,
    "avg_cost": 180.12,
    "close_price": 185.5,
}

REFUSED_HELD: list[tuple[dict[str, Any], str]] = [
    ({"quantity": 0}, "no shares"),
    ({"avg_cost": 0}, "a cost of nothing"),
    ({"close_price": -1}, "a negative close"),
]


@pytest.mark.parametrize(("change", "case"), REFUSED_HELD, ids=[r[1] for r in REFUSED_HELD])
def test_a_point_holding_the_schema_refuses(
    state: sqlite3.Connection, change: dict[str, Any], case: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert(state, "point_holdings", {**HELD, **change})


def test_one_row_a_stock_a_point(state: sqlite3.Connection) -> None:
    _insert(state, "point_holdings", HELD)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert(state, "point_holdings", HELD)
    _insert(state, "point_holdings", {**HELD, "session": "2026-12-08"})


def test_a_reading_may_publish_its_stop(state: sqlite3.Connection) -> None:
    with state:
        state.execute(
            "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, avg_cost, "
            "rec_stop) VALUES ('t', 'U1', 'CEZ', 1, 100, 110.5)"
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), state:
        state.execute(
            "INSERT INTO positions_history (captured_at, account_id, symbol, quantity, avg_cost, "
            "rec_stop) VALUES ('t', 'U1', 'CEZ', 1, 100, 0)"
        )
