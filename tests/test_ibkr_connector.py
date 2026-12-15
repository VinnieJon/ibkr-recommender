"""Tests for the connector's lifecycle and health probe, against a fake gateway.

No test here opens a socket: ``IB`` is replaced by :class:`FakeIB`, which records what the
connector asked of it.
"""

from __future__ import annotations

import inspect
import json
import math
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import structlog
from ib_async import (
    BarData,
    CommissionReport,
    Contract,
    ContractDetails,
    Execution,
    ExecutionFilter,
    Fill,
    Option,
    Stock,
    Ticker,
)
from ib_async.objects import Position as IbPosition
from ib_async.wrapper import RequestError
from structlog.testing import capture_logs

from trading_agent.config import Settings, build_settings
from trading_agent.ibkr import (
    BrokerError,
    BrokerNotReady,
    BrokerUnreachable,
    BrokerWrongAccount,
    HistoryFailed,
    HistoryPaced,
    HistoryRefused,
    HistoryTimedOut,
    IbkrConnector,
    connector,
)


class FakeEvent:
    def __init__(self) -> None:
        self.handlers: list[Callable[..., None]] = []

    def __iadd__(self, handler: Callable[..., None]) -> FakeEvent:
        self.handlers.append(handler)
        return self

    def __isub__(self, handler: Callable[..., None]) -> FakeEvent:
        self.handlers.remove(handler)
        return self

    def emit(self, *args: object) -> None:
        for handler in list(self.handlers):
            handler(*args)


class FakeClient:
    def __init__(self) -> None:
        self.apiStart = FakeEvent()


class FakeIB:
    instances: list[FakeIB] = []
    # Raised before the API handshake (nothing answered) or after it (the start-up sync failed).
    connect_error: BaseException | None = None
    error_after_handshake = False
    probe_error: BaseException | None = None
    connected_after_connect = True
    accounts: list[str] = ["DU1000001"]
    held: list[IbPosition] = []
    # A streamed quote's ticker as the broker fills it; an id not here gets one it never fills.
    tickers: dict[int, Ticker] = {}
    quote_error: BaseException | None = None
    # The clock a quote reads (``time.monotonic``, patched), which a wait on the broker moves on —
    # by the whole timeout, unless ``on_wait`` brings a tick in first.
    now: list[float] = [1000.0]
    on_wait: Callable[[FakeIB, float], None] = staticmethod(lambda ib, timeout: None)
    market_data_error: BaseException | None = None
    # t13: what the broker answers for a listing and for each kind of history.
    details: list[ContractDetails] = []
    details_error: BaseException | None = None
    history: dict[str, list[BarData]] = {}
    history_error: dict[str, BaseException] = {}
    # Called on every request, before it is answered: how a test's clock moves.
    on_request: Callable[[str], None] = staticmethod(lambda kind: None)
    # ADR 0027: the day's fills the broker answers with, and what the request raises instead.
    executions: list[Fill] = []
    executions_error: BaseException | None = None

    def __init__(self) -> None:
        self.RequestTimeout = 0.0
        self.RaiseRequestErrors = False
        self.detail_requests: list[Contract] = []
        self.history_requests: list[dict[str, object]] = []
        self.client = FakeClient()
        # The broker's errors: (reqId, code, message, the contract asked about).
        self.errorEvent = FakeEvent()
        self.connect_kwargs: dict[str, object] = {}
        self.connected = False
        self.disconnects = 0
        self.market_data_type: int | None = None
        # Each quote asked: its contract and whether as a snapshot; then the waits and the cancels.
        self.quote_requests: list[tuple[Contract, bool]] = []
        self.waits: list[float] = []
        self.cancelled: list[int] = []
        # The library's own copy of each fill, by execution id, which a late report updates.
        self.library_fills: dict[str, Fill] = {}
        self.execution_requests: list[tuple[ExecutionFilter, float, bool]] = []
        FakeIB.instances.append(self)

    def reqMarketDataType(self, kind: int) -> None:  # noqa: N802
        if FakeIB.market_data_error is not None:
            raise FakeIB.market_data_error
        self.market_data_type = kind

    def positions(self, account: str = "") -> list[IbPosition]:
        # Deliberately unfiltered, so the connector's own AC-05 filter is what is tested.
        return list(FakeIB.held)

    def reqMktData(  # noqa: N802
        self, contract: Contract, genericTickList: str, snapshot: bool, regulatorySnapshot: bool  # noqa: N803
    ) -> Ticker:
        assert genericTickList == "" and regulatorySnapshot is False  # nothing that costs a fee
        self.quote_requests.append((contract, snapshot))
        if FakeIB.quote_error is not None:
            raise FakeIB.quote_error
        ticker = FakeIB.tickers.get(contract.conId)
        if ticker is None:
            ticker = FakeIB.tickers[contract.conId] = Ticker(contract=contract)
        return ticker

    def cancelMktData(self, contract: Contract) -> None:  # noqa: N802
        self.cancelled.append(contract.conId)

    def waitOnUpdate(self, timeout: float = 0) -> bool:  # noqa: N802
        assert timeout > 0, "a timeout of 0 waits for ever"
        self.waits.append(timeout)
        before = FakeIB.now[0]
        FakeIB.on_wait(self, timeout)
        if FakeIB.now[0] == before:  # no tick came: the whole timeout passed
            FakeIB.now[0] += timeout
        return False

    def reqContractDetails(self, contract: Contract) -> list[ContractDetails]:  # noqa: N802
        self.detail_requests.append(contract)
        FakeIB.on_request("listing")
        if FakeIB.details_error is not None:
            raise FakeIB.details_error
        return list(FakeIB.details)

    def reqHistoricalData(self, contract: Contract, **kwargs: object) -> list[BarData]:  # noqa: N802
        kind = str(kwargs["whatToShow"])
        self.history_requests.append(
            {"conId": contract.conId, "raise": self.RaiseRequestErrors, **kwargs}
        )
        FakeIB.on_request(kind)
        if kind in FakeIB.history_error:
            raise FakeIB.history_error[kind]
        return list(FakeIB.history.get(kind, []))

    def reqExecutions(self, execFilter: ExecutionFilter) -> list[Fill]:  # noqa: N802, N803
        self.execution_requests.append((execFilter, self.RequestTimeout, self.RaiseRequestErrors))
        FakeIB.on_request("executions")
        if FakeIB.executions_error is not None:
            raise FakeIB.executions_error
        for f in FakeIB.executions:
            self.library_fills.setdefault(f.execution.execId, f)
        return list(FakeIB.executions)

    def fills(self) -> list[Fill]:
        return list(self.library_fills.values())

    def connect(self, host: str, port: int, **kwargs: object) -> None:
        self.connect_kwargs = {"host": host, "port": port, **kwargs}
        if FakeIB.connect_error is not None and not FakeIB.error_after_handshake:
            raise FakeIB.connect_error
        self.client.apiStart.emit()
        if FakeIB.connect_error is not None:
            raise FakeIB.connect_error
        self.connected = FakeIB.connected_after_connect

    def managedAccounts(self) -> list[str]:  # noqa: N802
        return list(FakeIB.accounts)

    def isConnected(self) -> bool:  # noqa: N802 -- the library's name
        return self.connected

    def reqCurrentTime(self) -> datetime:  # noqa: N802
        if FakeIB.probe_error is not None:
            raise FakeIB.probe_error
        return datetime(2026, 10, 12, 14, 0, tzinfo=UTC)

    def disconnect(self) -> None:
        self.disconnects += 1
        self.connected = False


@pytest.fixture(autouse=True)
def fake_ib(monkeypatch: pytest.MonkeyPatch) -> type[FakeIB]:
    FakeIB.instances = []
    FakeIB.connect_error = None
    FakeIB.error_after_handshake = False
    FakeIB.probe_error = None
    FakeIB.connected_after_connect = True
    FakeIB.accounts = ["DU1000001"]
    FakeIB.held = []
    FakeIB.tickers = {}
    FakeIB.quote_error = None
    FakeIB.now = [1000.0]
    FakeIB.on_wait = staticmethod(lambda ib, timeout: None)
    monkeypatch.setattr(connector.time, "monotonic", lambda: FakeIB.now[0])
    FakeIB.market_data_error = None
    FakeIB.details = []
    FakeIB.details_error = None
    FakeIB.history = {}
    FakeIB.history_error = {}
    FakeIB.on_request = staticmethod(lambda kind: None)
    FakeIB.executions = []
    FakeIB.executions_error = None
    monkeypatch.setattr(connector, "IB", FakeIB)
    structlog.reset_defaults()
    return FakeIB


@pytest.fixture
def settings(valid_yaml: Path, env_file: Path) -> Settings:
    return build_settings(valid_yaml, env_file)


def test_connects_read_only_to_the_configured_account(settings: Settings) -> None:
    with IbkrConnector(settings):
        ib = FakeIB.instances[0]
        assert ib.connect_kwargs["port"] == settings.secrets.ibkr_gateway_port
        assert ib.connect_kwargs["account"] == settings.secrets.ibkr_account_id
        assert ib.connect_kwargs["readonly"] is True
        assert ib.connect_kwargs["raiseSyncErrors"] is True
        assert ib.connect_kwargs["timeout"] == settings.broker.connect_timeout_s


def test_the_probe_never_waits_forever(settings: Settings) -> None:
    with IbkrConnector(settings) as broker:
        broker.health_check()
        # The library reads 0 as "wait forever".
        assert FakeIB.instances[0].RequestTimeout == settings.broker.connect_timeout_s


def test_nothing_survives_a_cycle(settings: Settings) -> None:
    with IbkrConnector(settings) as broker:
        broker.health_check()
    with IbkrConnector(settings) as broker:
        broker.health_check()
    first, second = FakeIB.instances
    assert first is not second
    assert first.disconnects == 1 and not first.connected
    assert second.disconnects == 1 and not second.connected


def test_disconnects_when_the_cycle_fails(settings: Settings) -> None:
    with pytest.raises(ValueError), IbkrConnector(settings):
        raise ValueError("something later in the cycle")
    assert FakeIB.instances[0].disconnects == 1


@pytest.mark.parametrize(
    "error",
    [ConnectionRefusedError(61, "Connection refused"), TimeoutError(), ConnectionError("broken")],
)
def test_unreachable_gateway_fails_without_hanging(
    settings: Settings, error: BaseException
) -> None:
    FakeIB.connect_error = error
    with capture_logs() as logs, pytest.raises(BrokerUnreachable):
        with IbkrConnector(settings):
            pytest.fail("the body must not run")
    assert [e["event"] for e in logs] == ["broker_unreachable"]
    assert logs[0]["log_level"] == "error"
    assert logs[0]["error"]  # the reason is in the log, not just a type name


def test_answered_but_failed_start_up_is_not_ready_rather_than_unreachable(
    settings: Settings,
) -> None:
    # The socket opened and the handshake completed, but the positions sync got no answer — a
    # gateway that is up and not logged in. AC-09 rests on not calling this "unreachable".
    FakeIB.connect_error = ConnectionError(["positions request timed out"])
    FakeIB.error_after_handshake = True
    with capture_logs() as logs, pytest.raises(BrokerNotReady):
        with IbkrConnector(settings):
            pytest.fail("the body must not run")
    assert [(e["event"], e["reason"]) for e in logs] == [("broker_not_ready", "startup_sync_failed")]


@pytest.mark.parametrize("served", [[], ["DU7654321"], ["DU7654321", "DU0000001"]])
def test_a_gateway_not_serving_the_configured_account_is_refused(
    settings: Settings, served: list[str]
) -> None:
    FakeIB.accounts = served
    with capture_logs() as logs, pytest.raises(BrokerWrongAccount):
        with IbkrConnector(settings):
            pytest.fail("the body must not run")
    assert [e["event"] for e in logs] == ["broker_wrong_account"]
    assert logs[0]["accounts_served"] == len(served)
    assert settings.secrets.ibkr_account_id not in repr(logs)
    assert FakeIB.instances[0].disconnects == 1


def test_a_connector_cannot_be_entered_twice(settings: Settings) -> None:
    broker = IbkrConnector(settings)
    with broker, pytest.raises(RuntimeError):
        with broker:
            pass
    assert len(FakeIB.instances) == 1


def test_the_account_id_stays_out_of_the_log(settings: Settings) -> None:
    FakeIB.connect_error = ConnectionRefusedError(61, "Connection refused")
    with capture_logs() as logs, pytest.raises(BrokerUnreachable):
        with IbkrConnector(settings):
            pass
    assert settings.secrets.ibkr_account_id not in repr(logs)


def test_healthy_gateway_answers_the_probe(settings: Settings) -> None:
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        broker.health_check()
    assert [e["event"] for e in logs] == ["broker_connected"]


@pytest.mark.parametrize(
    ("probe_error", "connected", "reason"),
    [
        (TimeoutError(), True, "probe_timeout"),
        (ConnectionError("lost"), True, "connection_lost"),
        (None, False, "disconnected"),
    ],
)
def test_connected_but_not_answering_is_not_ready(
    settings: Settings, probe_error: BaseException | None, connected: bool, reason: str
) -> None:
    FakeIB.probe_error = probe_error
    FakeIB.connected_after_connect = connected
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        with pytest.raises(BrokerNotReady):
            broker.health_check()
    assert [(e["event"], e["reason"]) for e in logs] == [("broker_not_ready", reason)]


def test_operations_outside_the_context_manager_are_refused(settings: Settings) -> None:
    with pytest.raises(RuntimeError):
        IbkrConnector(settings).health_check()


def test_exactly_five_public_operations() -> None:
    # ADR 0001 in executable form, widened by ADR 0012 to the fourth read and ADR 0027 to the fifth:
    # a sixth public method — an order, a cancel, anything — fails this test before a reviewer has
    # to notice it.
    public = {
        name
        for name, member in inspect.getmembers(IbkrConnector)
        if not name.startswith("_") and callable(member)
    }
    assert public == {
        "get_positions",
        "get_quote",
        "health_check",
        "get_daily_history",
        "get_fills",
    }


def test_the_connector_calls_nothing_that_touches_orders() -> None:
    # CLAUDE.md hard constraint 1, for the library calls the five reads make: no call whose name
    # mentions an order — placing, cancelling, or even listing one — appears in the module.
    source = Path(inspect.getfile(connector)).read_text(encoding="utf-8")
    assert re.findall(r"\.\w*[Oo]rder\w*\(", source) == []


# --- t07: reading positions and quotes ----------------------------------------------------------

ACCT = "DU1000001"

# A real paper session, recorded by scripts/proofs/record_broker.py on 12 Oct 2026 (Iter 3 t11):
# three positions and one delayed ticker for each, the account id replaced by ACCT. Shapes a real
# session shows come from here; the hand-built `_held` and `_ticker` below remain only for what a
# healthy paper account cannot show — a closed or short position, an option, two listings of one
# symbol, a second account, NaN, a midpoint, live data's `lastTimestamp`, time-outs and dropped
# connections.
_SESSION_FILE = Path(__file__).parent / "fixtures" / "broker" / "broker-session.json"
_SESSION: dict[str, Any] = json.loads(_SESSION_FILE.read_text(encoding="utf-8"))

# The ticker fields that are times. The recorder writes them as ISO text and NaN as "nan";
# library objects it does not serialise (market depth, tick lists) are placeholders, never read.
_TICKER_TIMES = frozenset({"time", "lastTimestamp", "delayedLastTimestamp"})


def _from_session(name: str, value: object) -> object:
    if value == "nan":
        return math.nan
    if name in _TICKER_TIMES and isinstance(value, str):
        return datetime.fromisoformat(value)
    return value


def _recorded_positions() -> list[IbPosition]:
    held = []
    for p in _SESSION["positions"]:
        c = p["contract"]
        contract = Stock(c["symbol"], c["exchange"], c["currency"], conId=c["conId"])
        contract.primaryExchange = c["primaryExchange"]
        contract.localSymbol = c["localSymbol"]
        contract.tradingClass = c["tradingClass"]
        held.append(IbPosition(p["account"], contract, p["position"], p["avgCost"]))
    return held


_TICKER_FIELDS = (
    "marketDataType",
    "bid",
    "bidSize",
    "ask",
    "askSize",
    "last",
    "lastSize",
    "close",
    "open",
    "high",
    "low",
    "volume",
    "time",
    "lastTimestamp",
    "delayedLastTimestamp",
)


def _recorded_tickers() -> dict[int, Ticker]:
    return {
        t["conId"]: _ticker(
            t["conId"], **{n: _from_session(n, t["ticker"][n]) for n in _TICKER_FIELDS}
        )
        for t in _SESSION["tickers"]
    }


def _held(con_id: int, symbol: str, qty: float, avg: float, account: str = ACCT) -> IbPosition:
    return IbPosition(account, Stock(symbol, "SMART", "USD", conId=con_id), qty, avg)


@pytest.mark.parametrize("name", ["broker-session.json", "acceptance-check.json"])
def test_the_recording_names_no_account_but_the_fake_one(name: str) -> None:
    # The recorder replaces the configured id wherever it appears, but the gateway could name an
    # account in any field or message: the whole file is searched, not the positions alone.
    raw = (_SESSION_FILE.parent / name).read_text(encoding="utf-8")
    assert set(re.findall(r"\b[DF]?U[A-Z]?\d{5,}\b", raw)) <= {ACCT}


def test_asks_for_delayed_data_on_connect(settings: Settings) -> None:
    with IbkrConnector(settings):
        assert FakeIB.instances[0].market_data_type == 3


def test_positions_carry_the_brokers_identity_quantity_and_cost(settings: Settings) -> None:
    # As recorded: each contract carries its listing exchange (NYSE, NASDAQ), not SMART, and an
    # empty primaryExchange. The connector reads neither: the conId is the identity.
    FakeIB.held = _recorded_positions()
    with IbkrConnector(settings) as broker:
        positions = broker.get_positions()
    assert [(p.instrument_id, p.symbol, p.quantity, p.average_cost) for p in positions] == [
        (6223250, "TSM", 23.0, 452.03348125),
        (265598, "AAPL", 10.0, 338.400003),
        (1000047, "NUKO", 10.0, 228.370003),
    ]
    assert {p.account_id for p in positions} == {ACCT}


def test_only_the_configured_account_is_read(settings: Settings) -> None:
    # AC-05: credentials that reach two accounts still yield only the configured one. The paper
    # user serves one account, so the second is hand-built.
    FakeIB.held = [*_recorded_positions(), _held(265598, "AAPL", 7.0, 90.0, "DU7654321")]
    with IbkrConnector(settings) as broker:
        assert [(p.symbol, p.quantity) for p in broker.get_positions()] == [
            ("TSM", 23.0),
            ("AAPL", 10.0),
            ("NUKO", 10.0),
        ]


def test_a_position_closed_today_is_not_held(settings: Settings) -> None:
    FakeIB.held = [_held(4521, "WEBO", 0.0, 96.5), _held(8314, "RUNE", 2.0, 150.0)]
    with IbkrConnector(settings) as broker:
        assert [p.symbol for p in broker.get_positions()] == ["RUNE"]


def test_an_empty_account_is_an_empty_list(settings: Settings) -> None:
    with IbkrConnector(settings) as broker:
        assert broker.get_positions() == []


def _ticker(con_id: int, **fields: object) -> Ticker:
    # Ticker resets its prices in __post_init__ and the library fills them in afterwards, so a
    # fixture has to do the same rather than pass them to the constructor.
    ticker = Ticker(contract=Contract(conId=con_id))
    for name, value in fields.items():
        setattr(ticker, name, value)
    return ticker


def test_a_quote_is_asked_for_by_id_never_by_name(settings: Settings) -> None:
    FakeIB.tickers = _recorded_tickers()
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(6223250)
    fake = FakeIB.instances[0]
    contract, snapshot = fake.quote_requests[0]
    assert contract.conId == 6223250
    assert contract.symbol == ""  # nothing to resolve by name
    # Streamed, not a snapshot, and cancelled once the price is in: nothing left open.
    assert snapshot is False
    assert fake.cancelled == [6223250]
    assert quote.price == 451.3


def test_the_brokers_time_for_the_last_trade_is_kept(settings: Settings) -> None:
    # Live data's shape — lastTimestamp — which the recorded delayed session does not show.
    traded = datetime(2026, 10, 12, 14, 45, tzinfo=UTC)
    FakeIB.tickers = {4521: _ticker(4521, last=97.25, lastTimestamp=traded)}
    with IbkrConnector(settings) as broker:
        assert broker.get_quote(4521).as_of == traded


def test_a_midpoint_has_no_broker_time(settings: Settings) -> None:
    # last outside bid/ask: the price is the midpoint, and lastTimestamp is not its time.
    traded = datetime(2026, 10, 12, 14, 45, tzinfo=UTC)
    FakeIB.tickers = {
        4521: _ticker(
            4521, bid=99.0, bidSize=100, ask=101.0, askSize=100, last=90.0, lastTimestamp=traded
        )
    }
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521)
    assert (quote.price, quote.as_of) == (100.0, None)


def test_a_placeholder_price_is_reported_not_judged(settings: Settings) -> None:
    # Judging -1 is the peak gate's job (AC-11), not the connector's.
    FakeIB.tickers = {4521: _ticker(4521, last=-1.0)}
    with IbkrConnector(settings) as broker:
        assert broker.get_quote(4521).price == -1.0
    # A price with no time of its own waits a moment for one, and no longer.
    assert FakeIB.instances[0].waits == [connector.QUOTE_STAMP_WAIT_S]


@pytest.mark.parametrize("tickers", [{}, {4521: Ticker(contract=Contract(conId=4521))}])
def test_no_price_is_an_answer_not_an_error(
    settings: Settings, tickers: dict[int, Ticker]
) -> None:
    FakeIB.tickers = tickers
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521)
    assert (quote.price, quote.as_of) == (None, None)
    assert [(e["event"], e["reason"]) for e in logs] == [("quote_unavailable", "no_price")]
    # It waited the time a quote may take, then gave the line up.
    fake = FakeIB.instances[0]
    assert sum(fake.waits) == connector.QUOTE_TIMEOUT_S
    assert fake.cancelled == [4521]


def test_a_price_that_comes_after_a_moment_is_taken(settings: Settings) -> None:
    traded = datetime(2026, 12, 8, 15, 24, 9, tzinfo=UTC)

    def ticks(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.7
        ticker = FakeIB.tickers[4521]
        ticker.last, ticker.delayedLastTimestamp = 112.93, traded

    FakeIB.on_wait = staticmethod(ticks)
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521)
    assert (quote.price, quote.as_of) == (112.93, traded)
    assert logs == []
    assert FakeIB.instances[0].waits == [connector.QUOTE_TIMEOUT_S]
    assert FakeIB.instances[0].cancelled == [4521]


def test_a_price_whose_time_follows_it_keeps_the_time(settings: Settings) -> None:
    traded = datetime(2026, 12, 8, 15, 24, 9, tzinfo=UTC)
    FakeIB.tickers = {4521: _ticker(4521, last=112.93)}

    def stamp(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.1
        FakeIB.tickers[4521].delayedLastTimestamp = traded

    FakeIB.on_wait = staticmethod(stamp)
    with IbkrConnector(settings) as broker:
        assert broker.get_quote(4521).as_of == traded


def test_a_connection_lost_while_quoting_fails_the_cycle(settings: Settings) -> None:
    FakeIB.quote_error = ConnectionError("Not connected")
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        with pytest.raises(BrokerNotReady):
            broker.get_quote(4521)
    assert [e["event"] for e in logs] == ["broker_not_ready"]


# --- from the review of PR #17 ------------------------------------------------------------------


def test_the_delayed_trade_time_is_kept(settings: Settings) -> None:
    # As recorded: with delayed data (marketDataType 3) the library files the trade time under
    # delayedLastTimestamp (tick 88) and leaves lastTimestamp unset. Each such quote also raised
    # warning 10167, "Requested market data is not subscribed. Displaying delayed market data." —
    # a notice on the error channel, not a failure: the price came with it, and the connector
    # does not listen on that channel at all.
    FakeIB.held = _recorded_positions()
    FakeIB.tickers = _recorded_tickers()
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        held = broker.get_positions()
        quotes = {p.symbol: broker.get_quote(p.instrument_id) for p in held}
    assert {s: (q.price, q.as_of) for s, q in quotes.items()} == {
        "TSM": (451.3, datetime(2026, 10, 12, 13, 59, 45, tzinfo=UTC)),
        "AAPL": (341.05, datetime(2026, 10, 12, 13, 59, 49, tzinfo=UTC)),
        "NUKO": (227.04, datetime(2026, 10, 12, 13, 59, 49, tzinfo=UTC)),
    }
    assert logs == []


def test_a_dropped_connection_is_not_an_empty_account(settings: Settings) -> None:
    # On a disconnect the library empties its position cache; [] would read as "sold everything".
    FakeIB.held = [_held(4521, "WEBO", 1.0, 96.5)]
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        FakeIB.instances[0].connected = False
        with pytest.raises(BrokerNotReady):
            broker.get_positions()
    assert [e["event"] for e in logs] == ["broker_not_ready"]


def test_only_stocks_are_passed_on(settings: Settings) -> None:
    # A WEBO call is also "WEBO": passed on, it would share the stock's peak.
    option = IbPosition(ACCT, Option("WEBO", "20261218", 100.0, "C", "SMART", conId=9001), 1.0, 350.0)
    FakeIB.held = [_held(4521, "WEBO", 1.0, 96.5), option]
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert [p.instrument_id for p in broker.get_positions()] == [4521]
    assert [(e["event"], e["symbol"], e["sec_type"], e["reason"]) for e in logs] == [
        ("position_skipped", "WEBO", "OPT", "not_a_stock")
    ]


def test_a_position_without_a_usable_cost_is_skipped_not_raised(settings: Settings) -> None:
    FakeIB.held = [_held(4521, "WEBO", 1.0, float("nan")), _held(8314, "RUNE", 2.0, 150.0)]
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert [p.symbol for p in broker.get_positions()] == ["RUNE"]
    assert [(e["event"], e["reason"]) for e in logs] == [("position_skipped", "not_a_number")]


def test_quote_unavailable_names_the_holding(settings: Settings) -> None:
    FakeIB.held = [_held(4521, "WEBO", 1.0, 96.5)]
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        broker.get_positions()
        broker.get_quote(4521)
    assert [(e["event"], e["symbol"]) for e in logs] == [("quote_unavailable", "WEBO")]


def test_the_read_budget_covers_the_whole_portfolio(settings: Settings) -> None:
    traded = datetime(2026, 12, 8, 15, 24, 9, tzinfo=UTC)
    FakeIB.tickers = {
        n: _ticker(n, last=10.0 * n, delayedLastTimestamp=traded) for n in (1, 2, 3, 4)
    }
    budget = settings.broker.read_timeout_s
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        broker.get_quote(1)
        FakeIB.now[0] += budget - 5  # the first quotes used most of the budget
        assert broker.get_quote(2).price == 20.0
        FakeIB.tickers[3] = Ticker(contract=Contract(conId=3))  # one that never comes
        assert broker.get_quote(3).price is None
        assert broker.get_quote(4).price is None  # and now the budget is gone
    fake = FakeIB.instances[0]
    # The silent one waited what was left of the budget, not its own 15 s; no fourth request.
    assert fake.waits == [5.0]
    assert [c.conId for c, _ in fake.quote_requests] == [1, 2, 3]
    # Cut short by the budget, not silent for its own 15 s: the Log says which.
    assert [(e["event"], e["reason"]) for e in logs] == [
        ("quote_unavailable", "read_budget_exhausted"),
        ("quote_unavailable", "read_budget_exhausted"),
    ]


def test_one_silent_quote_leaves_the_rest_of_the_budget_to_the_others(settings: Settings) -> None:
    # 7 Dec 2026, the live gateway: each snapshot took 12 s, five holdings spent the 60 s budget,
    # and AOX, the last, and RUNE's watch after it went unpriced every cycle. A quote that never
    # comes now costs its own 15 s at most, and the next is still asked.
    traded = datetime(2026, 12, 8, 15, 24, 9, tzinfo=UTC)
    FakeIB.tickers = {2: _ticker(2, last=197.16, delayedLastTimestamp=traded)}
    budget = settings.broker.read_timeout_s
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert broker.get_quote(1).price is None
        assert broker.get_quote(2).price == 197.16
    assert sum(FakeIB.instances[0].waits) == connector.QUOTE_TIMEOUT_S < budget / 2
    assert [(e["event"], e["reason"]) for e in logs] == [("quote_unavailable", "no_price")]


def test_a_connection_lost_while_waiting_for_a_quote_fails_the_cycle(settings: Settings) -> None:
    # A stream has no request for the library to fail on a disconnect: it resets, and the wait
    # would end as a missing price. The cycle must fail instead (AC-09).
    def drop(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.5
        ib.connected = False

    FakeIB.on_wait = staticmethod(drop)
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        with pytest.raises(BrokerNotReady):
            broker.get_quote(4521)
    assert [e["event"] for e in logs] == ["broker_not_ready"]
    assert FakeIB.instances[0].waits == [connector.QUOTE_TIMEOUT_S]


@pytest.mark.parametrize(
    "code, message",
    [
        (200, "No security definition has been found for the request"),
        (354, "Requested market data is not subscribed."),
        (10197, "No market data during competing live session"),
    ],
)
def test_a_refused_quote_ends_at_once(settings: Settings, code: int, message: str) -> None:
    def refuse(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.3
        contract, _ = ib.quote_requests[-1]
        ib.errorEvent.emit(7, 10167, "Displaying delayed market data.", contract)  # a notice
        ib.errorEvent.emit(8, code, message, Contract(conId=4521))  # another line's
        ib.errorEvent.emit(7, code, message, contract)

    FakeIB.on_wait = staticmethod(refuse)
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert broker.get_quote(4521).price is None
    fake = FakeIB.instances[0]
    assert fake.waits == [connector.QUOTE_TIMEOUT_S]  # one wait, ended by the refusal
    assert FakeIB.now[0] == 1000.3
    assert fake.cancelled == [4521]
    assert fake.errorEvent.handlers == []  # stopped listening
    assert [(e["event"], e["reason"], e["detail"]) for e in logs] == [
        ("quote_unavailable", "refused", f"{code}: {message}")
    ]


def test_a_notice_is_no_refusal(settings: Settings) -> None:
    traded = datetime(2026, 12, 8, 15, 24, 9, tzinfo=UTC)

    def notice_then_price(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.4
        contract, _ = ib.quote_requests[-1]
        for code in (10167, 10090, 2104):
            ib.errorEvent.emit(7, code, "a notice", contract)
        FakeIB.tickers[4521].last, FakeIB.tickers[4521].delayedLastTimestamp = 112.93, traded

    FakeIB.on_wait = staticmethod(notice_then_price)
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert broker.get_quote(4521).price == 112.93
    assert logs == []


def test_a_bid_and_ask_before_the_trade_wait_for_the_trade(settings: Settings) -> None:
    # Where delayed bid and ask are sent, they may come first; their midpoint is no trade.
    traded = datetime(2026, 12, 8, 15, 24, 9, tzinfo=UTC)
    FakeIB.tickers = {4521: _ticker(4521, bid=99.0, bidSize=100, ask=101.0, askSize=100)}

    def trade(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 1.2
        FakeIB.tickers[4521].last, FakeIB.tickers[4521].delayedLastTimestamp = 100.5, traded

    FakeIB.on_wait = staticmethod(trade)
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521)
    assert (quote.price, quote.as_of) == (100.5, traded)


def test_a_bid_and_ask_with_no_trade_give_their_midpoint_at_the_end(settings: Settings) -> None:
    FakeIB.tickers = {4521: _ticker(4521, bid=99.0, bidSize=100, ask=101.0, askSize=100)}
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521)
    assert (quote.price, quote.as_of) == (100.0, None)
    assert sum(FakeIB.instances[0].waits) == connector.QUOTE_TIMEOUT_S


def test_a_connection_lost_right_after_connecting_is_not_ready(settings: Settings) -> None:
    FakeIB.market_data_error = ConnectionError("Not connected")
    with capture_logs() as logs, pytest.raises(BrokerNotReady):
        with IbkrConnector(settings):
            pytest.fail("the body must not run")
    assert [e["event"] for e in logs] == ["broker_not_ready"]
    assert FakeIB.instances[0].disconnects == 1


# --- from the review of PR #20 ------------------------------------------------------------------


def test_a_short_position_is_skipped(settings: Settings) -> None:
    FakeIB.held = [_held(4521, "WEBO", -10.0, 96.5), _held(8314, "RUNE", 2.0, 150.0)]
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert [p.symbol for p in broker.get_positions()] == ["RUNE"]
    assert [(e["symbol"], e["reason"]) for e in logs] == [("WEBO", "short")]


def test_one_symbol_on_two_listings_is_skipped_rather_than_mixed(settings: Settings) -> None:
    shop_cad = IbPosition(ACCT, Stock("SHOP", "TSE", "CAD", conId=777), 3.0, 140.0)
    FakeIB.held = [_held(666, "SHOP", 2.0, 100.0), shop_cad, _held(8314, "RUNE", 2.0, 150.0)]
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        assert [p.symbol for p in broker.get_positions()] == ["RUNE"]
    assert [(e["symbol"], e["reason"]) for e in logs] == [
        ("SHOP", "listed_twice"),
        ("SHOP", "listed_twice"),
    ]


# --- Iter 4 t13: the fourth read, daily history -------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures" / "broker_history"
# The day t01 recorded them: its 11 years end at Friday 2026-10-09.
RECORDED = datetime(2026, 10, 12, 9, 0, tzinfo=UTC)
SINCE = date(2015, 12, 1)


def _recorded(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return loaded


def _bars(symbol: str, kind: str) -> list[BarData]:
    return [
        BarData(
            date=date.fromisoformat(b["date"]),
            open=b["open"],
            high=b["high"],
            low=b["low"],
            close=b["close"],
            volume=b["volume"],
            average=b["average"],
            barCount=b["barCount"],
        )
        for b in _recorded(f"{symbol}-{kind}.json")["bars"]
    ]


def _listing(con_id: int, currency: str = "USD", exchange: str = "NASDAQ") -> ContractDetails:
    return ContractDetails(
        contract=Stock("NUKO", "SMART", currency, conId=con_id, primaryExchange=exchange)
    )


def _details(symbol: str) -> list[ContractDetails]:
    return [
        ContractDetails(
            contract=Stock(
                symbol, "SMART", "USD", conId=d["conId"], primaryExchange=d["primaryExchange"]
            ),
            longName=d["longName"],
        )
        for d in _recorded(f"{symbol}-contract-details.json")["details"]
    ]


def _serve(symbol: str) -> None:
    FakeIB.details = _details(symbol)
    FakeIB.history = {kind: _bars(symbol, kind) for kind in ("ADJUSTED_LAST", "TRADES")}


class FakeTime:
    """A clock that each request moves forward, and a sleep that moves it too."""

    def __init__(self, per_request: float = 0.3) -> None:
        self.now = 5000.0
        self.per_request = per_request
        self.sleeps: list[float] = []
        self.requests: list[tuple[str, float]] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 6))
        self.now += seconds

    def on_request(self, kind: str) -> None:
        self.requests.append((kind, self.now))
        self.now += self.per_request


def _connector(settings: Settings, fake: FakeTime | None = None) -> IbkrConnector:
    fake = fake or FakeTime()
    FakeIB.on_request = staticmethod(fake.on_request)
    return IbkrConnector(settings, clock=fake.clock, sleep=fake.sleep, now=lambda: RECORDED)


def test_history_parses_the_recorded_answers(settings: Settings) -> None:
    # t01's NUKO, both kinds: TRADES restated for splits, ADJUSTED_LAST for dividends too.
    _serve("NUKO")
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert history.instrument_id == 1000047
    assert (history.symbol, history.primary_exchange) == ("NUKO", "NASDAQ")
    assert history.fetched_at == RECORDED
    assert len(history.bars) == 23
    assert history.bars[0].session == date(2015, 10, 13)
    assert history.bars[-1].session == date(2026, 10, 9)
    before_split = {b.session: b for b in history.bars}[date(2024, 6, 7)]
    # As traded that day: 1,208.88 — never offered as such (t01).
    assert before_split.split_close == 120.888
    assert before_split.adj_close == 120.5443
    assert (before_split.split_low, before_split.split_high) == (118.022, 121.692)
    assert [(e["event"], e["sessions"], e["without_split"]) for e in logs] == [
        ("history_read", 23, 0)
    ]


def test_history_is_asked_for_as_t01_found_it_works(settings: Settings) -> None:
    _serve("SPY")
    with _connector(settings) as broker:
        broker.get_daily_history("SPY", "ARCA", SINCE)
        ib = FakeIB.instances[0]
    (asked,) = ib.detail_requests
    assert (asked.symbol, asked.currency, asked.primaryExchange) == ("SPY", "USD", "ARCA")
    assert [r["whatToShow"] for r in ib.history_requests] == ["ADJUSTED_LAST", "TRADES"]
    con_id = _recorded("SPY-contract-details.json")["details"][0]["conId"]
    for request in ib.history_requests:
        assert request["conId"] == con_id
        assert request["endDateTime"] == ""
        # 2015-12-01 is 3,968 days before the recording: 11 whole years reach past it.
        assert request["durationStr"] == "11 Y"
        assert request["barSizeSetting"] == "1 day"
        assert request["useRTH"] is True
        assert request["timeout"] == settings.broker.read_timeout_s
        assert request["raise"] is True  # a refusal raises rather than reading as no bars
    # Restored for the three hourly reads, which rely on the library's default.
    assert ib.RaiseRequestErrors is False


@pytest.mark.parametrize(
    ("ticker", "asked_as"),
    [
        pytest.param("BRK-B", "BRK B", id="a class"),
        pytest.param("BF-A", "BF A", id="another class"),
        pytest.param("X2-A", "X2 A", id="a digit in the root"),
        pytest.param("CDR-PB", "CDR-PB", id="a preferred, as spelled"),
        pytest.param("TRTN-P", "TRTN-P", id="a one-letter preferred, as spelled"),
        pytest.param("XYZ-U", "XYZ-U", id="a unit, as spelled"),
        pytest.param("XYZ-W", "XYZ-W", id="a warrant, as spelled"),
        pytest.param("NUKO", "NUKO", id="no class"),
        pytest.param("BRK.B", "BRK.B", id="a dot, as spelled"),
    ],
)
def test_a_share_class_is_asked_for_as_the_broker_spells_it(
    settings: Settings, ticker: str, asked_as: str
) -> None:
    # The SEC spells a class with a dash, the broker with a space (Candidates t20).
    FakeIB.details = [_listing(1, exchange="NYSE")]
    FakeIB.history = {kind: _bars("NUKO", kind) for kind in ("ADJUSTED_LAST", "TRADES")}
    with _connector(settings) as broker:
        history = broker.get_daily_history(ticker, "NYSE", SINCE)
        ib = FakeIB.instances[0]
    (asked,) = ib.detail_requests
    assert (asked.symbol, asked.primaryExchange) == (asked_as, "NYSE")
    # Answered under the ticker it was asked for by, which is what the callers key on.
    assert history.symbol == ticker


def test_a_refused_listing_names_the_symbol_the_broker_was_sent(settings: Settings) -> None:
    # `BRK-B` refused: the line says `BRK B` was asked, so a wrong spelling shows in the log (t20).
    FakeIB.details = []
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryRefused):
            broker.get_daily_history("BRK-B", "NYSE", SINCE)
    assert [(e["event"], e["symbol"], e["asked"]) for e in logs] == [
        ("history_refused", "BRK-B", "BRK B")
    ]


def test_a_failed_listing_names_the_symbol_the_broker_was_sent(settings: Settings) -> None:
    FakeIB.details_error = RequestError(7, 100, "Max rate of messages per second has been exceeded")
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryFailed):
            broker.get_daily_history("BF-B", "NYSE", SINCE)
    assert [(e["event"], e["request"], e["asked"]) for e in logs] == [
        ("history_failed", "listing", "BF B")
    ]


@pytest.mark.parametrize(
    ("served", "error", "reason"),
    [
        pytest.param([], None, "no_listing", id="nothing"),
        pytest.param(
            [], RequestError(7, 200, "No security definition has been found"), "no_listing",
            id="code 200",
        ),
        pytest.param([_listing(1, currency="CAD")], None, "no_listing", id="not in dollars"),
        pytest.param([_listing(1, exchange="BATS")], None, "no_listing", id="another exchange"),
        pytest.param([_listing(1), _listing(2)], None, "several_listings", id="two"),
    ],
)
def test_no_listing_and_several_listings_are_each_a_refusal(
    settings: Settings,
    served: list[ContractDetails],
    error: BaseException | None,
    reason: str,
) -> None:
    FakeIB.details = served
    FakeIB.details_error = error
    FakeIB.history = {kind: _bars("NUKO", kind) for kind in ("ADJUSTED_LAST", "TRADES")}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryRefused) as refused:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        ib = FakeIB.instances[0]
    assert refused.value.reason == reason
    # A refusal for one stock is not the broker failing: the collection goes on with the next.
    assert not isinstance(refused.value, BrokerError)
    assert ib.history_requests == []  # no history asked for a listing it could not pin down
    assert [(e["event"], e["reason"]) for e in logs] == [("history_refused", reason)]
    assert ib.RaiseRequestErrors is False


def test_any_other_error_for_the_listing_fails_the_broker(settings: Settings) -> None:
    # Not about the stock, so not a refusal of it: refusing stock after stock would hide it.
    FakeIB.details_error = RequestError(7, 100, "Max rate of messages per second has been exceeded")
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryFailed):
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert [(e["event"], e["reason"], e["request"], e["code"]) for e in logs] == [
        ("history_failed", "broker_error", "listing", 100)
    ]


def test_requests_stay_within_the_brokers_pace(settings: Settings) -> None:
    # One request at a time, a second after the broker's previous answer, across instruments.
    fake = FakeTime(per_request=0.3)
    with _connector(settings, fake) as broker:
        _serve("SPY")
        broker.get_daily_history("SPY", "ARCA", SINCE)
        fake.now += 0.4  # the caller's own work between two instruments counts towards the pause
        _serve("IWM")
        broker.get_daily_history("IWM", "ARCA", SINCE)
    starts = [at for _, at in fake.requests]
    assert len(starts) == 6
    answers = [at + fake.per_request for at in starts[:-1]]
    gaps = [start - answer for answer, start in zip(answers, starts[1:], strict=True)]
    assert all(gap >= connector.HISTORY_PAUSE_S - 1e-9 for gap in gaps)
    # The first request of a connection waits for nothing; each later one a second from the
    # broker's last answer, less what has passed since.
    assert fake.sleeps == [1.0, 1.0, 0.6, 1.0, 1.0]


def test_the_pause_runs_from_the_answer_not_the_request(settings: Settings) -> None:
    # A slow answer earns no credit: the next request still waits the full second after it.
    fake = FakeTime(per_request=2.5)
    _serve("SPY")
    with _connector(settings, fake) as broker:
        broker.get_daily_history("SPY", "ARCA", SINCE)
    assert fake.sleeps == [1.0, 1.0]


PACING = (
    "Historical Market Data Service error message:"
    "API historical data query cancelled: pacing violation"
)
NO_DATA = (
    "Historical Market Data Service error message:"
    "HMDS query returned no data: NUKO@NASDAQ Trades"
)
# As the live gateway gave it for OPNW on 2026-12-06, one stock among hundreds read that night.
UNKNOWN_CONTRACT = "Historical Market Data Service error message:Unknown contract"
# As the host's gateway gave it for MODD on 2026-10-17, one stock among thousands (t23).
NO_PERMISSION = (
    "Historical Market Data Service error message:No market data permissions for AMEX, ARCA, "
    "BATS, BEX, BYX, CHX, DRCTEDGE, EDGEA, IEX, ISLAND, LTSE, MEMX, NYSE, NYSENAT, PEARL, PSX, "
    "T24X, TXSE STK"
)


def test_a_refusal_for_pace_is_a_typed_failure_with_no_retry(settings: Settings) -> None:
    _serve("NUKO")
    FakeIB.history_error = {"ADJUSTED_LAST": RequestError(9, 162, PACING)}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryPaced):
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        ib = FakeIB.instances[0]
    assert len(ib.history_requests) == 1  # asked once, never again in a loop
    assert [(e["event"], e["reason"]) for e in logs] == [("history_failed", "paced")]
    assert logs[0]["log_level"] == "error"
    assert ib.RaiseRequestErrors is False


def test_no_adjusted_data_refuses_the_stock_not_the_broker(settings: Settings) -> None:
    _serve("NUKO")
    FakeIB.history_error = {"ADJUSTED_LAST": RequestError(9, 162, NO_DATA)}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryRefused) as refused:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        ib = FakeIB.instances[0]
    assert refused.value.reason == "no_history"
    assert not isinstance(refused.value, BrokerError)
    assert len(ib.history_requests) == 1  # nothing to pair TRADES with
    assert [(e["event"], e["reason"]) for e in logs] == [("history_refused", "no_history")]


def test_an_unknown_contract_for_adjusted_data_refuses_the_stock_not_the_broker(
    settings: Settings,
) -> None:
    # The listing was found, but the history service does not know it: that stock's, so the
    # collection reads the rest and the free source may price it (OPNW, 6 Dec 2026).
    _serve("NUKO")
    FakeIB.history_error = {"ADJUSTED_LAST": RequestError(9, 162, UNKNOWN_CONTRACT)}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryRefused) as refused:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        ib = FakeIB.instances[0]
    assert refused.value.reason == "unknown_contract"
    assert not isinstance(refused.value, BrokerError)
    assert isinstance(refused.value.__cause__, RequestError)
    assert refused.value.instrument_id is not None  # the listing's id, for a quote
    assert len(ib.history_requests) == 1
    assert [(e["event"], e["reason"], e["request"], e["detail"]) for e in logs] == [
        ("history_refused", "unknown_contract", "ADJUSTED_LAST", UNKNOWN_CONTRACT)
    ]


def test_an_unknown_contract_for_split_restated_data_refuses_the_stock_too(
    settings: Settings,
) -> None:
    # Known for one request, unknown for the next: not a gap to keep quiet about — the stock is
    # refused, with the request it came on.
    _serve("NUKO")
    FakeIB.history_error = {"TRADES": RequestError(9, 162, UNKNOWN_CONTRACT)}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryRefused) as refused:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert refused.value.reason == "unknown_contract"
    assert [(e["event"], e["reason"], e["request"]) for e in logs] == [
        ("history_refused", "unknown_contract", "TRADES")
    ]


def test_no_permission_for_a_stocks_market_data_refuses_the_stock_not_the_broker(
    settings: Settings,
) -> None:
    _serve("NUKO")
    FakeIB.history_error = {"ADJUSTED_LAST": RequestError(9, 162, NO_PERMISSION)}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryRefused) as refused:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        ib = FakeIB.instances[0]
    assert refused.value.reason == "no_permission"
    assert not isinstance(refused.value, BrokerError)
    assert [(e["event"], e["reason"], e["request"]) for e in logs] == [
        ("history_refused", "no_permission", "ADJUSTED_LAST")
    ]
    assert ib.RaiseRequestErrors is False


def test_no_permission_for_split_restated_data_keeps_the_adjusted_history(
    settings: Settings,
) -> None:
    # As the broker's "no data" for TRADES: outcomes need only the adjusted prices.
    _serve("NUKO")
    FakeIB.history_error = {"TRADES": RequestError(9, 162, NO_PERMISSION)}
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert len(history.bars) == 23
    assert all(b.split_close is None and b.adj_close > 0 for b in history.bars)
    assert [e["event"] for e in logs] == ["history_read"]


def test_no_split_restated_data_keeps_the_adjusted_history(settings: Settings) -> None:
    # Outcomes need only the adjusted prices; without TRADES the bars just lack split prices.
    _serve("NUKO")
    FakeIB.history_error = {"TRADES": RequestError(9, 162, NO_DATA)}
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert len(history.bars) == 23
    assert all(b.split_close is None and b.adj_close > 0 for b in history.bars)
    assert [(e["event"], e["without_split"]) for e in logs] == [("history_read", 23)]


@pytest.mark.parametrize(
    "error",
    [
        RequestError(9, 162, "Historical Market Data Service error message:HMDS server broken"),
        RequestError(9, 162, "Historical Market Data Service error message:No permissions"),
        RequestError(9, 100, "Max rate of messages per second has been exceeded"),
    ],
    ids=["farm down", "a permission not for market data", "message rate"],
)
@pytest.mark.parametrize("kind", ["ADJUSTED_LAST", "TRADES"])
def test_any_other_history_error_fails_the_broker(
    settings: Settings, error: RequestError, kind: str
) -> None:
    _serve("NUKO")
    FakeIB.history_error = {kind: error}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryFailed) as failed:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        ib = FakeIB.instances[0]
    assert not isinstance(failed.value, HistoryPaced)
    assert [(e["event"], e["reason"], e["request"]) for e in logs] == [
        ("history_failed", "broker_error", kind)
    ]
    assert ib.RaiseRequestErrors is False


def test_a_timed_out_empty_answer_is_a_failure_not_no_history(settings: Settings) -> None:
    # The library cancels a timed-out request and returns an empty list, without an error.
    fake = FakeTime(per_request=0.3)
    _serve("NUKO")
    FakeIB.history = {"ADJUSTED_LAST": []}

    def slow(kind: str) -> None:
        fake.on_request(kind)
        if kind == "ADJUSTED_LAST":
            fake.now += settings.broker.read_timeout_s

    with capture_logs() as logs, _connector(settings, fake) as broker:
        FakeIB.on_request = staticmethod(slow)
        with pytest.raises(HistoryTimedOut) as failed:
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    # Fails the broker for the collection, as a refusal for pace does.
    assert isinstance(failed.value, BrokerError)
    assert [(e["event"], e["reason"], e["request"]) for e in logs] == [
        ("history_failed", "timed_out", "ADJUSTED_LAST")
    ]
    # The listing was found: its id goes with the failure, for the post-sale watch's quote.
    assert failed.value.instrument_id is not None


@pytest.mark.parametrize("kind", ["ADJUSTED_LAST", "TRADES"])
def test_an_empty_answer_is_a_time_out_whatever_the_clock_says(
    settings: Settings, kind: str
) -> None:
    # The broker says "no data" as an error; an empty list is only ever the library's, after it
    # cancelled the request. Judging it by elapsed time could put it either side of the time-out.
    _serve("NUKO")
    FakeIB.history[kind] = []
    with capture_logs() as logs, _connector(settings, FakeTime(per_request=0.3)) as broker:
        with pytest.raises(HistoryTimedOut):
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert [(e["event"], e["reason"], e["request"]) for e in logs] == [
        ("history_failed", "timed_out", kind)
    ]


def test_a_listing_that_times_out_is_a_failure(settings: Settings) -> None:
    FakeIB.details_error = TimeoutError()
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(HistoryTimedOut):
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
        # The library's timeout bounds the listing; 0 would mean "wait forever".
        assert FakeIB.instances[0].RequestTimeout == settings.broker.read_timeout_s
    assert [(e["event"], e["request"], e["asked"]) for e in logs] == [
        ("history_failed", "listing", "NUKO")
    ]


@pytest.mark.parametrize("where", ["listing", "ADJUSTED_LAST", "TRADES"])
def test_a_connection_lost_while_reading_history_is_not_ready(
    settings: Settings, where: str
) -> None:
    _serve("NUKO")
    if where == "listing":
        FakeIB.details_error = ConnectionError("Not connected")
    else:
        FakeIB.history_error = {where: ConnectionError("Not connected")}
    with capture_logs() as logs, _connector(settings) as broker:
        with pytest.raises(BrokerNotReady):
            broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert [(e["event"], e["reason"]) for e in logs] == [("broker_not_ready", "connection_lost")]


def test_bars_that_are_no_price_are_left_out_and_counted(settings: Settings) -> None:
    day = [date(2026, 10, 7), date(2026, 10, 8), date(2026, 10, 9)]
    FakeIB.details = _details("NUKO")
    FakeIB.history = {
        "ADJUSTED_LAST": [
            BarData(date=day[0], open=230.0, high=232.0, low=228.0, close=231.0),
            BarData(date=day[1], open=-1.0, high=-1.0, low=-1.0, close=-1.0),  # no price
            BarData(date=day[2], open=233.0, high=234.0, low=229.0, close=229.28),
            BarData(date=day[2], open=1.0, high=1.0, low=1.0, close=1.0),  # repeated
        ],
        "TRADES": [
            BarData(date=day[0], open=230.0, high=232.0, low=-1.0, close=231.0),
            BarData(date=day[1], open=231.0, high=233.0, low=230.0, close=232.0),
            # day[2] has no split-restated bar; a session with no adjusted one is left out
            BarData(date=date(2026, 10, 12), open=1.0, high=1.0, low=1.0, close=1.0),
        ],
    }
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert [b.session for b in history.bars] == [day[0], day[2]]
    first, last = history.bars
    assert (first.split_low, first.split_close) == (None, 231.0)
    assert last.split_close is None
    assert last.adj_close == 229.28
    (read,) = logs
    counts = (read["without_split"], read["split_only"], read["unusable"], read["duplicates"])
    assert counts == (1, 2, 1, 1)


def test_no_usable_adjusted_bar_is_no_history(settings: Settings) -> None:
    FakeIB.details = _details("NUKO")
    FakeIB.history = {"ADJUSTED_LAST": [BarData(date=date(2026, 10, 9), open=0.0, close=0.0)]}
    FakeIB.history_error = {"TRADES": RequestError(9, 162, NO_DATA)}
    with _connector(settings) as broker, pytest.raises(HistoryRefused) as refused:
        broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert refused.value.reason == "no_history"


def test_history_since_a_future_day_is_refused(settings: Settings) -> None:
    with _connector(settings) as broker, pytest.raises(ValueError, match="future"):
        broker.get_daily_history("NUKO", "NASDAQ", date(2026, 10, 13))
    assert FakeIB.instances[0].detail_requests == []


def test_today_is_new_yorks(settings: Settings) -> None:
    # 00:30 UTC on 13 October is 20:30 on the 12th in New York: the 13th is still tomorrow.
    evening = datetime(2026, 10, 13, 0, 30, tzinfo=UTC)
    fake = FakeTime()
    FakeIB.on_request = staticmethod(fake.on_request)
    connection = IbkrConnector(settings, clock=fake.clock, sleep=fake.sleep, now=lambda: evening)
    with connection as broker, pytest.raises(ValueError, match="future"):
        broker.get_daily_history("NUKO", "NASDAQ", date(2026, 10, 13))


@pytest.mark.parametrize(
    ("since", "years"),
    [
        (date(2026, 10, 12), 1),
        (date(2025, 10, 13), 1),
        (date(2025, 10, 12), 2),
        (date(2016, 1, 4), 11),
    ],
)
def test_the_duration_reaches_past_since(settings: Settings, since: date, years: int) -> None:
    _serve("SPY")
    with _connector(settings) as broker:
        broker.get_daily_history("SPY", "ARCA", since)
        assert {r["durationStr"] for r in FakeIB.instances[0].history_requests} == {f"{years} Y"}


def test_the_collection_connects_on_its_own_client_id(settings: Settings) -> None:
    # Two API clients with one id displace each other at the gateway (Iter 4 sad.md §7).
    with IbkrConnector(settings):
        pass
    with IbkrConnector(settings, client="collection"):
        pass
    hourly, daily = FakeIB.instances
    assert hourly.connect_kwargs["clientId"] == settings.secrets.ibkr_client_id
    assert daily.connect_kwargs["clientId"] == settings.secrets.ibkr_collection_client_id
    assert daily.connect_kwargs["readonly"] is True


def test_the_selection_connects_on_its_own_client_id(settings: Settings) -> None:
    # Candidates t11: the monthly selection may run beside the collection and the cycle.
    with IbkrConnector(settings, client="selection"):
        pass
    [monthly] = FakeIB.instances
    assert monthly.connect_kwargs["clientId"] == settings.secrets.selection_client_id
    assert settings.secrets.selection_client_id not in (
        settings.secrets.ibkr_client_id,
        settings.secrets.ibkr_collection_client_id,
    )
    assert monthly.connect_kwargs["readonly"] is True


def test_history_outside_the_context_manager_is_refused(settings: Settings) -> None:
    with pytest.raises(RuntimeError):
        IbkrConnector(settings).get_daily_history("SPY", "ARCA", SINCE)


# --- Candidates t09: the TRADES bars' volume ------------------------------------------------------


def _one_session(trades: BarData) -> None:
    """The broker's answer for one session: an adjusted bar, and ``trades`` as its TRADES bar."""
    FakeIB.details = _details("NUKO")
    FakeIB.history = {
        "ADJUSTED_LAST": [
            BarData(date=trades.date, open=233.0, high=234.0, low=229.0, close=229.28)
        ],
        "TRADES": [trades],
    }


def test_history_bars_carry_the_trades_volume(settings: Settings) -> None:
    # t01's NUKO: each bar's volume is its TRADES bar's, restated for the split as its prices are.
    _serve("NUKO")
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    recorded = {
        date.fromisoformat(b["date"]): b["volume"] for b in _recorded("NUKO-TRADES.json")["bars"]
    }
    assert {b.session: b.split_volume for b in history.bars} == recorded
    by_session = {b.session: b for b in history.bars}
    # The last session before the 10-for-1 split and the first after it, both in today's shares.
    before, after = by_session[date(2024, 6, 7)], by_session[date(2024, 6, 10)]
    assert (before.split_volume, after.split_volume) == (239856120.0, 248406461.0)
    assert before.split_close is not None and before.split_volume is not None
    # Traded that day: about 29 billion dollars, on whichever side of the split it is counted.
    assert round(before.split_close * before.split_volume / 1e9) == 29
    assert [(e["event"], e["without_volume"]) for e in logs] == [("history_read", 0)]


def test_the_volume_is_the_trades_bars_never_the_adjusted_ones(settings: Settings) -> None:
    day = [date(2026, 10, 7), date(2026, 10, 8)]
    FakeIB.details = _details("NUKO")
    FakeIB.history = {
        "ADJUSTED_LAST": [
            BarData(date=day[0], open=230.0, high=232.0, low=228.0, close=231.0, volume=999.0),
            BarData(date=day[1], open=231.0, high=233.0, low=230.0, close=232.0, volume=999.0),
        ],
        # day[1] has no TRADES bar: its volume is unknown, though its adjusted bar carries one.
        "TRADES": [
            BarData(date=day[0], open=230.0, high=232.0, low=228.0, close=231.0, volume=1234.0)
        ],
    }
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert [b.split_volume for b in history.bars] == [1234.0, None]
    assert [(e["without_split"], e["without_volume"]) for e in logs] == [(1, 1)]


@pytest.mark.parametrize(
    "volume",
    [-1.0, float("nan"), float("inf"), None],
    ids=["unknown (-1)", "NaN", "infinite", "no value"],
)
def test_a_volume_that_is_no_number_is_none_never_zero(
    settings: Settings, volume: float | None
) -> None:
    _one_session(
        BarData(date=date(2026, 10, 9), open=233.0, high=234.0, low=229.0, close=229.5,
                volume=volume)  # type: ignore[arg-type]
    )
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    (bar,) = history.bars
    assert bar.split_volume is None
    assert bar.split_close == 229.5  # the bar's prices stand; only its volume is unknown
    assert [e["without_volume"] for e in logs] == [1]


def test_a_zero_volume_the_broker_sent_is_kept(settings: Settings) -> None:
    # Unlike a price of 0, which is the broker's placeholder: a session in which nothing traded.
    _one_session(
        BarData(date=date(2026, 10, 9), open=233.0, high=234.0, low=229.0, close=229.5,
                volume=0.0)
    )
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    (bar,) = history.bars
    assert bar.split_volume == 0.0
    assert [e["without_volume"] for e in logs] == [0]


@pytest.mark.parametrize("refusal", [NO_DATA, NO_PERMISSION], ids=["no data", "no permission"])
def test_without_trades_bars_no_session_has_a_volume(settings: Settings, refusal: str) -> None:
    _serve("NUKO")
    FakeIB.history_error = {"TRADES": RequestError(9, 162, refusal)}
    with capture_logs() as logs, _connector(settings) as broker:
        history = broker.get_daily_history("NUKO", "NASDAQ", SINCE)
    assert len(history.bars) == 23
    assert all(b.split_volume is None for b in history.bars)
    assert [e["without_volume"] for e in logs] == [23]


def test_history_is_asked_for_once_never_kept_up_to_date(settings: Settings) -> None:
    # Keeping a 0 rests on the one-shot request: the library's update path, which a request kept
    # up to date uses, reads an empty volume as 0.
    _serve("SPY")
    with _connector(settings) as broker:
        broker.get_daily_history("SPY", "ARCA", SINCE)
        requests = FakeIB.instances[0].history_requests
    assert [r.get("keepUpToDate", False) for r in requests] == [False, False]


def test_the_library_reads_a_one_shot_bars_volume_as_the_broker_sent_it() -> None:
    # The other half of keeping a 0, pinned against an upgrade of the client library: on a
    # one-shot answer each bar's volume is parsed as sent — the broker's 0 stays 0 and its -1 stays
    # -1 — and an empty field is refused rather than read as 0.
    from ib_async.decoder import Decoder

    received: list[BarData] = []

    class Wrapper:
        def historicalData(self, req_id: int, bar: BarData) -> None:  # noqa: N802
            received.append(bar)

        def historicalDataEnd(self, req_id: int, start: str, end: str) -> None:  # noqa: N802
            pass

    decoder = Decoder(Wrapper(), serverVersion=176)  # type: ignore[arg-type]
    prices = ["233.0", "234.0", "229.0", "229.5"]
    # Message 17: request id, start, end, the bar count, then each bar's eight fields.
    decoder.historicalData(
        ["17", "1", "", "", "2"]
        + ["20261008", *prices, "0", "229.9", "0"]
        + ["20261009", *prices, "-1", "229.9", "0"]
    )
    assert [b.volume for b in received] == [0.0, -1.0]
    with pytest.raises(ValueError):
        decoder.historicalData(["17", "1", "", "", "1", "20261009", *prices, "", "229.9", "0"])


# --- portfolio progress t02: the fifth read, the day's fills (ADR 0027) --------------------------

FILLED_AT = datetime(2026, 12, 11, 15, 12, 3, tzinfo=UTC)


def _fill(
    exec_id: str,
    symbol: str = "CEZ",
    side: str = "SLD",
    shares: float = 10.0,
    price: float = 95.0,
    *,
    report: CommissionReport | None = None,
    account: str = ACCT,
    contract: Contract | None = None,
    at: datetime = FILLED_AT,
) -> Fill:
    execution = Execution(
        execId=exec_id, time=at, acctNumber=account, side=side, shares=shares, price=price
    )
    return Fill(
        contract or Stock(symbol, "SMART", "USD"), execution, report or CommissionReport(), at
    )


def _report(exec_id: str, commission: float = 1.0, realized: float = 12.5) -> CommissionReport:
    return CommissionReport(
        execId=exec_id, commission=commission, currency="USD", realizedPNL=realized
    )


def test_the_days_fills_come_with_their_reports_in_execution_order(settings: Settings) -> None:
    FakeIB.executions = [
        _fill("e2.01", "NUKO", "BOT", 1, 127.4, report=_report("e2.01", 0.35, 0.0)),
        _fill("e1.01", report=_report("e1.01")),
    ]
    with IbkrConnector(settings) as broker, capture_logs() as logs:
        ib = FakeIB.instances[0]
        ib.RequestTimeout = 30.0
        record = broker.get_fills()
    asked, timeout, raising = ib.execution_requests[0]
    assert asked.acctCode == ACCT  # only the configured account's record is asked for
    assert timeout == connector.FILLS_TIMEOUT_S and raising is True
    # Both put back as they were: a later request keeps its own time-out.
    assert (ib.RequestTimeout, ib.RaiseRequestErrors) == (30.0, False)
    # Each by the execution's own id, its correction's number dropped.
    assert [(f.execution_id, f.symbol, f.side, f.quantity, f.price) for f in record.fills] == [
        ("e1", "CEZ", "SELL", 10.0, 95.0),
        ("e2", "NUKO", "BUY", 1.0, 127.4),
    ]
    sell, buy = record.fills
    assert (sell.commission, sell.realized, sell.filled_at) == (1.0, 12.5, FILLED_AT)
    # A buy realizes nothing: the library's 0 for the broker's unset figure is not a profit.
    assert (buy.commission, buy.realized) == (0.35, None)
    assert (record.unreadable, record.unread) == ((), None)
    assert ib.waits == []  # every report in: no wait
    assert [(e["event"], e["count"], e["reported"]) for e in logs] == [("fills_read", 2, 2)]


def test_a_correction_replaces_the_fill_it_corrects(settings: Settings) -> None:
    # The broker sends a correction as the same id with the last number raised (IBKR's API).
    FakeIB.executions = [
        _fill("0000e0d5.6576a1b2.01.01", shares=10.0, report=_report("0000e0d5.6576a1b2.01.01")),
        _fill(
            "0000e0d5.6576a1b2.01.02",
            shares=8.0,
            report=_report("0000e0d5.6576a1b2.01.02", realized=10.0),
        ),
    ]
    with IbkrConnector(settings) as broker:
        (fill,) = broker.get_fills().fills
    assert (fill.execution_id, fill.quantity, fill.realized) == ("0000e0d5.6576a1b2.01", 8.0, 10.0)


def test_the_fills_time_is_given_back_to_the_read_budget(settings: Settings) -> None:
    # Read after the positions and before the quotes, the fills never cost a holding its price.
    FakeIB.executions = [_fill("e1.01")]
    with IbkrConnector(settings) as broker:
        broker.get_positions()
        deadline = broker._read_deadline
        assert deadline is not None
        broker.get_fills()  # no report comes: the whole wait passes
        assert broker._read_deadline == deadline + connector.FILLS_REPORT_WAIT_S


def test_a_report_that_comes_after_the_fills_is_waited_for(settings: Settings) -> None:
    FakeIB.executions = [_fill("e1.01")]

    def report_comes(ib: FakeIB, timeout: float) -> None:
        report = ib.library_fills["e1.01"].commissionReport
        report.execId, report.commission, report.realizedPNL = "e1.01", 1.02, -3.4
        FakeIB.now[0] += 0.2

    FakeIB.on_wait = staticmethod(report_comes)
    with IbkrConnector(settings) as broker:
        (fill,) = broker.get_fills().fills
    assert (fill.commission, fill.realized) == (1.02, -3.4)
    assert FakeIB.instances[0].waits == [connector.FILLS_REPORT_WAIT_S]


def test_a_fill_whose_report_never_comes_is_given_without_it(settings: Settings) -> None:
    FakeIB.executions = [_fill("e1.01")]
    with IbkrConnector(settings) as broker, capture_logs() as logs:
        (fill,) = broker.get_fills().fills
    assert (fill.commission, fill.realized) == (None, None)
    # One wait, the whole of it: the cycle spends no more on the reports than that.
    assert FakeIB.instances[0].waits == [connector.FILLS_REPORT_WAIT_S]
    assert [(e["count"], e["reported"]) for e in logs] == [(1, 0)]


def test_the_report_is_read_from_the_librarys_own_copy(settings: Settings) -> None:
    # A fill the library already held — seen live while connected — answers the request with a
    # fresh copy whose report never fills; the library's own carries it.
    FakeIB.executions = [_fill("e1.01")]

    def held_already(kind: str) -> None:
        if kind == "executions":
            FakeIB.instances[0].library_fills["e1.01"] = _fill("e1.01", report=_report("e1.01"))

    FakeIB.on_request = staticmethod(held_already)
    with IbkrConnector(settings) as broker:
        (fill,) = broker.get_fills().fills
    assert (fill.commission, fill.realized) == (1.0, 12.5)


@pytest.mark.parametrize(
    ("fill", "reason", "unreadable"),
    [
        (_fill("e1.01", account="DU9999999", report=_report("e1.01")), "another_account", ()),
        (
            _fill(
                "e1.01",
                contract=Option("CEZ", "20261218", 90.0, "P", "SMART"),
                report=_report("e1.01"),
            ),
            "not_a_stock",
            (),
        ),
        (_fill("", report=_report("")), "no_id", ("CEZ",)),
        (_fill("e1.01", side="XXX", report=_report("e1.01")), "unknown_side", ("CEZ",)),
        (_fill("e1.01", price=math.nan, report=_report("e1.01")), "not_a_number", ("CEZ",)),
        (_fill("e1.01", shares=0.0, report=_report("e1.01")), "not_a_number", ("CEZ",)),
        (
            _fill("e1.01", at=datetime(2026, 12, 11, 15, 12), report=_report("e1.01")),
            "no_time_zone",
            ("CEZ",),
        ),
    ],
)
def test_a_fill_that_cannot_be_taken_is_passed_over(
    settings: Settings, fill: Fill, reason: str, unreadable: tuple[str, ...]
) -> None:
    FakeIB.executions = [fill, _fill("e2.01", "WEBO", report=_report("e2.01"))]
    with IbkrConnector(settings) as broker, capture_logs() as logs:
        record = broker.get_fills()
    assert [f.symbol for f in record.fills] == ["WEBO"]
    # Another account's or another kind's is none of the account's stocks; the rest name theirs, so
    # its sale is not decided from the fills left.
    assert record.unreadable == unreadable
    skipped = [e for e in logs if e["event"] == "fill_skipped"]
    assert [(e["execution_id"], e["reason"]) for e in skipped] == [(fill.execution.execId, reason)]


def test_an_unset_commission_or_profit_is_no_figure(settings: Settings) -> None:
    unset = 1.7976931348623157e308
    FakeIB.executions = [
        _fill("e1.01", report=_report("e1.01", commission=unset)),
        _fill("e2.01", "WEBO", report=_report("e2.01", realized=unset)),
        _fill("e3.01", "AOX", report=_report("e3.01", commission=-0.5)),
        # The library turns the broker's unset profit into 0 before anyone sees it.
        _fill("e4.01", "RUNE", report=_report("e4.01", realized=0.0)),
    ]
    with IbkrConnector(settings) as broker, capture_logs() as logs:
        record = broker.get_fills()
    assert [(f.symbol, f.commission, f.realized) for f in record.fills] == [
        ("CEZ", None, None),
        ("WEBO", 1.0, None),
        ("AOX", None, None),
        ("RUNE", 1.0, None),
    ]
    odd = [(e["execution_id"], e["figure"]) for e in logs if e["event"] == "fill_report_unusable"]
    assert odd == [
        ("e1.01", "commission"),
        ("e2.01", "realized"),
        ("e3.01", "commission"),
        ("e4.01", "realized"),
    ]


@pytest.mark.parametrize(
    ("error", "reason", "why"),
    [
        (TimeoutError(), "timed_out", "no answer in 7 s"),
        (
            RequestError(7, 321, "Error validating request"),
            "refused",
            "the broker refused: 321 Error validating request",
        ),
        (ConnectionError("broken"), "connection_lost", "the connection was lost while it was asked"),
    ],
)
def test_a_record_that_does_not_come_is_unread_never_empty(
    settings: Settings, error: BaseException, reason: str, why: str
) -> None:
    FakeIB.executions_error = error
    with IbkrConnector(settings) as broker, capture_logs() as logs:
        record = broker.get_fills()
    assert (record.fills, record.unread) == ((), why)
    assert [(e["event"], e["reason"]) for e in logs] == [("fills_unread", reason)]
    assert FakeIB.instances[0].RaiseRequestErrors is False


def test_a_connection_lost_while_the_reports_are_awaited_is_unread(settings: Settings) -> None:
    FakeIB.executions = [_fill("e1.01")]

    def drop(ib: FakeIB, timeout: float) -> None:
        ib.connected = False
        FakeIB.now[0] += 0.1

    FakeIB.on_wait = staticmethod(drop)
    with IbkrConnector(settings) as broker:
        record = broker.get_fills()
    assert record.unread == "the connection was lost while it was asked"


def test_an_empty_record_is_an_answer(settings: Settings) -> None:
    with IbkrConnector(settings) as broker:
        record = broker.get_fills()
    assert (record.fills, record.unread) == ((), None)
    assert FakeIB.instances[0].waits == []


def test_a_record_that_did_not_come_has_no_fills() -> None:
    from trading_agent.ibkr.models import BrokerFill, FillsRecord

    fill = BrokerFill(
        execution_id="e1", symbol="CEZ", side="SELL", filled_at=FILLED_AT, quantity=1, price=9.0
    )
    with pytest.raises(ValueError, match="no fills"):
        FillsRecord(fills=(fill,), unread="no answer")


# --- market-or-stock t02: the previous close ----------------------------------------------------

_TRADED = datetime(2026, 12, 11, 20, 59, tzinfo=UTC)


def test_a_quote_asked_for_its_close_carries_the_brokers_previous_close(
    settings: Settings,
) -> None:
    # As the live gateway gave it on 13 Dec 2026: the previous close net of the dividend the stock
    # traded without that day (sad.md §4).
    FakeIB.tickers = {
        13824: _ticker(13824, last=124.17, delayedLastTimestamp=_TRADED, close=124.37)
    }
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(13824, previous_close=True)
    assert (quote.price, quote.close) == (124.17, 124.37)
    assert FakeIB.instances[0].waits == []  # the close came with the price: no wait


def test_a_quote_not_asked_for_its_close_has_none(settings: Settings) -> None:
    # Review of #211: whether a quote has a close never depends on which tick came first; the sold
    # watch's quotes, which do not ask, wait for nothing more.
    FakeIB.tickers = {1: _ticker(1, last=10.0, delayedLastTimestamp=_TRADED, close=9.5)}
    with IbkrConnector(settings) as broker:
        assert broker.get_quote(1).close is None
    assert FakeIB.instances[0].waits == []


def test_a_wanted_close_that_follows_the_price_is_waited_for_a_moment(settings: Settings) -> None:
    FakeIB.tickers = {4521: _ticker(4521, last=97.4, delayedLastTimestamp=_TRADED)}

    def close(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.2
        FakeIB.tickers[4521].close = 104.74

    FakeIB.on_wait = staticmethod(close)
    with IbkrConnector(settings) as broker:
        assert broker.get_quote(4521, previous_close=True).close == 104.74
    assert FakeIB.instances[0].waits == [connector.QUOTE_CLOSE_WAIT_S]


def test_the_close_and_the_trades_time_are_waited_for_together(settings: Settings) -> None:
    # Review of #211: neither stamp nor close — one second in all, not one after the other.
    FakeIB.tickers = {4521: _ticker(4521, last=97.4)}
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521, previous_close=True)
    assert (quote.price, quote.close) == (97.4, None)
    longest = max(connector.QUOTE_STAMP_WAIT_S, connector.QUOTE_CLOSE_WAIT_S)
    assert FakeIB.instances[0].waits == [longest]


@pytest.mark.parametrize("sent", [-1.0, 0.0, math.inf, connector._UNSET * 2])
def test_a_close_that_came_but_is_no_price_is_left_out_without_a_wait(
    settings: Settings, sent: float
) -> None:
    FakeIB.tickers = {4521: _ticker(4521, last=97.4, delayedLastTimestamp=_TRADED, close=sent)}
    with IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521, previous_close=True)
    assert (quote.price, quote.close) == (97.4, None)
    assert FakeIB.instances[0].waits == []  # it came: nothing to wait for


def test_a_refusal_while_the_close_is_waited_for_keeps_the_price(settings: Settings) -> None:
    # Review of #211: the trade is in; an error the broker sends while the close is awaited costs
    # the close, never the price.
    FakeIB.tickers = {4521: _ticker(4521, last=97.4, delayedLastTimestamp=_TRADED)}

    def refuse(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.3
        contract, _ = ib.quote_requests[-1]
        ib.errorEvent.emit(7, 10091, "Part of requested market data requires subscription", contract)

    FakeIB.on_wait = staticmethod(refuse)
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        quote = broker.get_quote(4521, previous_close=True)
    assert (quote.price, quote.close) == (97.4, None)
    assert logs == []  # a price: no quote_unavailable
    assert FakeIB.instances[0].cancelled == [4521]


def test_the_closes_wait_stays_within_the_read_budget(settings: Settings) -> None:
    FakeIB.tickers = {
        1: _ticker(1, last=10.0, delayedLastTimestamp=_TRADED),
        2: _ticker(2, last=20.0, delayedLastTimestamp=_TRADED),
    }
    budget = settings.broker.read_timeout_s
    with IbkrConnector(settings) as broker:
        broker.get_quote(1)
        FakeIB.now[0] += budget - 0.5  # half a second of the budget left
        quote = broker.get_quote(2, previous_close=True)
    assert (quote.price, quote.close) == (20.0, None)
    assert FakeIB.instances[0].waits == [0.5]


def test_a_connection_lost_while_waiting_for_the_close_fails_the_cycle(settings: Settings) -> None:
    FakeIB.tickers = {4521: _ticker(4521, last=97.4, delayedLastTimestamp=_TRADED)}

    def drop(ib: FakeIB, timeout: float) -> None:
        FakeIB.now[0] += 0.1
        ib.connected = False

    FakeIB.on_wait = staticmethod(drop)
    with capture_logs() as logs, IbkrConnector(settings) as broker:
        with pytest.raises(BrokerNotReady):
            broker.get_quote(4521, previous_close=True)
    assert [e["event"] for e in logs] == ["broker_not_ready"]
    assert FakeIB.instances[0].cancelled == [4521]
