"""The session's close: verdicts, SPY, the points filled in (portfolio progress t15; PRD AC-12,
AC-14 - AC-16, N5, N6). Synthetic values."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from trading_agent.config import Settings, build_settings
from trading_agent.ibkr import BrokerNotReady, DailyHistory, HistoryBar, HistoryRefused, Quote
from trading_agent.progress.returns import chained
from trading_agent.progress.sales import Fill, sales_of
from trading_agent.publish import price_decisions
from trading_agent.session_close import (
    BENCHMARK_FILL_DAYS,
    ClosePrices,
    Closing,
    close_session,
    closing,
    price_close,
)
from trading_agent.state.migrations import apply_migrations, utc_text
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import Holding, StateStore

ACCOUNT = "DU1000001"
NY = ZoneInfo("America/New_York")
AS_OF = datetime(2026, 12, 7, 21, 0, tzinfo=UTC)
NUKO = Holding(symbol="NUKO", quantity=4.0, average_cost=180.0, price=185.0, price_as_of=AS_OF)


def last_cycle(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 16, 16, tzinfo=NY)


@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path, env_file: Path) -> Settings:
    built = build_settings(valid_yaml, env_file)
    return built.model_copy(
        update={
            "paths": built.paths.model_copy(
                update={
                    "state_db": tmp_path / "state.db",
                    "disclosures_db": tmp_path / "disclosures.db",
                }
            )
        }
    )


@pytest.fixture
def store(settings: Settings) -> Iterator[StateStore]:
    apply_migrations(settings.paths.state_db)
    with StateStore(settings.paths.state_db) as s:
        yield s


def _reading(store: StateStore, holdings: list[Holding], at: datetime) -> tuple[int, object]:
    run = store.start_run()
    applied = store.apply_reading(ACCOUNT, holdings, run_id=run)
    with store.conn:
        store.conn.execute(
            "UPDATE positions_history SET captured_at = ? WHERE captured_at = "
            "(SELECT captured_at FROM positions_history ORDER BY id DESC LIMIT 1)",
            (utc_text(at),),
        )
    return run, applied


def _close(
    store: StateStore,
    settings: Settings,
    holdings: list[Holding],
    day: date,
    prices: ClosePrices | None = None,
) -> object:
    now = last_cycle(day)
    run, applied = _reading(store, holdings, now)
    return close_session(
        store,
        run,
        settings,
        holdings=holdings,
        decisions=price_decisions(holdings, applied.decisions),  # type: ignore[attr-defined]
        kept=False,
        now=now,
        prices=prices,
    )


def _events(store: StateStore) -> list[tuple[str, str]]:
    rows = store.conn.execute("SELECT event, detail FROM cycle_events ORDER BY id").fetchall()
    return [(r[0], r[1]) for r in rows]


def _sell(symbol: str, day: date, price: float, realized: float, qty: float = 1.0) -> None:
    fill = Fill(
        key=f"{symbol}-{day}",
        symbol=symbol,
        side="SELL",
        filled_at=datetime(day.year, day.month, day.day, 11, 0, tzinfo=NY),
        quantity=qty,
        price=price,
        commission=1.0,
        realized=realized,
    )
    (sale,) = sales_of([fill], {}, {}, source="STATEMENT", stop_within_pct=1.0).sales
    assert ProgressStore(_STORE).save_sale(ACCOUNT, sale, today=date(2027, 1, 1))


_STORE: StateStore


@pytest.fixture(autouse=True)
def _keep(store: StateStore) -> None:
    global _STORE
    _STORE = store


# --------------------------------------------------------------------------- what is asked
def test_only_a_sessions_last_cycle_asks_and_only_until_its_point(
    store: StateStore, settings: Settings
) -> None:
    monday = date(2026, 12, 7)
    assert closing(store, settings, datetime(2026, 12, 7, 15, 46, tzinfo=NY)) is None
    wanted = closing(store, settings, last_cycle(monday))
    # Monday 7 December is the first session filled from: nothing before it to fill in.
    assert wanted == Closing(session=monday, benchmark_since=monday, pending={})
    _close(store, settings, [NUKO], monday)
    assert closing(store, settings, datetime(2026, 12, 7, 19, 0, tzinfo=NY)) is None


def test_the_close_asks_from_the_first_session_to_fill_and_for_each_sale_waiting(
    store: StateStore, settings: Settings
) -> None:
    _sell("RUNE", date(2026, 12, 3), 206.0, -11.86)
    _sell("CEZ", date(2026, 11, 16), 90.0, 5.0)
    wanted = closing(store, settings, last_cycle(date(2026, 12, 9)))
    assert wanted is not None
    # No point made by a last cycle yet: SPY from 7 December, to fill Monday and Tuesday in.
    assert wanted.benchmark_since == date(2026, 12, 7)
    # No disclosures.db in the test: no exchange to ask a history on.
    assert wanted.pending == {"CEZ": (date(2026, 11, 16), None), "RUNE": (date(2026, 12, 3), None)}


# --------------------------------------------------------------------------- the broker
def _bar(day: date, close: float | None) -> HistoryBar:
    return HistoryBar(session=day, adj_open=100.0, adj_close=100.0, split_close=close)


def _history(symbol: str, bars: list[HistoryBar], instrument: int = 756733) -> DailyHistory:
    return DailyHistory(
        instrument_id=instrument,
        symbol=symbol,
        primary_exchange="ARCA",
        fetched_at=datetime(2026, 12, 9, 21, 16, tzinfo=UTC),
        bars=tuple(bars),
    )


class Broker:
    def __init__(self, histories: dict[str, DailyHistory], price: float | None = 600.0) -> None:
        self.histories = histories
        self.price = price
        self.asked: list[tuple[str, str, date]] = []
        self.lost_after: int | None = None
        self.quoted = 0

    def get_daily_history(self, symbol: str, exchange: str, since: date) -> DailyHistory:
        self.asked.append((symbol, exchange, since))
        if self.lost_after is not None and len(self.asked) > self.lost_after:
            raise BrokerNotReady("connection lost")
        if symbol not in self.histories:
            raise HistoryRefused("no_listing", symbol)
        return self.histories[symbol]

    def get_quote(self, instrument_id: int, *, previous_close: bool = False) -> Quote:
        self.quoted += 1
        return Quote(instrument_id=instrument_id, price=self.price, as_of=AS_OF)


def test_spy_then_each_waiting_stock_and_nothing_raised() -> None:
    spy = _history("SPY", [_bar(date(2026, 12, 8), 598.0)])
    rune = _history("RUNE", [_bar(date(2026, 12, 3), 206.0)], 1)
    broker = Broker({"SPY": spy, "RUNE": rune})
    wanted = Closing(
        session=date(2026, 12, 9),
        benchmark_since=date(2026, 12, 7),
        pending={
            "RUNE": (date(2026, 12, 3), "NASDAQ"),
            "CEZ": (date(2026, 11, 16), None),
            "BRK B": (date(2026, 11, 20), "NYSE"),
        },
    )
    got = price_close(broker, wanted, benchmark=("SPY", "ARCA"))
    assert broker.asked == [
        ("SPY", "ARCA", date(2026, 12, 7)),
        ("BRK-B", "NYSE", date(2026, 11, 20)),
        ("RUNE", "NASDAQ", date(2026, 12, 3)),
    ]
    assert got.benchmark == ((date(2026, 12, 8), 598.0),)
    assert got.benchmark_now == 600.0
    assert got.histories == {"RUNE": ((date(2026, 12, 3), 206.0),)}
    assert got.errors == (
        "BRK B: HistoryRefused: no_listing: BRK-B",
        "CEZ: no exchange known to ask its history on",
    )


def test_a_lost_connection_stops_the_close_and_raises_nothing() -> None:
    broker = Broker({"SPY": _history("SPY", [])})
    broker.lost_after = 1
    wanted = Closing(
        session=date(2026, 12, 9),
        benchmark_since=date(2026, 12, 9),
        pending={"RUNE": (date(2026, 12, 3), "NASDAQ")},
    )
    got = price_close(broker, wanted, benchmark=("SPY", "ARCA"))
    assert got.histories == {} and got.benchmark_now == 600.0
    assert got.errors[-1].startswith("the broker stopped answering — BrokerNotReady")


def test_out_of_time_the_rest_is_not_asked() -> None:
    ticks = iter([0.0, 100.0, 100.0])
    broker = Broker({})
    wanted = Closing(
        session=date(2026, 12, 9),
        benchmark_since=date(2026, 12, 9),
        pending={"RUNE": (date(2026, 12, 3), "NASDAQ")},
    )
    got = price_close(
        broker, wanted, benchmark=("SPY", "ARCA"), budget_s=90, clock=lambda: next(ticks)
    )
    assert [a[0] for a in broker.asked] == ["SPY"]
    assert got.errors[-1] == "RUNE: the time for the close's histories ran out"


# --------------------------------------------------------------------------- the point
def test_the_point_carries_spys_price_and_its_periods_factor(
    store: StateStore, settings: Settings
) -> None:
    monday, tuesday = date(2026, 12, 7), date(2026, 12, 8)
    _close(store, settings, [NUKO], monday, ClosePrices(benchmark_now=600.0))
    higher = NUKO.model_copy(update={"price": 194.25})
    point = _close(store, settings, [higher], tuesday, ClosePrices(benchmark_now=606.0))
    assert point is not None
    assert point.benchmark_close == 606.0  # type: ignore[attr-defined]
    assert point.period_factor == pytest.approx(194.25 / 185.0)  # type: ignore[attr-defined]


def test_without_spys_price_its_close_in_the_history_stands_in(
    store: StateStore, settings: Settings
) -> None:
    monday = date(2026, 12, 7)
    prices = ClosePrices(benchmark=((monday, 599.5),), errors=("SPY: no price",))
    point = _close(store, settings, [NUKO], monday, prices)
    assert point is not None and point.benchmark_close == 599.5  # type: ignore[attr-defined]
    assert _events(store)[0] == (
        "progress_close_unpriced",
        "the close of Mon 7 Dec 2026 asked the broker in vain: SPY: no price",
    )


# --------------------------------------------------------------------------- the verdicts
def _sessions_after(first: date, closes: list[float]) -> tuple[tuple[date, float | None], ...]:
    from trading_agent.progress.sessions import sessions_from

    days = sessions_from(first, date(2027, 3, 1))[1 : len(closes) + 1]
    return tuple(zip(days, closes, strict=True))


def test_a_sale_waiting_gets_its_last_close_then_its_verdict(
    store: StateStore, settings: Settings
) -> None:
    sold = date(2026, 11, 16)
    _sell("CEZ", sold, 91.0, 5.0)  # net 90.00
    few = ((sold, 91.0), *_sessions_after(sold, [95.0] * 5))
    _close(store, settings, [NUKO], date(2026, 12, 7), ClosePrices(histories={"CEZ": few}))
    progress = ProgressStore(store)
    [waiting] = progress.full_sales(ACCOUNT, stop_within_pct=1.0)
    assert waiting.verdict is not None and not waiting.verdict.fixed
    assert (waiting.verdict.price, waiting.verdict.sessions) == (95.0, 5)

    full = ((sold, 91.0), *_sessions_after(sold, [95.0] * 19 + [88.0, 99.0]))
    _close(store, settings, [NUKO], date(2026, 12, 8), ClosePrices(histories={"CEZ": full}))
    [fixed] = progress.full_sales(ACCOUNT, stop_within_pct=1.0)
    assert fixed.verdict is not None and fixed.verdict.fixed
    assert (fixed.verdict.price, fixed.verdict.value) == (88.0, pytest.approx(2.0))
    detail = [d for e, d in _events(store) if e == "progress_verdict_fixed"]
    assert detail == [
        f"CEZ sold 16 Nov 2026 at 90.00: saved 2.00 $ against the close, 88.00 on "
        f"{fixed.verdict.on.day} Dec 2026"  # type: ignore[union-attr]
    ]
    # Fixed for good: a later close changes nothing (AC-15).
    later = ((sold, 91.0), *_sessions_after(sold, [50.0] * 25))
    _close(store, settings, [NUKO], date(2026, 12, 9), ClosePrices(histories={"CEZ": later}))
    assert progress.full_sales(ACCOUNT, stop_within_pct=1.0) == [fixed]


def test_a_rebuy_the_readings_show_fixes_the_verdict_without_a_history(
    store: StateStore, settings: Settings
) -> None:
    sold = date(2026, 12, 3)
    _sell("CEZ", sold, 91.0, 5.0)
    # The readings: CEZ gone on the 4th, held again on the 7th at an average cost of 88.
    _reading(store, [NUKO], datetime(2026, 12, 4, 10, 46, tzinfo=NY))
    cez = Holding(symbol="CEZ", quantity=1.0, average_cost=88.0, price=88.5, price_as_of=AS_OF)
    _close(store, settings, [NUKO, cez], date(2026, 12, 7))
    [sv] = ProgressStore(store).full_sales(ACCOUNT, stop_within_pct=1.0)
    assert sv.verdict is not None
    assert (sv.verdict.fixed, sv.verdict.compared_with, sv.verdict.price) == (True, "REBUY", 88.0)
    assert sv.verdict.value == pytest.approx(2.0)


# --------------------------------------------------------------------------- the points filled in
def test_the_sessions_since_7_december_no_last_cycle_made_are_filled_in_once(
    store: StateStore, settings: Settings
) -> None:
    # Monday's and Tuesday's last cycles ran the code before this feature: their readings stored.
    _reading(store, [NUKO], last_cycle(date(2026, 12, 7)))
    tuesday = NUKO.model_copy(update={"price": 190.0})
    _reading(store, [tuesday], last_cycle(date(2026, 12, 8)))
    spy = ((date(2026, 12, 7), 600.0), (date(2026, 12, 8), 603.0))
    wednesday = NUKO.model_copy(update={"price": 199.5})
    point = _close(
        store, settings, [wednesday], date(2026, 12, 9), ClosePrices(benchmark=spy, benchmark_now=609.0)
    )
    points = ProgressStore(store).points(ACCOUNT)
    assert [(p.session.day, p.made_by) for p in points] == [
        (7, "FILLED"),
        (8, "FILLED"),
        (9, "CYCLE"),
    ]
    assert [p.benchmark_close for p in points] == [600.0, 603.0, 609.0]
    assert points[1].period_factor == pytest.approx(190.0 / 185.0)
    assert point == points[2]
    assert [d for e, d in _events(store) if e == "progress_point_made"][0] == (
        "the close of Mon 7 Dec 2026 (filled in from the reading stored at it): profit 20.00 $ "
        "— realized 0.00 $, held 20.00 $"
    )


def test_a_point_stored_without_spy_gets_its_close_the_next_evening(
    store: StateStore, settings: Settings
) -> None:
    # 8 Dec 2026: SPY's history and price both failed; the point was made without its close, and
    # the return lines left the next session out of both.
    monday, tuesday, wednesday = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)
    _close(store, settings, [NUKO], monday, ClosePrices(benchmark_now=600.0))
    higher = NUKO.model_copy(update={"price": 190.0})
    unpriced = ClosePrices(errors=("SPY: HistoryTimedOut: an empty ADJUSTED_LAST answer",))
    _close(store, settings, [higher], tuesday, unpriced)
    progress = ProgressStore(store)
    before = progress.points(ACCOUNT)[1]
    assert before.benchmark_close is None
    # Wednesday's close asks SPY's history back to Tuesday, not from Wednesday alone.
    wanted = closing(store, settings, last_cycle(wednesday))
    assert wanted is not None and wanted.benchmark_since == tuesday
    spy = ((tuesday, 603.0), (wednesday, 609.0))
    _close(store, settings, [higher], wednesday, ClosePrices(benchmark=spy))
    points = progress.points(ACCOUNT)
    assert [p.benchmark_close for p in points] == [600.0, 603.0, 609.0]
    assert points[1] == before.model_copy(update={"benchmark_close": 603.0})  # nothing else
    assert ("progress_benchmark_filled", "the S&P 500's close of Tue 8 Dec 2026 filled in from "
            "its history: 603.00") in _events(store)
    assert chained(points).left_out == 0
    # Filled once: the next evening asks from its own session again.
    assert closing(store, settings, last_cycle(date(2026, 12, 10))).benchmark_since == date(  # type: ignore[union-attr]
        2026, 12, 10
    )


def test_a_close_still_missing_is_asked_for_again(store: StateStore, settings: Settings) -> None:
    monday, tuesday, wednesday = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)
    _close(store, settings, [NUKO], monday, ClosePrices(benchmark_now=600.0))
    failed = ClosePrices(errors=("SPY: HistoryTimedOut: an empty ADJUSTED_LAST answer",))
    _close(store, settings, [NUKO], tuesday, failed)
    # Wednesday's history has no bar for Tuesday (and Wednesday's own price stands in for its own).
    _close(store, settings, [NUKO], wednesday, ClosePrices(benchmark=((monday, 600.0),), benchmark_now=609.0))
    assert [p.benchmark_close for p in ProgressStore(store).points(ACCOUNT)] == [600.0, None, 609.0]
    assert [e for e, _ in _events(store)].count("progress_benchmark_filled") == 0
    assert closing(store, settings, last_cycle(date(2026, 12, 10))).benchmark_since == tuesday  # type: ignore[union-attr]


def test_a_close_missing_past_the_days_it_is_filled_for_is_given_up(
    store: StateStore, settings: Settings
) -> None:
    tuesday = date(2026, 12, 8)
    failed = ClosePrices(errors=("SPY: HistoryTimedOut: an empty ADJUSTED_LAST answer",))
    _close(store, settings, [NUKO], tuesday, failed)
    last_day = tuesday + timedelta(days=BENCHMARK_FILL_DAYS)  # Thu 7 Jan 2027
    assert closing(store, settings, last_cycle(last_day)).benchmark_since == tuesday  # type: ignore[union-attr]
    a_day_later = last_day + timedelta(days=1)
    assert closing(store, settings, last_cycle(a_day_later)).benchmark_since == a_day_later  # type: ignore[union-attr]
    late = ClosePrices(benchmark=((tuesday, 603.0), (a_day_later, 640.0)))
    _close(store, settings, [NUKO], a_day_later, late)
    assert [p.benchmark_close for p in ProgressStore(store).points(ACCOUNT)] == [None, 640.0]


def test_none_is_filled_in_after_the_first_point_a_last_cycle_made(
    store: StateStore, settings: Settings
) -> None:
    _close(store, settings, [NUKO], date(2026, 12, 7))
    # Tuesday's last cycle failed before its point; a reading at its close is stored all the same.
    _reading(store, [NUKO], last_cycle(date(2026, 12, 8)))
    _close(store, settings, [NUKO], date(2026, 12, 9))
    assert [p.session.day for p in ProgressStore(store).points(ACCOUNT)] == [7, 9]


def test_a_session_without_a_reading_at_its_close_stays_a_gap(
    store: StateStore, settings: Settings
) -> None:
    _reading(store, [NUKO], datetime(2026, 12, 7, 12, 46, tzinfo=NY))  # its last cycle never ran
    _close(store, settings, [NUKO], date(2026, 12, 8))
    assert [p.session.day for p in ProgressStore(store).points(ACCOUNT)] == [8]
    assert ("progress_point_not_made", "no point filled in for Mon 7 Dec 2026: no holdings read at the close") in _events(store)


# --------------------------------------------------------------------------- the review of t15
def test_a_price_the_gate_refused_at_the_close_is_never_filled_in(
    store: StateStore, settings: Settings
) -> None:
    run, _ = _reading(store, [NUKO], last_cycle(date(2026, 12, 7)))
    with store.conn:
        store.conn.execute(
            "INSERT INTO cycle_events (run_id, at, event, level, symbol, detail) "
            "VALUES (?, ?, 'price_refused', 'warning', 'NUKO', 'NUKO: no new price')",
            (run, utc_text(datetime(2026, 12, 7, 16, 17, tzinfo=NY))),
        )
    _close(store, settings, [NUKO], date(2026, 12, 8))
    assert [p.session.day for p in ProgressStore(store).points(ACCOUNT)] == [8]
    assert (
        "progress_point_not_made",
        "no point filled in for Mon 7 Dec 2026: a price the gate refused at the close for NUKO",
    ) in _events(store)


def test_spys_own_close_comes_before_its_price_now() -> None:
    today = date(2026, 12, 9)
    broker = Broker({"SPY": _history("SPY", [_bar(today, 601.0)])}, price=603.0)
    got = price_close(
        broker, Closing(session=today, benchmark_since=today), benchmark=("SPY", "ARCA")
    )
    assert (got.benchmark, got.benchmark_now) == (((today, 601.0),), None)  # no quote asked


def test_spys_price_failing_still_asks_the_stocks_histories() -> None:
    class QuoteLost(Broker):
        def get_quote(self, instrument_id: int, *, previous_close: bool = False) -> Quote:
            raise BrokerNotReady("lost while reading a quote")

    rune = _history("RUNE", [_bar(date(2026, 12, 3), 206.0)], 1)
    broker = QuoteLost({"SPY": _history("SPY", []), "RUNE": rune})
    wanted = Closing(
        session=date(2026, 12, 9),
        benchmark_since=date(2026, 12, 9),
        pending={"RUNE": (date(2026, 12, 3), "NASDAQ")},
    )
    got = price_close(broker, wanted, benchmark=("SPY", "ARCA"))
    assert "RUNE" in got.histories
    assert got.errors == ("SPY's price: BrokerNotReady: lost while reading a quote",)


def test_a_fall_from_the_sale_to_the_close_is_no_split(
    store: StateStore, settings: Settings
) -> None:
    sold = date(2026, 11, 16)
    _sell("CEZ", sold, 93.0, 5.0)  # traded at 93, the day closed at 100: 0.93 is no split
    closes = ((sold, 100.0), *_sessions_after(sold, [95.0] * 20))
    _close(store, settings, [NUKO], date(2026, 12, 7), ClosePrices(histories={"CEZ": closes}))
    [sv] = ProgressStore(store).full_sales(ACCOUNT, stop_within_pct=1.0)
    assert sv.split_ratio == 1.0
    assert sv.verdict is not None and sv.verdict.price == 95.0


def test_one_sale_that_cannot_be_judged_costs_only_its_own_verdict(
    store: StateStore, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_agent import session_close

    sold = date(2026, 11, 16)
    _sell("CEZ", sold, 91.0, 5.0)
    _sell("RUNE", sold, 206.0, -1.0)
    real = session_close.judge

    def judge(sale, *args, **kwargs):  # type: ignore[no-untyped-def]
        if sale.symbol == "CEZ":
            raise ValueError("a row its model refuses")
        return real(sale, *args, **kwargs)

    monkeypatch.setattr(session_close, "judge", judge)
    closes = ((sold, 206.0), *_sessions_after(sold, [200.0] * 20))
    _close(store, settings, [NUKO], date(2026, 12, 7), ClosePrices(histories={"RUNE": closes}))
    by_symbol = {
        v.sale.symbol: v for v in ProgressStore(store).full_sales(ACCOUNT, stop_within_pct=1.0)
    }
    assert by_symbol["CEZ"].verdict is None
    assert by_symbol["RUNE"].verdict is not None and by_symbol["RUNE"].verdict.fixed
    assert (
        "progress_step_failed",
        "the verdict on CEZ sold 16 Nov 2026 for Mon 7 Dec 2026 not done: ValueError: a row its "
        "model refuses",
    ) in _events(store)
    assert ProgressStore(store).points(ACCOUNT) != []  # the point is still made


def test_disclosures_unreadable_costs_the_close_never_the_reading(
    store: StateStore, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_agent import session_close

    def unreadable(*_: object) -> dict[str, str]:
        raise OSError("disk I/O error")

    _sell("CEZ", date(2026, 11, 16), 91.0, 5.0)
    monkeypatch.setattr(session_close, "exchanges_for", unreadable)
    assert closing(store, settings, last_cycle(date(2026, 12, 7))) is None


def test_a_reading_before_the_sale_is_no_rebuy(store: StateStore) -> None:
    sold = date(2026, 12, 3)
    fill = Fill(
        key="cez-1",
        symbol="CEZ",
        side="SELL",
        filled_at=datetime(2026, 12, 3, 14, 0, tzinfo=NY),
        quantity=1.0,
        price=91.0,
        commission=1.0,
        realized=5.0,
    )
    (sale,) = sales_of([fill], {}, {}, source="BROKER", stop_within_pct=1.0).sales
    progress = ProgressStore(store)
    progress.store_fills(ACCOUNT, [fill], source="BROKER", seen_at=AS_OF)
    assert progress.save_sale(ACCOUNT, sale, today=sold)
    cez = Holding(symbol="CEZ", quantity=1.0, average_cost=80.0, price=90.0)
    # A reading without CEZ in the morning, one with it before the sale: neither after the sale.
    _reading(store, [NUKO], datetime(2026, 12, 3, 10, 46, tzinfo=NY))
    _reading(store, [NUKO, cez], datetime(2026, 12, 3, 11, 46, tzinfo=NY))
    assert progress.rebuy_after(ACCOUNT, "CEZ", sold) is None
    # Gone after the sale, then held again: that is a re-buy.
    _reading(store, [NUKO], datetime(2026, 12, 3, 14, 46, tzinfo=NY))
    _reading(store, [NUKO, cez], datetime(2026, 12, 4, 10, 46, tzinfo=NY))
    rebuy = progress.rebuy_after(ACCOUNT, "CEZ", sold)
    assert rebuy is not None and (rebuy.on, rebuy.price) == (date(2026, 12, 4), 80.0)


def test_the_cycles_own_quote_of_the_fund_is_its_price_now() -> None:
    # market-or-stock t04 (review of #213): the cycle already quoted the fund; not asked twice.
    broker = Broker({"SPY": _history("SPY", [_bar(date(2026, 12, 8), 598.0)])})
    wanted = Closing(session=date(2026, 12, 9), benchmark_since=date(2026, 12, 7), pending={})
    got = price_close(broker, wanted, benchmark=("SPY", "ARCA"), fund_now=601.5)
    assert (got.benchmark_now, broker.quoted) == (601.5, 0)
