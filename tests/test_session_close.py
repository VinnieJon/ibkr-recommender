"""The session's last cycle makes its point (portfolio progress t11; PRD AC-11, AC-12, N6).
Synthetic values."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from trading_agent import session_close
from trading_agent.config import Settings, build_settings
from trading_agent.progress.points import HeldAtClose
from trading_agent.progress.sales import Fill, sales_of
from trading_agent.publish import price_decisions
from trading_agent.session_close import close_session, held_at_close
from trading_agent.state.migrations import apply_migrations, utc_text
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import Holding, PriceDecision, StateStore

ACCOUNT = "DU1000001"  # the example settings'
NY = ZoneInfo("America/New_York")
# Monday 7 December 2026: the 16:15 cycle, a minute in; the 15:45 one; Thanksgiving's.
LAST = datetime(2026, 12, 7, 16, 16, tzinfo=NY)
EARLIER = datetime(2026, 12, 7, 15, 46, tzinfo=NY)
THANKSGIVING = datetime(2026, 11, 26, 16, 16, tzinfo=NY)
SATURDAY = datetime(2026, 12, 5, 16, 16, tzinfo=NY)
AS_OF = datetime(2026, 12, 7, 21, 0, tzinfo=UTC)

NUKO = Holding(symbol="NUKO", quantity=4.0, average_cost=180.0, price=185.5, price_as_of=AS_OF)
WEBO = Holding(symbol="WEBO", quantity=1.0, average_cost=100.0, price=98.0, price_as_of=AS_OF)


SETTINGS: Settings


@pytest.fixture(autouse=True)
def settings(tmp_path: Path, valid_yaml: Path, env_file: Path) -> Settings:
    """The example settings, its files in the test's own directory; the close's steps read it."""
    global SETTINGS
    built = build_settings(valid_yaml, env_file)
    SETTINGS = built.model_copy(
        update={
            "paths": built.paths.model_copy(
                update={
                    "state_db": tmp_path / "state.db",
                    "disclosures_db": tmp_path / "disclosures.db",
                }
            )
        }
    )
    assert SETTINGS.secrets.ibkr_account_id == ACCOUNT
    return SETTINGS


@pytest.fixture
def store(settings: Settings) -> Iterator[StateStore]:
    db = settings.paths.state_db
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def _cycle(
    store: StateStore, holdings: list[Holding], now: datetime, *, kept: bool = False
) -> tuple[int, object]:
    run = store.start_run()
    applied = store.apply_reading(ACCOUNT, holdings, run_id=run)
    # Dated as the cycle took it, whatever the test's own clock says.
    with store.conn:
        store.conn.execute(
            "UPDATE positions_history SET captured_at = ? WHERE captured_at = "
            "(SELECT captured_at FROM positions_history ORDER BY id DESC LIMIT 1)",
            (utc_text(now),),
        )
    decisions = price_decisions(holdings, applied.decisions)
    made = close_session(
        store, run, SETTINGS, holdings=holdings, decisions=decisions, kept=kept, now=now
    )
    return run, made


def _events(store: StateStore) -> list[tuple[str, str, str]]:
    rows = store.conn.execute("SELECT event, level, detail FROM cycle_events ORDER BY id")
    return [tuple(r) for r in rows.fetchall()]


def _a_sale(store: StateStore) -> None:
    sell = Fill(
        key="e1",
        symbol="RUNE",
        side="SELL",
        filled_at=datetime(2026, 12, 3, 10, 0, tzinfo=NY),
        quantity=1.0,
        price=158.74,
        commission=1.0,
        realized=1.49,
    )
    (sale,) = sales_of([sell], {}, {}, source="STATEMENT", stop_within_pct=1.0).sales
    progress = ProgressStore(store)
    progress.store_fills(ACCOUNT, [sell], source="STATEMENT", seen_at=AS_OF)
    assert progress.save_sale(ACCOUNT, sale, today=date(2026, 12, 4))


def test_the_last_cycle_makes_the_sessions_point_with_its_holdings(store: StateStore) -> None:
    _a_sale(store)
    _, point = _cycle(store, [NUKO, WEBO], LAST)

    progress = ProgressStore(store)
    assert progress.points(ACCOUNT) == [point]
    assert point is not None and point.session == date(2026, 12, 7)  # type: ignore[attr-defined]
    assert point.realized_total == 1.49  # type: ignore[attr-defined]
    assert point.held_profit == pytest.approx(20.0)  # type: ignore[attr-defined]
    assert point.value_at_close == pytest.approx(840.0)  # type: ignore[attr-defined]
    assert [h.symbol for h in progress.point_holdings(ACCOUNT, date(2026, 12, 7))] == [
        "NUKO",
        "WEBO",
    ]
    assert _events(store) == [
        (
            "progress_point_made",
            "info",
            "the close of Mon 7 Dec 2026: profit 21.49 $ — realized 1.49 $, held 20.00 $",
        )
    ]


@pytest.mark.parametrize("now", [EARLIER, THANKSGIVING, SATURDAY], ids=["15:45", "holiday", "Sat"])
def test_no_other_cycle_makes_a_point(store: StateStore, now: datetime) -> None:
    _, point = _cycle(store, [NUKO], now)
    assert point is None
    assert ProgressStore(store).points(ACCOUNT) == []
    assert _events(store) == []


def test_a_point_is_made_once_a_later_cycle_that_evening_keeps_it(store: StateStore) -> None:
    _, first = _cycle(store, [NUKO], LAST)
    later = NUKO.model_copy(update={"price": 200.0})
    _, again = _cycle(store, [later], datetime(2026, 12, 7, 19, 0, tzinfo=NY))
    assert first is not None and again is None
    assert ProgressStore(store).points(ACCOUNT) == [first]
    assert [e[0] for e in _events(store)] == ["progress_point_made"]


def test_a_holding_without_a_price_accepted_this_cycle_leaves_a_gap(store: StateStore) -> None:
    unpriced = WEBO.model_copy(update={"price": None, "price_as_of": None})
    _, point = _cycle(store, [NUKO, unpriced], LAST)
    assert point is None
    assert ProgressStore(store).points(ACCOUNT) == []
    assert _events(store) == [
        (
            "progress_point_not_made",
            "warning",
            "no point for Mon 7 Dec 2026: no price accepted this cycle for WEBO",
        )
    ]


def test_a_price_the_gate_refused_leaves_a_gap() -> None:
    refused = PriceDecision(reason="implausible_move", peak=190.0)
    accepted = PriceDecision(reason="within_band", peak=185.5)
    got = held_at_close([NUKO, WEBO], {"NUKO": accepted, "WEBO": refused}, kept=False)
    assert got == "no price accepted this cycle for WEBO"
    assert held_at_close([NUKO], {}, kept=False) == "no price accepted this cycle for NUKO"


def test_holdings_an_empty_reading_kept_make_no_point(store: StateStore) -> None:
    _, point = _cycle(store, [], LAST, kept=True)
    assert point is None
    [(event, level, detail)] = _events(store)
    assert (event, level) == ("progress_point_not_made", "warning")
    assert detail.endswith("the broker listed no positions, and the next reading has not confirmed it")


def test_no_shares_or_no_cost_from_the_broker_make_no_point() -> None:
    accepted = PriceDecision(reason="within_band", peak=185.5)
    free = NUKO.model_copy(update={"average_cost": 0.0})
    got = held_at_close([free], {"NUKO": accepted}, kept=False)
    assert got == "no shares or no cost from the broker for NUKO"


def test_nothing_held_is_still_a_point_of_the_realized(store: StateStore) -> None:
    _a_sale(store)
    _, point = _cycle(store, [], LAST)
    assert point is not None
    assert (point.realized_total, point.held_profit) == (1.49, 0.0)  # type: ignore[attr-defined]


def test_held_at_close_takes_this_cycles_price_and_the_brokers_cost() -> None:
    accepted = PriceDecision(reason="within_band", peak=185.5)
    assert held_at_close([NUKO], {"NUKO": accepted}, kept=False) == [
        HeldAtClose(symbol="NUKO", quantity=4.0, avg_cost=180.0, close=185.5)
    ]


def test_a_store_that_fails_costs_the_point_never_the_cycle_or_a_stop(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_: object, **__: object) -> float:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ProgressStore, "realized_through", busy)
    run = store.start_run()
    applied = store.apply_reading(ACCOUNT, [NUKO], run_id=run)
    peaks_before = store.peaks(ACCOUNT)
    point = close_session(
        store,
        run,
        SETTINGS,
        holdings=[NUKO],
        decisions=price_decisions([NUKO], applied.decisions),
        kept=False,
        now=LAST,
    )
    assert point is None
    assert store.peaks(ACCOUNT) == peaks_before  # N6: no peak or stop moved
    assert _events(store) == [
        (
            "progress_step_failed",
            "error",
            "the point for Mon 7 Dec 2026 not done: OperationalError: database is locked",
        )
    ]


def test_the_log_words_a_loss_with_its_sign() -> None:
    point = session_close.make_point(
        date(2026, 12, 7),
        [HeldAtClose(symbol="WEBO", quantity=1.0, avg_cost=100.0, close=98.0)],
        realized_total=-11.86,
    )
    assert session_close.point_detail(point) == (
        "the close of Mon 7 Dec 2026: profit -13.86 $ — realized -11.86 $, held -2.00 $"
    )


# --------------------------------------------------------------------------- the review of t11
TUESDAY_LAST = datetime(2026, 12, 8, 16, 16, tzinfo=NY)


def _dated(store: StateStore, captured_at: str) -> None:
    """The latest reading's rows dated as a cycle of that moment took them."""
    with store.conn:
        store.conn.execute(
            "UPDATE positions_history SET captured_at = ? WHERE captured_at = "
            "(SELECT captured_at FROM positions_history ORDER BY id DESC LIMIT 1)",
            (captured_at,),
        )


def test_a_stock_sold_with_no_sale_recorded_leaves_a_gap_until_it_is(store: StateStore) -> None:
    # Monday's point holds NUKO and WEBO; on Tuesday WEBO is gone, and no sale of it is stored yet
    # (the fills are not read before t05): its profit would show as lost for good.
    _, monday = _cycle(store, [NUKO, WEBO], LAST)
    assert monday is not None
    _, tuesday = _cycle(store, [NUKO], TUESDAY_LAST)
    assert tuesday is None
    assert _events(store)[-1] == (
        "progress_point_not_made",
        "warning",
        "no point for Tue 8 Dec 2026: WEBO held in fewer shares than at Mon 7 Dec 2026, with no "
        "sale recorded: its profit is not known until the sale is (import a fresh statement)",
    )
    # A fresh statement brings the sale in: Wednesday's point is made, Tuesday stays a gap.
    sell = Fill(
        key=None,
        symbol="WEBO",
        side="SELL",
        filled_at=datetime(2026, 12, 8, 11, 0, tzinfo=NY),
        quantity=1.0,
        price=99.0,
        commission=1.0,
        realized=-2.0,
    )
    (sale,) = sales_of([sell], {}, {}, source="STATEMENT", stop_within_pct=1.0).sales
    assert ProgressStore(store).save_sale(ACCOUNT, sale, today=date(2026, 12, 9))
    _, wednesday = _cycle(store, [NUKO], datetime(2026, 12, 9, 16, 16, tzinfo=NY))
    assert wednesday is not None and wednesday.realized_total == -2.0  # type: ignore[attr-defined]
    assert [p.session.day for p in ProgressStore(store).points(ACCOUNT)] == [7, 9]


def test_a_part_sold_with_its_sale_recorded_makes_the_point(store: StateStore) -> None:
    _cycle(store, [NUKO], LAST)
    sell = Fill(
        key="e9",
        symbol="NUKO",
        side="SELL",
        filled_at=datetime(2026, 12, 8, 11, 0, tzinfo=NY),
        quantity=1.0,
        price=186.0,
        commission=1.0,
        realized=5.0,
    )
    (sale,) = sales_of([sell], {}, {"NUKO": 3.0}, source="BROKER", stop_within_pct=1.0).sales
    assert sale.kind == "PART"
    assert ProgressStore(store).save_sale(ACCOUNT, sale, today=date(2026, 12, 8))
    _, tuesday = _cycle(store, [NUKO.model_copy(update={"quantity": 3.0})], TUESDAY_LAST)
    assert tuesday is not None and tuesday.realized_total == 5.0  # type: ignore[attr-defined]


def test_the_first_point_is_checked_against_the_last_reading_before_its_session(
    store: StateStore,
) -> None:
    # Friday's reading held WEBO; Monday's first point does not, and no sale is stored.
    run = store.start_run()
    store.apply_reading(ACCOUNT, [NUKO, WEBO], run_id=run)
    _dated(store, "2026-12-04T21:16:00.000000+00:00")
    _, point = _cycle(store, [NUKO], LAST)
    assert point is None
    assert _events(store)[-1][2] == (
        "no point for Mon 7 Dec 2026: WEBO held in fewer shares than at the reading of Fri 4 Dec "
        "2026, with no sale recorded: its profit is not known until the sale is (import a fresh "
        "statement)"
    )


def test_a_log_row_the_store_refuses_never_escapes(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    def busy(*_: object, **__: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    run = store.start_run()
    applied = store.apply_reading(ACCOUNT, [NUKO], run_id=run)
    monkeypatch.setattr(ProgressStore, "has_point", busy)
    monkeypatch.setattr(store, "record_event", locked)
    point = close_session(
        store,
        run,
        SETTINGS,
        holdings=[NUKO],
        decisions=price_decisions([NUKO], applied.decisions),
        kept=False,
        now=LAST,
    )
    assert point is None  # and nothing raised: the cycle goes on (N6)
