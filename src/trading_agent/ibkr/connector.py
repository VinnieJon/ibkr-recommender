"""The broker connection: one per cycle, five read operations, nothing else.

Contract: ``docs/modules/broker/contracts.md``. ADR 0001 fixes the
surface at reads only — three for the hourly cycle, the daily collection's fourth, daily history,
by ADR 0012, and the cycle's fifth, the account's filled trades of the day, by ADR 0027; ADR 0006
fixes the lifetime at one cycle — connect on entry, disconnect on exit, nothing kept between cycles.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Literal, NoReturn
from zoneinfo import ZoneInfo

import structlog
from ib_async import IB, BarData, Contract, ExecutionFilter, Fill, Stock, Ticker, util
from ib_async.ib import StartupFetchNONE
from ib_async.wrapper import RequestError

from trading_agent.config import Settings
from trading_agent.ibkr.models import (
    BrokerFill,
    DailyHistory,
    FillsRecord,
    HistoryBar,
    Position,
    Quote,
)
from trading_agent.sec.share_class import share_class

log = structlog.get_logger(__name__)

# reqMarketDataType: 1 live, 2 frozen, 3 delayed, 4 delayed-frozen.
_DELAYED = 3
# A quote is streamed and cancelled once its price is in, not asked as a snapshot. With delayed data
# only — the live account's own user subscribes to none — the broker holds a snapshot for its 11 s,
# waiting for a bid and an ask delayed data never sends: 12 s a stock on the live gateway, so five
# holdings spent the cycle's whole 60 s read budget and the last of them, AOX, went unpriced every
# cycle from 7 Dec 2026, with RUNE's watch asked after it. Streamed, each of seven stocks gave its
# price and the price's time in under a second (8 Dec 2026). A quote waits at most this long for
# its price, within the read budget.
QUOTE_TIMEOUT_S = 15.0
# The price's time comes as a tick of its own: once the price is in, how long it may wait for it.
QUOTE_STAMP_WAIT_S = 1.0
# So does the previous close (market-or-stock t02): when the caller wants it, how long after the
# trade came it may wait for it — alongside the wait for the trade's time, not after it. A close
# that has not come by then is left out of the quote, and the market reading with it.
QUOTE_CLOSE_WAIT_S = 1.0

# Iter 4 t01: on the paper gateway, eighteen daily-history requests — twelve back to back — came
# in 0.6–1.8 s each and nothing was held back; IBKR's hard pacing limits are written for bars of
# 30 seconds or less. A second between one answer and the next request keeps well inside them, and
# a first backfill of a few thousand companies still ends in hours.
HISTORY_PAUSE_S = 1.0
# The broker's codes: 162 is any historical-data error, its message saying which — "no data" is
# about the stock, "pacing violation" and the rest are not; 200 is "no security definition" for a
# contract it cannot find. "No market data permissions" was read as the account's trouble too, until
# the host's first backfill met it for one stock among thousands (MODD, Iter 4 t23): it refuses that
# stock, and the collection fails the broker only when stock after stock is refused so (the owner's
# decision, 2026-10-18). "Unknown contract" for a listing the broker has just found is that stock's
# too — its history service does not know the listing: LAB on 29 Nov 2026, OPNW on 6 Dec, each one
# among hundreds read that night — refused as `unknown_contract`; the collection fails the broker
# when stock after stock is refused so.
_HISTORY_ERROR = 162
_NO_DEFINITION = 200
# Sessions and `since` are New York dates; so is "today".
_NEW_YORK = ZoneInfo("America/New_York")

# The record of the day's fills (ADR 0027): how long the request may take, and then how long the
# commission reports, which the broker sends after the fills, are waited for — together within the
# 10 s a cycle may spend on it (portfolio progress N5). A fill whose report has not come is given
# without it, and the next cycle reads it again.
FILLS_TIMEOUT_S = 7.0
FILLS_REPORT_WAIT_S = 3.0
# The broker's words for a fill's side.
_SIDES: dict[str, Literal["BUY", "SELL"]] = {"BOT": "BUY", "SLD": "SELL"}
# The library's mark for a number the broker left unset.
_UNSET = 1e300

HistoryRefusal = Literal[
    "no_listing", "several_listings", "no_history", "no_permission", "unknown_contract"
]
# The processes that connect, each on a client id of its own (the settings refuse two alike).
Client = Literal["cycle", "collection", "selection"]
_NO_PERMISSION = "no market data permissions"
_UNKNOWN_CONTRACT = "unknown contract"


class BrokerError(Exception):
    """The broker could not be used this cycle. The cycle fails; stored peaks stay as they are."""


class BrokerUnreachable(BrokerError):
    """No connection inside the timeout (PRD AC-02)."""


class BrokerNotReady(BrokerError):
    """Connected, but the gateway did not answer — not to be read as an empty portfolio (AC-09)."""


class BrokerWrongAccount(BrokerError):
    """The gateway does not serve the configured account (AC-05)."""


class HistoryFailed(BrokerError):
    """A history request failed in a way that says nothing about the stock — the broker's own
    trouble, a farm down, a refused message rate. Ask it nothing more in this run — except for
    :class:`HistoryTimedOut`, which the collection and the selection catch first and take as that
    stock's until it comes stock after stock.

    ``instrument_id`` is the listing's id when the listing was found before the bars failed: a
    quote can still be asked by it (the post-sale watch, 17 Nov 2026). None otherwise."""

    instrument_id: int | None = None


class HistoryPaced(HistoryFailed):
    """A history request was refused for pace (code 162): a tight retry only lengthens the
    refusal (Iter 4 sad.md §8)."""


class HistoryTimedOut(HistoryFailed):
    """A history request came back empty. The broker says "no data" as an error, so an empty
    answer is the library's own, after it cancelled the request at its time-out — never read as
    "no history"."""


class HistoryRefused(Exception):
    """The broker has no history to give for this one stock: no listing in US dollars on its
    exchange, several, the broker's "no data", no permission for its market data, or "Unknown
    contract" for the listing it found. Not a broker failure: the collection goes on.
    ``instrument_id`` as for :class:`HistoryFailed`."""

    instrument_id: int | None = None

    def __init__(self, reason: HistoryRefusal, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason: HistoryRefusal = reason


class IbkrConnector:
    """Use as a context manager, once per cycle::

    with IbkrConnector(settings) as broker:
        broker.health_check()
        ...
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: Client = "cycle",
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = util.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        """``client``: which process connects, each on its own client id — two clients with one id
        displace each other at the gateway (Iter 4 sad.md §7): the hourly cycle, the daily
        collection, or the monthly selection (candidates t11). ``clock``, ``sleep`` and ``now``
        pace and date daily history, injectable for tests; ``sleep`` must let the library's event
        loop run, as its own does."""
        secrets = settings.secrets
        self._host = secrets.ibkr_gateway_host
        self._port = secrets.ibkr_gateway_port
        self._client_id = {
            "cycle": secrets.ibkr_client_id,
            "collection": secrets.ibkr_collection_client_id,
            "selection": secrets.selection_client_id,
        }[client]
        self._clock = clock
        self._sleep = sleep
        self._now = now
        # When the broker last answered a history request, for the pause before the next one.
        self._last_answer: float | None = None
        self._account_id = secrets.ibkr_account_id
        self._connect_timeout_s = settings.broker.connect_timeout_s
        self._read_timeout_s = settings.broker.read_timeout_s
        self._ib: IB | None = None
        # The read budget covers the whole portfolio, not each request (PRD §6): it starts at
        # the first read of a cycle and every later request gets what is left of it.
        self._read_deadline: float | None = None
        # Symbols by instrument id, from this cycle's positions, so a quote's log line can say
        # which holding it is about.
        self._symbols: dict[int, str] = {}

    def __enter__(self) -> IbkrConnector:
        if self._ib is not None:
            # A second connection would leak the first and hold its client id (ADR 0006).
            raise RuntimeError("IbkrConnector is already connected; use one per cycle")
        ib = IB()
        # The gateway answered the API handshake: anything failing after this is "not ready",
        # not "unreachable" — the distinction AC-09 rests on.
        handshake = False

        def on_api_start() -> None:
            nonlocal handshake
            handshake = True

        ib.client.apiStart += on_api_start
        try:
            ib.connect(
                self._host,
                self._port,
                clientId=self._client_id,
                timeout=self._connect_timeout_s,
                # Skips the open-order requests a read-only API session would refuse anyway.
                readonly=True,
                account=self._account_id,
                # Otherwise a failed start-up sync is only logged and the connection looks fine.
                raiseSyncErrors=True,
                # Positions are always fetched; nothing else is needed.
                fetchFields=StartupFetchNONE,
            )
        except OSError as exc:  # TimeoutError and ConnectionError are both OSError
            # The library has already disconnected. The account id is a secret (ADR 0005) and
            # appears in neither the log nor the exception.
            reason = str(exc) or type(exc).__name__
            if handshake:
                log.error("broker_not_ready", reason="startup_sync_failed", error=reason)
                raise BrokerNotReady(f"the gateway did not complete start-up: {reason}") from exc
            log.error(
                "broker_unreachable",
                port=self._port,
                timeout_s=self._connect_timeout_s,
                error=reason,
            )
            raise BrokerUnreachable(reason) from exc
        if self._account_id not in ib.managedAccounts():
            served = len(ib.managedAccounts())
            ib.disconnect()
            log.error("broker_wrong_account", accounts_served=served)
            raise BrokerWrongAccount("the gateway does not serve the configured account")
        try:
            # Delayed data (~15 minutes). Phase 1 has no live data (CLAUDE.md, out of scope), and
            # the gateway's real-time sharing with the owner's own session was left off in Iter 2:
            # it only works when both run on one device, and here they never do (docs/runbook.md).
            ib.reqMarketDataType(_DELAYED)
        except OSError as exc:
            ib.disconnect()
            log.error("broker_not_ready", reason="connection_lost")
            raise BrokerNotReady("connection lost right after connecting") from exc
        self._ib = ib
        self._read_deadline = None
        self._symbols = {}
        return self

    def __exit__(self, *args: object) -> None:
        ib, self._ib = self._ib, None
        if ib is not None:
            ib.disconnect()

    # ------------------------------------------- the five reads (ADR 0001, 0012, 0027)

    def health_check(self) -> None:
        """Prove the connection usable with a round trip, not a socket flag.

        Returns if usable; raises :class:`BrokerNotReady` with the reason if not.
        """
        ib = self._connected()
        if not ib.isConnected():
            log.error("broker_not_ready", reason="disconnected")
            raise BrokerNotReady("disconnected")
        # Set per operation: the library's default 0 means a request waits forever.
        ib.RequestTimeout = self._connect_timeout_s
        try:
            ib.reqCurrentTime()
        except TimeoutError as exc:
            log.error("broker_not_ready", reason="probe_timeout", timeout_s=self._connect_timeout_s)
            raise BrokerNotReady("no answer to the probe") from exc
        except ConnectionError as exc:
            log.error("broker_not_ready", reason="connection_lost")
            raise BrokerNotReady("connection lost during the probe") from exc
        log.info("broker_connected", port=self._port)

    def get_positions(self) -> list[Position]:
        """Every stock position held in the configured account, and only that account (AC-01, AC-05).

        Read from the positions the gateway sent while connecting. On a dropped connection the
        library empties that cache, so the connection is checked first: an empty list must mean an
        empty account, never a lost one (AC-09), or AC-08 would close every position.
        """
        ib = self._connected()
        self._start_read_budget()
        if not ib.isConnected():
            log.error("broker_not_ready", reason="disconnected")
            raise BrokerNotReady("disconnected before reading positions")
        held: list[Position] = []
        reported = [
            p
            for p in ib.positions(self._account_id)
            if p.account == self._account_id and p.position != 0 and p.contract.secType == "STK"
        ]
        # One symbol listed twice — the same company in two currencies or on two exchanges — would
        # share one peak keyed on the symbol. Neither is passed on rather than mixing them.
        listings: dict[str, int] = {}
        for p in reported:
            listings[p.contract.symbol] = listings.get(p.contract.symbol, 0) + 1
        for p in ib.positions(self._account_id):
            contract = p.contract
            # positions(account) already filters, and the library already drops a zero
            # quantity; both checks stay because AC-05 and AC-08 are promises, not side effects.
            if p.account != self._account_id or p.position == 0:
                continue
            if contract.secType != "STK":
                # An option or a future on WEBO is also "WEBO", and would share the stock's peak.
                # Phase 1 is stocks only (CLAUDE.md, options out of scope).
                log.warning(
                    "position_skipped",
                    symbol=contract.symbol,
                    sec_type=contract.secType,
                    reason="not_a_stock",
                )
                continue
            if not (math.isfinite(p.position) and math.isfinite(p.avgCost)):
                log.warning(
                    "position_skipped",
                    symbol=contract.symbol,
                    sec_type="STK",
                    reason="not_a_number",
                )
                continue
            if p.position < 0:
                # A trailing stop for a short sits above the price and follows a low; the peak
                # here follows a high. Phase 1 recommends for long positions only.
                log.warning(
                    "position_skipped", symbol=contract.symbol, sec_type="STK", reason="short"
                )
                continue
            if listings[contract.symbol] > 1:
                log.warning(
                    "position_skipped",
                    symbol=contract.symbol,
                    sec_type="STK",
                    reason="listed_twice",
                )
                continue
            self._symbols[contract.conId] = contract.symbol
            held.append(
                Position(
                    instrument_id=contract.conId,
                    symbol=contract.symbol,
                    quantity=p.position,
                    average_cost=p.avgCost,
                    account_id=p.account,
                )
            )
        return held

    def get_quote(self, instrument_id: int, *, previous_close: bool = False) -> Quote:
        """The current price of one instrument, asked for by the broker's id — never by a name.

        Streamed, and cancelled once the price is in (``QUOTE_TIMEOUT_S``). With ``previous_close``
        the quote also carries the broker's previous close from the same stream, waited for at most
        ``QUOTE_CLOSE_WAIT_S`` from the trade, alongside the wait for the trade's time and within
        the read budget; a close that has not come, or that is no price, is left out, and never
        costs the price (market-or-stock t02). Without it, no close is reported, so whether a quote
        has one never depends on which tick came first.

        No price is an answer, not an error (AC-10): it returns a quote without one and emits
        ``quote_unavailable`` with why — ``refused`` by the broker, ``no_price`` within the time a
        quote may take, or ``read_budget_exhausted`` before or while it was asked. A lost
        connection is an error and fails the cycle.
        """
        ib = self._connected()
        symbol = self._symbols.get(instrument_id)
        started = time.monotonic()
        remaining = self._start_read_budget() - started
        if remaining <= 0:
            log.warning(
                "quote_unavailable",
                symbol=symbol,
                instrument_id=instrument_id,
                reason="read_budget_exhausted",
            )
            return Quote(instrument_id=instrument_id)
        # conId alone identifies the instrument; market data still needs an exchange to route to.
        contract = Contract(conId=instrument_id, exchange="SMART")
        # A stream has no request for the library to end on the broker's error, so this line's
        # errors are listened for: a refusal ends the wait at once, not after QUOTE_TIMEOUT_S.
        refused: list[str] = []

        def on_error(req_id: int, code: int, message: str, about: Contract | None) -> None:
            if about is contract and not _is_notice(code):
                refused.append(f"{code}: {message}")

        ib.errorEvent += on_error
        try:
            ticker = ib.reqMktData(contract, "", False, False)
            try:
                price = _await_price(
                    ib,
                    ticker,
                    started + min(remaining, QUOTE_TIMEOUT_S),
                    refused,
                    want_close=previous_close,
                )
            finally:
                ib.cancelMktData(contract)
        except ConnectionError as exc:
            log.error("broker_not_ready", reason="connection_lost")
            raise BrokerNotReady("connection lost while reading a quote") from exc
        finally:
            ib.errorEvent -= on_error

        if math.isnan(price):
            if refused:
                reason, detail = "refused", refused[0]
            elif remaining < QUOTE_TIMEOUT_S:
                reason, detail = "read_budget_exhausted", "the budget ran out while it was asked"
            else:
                reason, detail = "no_price", f"none in {QUOTE_TIMEOUT_S:g} s"
            log.warning(
                "quote_unavailable",
                symbol=symbol,
                instrument_id=instrument_id,
                reason=reason,
                detail=detail,
            )
            return Quote(instrument_id=instrument_id)
        # The broker's own time for the price, when the price is the last trade and the time
        # carries a zone; otherwise unknown rather than guessed. Receipt time is not used. With
        # delayed data the library files the time under delayedLastTimestamp (tick 88).
        stamp = ticker.lastTimestamp or ticker.delayedLastTimestamp
        as_of = stamp if price == ticker.last and stamp is not None and stamp.tzinfo else None
        return Quote(
            instrument_id=instrument_id,
            price=price,
            as_of=as_of,
            close=_price(ticker.close) if previous_close else None,
        )

    def get_fills(self) -> FillsRecord:
        """The account's filled trades of the day, stocks only, each with its commission and
        realized profit once the broker has reported them (ADR 0027), in execution-id order. Only
        a read: it asks for what was already done, never for an order.

        The broker keeps the current day only, so every cycle asks again. A correction the broker
        sends of a fill replaces it. The request waits at most ``FILLS_TIMEOUT_S`` and the reports
        ``FILLS_REPORT_WAIT_S`` more; a fill still without its report is given without it. The time
        it takes is given back to the read budget: it never costs a quote (portfolio progress N6).
        Another account's fill, or one of something other than a stock, is passed over with
        ``fill_skipped``; one of the account's stocks with a side, quantity, price or time that is
        not one is passed over too, and its stock named as unreadable. A record that does not come —
        no answer, a refusal, a lost connection — is an answer with why, never an empty day: the
        caller concludes nothing from it (AC-05).
        """
        ib = self._connected()
        started = time.monotonic()
        timeout, raise_errors = ib.RequestTimeout, ib.RaiseRequestErrors
        ib.RequestTimeout = FILLS_TIMEOUT_S
        ib.RaiseRequestErrors = True
        try:
            answered = ib.reqExecutions(ExecutionFilter(acctCode=self._account_id))
            fills = _await_reports(ib, _corrected(answered), time.monotonic() + FILLS_REPORT_WAIT_S)
        except TimeoutError:
            return _unread(f"no answer in {FILLS_TIMEOUT_S:g} s", reason="timed_out")
        except RequestError as exc:
            return _unread(f"the broker refused: {exc.code} {exc.message}", reason="refused")
        except ConnectionError:
            return _unread("the connection was lost while it was asked", reason="connection_lost")
        finally:
            ib.RequestTimeout, ib.RaiseRequestErrors = timeout, raise_errors
            if self._read_deadline is not None:
                self._read_deadline += time.monotonic() - started
        read: list[BrokerFill] = []
        unreadable: set[str] = set()
        for key in sorted(fills):
            fill = self._fill(key, fills[key], unreadable)
            if fill is not None:
                read.append(fill)
        log.info(
            "fills_read",
            count=len(read),
            reported=sum(f.commission is not None for f in read),
            skipped=len(fills) - len(read),
        )
        return FillsRecord(fills=tuple(read), unreadable=tuple(sorted(unreadable)))

    def _fill(self, key: str, fill: Fill, unreadable: set[str]) -> BrokerFill | None:
        """One fill as the agent takes it, or None, said with ``fill_skipped``; a stock of the
        account's whose fill cannot be read is added to ``unreadable``."""
        e, contract, report = fill.execution, fill.contract, fill.commissionReport
        side = _SIDES.get(e.side)
        reason: str | None = None
        if e.acctNumber != self._account_id:
            reason = "another_account"  # the request asked for this one; a promise, not luck
        elif contract.secType != "STK":
            reason = "not_a_stock"
        elif not key:
            reason = "no_id"
        elif side is None:
            reason = "unknown_side"
        elif not (_positive(e.shares) and _positive(e.price)):
            reason = "not_a_number"
        elif e.time.tzinfo is None:
            reason = "no_time_zone"
        if reason is not None:
            log.warning(
                "fill_skipped",
                symbol=contract.symbol,
                sec_type=contract.secType,
                execution_id=e.execId,
                reason=reason,
            )
            if reason not in ("another_account", "not_a_stock"):
                unreadable.add(contract.symbol)
            return None
        assert side is not None  # for mypy: refused above
        # The library names the report's execution once the report has come; until then its
        # zeros are no figures.
        reported = bool(report.execId)
        commission: float | None = None
        realized: float | None = None
        if reported:
            if _set(report.commission) and report.commission >= 0:
                commission = report.commission
            else:
                _unusable(contract.symbol, e.execId, "commission", report.commission)
        if commission is not None and side == "SELL":
            # The library turns the broker's unset profit into 0, so a 0 is taken as none: the
            # sale waits rather than being told as breaking even (N2). A sell closing a holding
            # exactly at its cost, commissions included, to the cent, waits with it.
            if _set(report.realizedPNL) and report.realizedPNL != 0:
                realized = report.realizedPNL
            else:
                _unusable(contract.symbol, e.execId, "realized", report.realizedPNL)
        return BrokerFill(
            execution_id=key,
            symbol=contract.symbol,
            side=side,
            filled_at=e.time,
            quantity=e.shares,
            price=e.price,
            commission=commission,
            realized=realized,
        )

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        """Daily bars of one US stock or index fund, from ``since`` or earlier to the last session.

        Asked for by ticker and primary exchange — the SEC's, for a company (ADR 0012), a share
        class asked for as the broker spells it (``BRK-B`` as ``BRK B``) and answered under the
        SEC's spelling — and refused with :class:`HistoryRefused` unless exactly one stock listing
        in US dollars on that exchange matches. Then one fetch: ``ADJUSTED_LAST`` (splits and
        dividends) and ``TRADES`` (splits only, never as traded — Iter 4 t01 — and the session's
        volume, Candidates t09), each reaching back whole years past ``since``. One request at a
        time, :data:`HISTORY_PAUSE_S` after the broker's last answer. The broker's "no data" for
        ``ADJUSTED_LAST`` refuses the stock; for ``TRADES`` it leaves the bars without
        split-restated prices or volume, since outcomes need only the adjusted prices — and
        so does no permission for its market data; for ``ADJUSTED_LAST`` that refuses the stock as
        ``no_permission``.

        "Unknown contract", on either request, refuses the stock as ``unknown_contract``.

        Anything else the broker refuses raises :class:`HistoryFailed` — :class:`HistoryPaced` for
        pace, which fails the broker for the run, and :class:`HistoryTimedOut` for an empty answer,
        which its callers take as the stock's until it comes stock after stock. A lost connection
        raises :class:`BrokerNotReady`.
        """
        ib = self._connected()
        today = self._now().astimezone(_NEW_YORK).date()
        if since > today:
            raise ValueError(f"history since {since} is in the future")
        # Whole years, as the broker counts them: N years before today reach past `since`.
        duration = f"{(today - since).days // 365 + 1} Y"
        # A refusal raises from the request, rather than reading as no bars (the default).
        raise_errors = ib.RaiseRequestErrors
        ib.RaiseRequestErrors = True
        try:
            contract = self._listing(ib, symbol, primary_exchange)
            try:
                adjusted = self._history(ib, contract, symbol, duration, "ADJUSTED_LAST")
                if adjusted is None:
                    self._no_history(symbol, primary_exchange, "the broker has no adjusted history")
                split = self._history(ib, contract, symbol, duration, "TRADES") or []
            except (HistoryFailed, HistoryRefused) as exc:
                # The listing was found: its id goes with the failure, for a quote.
                exc.instrument_id = contract.conId
                raise
        finally:
            ib.RaiseRequestErrors = raise_errors
        fetched_at = self._now()

        split_by_session: dict[date, BarData] = {}
        for b in split:
            split_by_session.setdefault(_session_of(b), b)
        bars: dict[date, HistoryBar] = {}
        unusable = duplicates = 0
        for b in adjusted:
            session = _session_of(b)
            if session in bars:
                duplicates += 1
                continue
            adj_open, adj_close = _price(b.open), _price(b.close)
            if adj_open is None or adj_close is None:
                unusable += 1
                continue
            s = split_by_session.get(session)
            bars[session] = HistoryBar(
                session=session,
                adj_open=adj_open,
                adj_close=adj_close,
                split_open=None if s is None else _price(s.open),
                split_high=None if s is None else _price(s.high),
                split_low=None if s is None else _price(s.low),
                split_close=None if s is None else _price(s.close),
                split_volume=None if s is None else _volume(s.volume),
            )
        if not bars:
            self._no_history(symbol, primary_exchange, "no usable adjusted bar")
        ordered = tuple(bars[s] for s in sorted(bars))
        log.info(
            "history_read",
            symbol=symbol,
            primary_exchange=primary_exchange,
            sessions=len(ordered),
            first=ordered[0].session.isoformat(),
            last=ordered[-1].session.isoformat(),
            without_split=sum(1 for b in ordered if b.split_close is None),
            without_volume=sum(1 for b in ordered if b.split_volume is None),
            split_only=len(split_by_session.keys() - bars.keys()),
            unusable=unusable,
            duplicates=duplicates,
        )
        return DailyHistory(
            instrument_id=contract.conId,
            symbol=symbol,
            primary_exchange=primary_exchange,
            fetched_at=fetched_at,
            bars=ordered,
        )

    # -------------------------------------------------------------------------- private

    @staticmethod
    def _no_history(symbol: str, primary_exchange: str, detail: str) -> NoReturn:
        log.warning(
            "history_refused",
            symbol=symbol,
            primary_exchange=primary_exchange,
            reason="no_history",
            detail=detail,
        )
        raise HistoryRefused("no_history", f"{symbol}: {detail}")

    @staticmethod
    def _broker_error(
        symbol: str, request: str, exc: RequestError, asked: str | None = None
    ) -> NoReturn:
        # Not about the stock: a farm down, a refused message rate, a permission other than for
        # one stock's market data. Failing the broker for the day is honest; refusing stock after
        # stock for it would hide it. `asked`: the symbol sent, for the listing only — the bars are
        # asked for by the listing's id.
        log.error(
            "history_failed",
            symbol=symbol,
            reason="broker_error",
            request=request,
            code=exc.code,
            detail=exc.message,
            **({} if asked is None else {"asked": asked}),
        )
        raise HistoryFailed(f"{request} for {symbol}: {exc.code} {exc.message}") from exc

    def _pace(self) -> None:
        """One request at a time, a pause after the broker's last answer (t01)."""
        if self._last_answer is not None:
            wait = HISTORY_PAUSE_S - (self._clock() - self._last_answer)
            if wait > 0:
                self._sleep(wait)

    def _listing(self, ib: IB, symbol: str, primary_exchange: str) -> Contract:
        """The one US-dollar stock listing of ``symbol`` on ``primary_exchange``, or a refusal."""
        self._pace()
        ib.RequestTimeout = self._read_timeout_s
        # The symbol the broker is sent, in each line about the listing: a class's spelling (t20).
        spelled = _broker_symbol(symbol)
        asked = Stock(spelled, "SMART", "USD", primaryExchange=primary_exchange)
        try:
            details = ib.reqContractDetails(asked)
        except RequestError as exc:
            if exc.code != _NO_DEFINITION:
                self._broker_error(symbol, "listing", exc, asked=spelled)
            details = []
        except TimeoutError as exc:
            log.error(
                "history_failed",
                symbol=symbol,
                asked=spelled,
                reason="timed_out",
                request="listing",
            )
            raise HistoryTimedOut(f"no answer for {symbol}'s listing") from exc
        except ConnectionError as exc:
            log.error("broker_not_ready", reason="connection_lost")
            raise BrokerNotReady("connection lost while resolving a listing") from exc
        finally:
            self._last_answer = self._clock()
        listings = [
            d.contract
            for d in details
            if d.contract is not None
            and d.contract.secType == "STK"
            and d.contract.currency == "USD"
            and d.contract.primaryExchange == primary_exchange
        ]
        if len(listings) != 1:
            reason: HistoryRefusal = "no_listing" if not listings else "several_listings"
            log.warning(
                "history_refused",
                symbol=symbol,
                asked=spelled,
                primary_exchange=primary_exchange,
                reason=reason,
                listings=len(listings),
            )
            raise HistoryRefused(reason, f"{symbol} on {primary_exchange}: {len(listings)} found")
        return listings[0]

    def _history(
        self, ib: IB, contract: Contract, symbol: str, duration: str, kind: str
    ) -> list[BarData] | None:
        """One kind of bars; None for the broker's "no data" — and for no permission on
        ``TRADES``, whose prices outcomes do not need. No permission on ``ADJUSTED_LAST`` refuses the
        stock as ``no_permission``, and "Unknown contract" on either as ``unknown_contract``; anything
        else raises a :class:`HistoryFailed`."""
        self._pace()
        # The request's own timeout cancels it at the gateway; the library's would not.
        ib.RequestTimeout = 0
        started = self._clock()
        try:
            bars = ib.reqHistoricalData(
                contract,
                # Empty: the broker requires it for ADJUSTED_LAST, and both kinds end today.
                endDateTime="",
                durationStr=duration,
                barSizeSetting="1 day",
                whatToShow=kind,
                useRTH=True,
                formatDate=1,
                timeout=self._read_timeout_s,
            )
        except RequestError as exc:
            message = exc.message.lower()
            if exc.code == _HISTORY_ERROR and "no data" in message:
                return None
            if exc.code == _HISTORY_ERROR and _UNKNOWN_CONTRACT in message:
                log.warning(
                    "history_refused",
                    symbol=symbol,
                    primary_exchange=contract.primaryExchange,
                    reason="unknown_contract",
                    request=kind,
                    detail=exc.message,
                )
                raise HistoryRefused("unknown_contract", f"{symbol}: {exc.message}") from exc
            if exc.code == _HISTORY_ERROR and _NO_PERMISSION in message:
                if kind == "TRADES":
                    return None  # as its "no data": the adjusted bars are kept
                log.warning(
                    "history_refused",
                    symbol=symbol,
                    primary_exchange=contract.primaryExchange,
                    reason="no_permission",
                    request=kind,
                    detail=exc.message,
                )
                raise HistoryRefused("no_permission", f"{symbol}: {exc.message}") from exc
            if exc.code == _HISTORY_ERROR and "pacing" in message:
                log.error("history_failed", symbol=symbol, reason="paced", request=kind)
                raise HistoryPaced(f"{exc.code} {exc.message}") from exc
            self._broker_error(symbol, kind, exc)
        except ConnectionError as exc:
            log.error("broker_not_ready", reason="connection_lost")
            raise BrokerNotReady("connection lost while reading history") from exc
        finally:
            self._last_answer = self._clock()
        if not bars:
            # With request errors raised, the broker's "no data" is an error; an empty list is
            # the library's own, after it cancelled the request at its time-out. Not judged by
            # the clock, which could put an answer either side of the time-out.
            log.error(
                "history_failed",
                symbol=symbol,
                reason="timed_out",
                request=kind,
                seconds=round(self._last_answer - started, 1),
            )
            raise HistoryTimedOut(f"an empty {kind} answer for {symbol}")
        return list(bars)

    def _start_read_budget(self) -> float:
        if self._read_deadline is None:
            self._read_deadline = time.monotonic() + self._read_timeout_s
        return self._read_deadline

    def _connected(self) -> IB:
        if self._ib is None:
            raise RuntimeError("IbkrConnector used outside of its context manager")
        return self._ib


def _is_notice(code: int) -> bool:
    """A broker message that is no answer to a quote: 10167, delayed data shown in place of live;
    10090, part of the data not subscribed, the rest still coming; 21xx, its data farms."""
    return code in (10090, 10167) or 2100 <= code < 2200


def _await_price(
    ib: IB, ticker: Ticker, until: float, refused: list[str], *, want_close: bool = False
) -> float:
    """The streamed ticker's price once its last trade is in, with the trade's time if that follows
    within ``QUOTE_STAMP_WAIT_S`` and, with ``want_close``, the previous close if that follows
    within ``QUOTE_CLOSE_WAIT_S`` — both counted from the trade, so the two waits overlap; at
    ``until`` (a ``time.monotonic`` time), whatever price it has — a midpoint of bid and ask, or
    NaN for none. NaN at once when the broker refuses the line (``refused``, filled as its errors
    come). A close sent as -1 or 0 has come, and is not waited for. A lost connection ends a stream
    without a word, so it is checked for and raised as ``ConnectionError``."""
    traded_at: float | None = None
    while True:
        if not ib.isConnected():
            raise ConnectionError("connection lost while waiting for a quote")
        if refused:
            # A line refused before its trade came has no price. One refused after — while its
            # time or its close was waited for — keeps the price: the extras never cost it.
            return math.nan if math.isnan(ticker.last) else ticker.marketPrice()
        now = time.monotonic()
        wait_until = until
        # The last trade, not the first price: delayed bid and ask may come before it, and their
        # midpoint is no trade (the snapshot waited for every tick).
        if not math.isnan(ticker.last):
            traded_at = now if traded_at is None else traded_at
            pending = []
            if not (ticker.lastTimestamp or ticker.delayedLastTimestamp):
                pending.append(traded_at + QUOTE_STAMP_WAIT_S)
            if want_close and math.isnan(ticker.close):
                pending.append(traded_at + QUOTE_CLOSE_WAIT_S)
            if not pending:
                return ticker.marketPrice()
            wait_until = min(until, max(pending))
        if now >= wait_until:
            return ticker.marketPrice()
        # A timeout of 0 would wait for ever: ``now`` is short of ``wait_until`` here.
        ib.waitOnUpdate(timeout=wait_until - now)


def _execution(execution_id: str) -> tuple[str, int]:
    """An execution id as the execution's own and its correction's number: the broker sends a
    correction of ``…01.01`` as ``…01.02``, alike but for the digits after the last point."""
    stem, _, number = execution_id.rpartition(".")
    return (stem, int(number)) if stem and number.isdigit() else (execution_id, 0)


def _corrected(answered: list[Fill]) -> dict[str, Fill]:
    """Each execution's latest correction, by the execution's own id: a correction replaces the
    fill it corrects."""
    latest: dict[str, tuple[int, Fill]] = {}
    for f in answered:
        stem, number = _execution(f.execution.execId)
        if stem not in latest or number > latest[stem][0]:
            latest[stem] = (number, f)
    return {stem: f for stem, (_, f) in latest.items()}


def _await_reports(ib: IB, answered: dict[str, Fill], until: float) -> dict[str, Fill]:
    """The fills answered, by the execution's own id, each as the library holds it once its
    commission report has come, or as it stands at ``until`` (a ``time.monotonic`` time). The
    reports come after the fills and update the library's own copy of each, which is the one read
    here."""
    while True:
        held = {f.execution.execId: f for f in ib.fills()}
        fills = {k: held.get(f.execution.execId, f) for k, f in answered.items()}
        if all(f.commissionReport.execId for f in fills.values()):
            return fills
        if not ib.isConnected():
            raise ConnectionError("connection lost while waiting for the fills' reports")
        now = time.monotonic()
        if now >= until:
            return fills
        ib.waitOnUpdate(timeout=until - now)


def _unread(why: str, *, reason: str) -> FillsRecord:
    log.warning("fills_unread", reason=reason, detail=why)
    return FillsRecord(unread=why)


def _unusable(symbol: str, execution_id: str, figure: str, value: float) -> None:
    log.warning(
        "fill_report_unusable",
        symbol=symbol,
        execution_id=execution_id,
        figure=figure,
        value=value,
    )


def _set(value: float) -> bool:
    """A number the broker set: finite, and not the library's mark for one it left unset."""
    return math.isfinite(value) and abs(value) < _UNSET


def _positive(value: float) -> bool:
    return _set(value) and value > 0


def _session_of(bar: BarData) -> date:
    # Daily bars carry a date; a datetime would be an intraday bar's, whose date is the session.
    return bar.date.date() if isinstance(bar.date, datetime) else bar.date


def _price(value: float) -> float | None:
    """The broker's number as a price, or None: it marks a missing one as -1, 0, NaN or the
    library's unset mark."""
    return value if _positive(value) else None


def _volume(value: float | None) -> float | None:
    """The broker's number as a volume, or None: it marks an unknown one as -1, and NaN or no value
    is no number. Unlike a price, 0 is kept — the library reads a one-shot answer's field as sent,
    with no default, so a 0 here is the broker's own (t09)."""
    return value if value is not None and math.isfinite(value) and value >= 0 else None


def _broker_symbol(symbol: str) -> str:
    """The SEC's ``symbol`` as the broker spells it (Candidates t20).

    The SEC spells a share class with a dash and the broker with a space: `BRK-B` is its `BRK B`,
    which the dash refused as no listing (Iter 4 t23: four of the fourth collection's 80). What
    is a class is :func:`~trading_agent.sec.share_class.share_class`'s rule, the universe's too.
    A preferred, unit, warrant, right or when-issued share (`CDR-PB`, the broker's `CDR PRB`;
    `XYZ-U`) is asked for as spelled, and so refused.
    """
    found = share_class(symbol)
    return f"{found.root} {found.letter}" if found else symbol
