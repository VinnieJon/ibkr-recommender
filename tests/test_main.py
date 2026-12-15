"""End-to-end tests of the cycle in main(), against a fake broker.

The broker is replaced by :class:`FakeBroker`; everything else — settings, migrations, the store and
its gates — is real. From Iter 7 (t12) the chat and the watcher answer from recorded answers, on the
fetcher's fake clock, and the cycle's wall clock is the test's (:class:`Wall`).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pytest
import structlog
from pydantic import SecretStr

from tests.test_fetch import FakeClock
from tests.test_notify_send import (
    API_KEY,
    CHAT,
    CHECK,
    LOOK_UP,
    PING,
    PING_KEY,
    PINGED,
    SEND,
    TOKEN,
    UPDATE,
    UPDATED,
    _checks,
    _confirmed,
)
from trading_agent import config, main as main_module
from trading_agent.logging_setup import Process, log_file
from trading_agent.config import build_settings
from trading_agent.dashboard.content import TabContent
from trading_agent.earnings.models import EarningsDate
from trading_agent.fetch import Fetcher, Recorded, Replay
from trading_agent.ibkr import (
    BrokerFill,
    BrokerNotReady,
    BrokerUnreachable,
    DailyHistory,
    FillsRecord,
    HistoryRefused,
    Position,
    Quote,
)
from trading_agent.notify import ending as ending_module
from trading_agent.candidates.rules import RulesRead
from trading_agent.publish import Disclosures
from trading_agent.sheets import MineRead
from trading_agent.state import notification_store as outbox_module, store as store_module
from trading_agent.state.candidate_store import CandidateStore
from trading_agent.state.migrations import apply_notifications_migrations, utc_text
from trading_agent.state.notification_store import NotificationStore, Outgoing
from trading_agent.state.store import StateStore, Tab, TabOutcome
from trading_agent.trailing import MineRow

ACCT = "DU1000001"
# Kept before the fixture below replaces it, for the tests of the real one.
_real_open_spreadsheet = main_module.open_spreadsheet


class FakeBroker:
    """Stands in for IbkrConnector: a portfolio, prices by instrument id, and failure switches."""

    held: list[Position] = []
    prices: dict[int, float | None] = {}
    # The broker's previous close by instrument id, given only when asked (market-or-stock t04).
    closes: dict[int, float] = {}
    # Each quote asked: its id and whether its previous close was.
    quotes_asked: list[tuple[int, bool]] = []
    # The broker's time for every price; None for a quote that comes without one.
    as_of: datetime | None = datetime(2026, 10, 23, 16, 17, tzinfo=UTC)
    enter_error: Exception | None = None
    health_error: Exception | None = None
    quote_error: BaseException | None = None
    entered = 0
    histories: dict[str, DailyHistory] = {}
    histories_asked: list[str] = []
    # The day's fills (ADR 0027), or why their record did not come.
    fills: list[BrokerFill] = []
    fills_unread: str | None = None

    def __init__(self, settings: config.Settings) -> None:
        self.settings = settings

    def __enter__(self) -> FakeBroker:
        FakeBroker.entered += 1
        if FakeBroker.enter_error is not None:
            raise FakeBroker.enter_error
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def health_check(self) -> None:
        if FakeBroker.health_error is not None:
            raise FakeBroker.health_error

    def get_positions(self) -> list[Position]:
        return list(FakeBroker.held)

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        """The session's close asks SPY's and a waiting sale's (portfolio progress t15): given
        when set, else refused, as a listing the broker does not find."""
        FakeBroker.histories_asked.append(symbol)
        history = FakeBroker.histories.get(symbol)
        if history is None:
            raise HistoryRefused("no_listing", f"{symbol}: no listing in this test")
        return history

    def get_fills(self) -> FillsRecord:
        if FakeBroker.fills_unread is not None:
            return FillsRecord(unread=FakeBroker.fills_unread)
        return FillsRecord(fills=tuple(FakeBroker.fills))

    def get_quote(self, instrument_id: int, *, previous_close: bool = False) -> Quote:
        FakeBroker.quotes_asked.append((instrument_id, previous_close))
        if FakeBroker.quote_error is not None:
            raise FakeBroker.quote_error
        price = FakeBroker.prices.get(instrument_id)
        return Quote(
            instrument_id=instrument_id,
            price=price,
            as_of=FakeBroker.as_of if price is not None else None,
            close=FakeBroker.closes.get(instrument_id) if previous_close else None,
        )


def _position(con_id: int, symbol: str, qty: float = 1.0, avg: float = 90.0) -> Position:
    return Position(
        instrument_id=con_id, symbol=symbol, quantity=qty, average_cost=avg, account_id=ACCT
    )


class FakeSpreadsheet:
    """Stands in for the dashboard's spreadsheet: `Mine` as given, every tab written unless told
    otherwise, and what was written kept."""

    mine: MineRead = MineRead(rows=())
    # None: the cycle must not ask, as when the settings name no Rules tab.
    rules: RulesRead | None = None
    refused: dict[str, str] = {}
    stop_at: str | None = None
    written: list[TabContent] = []
    requests_sent = 0

    def __init__(self, settings: config.Settings) -> None:
        self.settings = settings

    def read_mine(self) -> MineRead:
        return FakeSpreadsheet.mine

    def read_rules(self) -> RulesRead:
        if FakeSpreadsheet.rules is None:
            raise AssertionError("Rules read with no rules_tab_id in the settings")
        return FakeSpreadsheet.rules

    def write(self, content: TabContent) -> TabOutcome:
        if content.tab == FakeSpreadsheet.stop_at:
            raise SystemExit(143)  # systemd's stop, as shutdown.stop_on_sigterm raises it
        if content.tab in FakeSpreadsheet.refused:
            return TabOutcome(
                tab=content.tab, written=False, reason=FakeSpreadsheet.refused[content.tab]
            )
        FakeSpreadsheet.written.append(content)
        return TabOutcome(tab=content.tab, written=True)

    @staticmethod
    def tab(tab: Tab) -> TabContent:
        return next(c for c in reversed(FakeSpreadsheet.written) if c.tab == tab)


@pytest.fixture(autouse=True)
def fake_spreadsheet(monkeypatch: pytest.MonkeyPatch) -> type[FakeSpreadsheet]:
    FakeSpreadsheet.mine = MineRead(rows=())
    FakeSpreadsheet.rules = None
    FakeSpreadsheet.refused = {}
    FakeSpreadsheet.stop_at = None
    FakeSpreadsheet.written = []
    monkeypatch.setattr(main_module, "open_spreadsheet", FakeSpreadsheet)
    return FakeSpreadsheet


@pytest.fixture(autouse=True)
def fake_broker(monkeypatch: pytest.MonkeyPatch) -> type[FakeBroker]:
    FakeBroker.held = []
    FakeBroker.prices = {}
    FakeBroker.closes = {}
    FakeBroker.quotes_asked = []
    FakeBroker.as_of = datetime(2026, 10, 23, 16, 17, tzinfo=UTC)
    FakeBroker.enter_error = None
    FakeBroker.histories = {}
    FakeBroker.histories_asked = []
    FakeBroker.health_error = None
    FakeBroker.quote_error = None
    FakeBroker.entered = 0
    FakeBroker.fills = []
    FakeBroker.fills_unread = None
    monkeypatch.setattr(main_module, "IbkrConnector", FakeBroker)
    return FakeBroker


@pytest.fixture
def isolated_settings(
    tmp_path: Path, valid_yaml: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[config.Settings]:
    """Build Settings pointing db/logs into a temp dir, and stub load_settings."""
    env_file = tmp_path / ".env"
    env_file.write_text(f"IBKR_ACCOUNT_ID={ACCT}\nLOG_LEVEL=INFO\n", encoding="utf-8")

    settings = build_settings(valid_yaml, env_file)
    settings = settings.model_copy(
        update={
            "paths": settings.paths.model_copy(
                update={
                    "state_db": tmp_path / "data" / "state.db",
                    "disclosures_db": tmp_path / "data" / "disclosures.db",
                    "candidates_db": tmp_path / "data" / "candidates.db",
                    "notifications_db": tmp_path / "data" / "notifications.db",
                    "logs_dir": tmp_path / "logs",
                }
            )
        }
    )
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)

    # The real logging setup caches every module's logger on first use, which is right in
    # production and would stop later tests from capturing those modules' events. Keep the file
    # handler these tests read, without the cache, and put structlog back afterwards.
    real_setup = main_module.setup_logging

    def setup_without_cache(logs_dir: Path, level: str, process: Process) -> None:
        real_setup(logs_dir, level, process)
        structlog.configure(cache_logger_on_first_use=False)

    monkeypatch.setattr(main_module, "setup_logging", setup_without_cache)
    yield settings
    structlog.reset_defaults()


def _last_run(settings: config.Settings) -> tuple[str, str | None]:
    with StateStore(settings.paths.state_db) as s:
        row = s.conn.execute(
            "SELECT status, error_message FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return str(row[0]), row[1]


def _history(settings: config.Settings) -> list[tuple[object, ...]]:
    with StateStore(settings.paths.state_db) as s:
        rows = s.conn.execute(
            "SELECT symbol, quantity, avg_cost, last_price FROM positions_history ORDER BY id"
        ).fetchall()
    return [tuple(r) for r in rows]


def _peak(settings: config.Settings, symbol: str) -> float | None:
    with StateStore(settings.paths.state_db) as s:
        return s.get_hwm(ACCT, symbol)


def _log(settings: config.Settings) -> str:
    return log_file(settings.paths.logs_dir, "cycle").read_text("utf-8")


# --- AC-01: the happy path ---------------------------------------------------------------------


def test_a_successful_cycle_records_every_holding_and_is_ok(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO", 1.0, 90.0), _position(8314, "RUNE", 0.5, 150.0)]
    FakeBroker.prices = {4521: 96.0, 8314: 152.5}
    assert main_module.main() == 0
    assert _last_run(isolated_settings) == ("OK", None)
    assert _history(isolated_settings) == [("WEBO", 1.0, 90.0, 96.0), ("RUNE", 0.5, 150.0, 152.5)]
    assert (_peak(isolated_settings, "WEBO"), _peak(isolated_settings, "RUNE")) == (96.0, 152.5)
    assert "positions_read" in _log(isolated_settings)


# --- portfolio progress t05: the day's fills in the cycle (ADR 0027) ----------------------------


def test_a_record_of_fills_not_read_fails_nothing(isolated_settings: config.Settings) -> None:
    FakeBroker.held = [_position(4521, "WEBO", 1.0, 90.0)]
    FakeBroker.prices = {4521: 96.0}
    FakeBroker.fills_unread = "no answer in 7 s"
    assert main_module.main() == 0
    assert _last_run(isolated_settings) == ("OK", None)
    assert _peak(isolated_settings, "WEBO") == 96.0
    (unread,) = [d for e, _, d in _events(isolated_settings) if e == "fills_unread"]
    assert "(no answer in 7 s)" in unread


def test_a_sale_the_broker_reports_is_recorded_by_the_next_cycle(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO", 1.0, 90.0), _position(7001, "CEZ", 10.0, 120.00)]
    FakeBroker.prices = {4521: 96.0, 7001: 100.0}
    assert main_module.main() == 0
    FakeBroker.held = [_position(4521, "WEBO", 1.0, 90.0)]
    FakeBroker.fills = [
        BrokerFill(
            execution_id="0001.01",
            symbol="CEZ",
            side="SELL",
            filled_at=datetime.now(UTC),
            quantity=10.0,
            price=95.0,
            commission=1.0,
            realized=-264.1,
        )
    ]
    assert main_module.main() == 0
    assert _last_run(isolated_settings) == ("OK", None)
    with StateStore(isolated_settings.paths.state_db) as s:
        sales = s.conn.execute(
            "SELECT symbol, kind, quantity, net_price, realized, avg_cost, source FROM sales"
        ).fetchall()
    assert sales == [("CEZ", "FULL", 10.0, 94.9, -264.1, 120.00, "BROKER")]
    assert [s for e, s, _ in _events(isolated_settings) if e == "sale_recorded"] == ["CEZ"]


# --- AC-02 / AC-09: a broker that cannot be used -----------------------------------------------


def test_an_unreachable_gateway_records_a_failed_cycle_with_the_reason(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")
    assert main_module.main() == 1
    status, error = _last_run(isolated_settings)
    assert status == "FAILED" and error == "BrokerUnreachable: Connection refused"
    assert _history(isolated_settings) == []
    assert "run_failed" in _log(isolated_settings)


def test_an_unhealthy_connection_fails_and_closes_nothing(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 96.0}
    assert main_module.main() == 0
    # Now the probe fails and the broker would report nothing at all.
    FakeBroker.held = []
    FakeBroker.health_error = BrokerNotReady("no answer to the probe")
    assert main_module.main() == 1
    assert _last_run(isolated_settings)[0] == "FAILED"
    with StateStore(isolated_settings.paths.state_db) as s:
        closed = s.conn.execute(
            "SELECT position_closed_at FROM hwm WHERE symbol = 'WEBO'"
        ).fetchone()[0]
    assert closed is None  # a failed cycle counts for nothing (AC-08)


def _closed_at(settings: config.Settings, symbol: str) -> object:
    with StateStore(settings.paths.state_db) as s:
        return s.conn.execute(
            "SELECT position_closed_at FROM hwm WHERE symbol = ?", (symbol,)
        ).fetchone()[0]


def test_a_healthy_empty_portfolio_is_a_successful_cycle(
    isolated_settings: config.Settings,
) -> None:
    # Iter 3 AC-09 as ADR 0023 changes it: an empty account closes the peaks once the next reading
    # confirms it, and every cycle on the way is a successful one.
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 96.0}
    main_module.main()
    FakeBroker.held = []
    assert main_module.main() == 0
    assert _last_run(isolated_settings) == ("OK", None)
    assert _closed_at(isolated_settings, "WEBO") is None  # kept: one empty reading is not a sale
    assert main_module.main() == 0
    assert _last_run(isolated_settings) == ("OK", None)
    assert _closed_at(isolated_settings, "WEBO") is not None  # sold: the next sighting starts anew
    # The step no repair undoes is said aloud, with how many peaks it closed.
    assert ("positions_all_closed", None, main_module.closed_detail(1)) in _events(isolated_settings)
    assert any(r[3] == "positions_all_closed" for r in FakeSpreadsheet.tab("log").rows)


def test_a_kept_holding_never_priced_claims_no_peak(isolated_settings: config.Settings) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {}  # no price: a position, a percent, no peak
    assert main_module.main() == 0
    FakeBroker.held = []

    assert main_module.main() == 0

    assert _positions_row("WEBO")[10] == (
        "no price yet: the broker listed no positions; kept until the next reading"
    )


def test_an_empty_reading_keeps_the_positions_and_says_so(
    isolated_settings: config.Settings,
) -> None:
    # ADR 0023: a reading with no positions after one with some is held back — the peak, the
    # percent and the row stay, each row saying why it has no new price, and the Log tab says it.
    FakeBroker.held = [_position(4521, "WEBO", qty=3, avg=90)]
    FakeBroker.prices = {4521: 96.0}
    assert main_module.main() == 0
    FakeBroker.held = []

    assert main_module.main() == 0

    row = _positions_row("WEBO")
    assert row[1] == "OK" and row[3] == 96.0 and row[8] == 3  # flag, last accepted price, quantity
    assert row[10] == "no new price: the broker listed no positions; kept until the next reading"
    assert ("positions_kept", None, main_module.KEPT_DETAIL) in _events(isolated_settings)
    assert any(r[3] == "positions_kept" for r in FakeSpreadsheet.tab("log").rows)
    with StateStore(isolated_settings.paths.state_db) as s:
        assert s.percents_in_force(ACCT)  # still in force
        assert s.conn.execute(
            "SELECT positions_read FROM runs ORDER BY id"
        ).fetchall() == [(1,), (0,)]


def test_an_empty_reading_on_an_empty_store_keeps_nothing_and_says_nothing(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = []

    assert main_module.main() == 0

    assert FakeSpreadsheet.tab("positions").rows == ()
    assert not [e for e in _events(isolated_settings) if e[0] == "positions_kept"]


def test_a_connection_lost_on_the_second_quote_changes_nothing(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two holdings and a failure on the second: a cycle that wrote as it went would already have
    # raised WEBO's peak and closed RUNE. This one writes only after the whole reading.
    FakeBroker.held = [_position(4521, "WEBO"), _position(8314, "RUNE")]
    FakeBroker.prices = {4521: 100.0, 8314: 150.0}
    assert main_module.main() == 0
    history_before = _history(isolated_settings)

    FakeBroker.held = [_position(4521, "WEBO")]  # RUNE sold: would be closed
    FakeBroker.prices = {4521: 110.0}  # WEBO up: would raise the peak
    real_quote = FakeBroker.get_quote
    calls = [0]

    def second_fails(
        self: FakeBroker, instrument_id: int, *, previous_close: bool = False
    ) -> Quote:
        calls[0] += 1
        if calls[0] == 2:
            raise BrokerNotReady("connection lost while reading a quote")
        return real_quote(self, instrument_id, previous_close=previous_close)

    FakeBroker.held = [_position(4521, "WEBO"), _position(9999, "KO")]
    monkeypatch.setattr(FakeBroker, "get_quote", second_fails)
    assert main_module.main() == 1
    assert _last_run(isolated_settings)[0] == "FAILED"
    assert _history(isolated_settings) == history_before
    assert _peak(isolated_settings, "WEBO") == 100.0
    with StateStore(isolated_settings.paths.state_db) as s:
        closed = s.conn.execute(
            "SELECT position_closed_at FROM hwm WHERE symbol = 'RUNE'"
        ).fetchone()[0]
    assert closed is None


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(143)])
def test_an_interrupted_cycle_is_recorded_not_left_running(
    isolated_settings: config.Settings, interrupt: BaseException
) -> None:
    # Ctrl-C, or SIGTERM from systemd turned into SystemExit by shutdown.stop_on_sigterm.
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.quote_error = interrupt  # type: ignore[assignment]
    with pytest.raises(type(interrupt)):
        main_module.main()
    status, error = _last_run(isolated_settings)
    assert status == "FAILED" and error is not None and type(interrupt).__name__ in error


# --- AC-10: no price is not a failure ----------------------------------------------------------


def test_a_holding_without_a_price_is_recorded_and_the_cycle_completes(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO"), _position(8314, "RUNE")]
    FakeBroker.prices = {4521: None, 8314: 152.5}
    assert main_module.main() == 0
    assert _history(isolated_settings) == [("WEBO", 1.0, 90.0, None), ("RUNE", 1.0, 90.0, 152.5)]
    assert _peak(isolated_settings, "WEBO") is None
    assert _peak(isolated_settings, "RUNE") == 152.5


# --- AC-03 as amended: the previous reading comes from history ---------------------------------


def test_a_jump_is_confirmed_by_the_next_cycle_through_history(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "XYZ")]
    for price, expected_peak in [(100.0, 100.0), (130.0, 100.0), (131.0, 131.0)]:
        FakeBroker.prices = {4521: price}
        assert main_module.main() == 0
        assert _peak(isolated_settings, "XYZ") == expected_peak


def test_a_failed_cycle_is_not_the_previous_reading(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "XYZ")]
    FakeBroker.prices = {4521: 100.0}
    main_module.main()
    FakeBroker.prices = {4521: 130.0}
    main_module.main()  # refused, recorded as the previous reading
    FakeBroker.quote_error = BrokerNotReady("lost")
    main_module.main()  # fails: records nothing
    FakeBroker.quote_error = None
    FakeBroker.prices = {4521: 131.0}
    main_module.main()  # confirmed by 130, two cycles back but the previous *successful* one
    assert _peak(isolated_settings, "XYZ") == 131.0


# --- the orchestration itself ------------------------------------------------------------------


def test_an_unexpected_error_is_recorded_and_raised(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    FakeBroker.held = [_position(4521, "WEBO")]

    # Not on `log`: a lazy logger patched and put back keeps the bound method it handed out,
    # bound to this test's logging, for every test after it.
    monkeypatch.setattr(main_module, "_read_broker", _boom)
    with pytest.raises(RuntimeError):
        main_module.main()
    status, error = _last_run(isolated_settings)
    assert status == "FAILED" and "boom" in str(error)


def test_the_orchestration_itself_makes_no_network_calls(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Re-scoped in Iter 3, not deleted: the broker is the only thing allowed to reach the network,
    # and it is faked here, so anything else in the cycle opening a socket fails this test.
    import socket

    calls: list[object] = []
    real_socket = socket.socket

    def _tracking_socket(*args: object, **kwargs: object) -> object:
        calls.append(args)
        return real_socket(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "socket", _tracking_socket)
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 96.0}
    assert main_module.main() == 0
    assert FakeBroker.entered == 1
    assert calls == []


# --- Iter 6 t09: the cycle publishes -------------------------------------------------------------


def _run_tabs(settings: config.Settings) -> dict[str, tuple[str, str | None]]:
    with StateStore(settings.paths.state_db) as s:
        rows = s.conn.execute(
            "SELECT tab, outcome, reason FROM run_tabs WHERE run_id = (SELECT MAX(id) FROM runs)"
        ).fetchall()
    return {tab: (outcome, reason) for tab, outcome, reason in rows}


def _events(settings: config.Settings) -> list[tuple[str, str | None, str]]:
    with StateStore(settings.paths.state_db) as s:
        rows = s.conn.execute(
            "SELECT event, symbol, detail FROM cycle_events ORDER BY id"
        ).fetchall()
    return [tuple(r) for r in rows]


def _whole_positions_row(symbol: str) -> tuple[object, ...]:
    return next(r for r in FakeSpreadsheet.tab("positions").rows if r[0] == symbol)


def _positions_row(symbol: str) -> tuple[object, ...]:
    """The row's first eleven cells, Iter 6's; Avg Cost after them is checked on its own (t08)."""
    return _whole_positions_row(symbol)[:11]


def test_a_cycle_writes_the_four_tabs_stops_first_log_last_and_is_ok(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 0

    # The example names no id for the tabs of Iter 5: passed over, and the cycle is OK.
    assert [c.tab for c in FakeSpreadsheet.written] == ["positions", "calendar", "scorecard", "log"]
    assert main_module.ORDER[0] == "positions" and main_module.ORDER[-1] == "log"
    # The Congress tab was retired (ADR 0019): never written, never recorded as not written.
    assert main_module.ORDER == (
        "positions", "calendar", "scorecard", "candidates", "findings", "sold", "progress", "log"
    )
    assert "congress" not in _run_tabs(isolated_settings)
    assert _last_run(isolated_settings) == ("OK", None)
    assert set(_run_tabs(isolated_settings).values()) == {("WRITTEN", None)}
    # Avg Cost is the broker's (portfolio progress t08, ADR 0027), in the agent's twelfth column.
    assert _whole_positions_row("WEBO")[11] == FakeBroker.held[0].average_cost
    symbol, flag, dist, last, _, stop, peak, pct, qty, earnings, note = _positions_row("WEBO")
    assert (symbol, flag, last, stop, peak, pct, qty, note) == (
        "WEBO",
        "NEW",
        100.0,
        92.0,
        100.0,
        0.08,
        1.0,
        None,
    )
    assert earnings == "no calendar yet"  # no disclosures.db on this machine
    assert "cycle_finished" in _log(isolated_settings)
    assert "settings_keys_retired" not in _log(isolated_settings)  # the example holds none


def test_a_settings_file_with_retired_keys_runs_and_names_them_in_the_log(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The host's file still holds the keys retired with congressional trades (ADR 0019).
    old_file = isolated_settings.model_copy()
    old_file._retired_keys = ("congress", "sheets.congress_tab_id")  # as the loader sets it
    monkeypatch.setattr(main_module, "load_settings", lambda: old_file)
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 0

    [line] = [json.loads(x) for x in _log(isolated_settings).splitlines() if "keys_retired" in x]
    assert (line["event"], line["level"]) == ("settings_keys_retired", "warning")
    assert line["keys"] == ["congress", "sheets.congress_tab_id"]


def test_a_failed_reading_writes_the_log_tab_only_with_the_failure_on_it(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")

    assert main_module.main() == 1

    assert [c.tab for c in FakeSpreadsheet.written] == ["log"]
    events = [row[3] for row in FakeSpreadsheet.tab("log").rows]
    # At the top, the notifications as they stand: off, with no credentials in these settings.
    assert events[:2] == ["notifications_off", "run_failed"]
    assert _run_tabs(isolated_settings) == {}  # a failed run records no tab


def test_a_tab_not_written_leaves_the_reading_stored_and_the_run_partial(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    FakeSpreadsheet.refused = {"calendar": 'layout changed: B5 reads "Next"'}

    assert main_module.main() == 2

    assert _last_run(isolated_settings)[0] == "PARTIAL"
    assert _run_tabs(isolated_settings)["calendar"] == (
        "NOT_WRITTEN",
        'layout changed: B5 reads "Next"',
    )
    assert _peak(isolated_settings, "WEBO") == 100.0
    assert ("tab_not_written", None, 'calendar: layout changed: B5 reads "Next"') in _events(
        isolated_settings
    )
    # The Log tab, written last, already shows it.
    assert "tab_not_written" in [r[3] for r in FakeSpreadsheet.tab("log").rows]


def test_a_falling_price_never_lowers_the_stop(isolated_settings: config.Settings) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    stops = []
    for price in (100.0, 97.0, 93.5):
        FakeBroker.prices = {4521: price}
        main_module.main()
        stops.append(_positions_row("WEBO")[5])
    assert stops == [92.0, 92.0, 92.0]  # AC-03
    assert _positions_row("WEBO")[1] == "WATCH"  # 93.50 is within 2% above 92.00


def test_a_missing_price_with_a_changed_percent_moves_the_stop_and_keeps_the_peak(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    main_module.main()

    FakeBroker.prices = {4521: None}
    FakeSpreadsheet.mine = MineRead(rows=(MineRow(symbol="webo", value=12),))
    assert main_module.main() == 0

    _, flag, dist, last, _, stop, peak, pct, _, _, note = _positions_row("WEBO")
    assert (last, stop, peak, pct) == (100.0, 88.0, 100.0, 0.12)  # AC-07, ADR 0017
    assert note == "no new price: the broker sent none"
    assert flag == "OK" and dist == pytest.approx(12 / 88)
    with StateStore(isolated_settings.paths.state_db) as s:
        change = s.conn.execute(
            "SELECT old_pct, new_pct, new_source, old_stop, new_stop FROM trail_changes"
        ).fetchone()
    assert tuple(change) == (8.0, 12.0, "MINE", 92.0, 88.0)
    assert "trail_pct_changed" in _log(isolated_settings)
    assert "trail_pct_changed" in [r[3] for r in FakeSpreadsheet.tab("log").rows]


def test_a_value_refused_on_mine_is_recorded_once_while_it_stays(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    FakeSpreadsheet.mine = MineRead(rows=(MineRow(symbol="WEBO", value="abc"),))

    main_module.main()
    main_module.main()

    refused = [e for e in _events(isolated_settings) if e[0] == "mine_value_refused"]
    assert len(refused) == 1
    assert refused[0][:2] == ("mine_value_refused", "WEBO")
    assert refused[0][2].startswith('WEBO: "abc" — ')
    assert _positions_row("WEBO")[7] == 0.08  # the default holds


def test_mine_not_read_keeps_the_percent_set_there_and_says_why(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    FakeSpreadsheet.mine = MineRead(rows=(MineRow(symbol="WEBO", value=12),))
    main_module.main()

    FakeSpreadsheet.mine = MineRead(rows=None, reason="no tab with id 106 in the spreadsheet")
    assert main_module.main() == 0

    assert _positions_row("WEBO")[7] == 0.12  # AC-06
    assert ("mine_unread", None, "no tab with id 106 in the spreadsheet") in _events(
        isolated_settings
    )


def test_a_cycle_stopped_after_storing_its_reading_is_partial_and_names_the_tabs_left(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    FakeSpreadsheet.stop_at = "scorecard"

    with pytest.raises(SystemExit):
        main_module.main()

    status, error = _last_run(isolated_settings)
    stopped = "not written: the cycle stopped — SystemExit: 143"
    assert (status, error) == ("PARTIAL", stopped)
    assert _run_tabs(isolated_settings) == {
        "positions": ("WRITTEN", None),
        "calendar": ("WRITTEN", None),
        "scorecard": ("NOT_WRITTEN", stopped),
        "log": ("NOT_WRITTEN", stopped),
    }
    assert _peak(isolated_settings, "WEBO") == 100.0


def test_an_unexpected_error_after_the_reading_is_partial_and_raised(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    monkeypatch.setattr(main_module, "resolve", _boom)

    with pytest.raises(RuntimeError):
        main_module.main()

    assert _last_run(isolated_settings) == (
        "PARTIAL",
        "not written: the cycle stopped — RuntimeError: boom",
    )
    assert _peak(isolated_settings, "WEBO") == 100.0


def test_no_tab_is_begun_after_the_seventh_minute(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    monkeypatch.setattr(main_module, "PUBLISH_WITHIN_S", -1)

    assert main_module.main() == 2

    assert FakeSpreadsheet.written == []
    assert set(_run_tabs(isolated_settings).values()) == {("NOT_WRITTEN", main_module.OUT_OF_TIME)}


def test_a_refused_price_is_recorded_and_noted_on_its_row(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    main_module.main()
    FakeBroker.prices = {4521: 0.0}

    main_module.main()

    assert ("price_refused", "WEBO", "WEBO: no new price — the broker's price was not positive") in (
        _events(isolated_settings)
    )
    assert _positions_row("WEBO")[10] == "no new price: the broker's price was not positive"


def test_a_holding_never_priced_is_new_with_no_stop_and_no_price_yet(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: None}

    assert main_module.main() == 0

    _, flag, dist, last, at, stop, peak, _, _, _, note = _positions_row("WEBO")
    assert (flag, dist, last, at, stop, peak, note) == (
        "NEW",
        None,
        None,
        None,
        None,
        None,
        "no price yet",
    )


def test_the_settings_own_percents_are_reported_unused(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    trailing = isolated_settings.trailing.model_copy(
        update={"per_ticker_overrides": {"NUKO": 12.0}}
    )
    settings = isolated_settings.model_copy(update={"trailing": trailing})
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    FakeBroker.held = []

    assert main_module.main() == 0

    (event,) = [e for e in _events(settings) if e[0] == "trailing_overrides_unused"]
    assert "NUKO" in event[2] and "Mine" in event[2]


def test_tabs_whose_disclosures_cannot_be_read_this_cycle_are_left_as_they_were(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_read = Disclosures(
        not_read="disclosures.db could not be read this cycle: database is locked"
    )
    monkeypatch.setattr(main_module, "read_disclosures", lambda *a, **k: not_read)
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 2

    tabs = _run_tabs(isolated_settings)
    for tab in ("calendar", "scorecard", "log"):  # the Log for its collections
        assert tabs[tab] == ("NOT_WRITTEN", not_read.not_read)
    assert tabs["positions"] == ("WRITTEN", None)  # the stops never wait for the disclosures
    assert _positions_row("WEBO")[9] == "calendar not read this cycle"


def test_a_tab_that_cannot_be_built_costs_that_tab_only(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import trading_agent.publish as publish

    def _refused(*args: object, **kwargs: object) -> None:
        raise ValueError("a row the model refuses")

    monkeypatch.setattr(publish, "calendar_tab", _refused)
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 2

    tabs = _run_tabs(isolated_settings)
    assert tabs["calendar"] == ("NOT_WRITTEN", "not built: ValueError: a row the model refuses")
    assert tabs["scorecard"] == tabs["log"] == ("WRITTEN", None)
    assert "tab_not_written" in [r[3] for r in FakeSpreadsheet.tab("log").rows]


def test_a_changed_percent_records_the_stop_the_user_last_saw_though_the_peak_rose(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    main_module.main()  # stop 92.00 at 8%

    FakeBroker.prices = {4521: 105.0}  # a new peak, in the same cycle as the change
    FakeSpreadsheet.mine = MineRead(rows=(MineRow(symbol="WEBO", value=12),))
    main_module.main()

    with StateStore(isolated_settings.paths.state_db) as s:
        old_stop, new_stop = s.conn.execute(
            "SELECT old_stop, new_stop FROM trail_changes"
        ).fetchone()
    assert (old_stop, new_stop) == (92.0, 92.4)
    assert _positions_row("WEBO")[5] == 92.4


def test_a_price_without_the_brokers_time_says_so_rather_than_stay_blank(
    isolated_settings: config.Settings,
) -> None:
    # The hand run of 23 October: NUKO's delayed price came with no time, and its row was silent.
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    FakeBroker.as_of = None

    assert main_module.main() == 0

    _, _, _, last, at, _, _, _, _, _, note = _positions_row("WEBO")
    assert (last, at, note) == (100.0, None, "the broker gave no time for this price")


def test_a_price_with_the_brokers_time_has_no_note(isolated_settings: config.Settings) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    main_module.main()

    _, _, _, _, at, _, _, _, _, _, note = _positions_row("WEBO")
    assert at is not None and note is None


def test_a_first_price_refused_says_why_beside_no_price_yet(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 0.0}

    main_module.main()

    assert _positions_row("WEBO")[10] == "no price yet: the broker's price was not positive"


def test_a_peak_kept_from_iter_1_without_its_last_price_is_shown_not_judged(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    main_module.main()
    with StateStore(isolated_settings.paths.state_db) as s, s.conn:
        s.conn.execute(
            "UPDATE hwm SET last_accepted_price = NULL, last_accepted_at = NULL, "
            "last_accepted_as_of = NULL"
        )
    FakeBroker.prices = {4521: None}

    assert main_module.main() == 0

    _, flag, dist, _, _, stop, peak, _, _, _, note = _positions_row("WEBO")
    assert (flag, dist, stop, peak) == ("NEW", None, 92.0, 100.0)
    assert note == "no accepted price kept with this peak: the next one sets it"


def test_without_disclosures_the_tabs_that_read_them_say_so(
    isolated_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    main_module.main()

    for tab in ("calendar", "scorecard"):
        assert FakeSpreadsheet.tab(tab).lines[1].startswith("Disclosures not available yet: ")
    assert FakeSpreadsheet.tab("calendar").rows == (("WEBO", "no calendar yet", None, None),)


def test_with_a_migrated_disclosures_file_the_tabs_read_it(
    isolated_settings: config.Settings,
) -> None:
    from datetime import date, timedelta

    from trading_agent.earnings.models import EarningsDate
    from trading_agent.state.disclosure_store import DisclosureStore
    from trading_agent.state.migrations import apply_disclosures_migrations

    db = isolated_settings.paths.disclosures_db
    db.parent.mkdir(parents=True, exist_ok=True)
    apply_disclosures_migrations(db)
    soon = date.today() + timedelta(days=10)
    with DisclosureStore(db) as ds:
        ds.replace_earnings_calendar(
            [
                EarningsDate(
                    symbol="WEBO", report_date=soon, time_of_day=None, fiscal_date_ending=None
                )
            ],
            date.today(),
        )
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 0

    assert FakeSpreadsheet.tab("scorecard").lines[1] == "No collection yet"
    calendar_row = FakeSpreadsheet.tab("calendar").rows[0]
    assert calendar_row[0] == "WEBO" and calendar_row[2] in (9, 10, 11)
    assert isinstance(_positions_row("WEBO")[9], int)  # the date as a serial number


def test_no_spreadsheet_in_the_secrets_writes_nothing_and_says_why(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "open_spreadsheet", _real_open_spreadsheet)
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 2

    assert set(_run_tabs(isolated_settings).values()) == {
        ("NOT_WRITTEN", main_module.NO_SPREADSHEET)
    }
    assert ("mine_unread", None, main_module.NO_SPREADSHEET) in _events(isolated_settings)


def test_a_failed_reading_without_a_spreadsheet_reads_no_disclosures(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _not_wanted(*args: object, **kwargs: object) -> None:
        raise AssertionError("nothing to write it to: no reason to read it")

    monkeypatch.setattr(main_module, "open_spreadsheet", _real_open_spreadsheet)
    monkeypatch.setattr(main_module, "read_disclosures", _not_wanted)
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")

    assert main_module.main() == 1

    assert ("tab_not_written", None, f"log: {main_module.NO_SPREADSHEET}") in _events(
        isolated_settings
    )


def test_a_relative_key_path_is_read_from_the_checkout(
    isolated_settings: config.Settings,
) -> None:
    secrets = isolated_settings.secrets.model_copy(
        update={
            "google_service_account_json_path": "config/no-such-key.json",
            "sheets_spreadsheet_id": "X",
        }
    )

    sheet = _real_open_spreadsheet(isolated_settings.model_copy(update={"secrets": secrets}))

    assert str(config.PROJECT_ROOT / "config" / "no-such-key.json") in sheet.read_mine().reason


def test_a_key_that_cannot_be_read_is_no_spreadsheet_with_the_reason(
    isolated_settings: config.Settings, tmp_path: Path
) -> None:
    secrets = isolated_settings.secrets.model_copy(
        update={
            "google_service_account_json_path": str(tmp_path / "missing.json"),
            "sheets_spreadsheet_id": "SPREADSHEET_ID",
        }
    )
    settings = isolated_settings.model_copy(update={"secrets": secrets})

    sheet = _real_open_spreadsheet(settings)

    assert sheet.read_mine().reason == (
        f"the service account's key was refused: its file {tmp_path / 'missing.json'} cannot be "
        "read (FileNotFoundError)"
    )
    assert sheet.requests_sent == 0


def test_a_readable_key_opens_the_spreadsheet_without_asking_google_yet(
    isolated_settings: config.Settings, tmp_path: Path
) -> None:
    import json

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from trading_agent.sheets import Sheets

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    key = tmp_path / "key.json"
    key.write_text(
        json.dumps(
            {
                "type": "service_account",
                "project_id": "test",
                "private_key_id": "0",
                "private_key": pem.decode(),
                "client_email": "agent@test.invalid",
                "client_id": "0",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        )
    )
    secrets = isolated_settings.secrets.model_copy(
        update={"google_service_account_json_path": str(key), "sheets_spreadsheet_id": "X"}
    )

    sheet = _real_open_spreadsheet(isolated_settings.model_copy(update={"secrets": secrets}))

    assert isinstance(sheet, Sheets) and sheet.requests_sent == 0


# --- Iter 5 (candidates t12 - t14): the Candidates, Findings and Rules tabs ------------------------
ITER5_IDS = {
    "candidates_tab_id": 107,
    "findings_tab_id": 108,
    "rules_tab_id": 109,
    "sold_tab_id": 110,  # the post-sale watch's (ADR 0024)
    "progress_tab_id": 111,  # portfolio progress's (ADR 0027)
}


def _rules(company: object = 10, industry: object = 20) -> RulesRead:
    from trading_agent.candidates.rules import RuleCell

    return RulesRead(
        cells=(
            RuleCell(rule="MAX_PER_COMPANY", value=company),  # type: ignore[arg-type]
            RuleCell(rule="MAX_PER_INDUSTRY", value=industry),  # type: ignore[arg-type]
        )
    )


@pytest.fixture
def iter5_settings(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> config.Settings:
    """The settings naming the three tabs' ids, as once the owner has added them."""
    sheets = isolated_settings.sheets.model_copy(update=ITER5_IDS)
    settings = isolated_settings.model_copy(update={"sheets": sheets})
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    FakeSpreadsheet.rules = _rules()
    return settings


def _a_selection(settings: config.Settings) -> None:
    from tests.candidates_data import write_selection

    settings.paths.candidates_db.parent.mkdir(parents=True, exist_ok=True)
    # T1 and T2 shown, T90 and T91 in the universe too; a warning sign found on T2 since.
    write_selection(settings.paths.candidates_db, (1, 2), warn=(2,))


def _candidates_row(symbol: str) -> dict[str, object]:
    from trading_agent.dashboard.layout import LAYOUTS

    row = next(r for r in FakeSpreadsheet.tab("candidates").rows if r[0] == symbol)
    return dict(zip(LAYOUTS["candidates"].columns, row, strict=True))


def test_with_the_ids_set_the_cycle_writes_candidates_and_findings_and_is_ok(
    iter5_settings: config.Settings,
) -> None:
    _a_selection(iter5_settings)
    # $1,000 of T1, a candidate, and $3,000 of T90, in the same industry: $4,000 in all.
    FakeBroker.held = [_position(1, "T1", qty=10.0), _position(90, "T90", qty=30.0)]
    FakeBroker.prices = {1: 100.0, 90: 100.0}

    assert main_module.main() == 0

    assert [c.tab for c in FakeSpreadsheet.written] == list(main_module.ORDER)
    assert _last_run(iter5_settings) == ("OK", None)
    tab = FakeSpreadsheet.tab("candidates")
    assert [r[0] for r in tab.rows] == ["T1", "T2"]
    assert tab.lines[5] == (
        "Portfolio column: holdings $4,000 at their last accepted prices · max per company 10% · "
        "max per industry 20%"
    )
    industry = "industry 35 Industrial and commercial machinery and computer equipment 100% of 20%"
    assert _candidates_row("T1")["Portfolio"] == f"{industry}, over · held, 25% of 10%, over"
    assert _candidates_row("T2")["Portfolio"] == f"{industry}, over · not held, room ~$400"
    assert _candidates_row("T2")["Warning signs"] == "⚠ new warning sign"
    assert _candidates_row("T1")["Insider buys 90d"] == "no collection yet"  # no disclosures.db
    assert _candidates_row("T1")["Next earnings"] == "no calendar yet"
    [finding] = FakeSpreadsheet.tab("findings").rows
    assert finding[:3] == ("T2", "warning sign", "an auditor change: 8-K item 4.01")
    assert "rules_changed" in [r[3] for r in FakeSpreadsheet.tab("log").rows]
    assert "tabs_skipped" not in [e[0] for e in _events(iter5_settings)]


def test_the_portfolio_column_follows_this_cycles_holdings_not_the_selection(
    iter5_settings: config.Settings,
) -> None:
    # AC-12: the holdings change during the month; the column is worked out again, the rows not.
    _a_selection(iter5_settings)
    FakeBroker.held = [_position(1, "T1", qty=10.0), _position(90, "T90", qty=30.0)]
    FakeBroker.prices = {1: 100.0, 90: 100.0}
    main_module.main()
    before = _candidates_row("T1")

    FakeBroker.held = [_position(1, "T1", qty=20.0), _position(90, "T90", qty=30.0)]
    main_module.main()
    after = _candidates_row("T1")

    assert "held, 25% of 10%" in str(before["Portfolio"])
    assert "held, 40% of 10%" in str(after["Portfolio"])
    assert {k: v for k, v in before.items() if k != "Portfolio"} == {
        k: v for k, v in after.items() if k != "Portfolio"
    }


def test_candidates_db_not_made_yet_writes_the_two_tabs_with_no_selection_yet(
    iter5_settings: config.Settings,
) -> None:
    # Iter 7 t12, the review of PR #133: before the first selection there is no candidates.db, and
    # the two tabs say so — as the tabs of disclosures.db say there is no collection yet — rather
    # than being left as they were, which made every cycle PARTIAL until the first selection.
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 0

    tabs = _run_tabs(iter5_settings)
    assert tabs["candidates"] == tabs["findings"] == ("WRITTEN", None)
    assert "No selection yet" in str(FakeSpreadsheet.tab("candidates").lines)
    assert FakeSpreadsheet.tab("findings").lines[1] == "No selection yet"
    assert FakeSpreadsheet.tab("candidates").rows == FakeSpreadsheet.tab("findings").rows == ()
    assert not iter5_settings.paths.candidates_db.exists()  # never created by the cycle


def test_candidates_db_not_migrated_leaves_the_two_tabs_as_they_were_and_the_run_says_so(
    iter5_settings: config.Settings,
) -> None:
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    iter5_settings.paths.candidates_db.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(iter5_settings.paths.candidates_db).close()  # made, never migrated

    assert main_module.main() == 2

    why = "candidates.db is not migrated yet: the next selection migrates it"
    tabs = _run_tabs(iter5_settings)
    assert tabs["candidates"] == tabs["findings"] == ("NOT_WRITTEN", why)
    assert tabs["positions"] == tabs["log"] == ("WRITTEN", None)  # the stops never wait for it
    with StateStore(iter5_settings.paths.state_db) as s:
        assert set(s.rules_in_force()) == {"MAX_PER_COMPANY", "MAX_PER_INDUSTRY"}


def test_the_log_tab_words_the_monthly_selections_whatever_the_tabs_of_iter5(
    isolated_settings: config.Settings,
) -> None:
    # Candidates AC-10, t11: a failed selection is on the Log tab with its reason, before the
    # owner has added the Candidates tab to the spreadsheet as after.
    _a_selection(isolated_settings)
    with CandidateStore(isolated_settings.paths.candidates_db) as store:
        failed = store.start_selection("2026-12", isolated_settings.candidates)
        store.fail_selection(failed, "the SEC: refused with HTTP 503")
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 0

    rows = [(r[1], r[3], r[4]) for r in FakeSpreadsheet.tab("log").rows if r[1] == "selection"]
    assert rows == [
        ("selection", "selection_failed",
         "the December 2026 selection failed: the SEC: refused with HTTP 503"),
        ("selection", "selection_finished", "the November 2026 selection made"),
    ]


def test_a_candidates_db_held_busy_leaves_the_log_tab_as_it_was(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Written without the selections' rows, the tab would lose the record AC-10 relies on; left as
    # it was, as when disclosures.db is busy, the next cycle writes it whole.
    import sqlite3

    from trading_agent.state import migrations

    _a_selection(isolated_settings)
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}
    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.1)
    selection = sqlite3.connect(isolated_settings.paths.candidates_db)
    selection.execute("BEGIN EXCLUSIVE")  # the selection, finishing
    try:
        assert main_module.main() == 2
    finally:
        selection.rollback()
        selection.close()
    why = "candidates.db could not be read this cycle: database is locked"
    tabs = _run_tabs(isolated_settings)
    assert tabs["log"] == ("NOT_WRITTEN", why)
    assert tabs["positions"] == ("WRITTEN", None)  # the stops never wait for it


def test_tab_ids_unset_the_cycle_passes_over_the_tabs_and_says_so_on_its_own_row(
    isolated_settings: config.Settings,
) -> None:
    # The example names none of the three ids: FakeSpreadsheet.rules is None, so a read would fail.
    FakeBroker.held = [_position(4521, "WEBO")]
    FakeBroker.prices = {4521: 100.0}

    assert main_module.main() == 0
    assert main_module.main() == 0

    detail = (
        "passed over, no tab id in the settings: sheets.candidates_tab_id, "
        "sheets.findings_tab_id, sheets.rules_tab_id, sheets.sold_tab_id, "
        "sheets.progress_tab_id"
    )
    skipped = [e for e in _events(isolated_settings) if e[0] == "tabs_skipped"]
    assert skipped == [("tabs_skipped", None, detail)] * 2  # once in each run's record
    assert "candidates" not in _run_tabs(isolated_settings)
    log_rows = FakeSpreadsheet.tab("log").rows
    assert "tabs_skipped" not in [r[3] for r in log_rows]  # no row of its own
    [first] = [r for r in log_rows if r[3] == "cycle_finished"]  # the second run is at work
    assert str(first[4]).endswith(f" · {detail}")
    assert "tabs_skipped" in _log(isolated_settings)


def test_a_refused_rule_a_cleared_rule_and_an_unreadable_rules_tab(
    iter5_settings: config.Settings,
) -> None:
    from trading_agent.candidates.rules import BELOW_MINIMUM

    _a_selection(iter5_settings)
    FakeBroker.held = [_position(1, "T1", qty=10.0)]
    FakeBroker.prices = {1: 100.0}
    main_module.main()  # 10 and 20 in force

    FakeSpreadsheet.rules = _rules("0.1", "")  # a percent-formatted cell, and a cleared one
    main_module.main()
    main_module.main()  # the same again: the refusal is not recorded twice
    with StateStore(iter5_settings.paths.state_db) as s:
        assert {r: v.pct for r, v in s.rules_in_force().items()} == {"MAX_PER_COMPANY": 10.0}
        refused = [e for e in s.recent_rule_events(50) if e.kind == "REFUSED"]
    assert [(e.rule, e.value, e.reason) for e in refused] == [
        ("MAX_PER_COMPANY", "0.1", BELOW_MINIMUM)
    ]
    assert "industry" not in str(_candidates_row("T1")["Portfolio"])  # a rule cleared is not shown

    FakeSpreadsheet.rules = RulesRead.not_read("no tab with id 109 in the spreadsheet")
    assert main_module.main() == 0  # nothing else fails because of it
    with StateStore(iter5_settings.paths.state_db) as s:
        assert {r: v.pct for r, v in s.rules_in_force().items()} == {"MAX_PER_COMPANY": 10.0}
    log_rows = FakeSpreadsheet.tab("log").rows
    unread = [r[4] for r in log_rows if r[3] == "rules_unread"]
    assert unread == [
        "Rules not read: no tab with id 109 in the spreadsheet; the rules last read stay in force"
    ]
    assert [r[4] for r in log_rows if r[3] == "rules_value_refused"] == [
        f'Max per company: "0.1" — {BELOW_MINIMUM}; the rule in force stays'
    ]
    assert "Max per industry: 20% → not set (cell cleared)" in [
        r[4] for r in log_rows if r[3] == "rules_changed"
    ]
    lines = [json.loads(x) for x in _log(iter5_settings).splitlines()]
    events = [x["event"] for x in lines]
    assert events.count("rules_value_refused") == 1
    assert events.count("rules_unread") == 2  # one line per rule
    assert events.count("rules_changed") == 3  # two set, one cleared
    assert _candidates_row("T1")["Portfolio"] == "held, 100% of 10%, over"  # the rule last read


def test_with_disclosures_the_candidates_rows_count_the_insiders_purchases(
    iter5_settings: config.Settings,
) -> None:
    from tests.candidates_data import cik
    from trading_agent.state.disclosure_store import (
        DisclosureStore,
        Filing,
        Insider,
        Issuer,
        Purchase,
    )
    from trading_agent.state.migrations import apply_disclosures_migrations

    _a_selection(iter5_settings)
    db = iter5_settings.paths.disclosures_db
    apply_disclosures_migrations(db)
    today = datetime.now(UTC).date()
    with DisclosureStore(db) as store:
        store.store_issuers(
            [Issuer(cik=cik(1), name="Test Co 1", ticker="T1", exchange="NYSE", map_date=today)]
        )
        store.store_insiders([Insider(cik=cik(500), name="A Director")])
        store.store_filings(
            [
                Filing(
                    accession="0000000500-26-000001",
                    issuer_cik=cik(1),
                    form_type="4",
                    filed_date=today,
                    accepted_at=None,
                )
            ]
        )
        store.store_purchases(
            [
                Purchase(
                    accession="0000000500-26-000001",
                    line_no=n,
                    owner_cik=cik(500),
                    role="DIRECTOR",
                    transaction_date=today,
                    shares=100.0,
                    price=10.0,
                    ticker_as_filed="T1",
                    footnotes=None,
                    held_in_paper=None,
                )
                for n in (1, 2)
            ]
        )
    FakeBroker.held = []

    assert main_module.main() == 0

    assert _candidates_row("T1")["Insider buys 90d"] == "2 purchases by 1 insider"
    assert _candidates_row("T2")["Insider buys 90d"] == "none"
    assert _candidates_row("T1")["Portfolio"] == (
        "no holdings at market value to measure the rules against"
    )


# --- Iter 7 t12: the cycle notifies ---------------------------------------------------------------

# Monday 26 and Tuesday 27 October 2026: New York on daylight time (UTC-4), Kyiv on winter time
# (UTC+2) since the 25th. Each cycle starts a few seconds after its timer, as the host's do.
MON_0945 = datetime(2026, 10, 26, 13, 45, 4, tzinfo=UTC)  # 15:45 Kyiv
MON_1045 = datetime(2026, 10, 26, 14, 45, 4, tzinfo=UTC)  # 16:45 Kyiv
MON_1145 = datetime(2026, 10, 26, 15, 45, 4, tzinfo=UTC)
MON_1245 = datetime(2026, 10, 26, 16, 45, 4, tzinfo=UTC)
MON_1615 = datetime(2026, 10, 26, 20, 15, 4, tzinfo=UTC)  # the day's last
TUESDAY = tuple(
    datetime.combine(date(2026, 10, 27), slot, tzinfo=ZoneInfo(config.CYCLE_ZONE)).astimezone(UTC)
    + timedelta(seconds=4)
    for slot in config.CYCLE_TIMES_ET
)
# The watcher, for settings that report: the check looked up, its timeout set, the ping.
WATCHER: dict[str, Recorded] = {PING: PINGED, LOOK_UP: _checks(CHECK), UPDATE: UPDATED}


class Wall:
    """The wall clock the cycle, its state store and its outbox read: the test sets it."""

    def __init__(self) -> None:
        self.now = MON_0945

    def __call__(self) -> datetime:
        return self.now

    def text(self) -> str:
        return utc_text(self.now)


@pytest.fixture
def wall(monkeypatch: pytest.MonkeyPatch) -> Wall:
    w = Wall()
    monkeypatch.setattr(main_module, "_now", w)
    monkeypatch.setattr(store_module, "utcnow", w.text)
    monkeypatch.setattr(outbox_module, "utcnow", w.text)
    return w


# How long the chat takes over each request: at once (None), so many seconds, or all the time it is
# given — a service that never answers.
Delay = float | Literal["all"] | None


class SlowChat(Replay):
    """The chat as a slow or a dead service, on the fetcher's fake clock."""

    def __init__(self, routes: Mapping[str, Recorded], clock: FakeClock, delay: Delay) -> None:
        super().__init__(routes)
        self._clock = clock
        self._delay = delay

    def _answer(self, request: Any, clock: Any) -> Any:
        if request.url.host == "api.telegram.org" and self._delay is not None:
            timeout = request.extensions.get("timeout")
            read = timeout.get("read") if isinstance(timeout, dict) else None
            self._clock.now += float(read or 0.0) if self._delay == "all" else self._delay
        return super()._answer(request, clock)


class Chat:
    """The chat the cycle sends to, and the watcher when its settings report: recorded answers."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        settings: config.Settings,
        routes: Mapping[str, Recorded],
        delay: Delay,
    ) -> None:
        self.settings = settings
        self.clock = FakeClock()
        self.replay = SlowChat(routes, self.clock, delay)
        monkeypatch.setattr(main_module, "load_settings", lambda: settings)
        monkeypatch.setattr(ending_module, "Fetcher", self.fetcher)

    def fetcher(self, settings: config.Settings) -> Fetcher:
        return Fetcher(settings, replay=self.replay, clock=self.clock, sleep=self.clock.sleep)

    def texts(self) -> list[str]:
        """What reached the chat, in order."""
        return [json.loads(s.content)["text"] for s in self.replay.seen if s.url == SEND]

    def asked(self) -> list[str]:
        return [s.url for s in self.replay.seen]


def _chat(
    monkeypatch: pytest.MonkeyPatch,
    settings: config.Settings,
    routes: Mapping[str, Recorded] | None = None,
    *,
    reports: bool = False,
    mark: str = "",
    delay: Delay = None,
) -> Chat:
    """Notifications on — the bot's token and the chat id in the secrets — and with ``reports`` the
    watcher's keys too; the development machine's ``mark`` before every message."""
    secrets: dict[str, SecretStr] = {
        "telegram_bot_token": SecretStr(TOKEN),
        "telegram_chat_id": SecretStr(CHAT),
    }
    if reports:
        secrets["healthchecks_ping_key"] = SecretStr(PING_KEY)
        secrets["healthchecks_api_key"] = SecretStr(API_KEY)
    notifying = settings.model_copy(
        update={
            "secrets": settings.secrets.model_copy(update=secrets),
            "notify": settings.notify.model_copy(update={"mark": mark}),
        }
    )
    return Chat(monkeypatch, notifying, routes or {SEND: _confirmed()}, delay)


def _hold(price: float | None = 100.0, qty: float = 3) -> None:
    FakeBroker.held = [_position(4521, "WEBO", qty=qty)]
    FakeBroker.prices = {4521: price} if price is not None else {}


def _cycle_at(wall: Wall, at: datetime) -> int:
    wall.now = at
    return main_module.main()


def _messages(settings: config.Settings) -> list[tuple[str, str, bool]]:
    """Every message the outbox holds, oldest first: its kind, its text, whether it was delivered."""
    with NotificationStore(settings.paths.notifications_db) as s:
        rows = s.conn.execute(
            "SELECT kind, text, delivered_at IS NOT NULL FROM messages ORDER BY id"
        ).fetchall()
    return [(str(kind), str(text), bool(delivered)) for kind, text, delivered in rows]


def _kinds(settings: config.Settings) -> list[str]:
    return [kind for kind, _, _ in _messages(settings)]


def _waiting(settings: config.Settings, count: int) -> None:
    """Messages earlier runs queued and could not send."""
    path = settings.paths.notifications_db
    path.parent.mkdir(parents=True, exist_ok=True)
    apply_notifications_migrations(path)
    with NotificationStore(path) as s:
        s.queue(
            [
                Outgoing(
                    process="collection",
                    kind="PRICE_REFUSED",
                    happened_at=MON_0945 - timedelta(hours=1),
                    text=f"waiting {n}",
                )
                for n in range(count)
            ]
        )


@pytest.mark.parametrize(
    ("answer", "delay"),
    [
        pytest.param(Recorded(fails="timeout"), "all", id="the chat never answers"),
        pytest.param(_confirmed(), 2.5, id="the chat answers slowly"),
    ],
)
def test_a_cycle_with_the_chat_down_fails_nothing_and_adds_at_most_15_seconds(
    isolated_settings: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
    wall: Wall,
    answer: Recorded,
    delay: Delay,
) -> None:
    # N3, AC-03 and t12's definition of done: the chat costs the cycle its budget at most, and
    # nothing else — the run, its exit code and its dashboard are what they would have been.
    chat = _chat(
        monkeypatch, isolated_settings, {SEND: answer, **WATCHER}, reports=True, delay=delay
    )
    _waiting(chat.settings, 20)
    _hold()
    started = chat.clock.now

    assert _cycle_at(wall, MON_0945) == 0

    assert _last_run(chat.settings) == ("OK", None)
    assert {"positions", "log"} <= {c.tab for c in FakeSpreadsheet.written}
    assert chat.clock.now - started <= chat.settings.notify.budget_seconds
    messages = _messages(chat.settings)
    assert len(messages) == 21  # the twenty, then this cycle's: notifications start
    delivered = [m for m in messages if m[2]]
    if delay == "all":
        assert delivered == []
        assert PING not in chat.asked()  # silent: the watcher alarms if it lasts (AC-06)
    else:
        assert 0 < len(delivered) < len(messages)
        assert messages[: len(delivered)] == delivered  # oldest first; the rest wait, in order
        assert PING in chat.asked()  # the chat took every message it was given: reported


def test_a_quiet_day_queues_exactly_one_message_the_summary(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # N4, AC-09 and t12's definition of done: nothing changes all Tuesday, so its one message is
    # the summary after the day's last cycle.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    assert _cycle_at(wall, MON_1615) == 0  # notifications start, and Monday's summary
    monday = len(_messages(chat.settings))

    for slot in TUESDAY:
        assert _cycle_at(wall, slot) == 0

    tuesday = _messages(chat.settings)[monday:]
    assert [kind for kind, _, _ in tuesday] == ["DAY_SUMMARY"]
    assert "Tue 27 Oct 2026: 8 of 8 cycles" in tuesday[0][1]
    assert all(delivered for _, _, delivered in _messages(chat.settings))


def test_without_the_bots_credentials_nothing_is_queued_and_the_log_tab_says_why(
    isolated_settings: config.Settings, wall: Wall
) -> None:
    # AC-19: the cycle runs and writes the dashboard as before, and the outbox is not even opened.
    _hold()

    assert _cycle_at(wall, MON_1615) == 0  # the day's last: a summary would be due

    assert _last_run(isolated_settings) == ("OK", None)
    assert not isolated_settings.paths.notifications_db.exists()
    top = FakeSpreadsheet.tab("log").rows[0]
    reason = isolated_settings.notifications.reason
    assert top[3:] == ("notifications_off", f"notifications off: {reason}")
    assert "notifications_off" in _log(isolated_settings)


def test_notifications_start_then_a_fall_refused_and_confirmed_is_told_as_a_stop(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-12 (the holdings as notifications start), AC-10 (a refused price, with the last accepted),
    # AC-01 and AC-04 (the stop once the next reading confirms the fall), N6 (the development mark).
    chat = _chat(monkeypatch, isolated_settings, mark="[dev]")
    _hold(100.0)
    assert _cycle_at(wall, MON_0945) == 0
    _hold(70.0)  # −30%: not taken until the next reading confirms it
    assert _cycle_at(wall, MON_1045) == 0
    assert _cycle_at(wall, MON_1145) == 0

    assert _kinds(chat.settings) == ["HOLDINGS", "PRICE_REFUSED", "FLAG"]
    start, refused, stop = chat.texts()
    assert all(text.startswith("[dev] ") for text in chat.texts())
    assert "Notifications start: you hold 1 position" in start
    assert "WEBO 3, stop now 92.00" in start
    assert "the broker's price 70.00 was not taken" in refused
    assert "last accepted 100.00" in refused
    assert "STOP TRIGGERED WEBO 70.00 ≤ stop 92.00" in stop


def test_a_failed_cycle_is_told_once_with_what_holds_and_the_next_good_one_says_it_is_back(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-07: one message for failures in a row, with the stops still shown; one when it is back.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    assert _cycle_at(wall, MON_0945) == 0
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")
    assert _cycle_at(wall, MON_1045) == 1
    assert _cycle_at(wall, MON_1145) == 1
    FakeBroker.enter_error = None
    assert _cycle_at(wall, MON_1245) == 0

    assert _kinds(chat.settings) == ["HOLDINGS", "RUN_FAILED", "RUN_BACK"]
    _, failed, back = chat.texts()
    assert "The cycle of Mon 26 Oct 16:45 Kyiv failed: BrokerUnreachable" in failed
    assert "the stops shown are as of Mon 26 Oct 15:45 Kyiv" in failed
    assert "back after 2 failed runs since Mon 26 Oct 16:45 Kyiv" in back


def test_a_first_cycle_that_fails_has_no_stops_to_point_to(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-07's "what still holds": no cycle ever wrote Positions, so the message names no stops.
    chat = _chat(monkeypatch, isolated_settings)
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")

    assert _cycle_at(wall, MON_0945) == 1

    assert _kinds(chat.settings) == ["RUN_FAILED"]
    assert "stops shown" not in chat.texts()[0]


def test_a_cycle_stopped_by_an_error_after_its_reading_still_tells_it(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # The reading stored, then an error: the run is PARTIAL, told as failed, and the error raised.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()

    def down(self: FakeSpreadsheet) -> MineRead:
        raise RuntimeError("Google is down")

    monkeypatch.setattr(FakeSpreadsheet, "read_mine", down)

    with pytest.raises(RuntimeError):
        _cycle_at(wall, MON_0945)

    assert _kinds(chat.settings) == ["RUN_FAILED"]
    # The error once, then the tabs it left — as the run's record keeps them (the review of #133).
    assert (
        "failed: the cycle stopped after storing the reading: RuntimeError: Google is down; "
        "not written: calendar, log, positions, scorecard\n"
    ) in chat.texts()[0]


def test_a_cycle_stopped_by_a_signal_sends_nothing_on_its_way_out(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # systemd's stop — SIGTERM, raised as SystemExit — ends the run at once: no queue, no send.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    FakeSpreadsheet.stop_at = "calendar"

    with pytest.raises(SystemExit):
        _cycle_at(wall, MON_0945)

    assert not chat.settings.paths.notifications_db.exists()
    assert chat.asked() == []


def test_a_cycle_that_writes_part_of_the_dashboard_is_told_as_failed_with_its_tabs(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-07, "succeeds only in part — a tab not written": Positions was written, so its stops hold.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    FakeSpreadsheet.refused = {"calendar": 'layout changed: B5 reads "Next"'}

    assert _cycle_at(wall, MON_0945) == 2

    assert _kinds(chat.settings) == ["HOLDINGS", "RUN_FAILED"]
    failed = chat.texts()[1]
    assert 'calendar: layout changed: B5 reads "Next"' in failed
    assert "the stops shown are as of Mon 26 Oct 15:45 Kyiv" in failed


def test_the_days_last_cycle_sends_the_summary_even_when_it_cannot_read_the_broker(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-09, "whatever its outcome": the holdings as the last reading left them.
    chat = _chat(monkeypatch, isolated_settings)
    _hold(100.0)
    assert _cycle_at(wall, MON_0945) == 0
    _hold(93.0)  # WATCH: within 5% of the 92.00 stop
    assert _cycle_at(wall, MON_1045) == 0
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")

    assert _cycle_at(wall, MON_1615) == 1

    assert _kinds(chat.settings) == ["HOLDINGS", "FLAG", "RUN_FAILED", "DAY_SUMMARY"]
    summary = chat.texts()[-1]
    assert "Mon 26 Oct 2026: 2 of 8 cycles" in summary
    assert "WATCH: WEBO" in summary


@pytest.mark.parametrize(
    "error",
    [sqlite3.OperationalError("database is locked"), KeyError("a bug")],
    ids=["the outbox locked", "a bug"],
)
def test_an_error_in_the_notifications_costs_the_cycle_nothing(
    isolated_settings: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
    wall: Wall,
    error: Exception,
) -> None:
    # N3, sad §4: the run keeps its status, its exit code and its dashboard; it neither sends nor
    # reports, so an error at every cycle ends in the watcher's alarm.
    chat = _chat(monkeypatch, isolated_settings, {SEND: _confirmed(), **WATCHER}, reports=True)
    _waiting(chat.settings, 1)

    def fails(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(main_module, "queue_cycle", fails)
    _hold()

    assert _cycle_at(wall, MON_0945) == 0

    assert _last_run(chat.settings) == ("OK", None)
    assert "positions" in {c.tab for c in FakeSpreadsheet.written}
    assert chat.asked() == []
    assert "notifications_failed" in _log(chat.settings)


def test_a_percent_typed_on_mine_is_told_with_its_stop_and_a_value_refused_once(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-11: an applied percent with the stop it moved; a refused value once while it stays.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    assert _cycle_at(wall, MON_0945) == 0
    FakeSpreadsheet.mine = MineRead(rows=(MineRow(symbol="WEBO", value=10),))
    assert _cycle_at(wall, MON_1045) == 0
    FakeSpreadsheet.mine = MineRead(rows=(MineRow(symbol="WEBO", value="abc"),))
    assert _cycle_at(wall, MON_1145) == 0
    assert _cycle_at(wall, MON_1245) == 0  # still refused: not told again

    assert _kinds(chat.settings) == ["HOLDINGS", "TRAIL_CHANGED", "MINE_REFUSED"]
    _, changed, refused = chat.texts()
    assert "WEBO: your trailing percent 8.00% → 10.00% · stop 92.00 → 90.00" in changed
    assert 'Mine: WEBO "abc" not taken' in refused
    assert "the percent in force stays 10.00%" in refused


def test_the_log_tab_shows_what_waits_for_the_chat_and_why(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-03: the chat's failure appears on the Log tab, at its top.
    chat = _chat(monkeypatch, isolated_settings, {SEND: Recorded(fails="timeout")}, delay="all")
    _hold()
    assert _cycle_at(wall, MON_0945) == 0

    assert _cycle_at(wall, MON_1045) == 0

    top = FakeSpreadsheet.tab("log").rows[0]
    assert top[3] == "notifications_waiting"
    # As of the cycle's start: the refusal shows at the next cycle (the review of PR #133).
    assert str(top[4]).startswith(
        "as of this cycle's start, 1 message waits for the chat, the oldest of Mon 26 Oct 15:45 "
        "Kyiv; not delivered after 1 attempt: "
    )
    assert not any(delivered for _, _, delivered in _messages(chat.settings))


def test_an_outbox_the_log_tab_cannot_read_costs_only_its_rows(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # The review of PR #133: whatever reading the outbox raises, the Log tab is still written.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    assert _cycle_at(wall, MON_0945) == 0

    def broken(self: NotificationStore) -> None:
        raise RuntimeError("an unexpected fault")

    monkeypatch.setattr(NotificationStore, "oldest_waiting", broken)
    assert _cycle_at(wall, MON_1045) == 0

    assert _last_run(chat.settings) == ("OK", None)
    top = FakeSpreadsheet.tab("log").rows[0]
    assert top[3:] == (
        "notifications_waiting",
        "the messages waiting were not read: notifications.db could not be read this cycle: an "
        "unexpected fault",
    )


def test_a_cycle_with_nothing_to_tell_queues_nothing(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # The review of PR #133: no empty write to the outbox on a quiet cycle.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    assert _cycle_at(wall, MON_0945) == 0
    queued: list[int] = []
    real = NotificationStore.queue

    def counting(self: NotificationStore, messages: Sequence[Outgoing]) -> list[int | None]:
        queued.append(len(messages))
        return real(self, messages)

    monkeypatch.setattr(NotificationStore, "queue", counting)

    assert _cycle_at(wall, MON_1045) == 0

    assert queued == []
    assert _kinds(chat.settings) == ["HOLDINGS"]


def test_notifications_that_start_on_a_failed_last_cycle_still_start_at_the_next_good_one(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # The review of PR #133: the first cycle with the credentials is the day's last and cannot read
    # the broker. Its summary delivers nothing, so it is nothing told, and the next good cycle says
    # that notifications start rather than calling every holding new.
    _hold()
    assert main_module.main() == 0  # before the credentials: a reading, nothing queued
    chat = _chat(monkeypatch, isolated_settings)
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")
    assert _cycle_at(wall, MON_1615) == 1
    FakeBroker.enter_error = None

    assert _cycle_at(wall, TUESDAY[0]) == 0

    assert _kinds(chat.settings) == ["RUN_FAILED", "DAY_SUMMARY", "HOLDINGS", "RUN_BACK"]
    assert "Notifications start: you hold 1 position" in chat.texts()[2]


def test_a_new_reason_within_a_row_of_failures_is_told_and_the_summary_names_each(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # A row of failures is told once while its reason stays of one class; a broker outage inside a
    # row that began with a tab not written is told too (AC-07, the owner, 2026-10-26), and the
    # summary names every failed cycle that evening (the review of PR #133).
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    FakeSpreadsheet.refused = {"calendar": "HTTP 503"}
    assert _cycle_at(wall, MON_0945) == 2
    assert _cycle_at(wall, MON_1045) == 2
    FakeBroker.enter_error = BrokerUnreachable("Connection refused")

    assert _cycle_at(wall, MON_1615) == 1

    assert _kinds(chat.settings) == ["HOLDINGS", "RUN_FAILED", "RUN_FAILED", "DAY_SUMMARY"]
    tabs, broker = chat.texts()[1:3]
    assert "The cycle of Mon 26 Oct 15:45 Kyiv failed: the reading was stored" in tabs
    assert (
        "The cycle of Mon 26 Oct 22:15 Kyiv failed for another reason: "
        "BrokerUnreachable: Connection refused"
    ) in broker
    assert "failing since Mon 26 Oct 15:45 Kyiv" in broker
    summary = chat.texts()[-1]
    assert "Mon 26 Oct 2026: 0 of 8 cycles" in summary
    assert (
        "failed 15:45 Kyiv, 16:45 Kyiv: the reading was stored, but not every tab was written — "
        "calendar: HTTP 503"
    ) in summary
    assert "failed 22:15 Kyiv: BrokerUnreachable: Connection refused" in summary


def test_sheets_failing_on_other_tabs_each_cycle_is_one_class_told_once(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # The classes are coarse (AC-07, the owner, 2026-10-26): Google refusing a different tab each
    # cycle is one class, `tabs`, told once in the row.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    for at, tabs in (
        (MON_0945, ("calendar",)),
        (MON_1045, ("log",)),
        (MON_1145, ("calendar", "scorecard")),
    ):
        FakeSpreadsheet.refused = dict.fromkeys(tabs, "HTTP 503")
        assert _cycle_at(wall, at) == 2
    assert _kinds(chat.settings) == ["HOLDINGS", "RUN_FAILED"]


def test_the_broker_and_the_tabs_alternating_are_each_told_once(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    for at, broker_down in ((MON_0945, False), (MON_1045, True), (MON_1145, False), (MON_1245, True)):
        FakeBroker.enter_error = BrokerUnreachable("Connection refused") if broker_down else None
        FakeSpreadsheet.refused = {} if broker_down else {"calendar": "HTTP 503"}
        assert _cycle_at(wall, at) in (1, 2)
    assert _kinds(chat.settings) == ["HOLDINGS", "RUN_FAILED", "RUN_FAILED"]
    with NotificationStore(chat.settings.paths.notifications_db) as s:
        standing = s.standing("cycle")
    assert (standing.failed_runs, standing.failing_kinds) == (4, ("broker", "tabs"))


def test_a_crash_before_the_reading_then_a_tab_not_written_is_told_twice(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # A crash before the reading is stored, then a cycle that stored it and left a tab: two classes.
    chat = _chat(monkeypatch, isolated_settings)
    _hold()
    FakeBroker.enter_error = ValueError("a row the models refuse")
    with pytest.raises(ValueError, match="a row the models refuse"):
        _cycle_at(wall, MON_0945)
    FakeBroker.enter_error = None
    FakeSpreadsheet.refused = {"calendar": "HTTP 503"}
    assert _cycle_at(wall, MON_1045) == 2

    assert _kinds(chat.settings) == ["RUN_FAILED", "HOLDINGS", "RUN_FAILED"]
    crash, _, tabs = chat.texts()
    assert "The cycle of Mon 26 Oct 15:45 Kyiv failed: ValueError: a row the models refuse" in crash
    assert "The cycle of Mon 26 Oct 16:45 Kyiv failed for another reason" in tabs
    assert "failing since Mon 26 Oct 15:45 Kyiv" in tabs


def test_a_held_companys_report_is_told_from_two_weekdays_ahead_once(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-13, from the dates the Earnings column shows: Wednesday's report is told on Monday.
    chat = _chat(monkeypatch, isolated_settings)
    report = EarningsDate(
        symbol="WEBO",
        report_date=date(2026, 10, 28),
        time_of_day="pre-market",
        fiscal_date_ending=None,
    )

    def reports(disclosures: Disclosures, held: Sequence[str], now: datetime) -> dict[str, Any]:
        return dict.fromkeys(held, report)

    monkeypatch.setattr(main_module, "earnings_for", reports)
    _hold()
    assert _cycle_at(wall, MON_0945) == 0
    assert _cycle_at(wall, MON_1045) == 0

    assert _kinds(chat.settings) == ["HOLDINGS", "EARNINGS"]
    assert "WEBO reports Wed 28 Oct 2026, before the open" in chat.texts()[1]


def test_an_empty_reading_kept_then_listed_again_is_told_and_logged(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # ADR 0023, AC-12: kept, then the positions listed again — the empty reading closed nothing.
    chat = _chat(monkeypatch, isolated_settings)
    _hold(96.0)
    assert _cycle_at(wall, MON_0945) == 0
    FakeBroker.held = []
    assert _cycle_at(wall, MON_1045) == 0
    _hold(96.0)
    assert _cycle_at(wall, MON_1145) == 0

    assert _kinds(chat.settings) == ["HOLDINGS", "HOLDINGS", "HOLDINGS"]
    _, kept, again = chat.texts()
    assert "The broker listed no positions" in kept
    assert "The broker lists the positions again" in again
    detail = main_module.LISTED_AGAIN_DETAIL
    assert ("positions_listed_again", None, detail) in _events(chat.settings)
    assert any(r[3] == "positions_listed_again" for r in FakeSpreadsheet.tab("log").rows)


def test_a_confirmed_empty_reading_that_closed_no_peak_is_said_too(
    isolated_settings: config.Settings, wall: Wall
) -> None:
    # A holding never priced has a percent in force and no peak: the empty reading confirmed closes
    # none, and the Log tab still says the positions kept are gone.
    _hold(None)
    assert _cycle_at(wall, MON_0945) == 0
    FakeBroker.held = []
    assert _cycle_at(wall, MON_1045) == 0

    assert _cycle_at(wall, MON_1145) == 0

    closed = main_module.closed_detail(0)
    assert ("positions_all_closed", None, closed) in _events(isolated_settings)


# ----------------------------------------------------------- the post-sale watch t04 (ADR 0024)
from trading_agent.reentry import SoldCells  # noqa: E402
from trading_agent.state.sold_store import SoldWatches  # noqa: E402

RUNE_ID = 10079


def _sold_mine(*rows: tuple[str, object, object]) -> MineRead:
    return MineRead(
        rows=tuple(MineRow(symbol=s, value=None) for s, _, _ in rows),
        sold=tuple(SoldCells(symbol=s, sold_at=p) for s, _, p in rows),
    )


def _open_watches(settings: config.Settings) -> dict[str, Any]:
    with StateStore(settings.paths.state_db) as s:
        return SoldWatches(s).open(ACCT)


def test_a_sale_the_broker_reports_begins_its_watch_with_nothing_typed(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
) -> None:
    # Portfolio progress t06 (ADR 0027): the broker's sale, its price and cost, begin the watch.
    webo = _position(2, "WEBO", avg=120.0)
    fake_broker.held = [_position(RUNE_ID, "RUNE", qty=0.5, avg=205.0), webo]
    fake_broker.prices = {RUNE_ID: 225.42, 2: 128.0}
    assert main_module.main() == 0

    fake_broker.held = [webo]
    fake_broker.fills = [
        BrokerFill(
            execution_id="e1",
            symbol="RUNE",
            side="SELL",
            filled_at=datetime.now(UTC),
            quantity=0.5,
            price=227.0,
            commission=1.0,
            realized=10.0,
        )
    ]
    fake_spreadsheet.mine = _sold_mine(("WEBO", None, None))
    assert main_module.main() == 0
    (watch,) = _open_watches(isolated_settings).values()
    # 227 less 1.00 of commission on half a share: 225 a share, against the broker's cost.
    assert (watch.symbol, watch.sale_price, watch.avg_cost) == ("RUNE", 225.0, 205.0)
    events = [(e, s) for e, s, _ in _events(isolated_settings)]
    assert ("sale_recorded", "RUNE") in events and ("watch_begun", "RUNE") in events

    # `no` in its Sold at switches it off.
    fake_broker.fills = []
    fake_spreadsheet.mine = _sold_mine(("RUNE", None, "no"))
    assert main_module.main() == 0
    assert _open_watches(isolated_settings) == {}


def test_a_sold_stock_is_watched_priced_and_signalled(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
) -> None:
    # Held and read once: the agent's own last price is 225.42, its broker id recorded. WEBO stays
    # held throughout: a reading with no positions at all waits a cycle to be confirmed (ADR 0023).
    webo = _position(2, "WEBO", avg=120.0)
    fake_broker.held = [_position(RUNE_ID, "RUNE", qty=0.5, avg=205.0), webo]
    fake_broker.prices = {RUNE_ID: 225.42, 2: 128.0}
    assert main_module.main() == 0

    # Sold on paper, the sale price typed: the watch begins from the sale, not yet priced.
    fake_broker.held = [webo]
    fake_spreadsheet.mine = _sold_mine(("RUNE", 205, 225))
    assert main_module.main() == 0
    (watch,) = _open_watches(isolated_settings).values()
    assert (watch.symbol, watch.sale_price, watch.instrument_id, watch.last_price) == (
        "RUNE", 225.0, RUNE_ID, None,
    )  # fmt: skip
    assert ("watch_begun", "RUNE") in [(e, s) for e, s, _ in _events(isolated_settings)]

    # Priced by its broker id: no exchange known here, so on hourly prices alone.
    fake_broker.prices = {RUNE_ID: 212.0, 2: 128.0}
    assert main_module.main() == 0
    (watch,) = _open_watches(isolated_settings).values()
    assert (watch.last_price, watch.low) == (212.0, 212.0)

    # 212 × 1.08 = 228.96 reached: one signal, recorded.
    fake_broker.prices = {RUNE_ID: 229.5, 2: 128.0}
    assert main_module.main() == 0
    signalled = [d for e, s, d in _events(isolated_settings) if e == "watch_signalled"]
    assert len(signalled) == 1 and "228.96" in signalled[0] and "Trail % 8" in signalled[0]
    assert _open_watches(isolated_settings)["RUNE"].signalled_low == 212.0


def test_a_broker_lost_while_pricing_watches_keeps_the_reading(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_broker.held = [_position(RUNE_ID, "RUNE"), _position(2, "WEBO", avg=120.0)]
    fake_broker.prices = {RUNE_ID: 225.42, 2: 128.0}
    assert main_module.main() == 0
    fake_broker.held = [_position(2, "WEBO", avg=120.0)]
    fake_spreadsheet.mine = _sold_mine(("RUNE", 205, 225))
    assert main_module.main() == 0

    class LostOnRost(FakeBroker):
        def get_quote(self, instrument_id: int, *, previous_close: bool = False) -> Quote:
            if instrument_id == RUNE_ID:
                raise BrokerNotReady("connection lost while reading a quote")
            return super().get_quote(instrument_id, previous_close=previous_close)

    monkeypatch.setattr(main_module, "IbkrConnector", LostOnRost)
    fake_broker.prices = {RUNE_ID: 212.0, 2: 129.0}
    # N5: the cycle is whole — WEBO's reading stored, the tabs written — and says why RUNE is not.
    assert main_module.main() == 0
    assert _last_run(isolated_settings) == ("OK", None)
    with StateStore(isolated_settings.paths.state_db) as s:
        assert s.peaks(ACCT)["WEBO"].last_price == 129.0
    stopped = [d for e, _, d in _events(isolated_settings) if e == "watch_pricing_stopped"]
    assert stopped and "BrokerNotReady" in stopped[0]
    assert _open_watches(isolated_settings)["RUNE"].last_price is None


def test_a_value_typed_before_the_paper_sale_waits_and_is_said_once(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
) -> None:
    fake_broker.held = [_position(RUNE_ID, "RUNE")]
    fake_broker.prices = {RUNE_ID: 225.42}
    fake_spreadsheet.mine = _sold_mine(("RUNE", 205, 225))
    assert main_module.main() == 0
    assert main_module.main() == 0
    waiting = [s for e, s, _ in _events(isolated_settings) if e == "watch_waiting"]
    assert waiting == ["RUNE"]
    assert _open_watches(isolated_settings) == {}


def test_watches_that_cannot_be_decided_fail_nothing(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trading_agent import sold as sold_module

    def _boom(**_: object) -> None:
        raise ValueError("a plan that cannot be made")

    monkeypatch.setattr(sold_module, "plan", _boom)
    fake_spreadsheet.mine = _sold_mine(("RUNE", 205, 225))
    assert main_module.main() == 0
    assert ("watches_not_decided", None) in [(e, s) for e, s, _ in _events(isolated_settings)]


def test_with_its_id_set_the_sold_tab_is_written_and_left_alone_when_undecided(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trading_agent import sold as sold_module

    sheets = isolated_settings.sheets.model_copy(update={"sold_tab_id": 110})
    settings = isolated_settings.model_copy(update={"sheets": sheets})
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    fake_broker.held = [_position(2, "WEBO", avg=120.0)]
    fake_broker.prices = {2: 128.0}
    assert main_module.main() == 0
    assert fake_spreadsheet.tab("sold").lines[1].startswith("No stock watched")

    def _boom(**_: object) -> None:
        raise ValueError("a plan that cannot be made")

    monkeypatch.setattr(sold_module, "plan", _boom)
    assert main_module.main() == 2  # the tab left as it was: the run PARTIAL, nothing else lost
    assert _run_tabs(settings)["sold"] == (
        "NOT_WRITTEN", "the watches were not decided this cycle",
    )  # fmt: skip


# --- portfolio progress t11: the session's point and the Progress tab's first line ----------------
def test_the_days_last_cycle_makes_its_point_and_the_progress_tab_shows_the_total(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
    monkeypatch: pytest.MonkeyPatch,
    wall: Wall,
) -> None:
    sheets = isolated_settings.sheets.model_copy(update={"progress_tab_id": 111})
    settings = isolated_settings.model_copy(update={"sheets": sheets})
    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    fake_broker.held = [_position(2, "WEBO", qty=2.0, avg=120.0)]
    fake_broker.prices = {2: 128.0}

    wall.now = MON_1245  # not the day's last: no point, and the line says when it comes
    assert main_module.main() == 0
    assert fake_spreadsheet.tab("progress").lines[1].startswith("No session closed yet")
    assert fake_broker.histories_asked == []  # N5: no history but in the last cycle
    peaks = _peaks(settings)

    wall.now = MON_1615
    assert main_module.main() == 0
    # SPY's history, refused in this test: the point is made without it (t15).
    assert fake_broker.histories_asked == ["SPY"]
    assert fake_spreadsheet.tab("progress").lines[1] == (
        "Profit at the close of Mon 26 Oct 2026: 16.00 $ = realized 0.00 $ (no trade recorded "
        "yet) + held 16.00 $ · dividends, interest and fees not included"
    )
    assert ("progress_point_made", None) in [(e, s) for e, s, _ in _events(settings)]
    assert _peaks(settings) == peaks  # N6: the same price, the point moving no peak
    with StateStore(settings.paths.state_db) as s:
        assert s.conn.execute("SELECT session, held_profit FROM session_points").fetchall() == [
            ("2026-10-26", 16.0)
        ]


def test_without_its_id_the_point_is_still_made_and_the_tab_passed_over(
    isolated_settings: config.Settings,
    fake_broker: type[FakeBroker],
    fake_spreadsheet: type[FakeSpreadsheet],
    wall: Wall,
) -> None:
    # AC-19: the example names no progress_tab_id.
    fake_broker.held = [_position(2, "WEBO", avg=120.0)]
    fake_broker.prices = {2: 128.0}
    wall.now = MON_1615
    assert main_module.main() == 0
    assert "progress" not in [c.tab for c in fake_spreadsheet.written]
    assert "progress" not in _run_tabs(isolated_settings)
    with StateStore(isolated_settings.paths.state_db) as s:
        assert s.conn.execute("SELECT COUNT(*) FROM session_points").fetchone() == (1,)


def _peaks(settings: config.Settings) -> list[tuple[object, ...]]:
    with StateStore(settings.paths.state_db) as s:
        rows = s.conn.execute(
            "SELECT symbol, hwm_price, hwm_set_at, position_opened_at FROM hwm ORDER BY symbol"
        )
        return [tuple(r) for r in rows.fetchall()]



# --- market-or-stock t04: the market reading in a stop message ------------------------------------

SPY_ID = 756733  # the fund's broker id, the default (config.SPY_INSTRUMENT_ID)


def test_a_stop_message_says_whether_the_market_or_the_stock_moved(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-01, AC-08: WEBO falls 9% on a day the S&P 500 fund rises 0.3% — its own move, second line.
    chat = _chat(monkeypatch, isolated_settings)
    _hold(100.0)
    assert _cycle_at(wall, MON_0945) == 0
    _hold(91.0)
    FakeBroker.prices[SPY_ID] = 702.1
    FakeBroker.closes = {4521: 100.0, SPY_ID: 700.0}
    assert _cycle_at(wall, MON_1045) == 0
    stop = chat.texts()[-1]
    assert stop.splitlines()[1] == "Today: WEBO -9.0% · S&P 500 +0.3% → own move, not the market's"
    # The holding and the fund asked with their previous closes; the fund last, after the watches.
    asked = FakeBroker.quotes_asked[-2:]
    assert asked == [(4521, True), (SPY_ID, True)]


def test_a_stop_without_the_funds_price_goes_without_the_line_and_the_log_says_so_once(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # AC-09: the message goes in the same cycle without the line; the Log tab says why, once a day.
    chat = _chat(monkeypatch, isolated_settings)
    _hold(100.0)
    assert _cycle_at(wall, MON_0945) == 0
    _hold(91.0)
    FakeBroker.closes = {4521: 100.0}  # no price for the fund at all
    assert _cycle_at(wall, MON_1045) == 0
    assert _cycle_at(wall, MON_1145) == 0
    stop = [t for t in chat.texts() if "STOP TRIGGERED" in t]
    assert len(stop) == 1
    assert "Today:" not in stop[0]
    with StateStore(isolated_settings.paths.state_db) as s:
        told = [e for e in s.recent_events(50) if e.event == "reading_left_out"]
    assert [(e.symbol, e.detail) for e in told] == [
        ("WEBO", "WEBO: no price for the S&P 500 fund this cycle")
    ]


def test_the_funds_quote_failing_fails_nothing_else(
    isolated_settings: config.Settings, monkeypatch: pytest.MonkeyPatch, wall: Wall
) -> None:
    # N2: the fund's quote is its own; the holdings' reading stands and the cycle is whole.
    real_quote = FakeBroker.get_quote

    def fund_lost(
        self: FakeBroker, instrument_id: int, *, previous_close: bool = False
    ) -> Quote:
        if instrument_id == SPY_ID:
            raise BrokerNotReady("connection lost while reading a quote")
        return real_quote(self, instrument_id, previous_close=previous_close)

    chat = _chat(monkeypatch, isolated_settings)
    monkeypatch.setattr(FakeBroker, "get_quote", fund_lost)
    _hold(100.0)
    assert _cycle_at(wall, MON_0945) == 0
    _hold(91.0)  # a stop fires in the cycle whose fund quote fails
    FakeBroker.closes = {4521: 100.0}
    assert _cycle_at(wall, MON_1045) == 0
    assert _last_run(isolated_settings) == ("OK", None)
    assert "market_unpriced" in _log(isolated_settings)
    stop = [t for t in chat.texts() if "STOP TRIGGERED WEBO" in t]
    assert len(stop) == 1 and "Today:" not in stop[0]
