"""The daily collection command (Iter 4 t20): one check per source, a failing source never stops
the others, a source that is off is never called, and a day ends in a verdict snapshot.

The source steps are replaced by recorded ones that store what their module would have stored —
each module has its own tests on recorded responses (t08-t10) — and the broker by a fake with the
connector's reads. The free source runs for real on recorded answers. No network, no gateway.
"""

from __future__ import annotations

import sqlite3

import ast
import io
import json
import signal
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from pydantic import SecretStr
from pathlib import Path
from typing import Any, Literal

import pytest
from structlog.testing import capture_logs

from trading_agent import collect as collect_module
from trading_agent.collect import EXIT_SOURCE_FAILED, Steps, collect
from trading_agent.config import (
    ConfigError,
    PathsConfig,
    PricesConfig,
    Settings,
    SourceSwitch,
    build_settings,
)
from trading_agent.fetch import Fetcher, Recorded, Refused, Replay
from trading_agent.ibkr import (
    BrokerUnreachable,
    DailyHistory,
    HistoryBar,
    HistoryRefused,
    HistoryTimedOut,
    Position,
)
from trading_agent.prices.listings import LIST_URL
from trading_agent.scoring.method import NEW_YORK
from trading_agent.sec import acceptance, bulk, daily, shares, tickers
from trading_agent.state.disclosure_store import (
    DailyBar,
    DisclosureStore,
    Filing,
    Insider,
    Issuer,
    Purchase,
    SharesOutstanding,
    TradeMonth,
)
from trading_agent.state.migrations import apply_disclosures_migrations

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc)  # 13:00 Kyiv, a Monday
FETCHED = datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc)
ACME, ZETA, GONE, LOST = "0000000101", "0000000102", "0000000201", "0000000202"
INSIDER = "0000000901"
BOUGHT = date(2025, 3, 3)  # a Monday
KEY = "0123456789abcdef0123456789abcdef01234567"


# ------------------------------------------------------------------------------- settings


@pytest.fixture
def settings(valid_yaml: Path, tmp_path: Path) -> Settings:
    env = tmp_path / ".env"
    env.write_text(f"IBKR_ACCOUNT_ID=DU1000001\nLOG_LEVEL=INFO\nTIINGO_API_KEY={KEY}\n")
    base = build_settings(valid_yaml, env)
    paths = PathsConfig(
        state_db=tmp_path / "state.db",
        disclosures_db=tmp_path / "disclosures.db",
        logs_dir=tmp_path / "logs",
    )
    return base.model_copy(update={"paths": paths})


def switched(settings: Settings, **switches: SourceSwitch) -> Settings:
    return settings.model_copy(
        update={"sources": settings.sources.model_copy(update=switches)}
    )


@pytest.fixture
def store(settings: Settings) -> Iterator[DisclosureStore]:
    apply_disclosures_migrations(settings.paths.disclosures_db)
    with DisclosureStore(settings.paths.disclosures_db) as s:
        yield s


# ---------------------------------------------------------------------------- the market


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return [d for d in days if d.weekday() < 5]


SESSIONS = weekdays(date(2025, 2, 3), date(2025, 5, 30))


def history(
    symbol: str,
    price: Callable[[date], float] = lambda d: 10.0,
    *,
    sessions: Sequence[date] = SESSIONS,
    spread: float = 0.02,
) -> DailyHistory:
    """A broker history: the adjusted open and close at ``price``; the split-restated range
    ``spread`` either side of it."""
    return DailyHistory(
        instrument_id=hash(symbol) % 10_000,
        symbol=symbol,
        primary_exchange="NYSE",
        fetched_at=FETCHED,
        bars=tuple(
            HistoryBar(
                session=d,
                adj_open=price(d),
                adj_close=price(d),
                split_open=price(d),
                split_high=price(d) * (1 + spread),
                split_low=price(d) * (1 - spread),
                split_close=price(d),
            )
            for d in sessions
        ),
    )


@dataclass
class FakeBroker:
    """The connector's reads; ``histories`` by symbol: a history, or what asking it raises — or a
    list of those, given in turn, the last one for every later ask."""

    positions: list[Position] = field(default_factory=list)
    histories: dict[str, DailyHistory | Exception | list[DailyHistory | Exception]] = field(
        default_factory=dict
    )
    fails: Exception | None = None
    asked: list[tuple[str, str, date]] = field(default_factory=list)
    entered: int = 0

    def __call__(self) -> FakeBroker:
        return self

    def __enter__(self) -> FakeBroker:
        self.entered += 1
        if self.fails is not None:
            raise self.fails
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def health_check(self) -> None:
        return None

    def get_positions(self) -> list[Position]:
        return self.positions

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        self.asked.append((symbol, primary_exchange, since))
        got = self.histories[symbol]
        if isinstance(got, list):
            got = got.pop(0) if len(got) > 1 else got[0]
        if isinstance(got, Exception):
            raise got
        return got


def broker_for(**companies: DailyHistory | Exception | list[DailyHistory | Exception]) -> FakeBroker:
    # The large fund rises 10% between the first session and the last; the small one 5%.
    def spy(d: date) -> float:
        return 100.0 * (1 + 0.10 * SESSIONS.index(d) / (len(SESSIONS) - 1))

    def iwm(d: date) -> float:
        return 50.0 * (1 + 0.05 * SESSIONS.index(d) / (len(SESSIONS) - 1))

    return FakeBroker(
        positions=[Position(instrument_id=1, symbol="acme", quantity=10, average_cost=9.0,
                            account_id="DU1000001")],
        histories={"SPY": history("SPY", spy), "IWM": history("IWM", iwm), **companies},
    )


# ------------------------------------------------------------------------------- the facts


@dataclass
class Facts:
    """What the recorded source steps store, and what they were asked."""

    issuers: list[Issuer] = field(default_factory=list)
    filings: list[Filing] = field(default_factory=list)
    purchases: list[Purchase] = field(default_factory=list)
    shares: list[SharesOutstanding] = field(default_factory=list)
    months: list[TradeMonth] = field(default_factory=list)
    fail: dict[str, BaseException] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    held: list[frozenset[str] | None] = field(default_factory=list)
    share_ciks: list[list[str]] = field(default_factory=list)
    afters: list[date] = field(default_factory=list)

    def steps(self) -> Steps:
        def step(name: str) -> None:
            self.calls.append(name)
            if name in self.fail:
                raise self.fail[name]

        def load_history(fetcher: Fetcher, store: DisclosureStore) -> bulk.Loaded:
            step("history")
            return bulk.Loaded(quarters=(), new_filings=0, new_purchases=0, new_trade_months=0,
                               latest="2025Q4")

        def collect_daily(fetcher: Fetcher, store: DisclosureStore, *, after: date, today: date,
                          held: frozenset[str] | None) -> daily.Collected:
            self.afters.append(after)
            step("daily")
            self.held.append(held)
            store.add_issuers(self.issuers)
            store.store_insiders([Insider(cik=INSIDER, name="A Director")])
            store.store_filings(self.filings)
            new = store.store_purchases(self.purchases)
            store.store_trade_months(self.months)
            return daily.Collected(days=(today,), filings_read=len(self.filings), new_filings=0,
                                   new_purchases=new, new_trade_months=0, unreadable=0, malformed=0,
                                   missing=0,
                                   covered_through=today)

        def refresh_tickers(fetcher: Fetcher, store: DisclosureStore, today: date) -> tickers.Applied:
            step("tickers")
            store.store_issuers([i.model_copy(update={"map_date": today}) for i in self.issuers])
            return tickers.Applied(living=0, vanished=0, newly_vanished=0, newly_living=0, newer=0,
                                   skipped_rows=0)

        def fill_acceptance(fetcher: Fetcher, store: DisclosureStore, *, limit: int) -> acceptance.Filled:
            step("acceptance")
            return acceptance.Filled(filled=0, missing=0)

        def collect_shares(fetcher: Fetcher, store: DisclosureStore, ciks: Any) -> shares.Collected:
            step("shares")
            asked = list(ciks)
            self.share_ciks.append(asked)
            store.store_shares([s for s in self.shares if s.issuer_cik in asked])
            return shares.Collected(companies=len(asked), new_counts=0, balance_sheet=0,
                                    not_reported=0, conflicting=0, unusable=0)

        return Steps(load_history=load_history, collect_daily=collect_daily,
                     fill_acceptance=fill_acceptance, refresh_tickers=refresh_tickers,
                     collect_shares=collect_shares)


def accession(n: int) -> str:
    return f"0000000001-25-{n:06d}"


def bought(
    facts: Facts,
    n: int,
    cik: str,
    *,
    ticker: str | None = "ACME",
    filed_ticker: str | None = None,
    exchange: str | None = "NYSE",
    on: date = BOUGHT,
    price: float | None = 10.0,
    transacted: date | None = None,
) -> None:
    """One director's purchase in ``cik``, accepted after the close of ``on`` and transacted then,
    or on ``transacted`` when given."""
    if all(i.cik != cik for i in facts.issuers):
        facts.issuers.append(Issuer(cik=cik, name=f"Company {cik}", ticker=ticker,
                                    exchange=exchange if ticker else None, map_date=NOW.date()))
    facts.filings.append(Filing(accession=accession(n), issuer_cik=cik, form_type="4",
                                filed_date=on, accepted_at=datetime(on.year, on.month, on.day, 22,
                                                                    tzinfo=timezone.utc)))
    facts.purchases.append(Purchase(accession=accession(n), line_no=1, owner_cik=INSIDER,
                                    role="DIRECTOR", transaction_date=transacted or on,
                                    shares=1000.0,
                                    price=price, ticker_as_filed=filed_ticker or ticker,
                                    footnotes=None, held_in_paper=None))
    facts.shares.append(SharesOutstanding(issuer_cik=cik, as_of=date(2025, 1, 31), shares=1e8,
                                          accession=None, filed_date=date(2025, 2, 10),
                                          basis="COVER"))


def opportunistic(facts: Facts) -> None:
    """The director traded in 2022, 2023 and 2024, never twice in the same month: opportunistic
    for 2025."""
    facts.months += [TradeMonth(owner_cik=INSIDER, year=y, month=m)
                     for y, m in ((2022, 1), (2023, 2), (2024, 3))]


def paced_fetcher(settings: Settings, replay: Replay) -> Fetcher:
    """A fetcher on time that moves only when it sleeps. A retry is paced like any request, so the
    calendar's retry after a 503 waits out Alpha Vantage's two seconds — forever on a clock that
    stood still."""
    moment = [0.0]

    def sleep(seconds: float) -> None:
        moment[0] += seconds

    return Fetcher(settings, replay=replay, clock=lambda: moment[0], sleep=sleep)


def run(
    settings: Settings,
    store: DisclosureStore,
    facts: Facts,
    broker: FakeBroker,
    routes: dict[str, Recorded] | None = None,
    *,
    now: datetime = NOW,
) -> tuple[bool, Replay]:
    replay = Replay(routes or {})
    fetcher = paced_fetcher(settings, replay)
    ok = collect(settings, store, fetcher=fetcher, steps=facts.steps(), broker=broker,
                 now=lambda: now)
    return ok, replay


def checks(store: DisclosureStore) -> dict[str, tuple[str, int | None, str | None]]:
    rows = store.conn.execute(
        "SELECT source, outcome, new_items, reason FROM checks ORDER BY id"
    ).fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def signals(store: DisclosureStore) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in store.conn.execute(
        "SELECT issuer_cik, label, entry_session, size_class, exit_session, early_exit, outcome, "
        "excluded_reason, first_price FROM signals ORDER BY id"
    ).fetchall()]


def exclusions(store: DisclosureStore) -> list[tuple[str, str]]:
    return [tuple(r) for r in store.conn.execute(
        "SELECT p.accession, pe.reason FROM purchase_exclusions AS pe "
        "JOIN purchases AS p ON p.id = pe.purchase_id ORDER BY p.accession"
    ).fetchall()]


# ------------------------------------------------------------------------------- the day


def test_a_day_runs_every_source_and_scores_a_purchase_end_to_end(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    # ACME: 10.00 at the entry, 11.00 from the second session after, so +10% over its window.
    entry = date(2025, 3, 4)
    acme = history("ACME", lambda d: 10.0 if d <= entry else 11.0)
    broker = broker_for(ACME=acme)
    ok, _ = run(settings, store, facts, broker)
    assert ok
    assert checks(store) == {
        "sec": ("OK", 1, None),
        # Off until ALPHAVANTAGE_API_KEY is set (Iter 6 t02); reading the calendar is t13's.
        "earnings": ("OFF", None, settings.sources.earnings.reason),
        "broker": ("OK", 3 * len(SESSIONS), None),
        "prices": ("OK", 0, None),
    }
    # The held mark comes from the broker's positions, upper case (PRD AC-08).
    assert facts.held == [frozenset({"ACME"})]
    [(cik, label, entry_session, size, exit_session, early, outcome, reason, first)] = signals(store)
    assert (cik, label, entry_session, size, early, reason) == (
        ACME, "OPPORTUNISTIC", "2025-03-04", "SMALL", 0, None
    )
    # 100M shares at 10.00 is $1B: a small company, against the small fund.
    assert exit_session == "2025-04-03"
    i = {d: SESSIONS.index(d) for d in SESSIONS}
    iwm = (1 + 0.05 * i[date(2025, 4, 3)] / (len(SESSIONS) - 1)) / (
        1 + 0.05 * i[entry] / (len(SESSIONS) - 1)
    )
    assert outcome == pytest.approx(0.10 - (iwm - 1))
    # The first price is the entry's open as traded, from the broker's split-restated bar of a
    # session no split has followed (R-2).
    assert first == 10.0
    verdicts = store.conn.execute("SELECT scope, line_id FROM verdicts ORDER BY id").fetchall()
    assert [tuple(v) for v in verdicts] == [("LIVING", None), ("ALL", None)]
    status = store.conn.execute("SELECT status FROM collections").fetchall()
    assert [tuple(s) for s in status] == [("OK",)]


def test_bars_are_read_company_by_company(
    settings: Settings, store: DisclosureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Purchases interleaved by date — ACME, ZETA, ACME, ZETA, ACME — are worked on company by
    # company, so each company's bars are read once a pass, not once a purchase, though only one
    # company's are held at a time. A first collection has thousands of companies (t23).
    facts = Facts()
    for n, (cik, ticker) in enumerate([(ACME, "ACME"), (ZETA, "ZETA")] * 2 + [(ACME, "ACME")], 1):
        bought(facts, n, cik, ticker=ticker, on=SESSIONS[SESSIONS.index(BOUGHT) + n])
    opportunistic(facts)
    reads: list[tuple[str, str]] = []
    real = store.bars_of

    def counted(instrument: str, source: Literal["BROKER", "TIINGO"]) -> list[DailyBar]:
        reads.append((instrument, source))
        return real(instrument, source)

    monkeypatch.setattr(store, "bars_of", counted)
    ok, _ = run(settings, store, facts, broker_for(ACME=history("ACME"), ZETA=history("ZETA")))
    assert ok
    found = signals(store)
    assert len(found) == 5 and all(outcome is not None for *_, outcome, _reason, _first in found)
    # Once a pass — the unsettled check, the day ranges, the signals — not once a purchase.
    assert reads.count((ACME, "BROKER")) <= 3 and reads.count((ZETA, "BROKER")) <= 3
    # The index funds are held throughout: the large one read once, for the calendar; the small
    # one once, as these small companies' benchmark.
    assert reads.count((collect_module.LARGE_INDEX, "BROKER")) == 1
    assert reads.count((collect_module.SMALL_INDEX, "BROKER")) == 1


def test_one_companys_bars_are_held_at_a_time_and_the_index_funds_throughout(
    settings: Settings, store: DisclosureStore
) -> None:
    fund = collect_module.SMALL_INDEX
    store.store_bars([
        bar for cik, symbol in ((ACME, "ACME"), (ZETA, "ZETA"), (fund, fund))
        for bar in collect_module._bars(history(symbol), cik)
    ])
    replay = Replay({})
    held = collect_module._Run(
        settings=settings, store=store, fetcher=Fetcher(settings, replay=replay), steps=Facts().steps(),
        broker=lambda: broker_for(), now=lambda: NOW, collection_id=0,
    )
    held._read(fund, "BROKER")
    held._read(ACME, "BROKER")
    held._read(ACME, "TIINGO")
    assert held.company is not None and held.company[0] == ACME and len(held.company[1]) == 2
    held._read(ZETA, "BROKER")
    # ACME's bars are let go, both sources; the fund's are kept.
    assert held.company is not None and held.company[0] == ZETA and set(held.company[1]) == {"BROKER"}
    assert set(held.funds) == {(fund, "BROKER")}
    assert held._day(ZETA, "BROKER", SESSIONS[0]) is not None


def test_a_stock_refused_for_want_of_permissions_costs_only_itself(
    settings: Settings, store: DisclosureStore
) -> None:
    # MODD on the host (t23): one stock refused so, and the broker goes on to the next.
    facts = Facts()
    bought(facts, 1, ACME)
    bought(facts, 2, ZETA, ticker="ZETA", on=SESSIONS[SESSIONS.index(BOUGHT) + 1])
    opportunistic(facts)
    denied = HistoryRefused("no_permission", "ACME: No market data permissions for NYSE STK")
    # The free source would price ACME next; not this test's business.
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    with capture_logs() as logs:
        run(quiet, store, facts, broker_for(ACME=denied, ZETA=history("ZETA")))
    assert checks(store)["broker"][0] == "OK"
    refused = [e for e in logs if e["event"] == "broker_history_refused"]
    assert [(e["ticker"], e["reason"]) for e in refused] == [("ACME", "no_permission")]
    assert store.bars_of(ZETA, "BROKER")
    (step,) = [e for e in logs if e["event"] == "broker_prices_collected"]
    assert (step["finished"], step["read"], step["refused"]) == (True, 1, {"no_permission": 1})


def test_five_stocks_in_a_row_refused_for_want_of_permissions_fail_the_broker(
    settings: Settings, store: DisclosureStore
) -> None:
    # The account has lost its permissions, more likely than five stocks each lacking them.
    facts = Facts()
    tickers = [f"T{n}" for n in range(1, collect_module.NO_PERMISSION_IN_A_ROW + 1)]
    for n, ticker in enumerate(tickers, 1):
        bought(facts, n, f"00000003{n:02d}", ticker=ticker)
    opportunistic(facts)
    denied = {t: HistoryRefused("no_permission", f"{t}: no permissions") for t in tickers}
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    run(quiet, store, facts, broker_for(**denied))
    outcome, _, reason = checks(store)["broker"]
    assert outcome == "FAILED" and reason is not None
    assert f"{len(tickers)} stocks in a row refused for want of market data permissions" in reason


@pytest.mark.parametrize(
    ("between", "outcome"),
    [("read", "OK"), ("no_history", "FAILED")],
    ids=["a stock read starts the count again", "another refusal does not"],
)
def test_only_a_stock_read_between_permission_refusals_starts_the_count_again(
    settings: Settings, store: DisclosureStore, between: str, outcome: str
) -> None:
    # One short of the limit refused, then one stock answered otherwise, then as many refused
    # again: five in a row only if the one between says nothing about permissions.
    short = collect_module.NO_PERMISSION_IN_A_ROW - 1
    facts = Facts()
    tickers = [f"T{n}" for n in range(1, 2 * short + 2)]
    for n, ticker in enumerate(tickers, 1):
        bought(facts, n, f"00000003{n:02d}", ticker=ticker)
    opportunistic(facts)
    answers: dict[str, DailyHistory | Exception] = {
        t: HistoryRefused("no_permission", f"{t}: no permissions") for t in tickers
    }
    middle = tickers[short]
    answers[middle] = (
        history(middle) if between == "read" else HistoryRefused("no_history", f"{middle}: none")
    )
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    run(quiet, store, facts, broker_for(**answers))
    assert checks(store)["broker"][0] == outcome


@pytest.mark.parametrize("in_a_row", [False, True], ids=["one stock", "stock after stock"])
def test_an_unknown_contract_refuses_the_stock_and_three_in_a_row_fail_the_broker(
    settings: Settings, store: DisclosureStore, in_a_row: bool
) -> None:
    # OPNW on 6 Dec 2026 failed the night's broker check; one stock's "Unknown contract" is that
    # stock's. Stock after stock so is the history service's trouble, not theirs.
    limit = collect_module.UNKNOWN_CONTRACT_IN_A_ROW
    facts = Facts()
    tickers = [f"T{n}" for n in range(1, limit + 2)]
    for n, ticker in enumerate(tickers, 1):
        bought(facts, n, f"00000003{n:02d}", ticker=ticker)
    opportunistic(facts)
    unknown = HistoryRefused("unknown_contract", "Unknown contract")
    answers: dict[str, DailyHistory | Exception] = {t: history(t) for t in tickers}
    for t in tickers[: limit if in_a_row else 1]:
        answers[t] = unknown
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    with capture_logs() as logs:
        run(quiet, store, facts, broker_for(**answers))
    outcome, _, reason = checks(store)["broker"]
    if in_a_row:
        assert outcome == "FAILED" and reason is not None
        assert f"{limit} stocks in a row refused as unknown contracts" in reason
    else:
        assert outcome == "OK"
        (step,) = [e for e in logs if e["event"] == "broker_prices_collected"]
        assert (step["read"], step["refused"]) == (limit, {"unknown_contract": 1})


# ------------------------------------------------------------- an empty answer (ACFN, 17 Nov)
def _empty(ticker: str) -> HistoryTimedOut:
    return HistoryTimedOut(f"an empty ADJUSTED_LAST answer for {ticker}")


def test_an_empty_answer_is_asked_again_once_and_the_second_answer_counts(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    broker = broker_for(ACME=[_empty("ACME"), history("ACME")])
    run(quiet, store, facts, broker)
    assert checks(store)["broker"][0] == "OK"
    assert [a[0] for a in broker.asked].count("ACME") == 2
    assert store.bars_of(ACME, "BROKER")


def test_one_stock_empty_twice_waits_for_the_next_collection_and_costs_only_itself(
    settings: Settings, store: DisclosureStore
) -> None:
    # ACFN on the host, 17 November 2026: one stock's history came back empty, and the whole
    # broker step failed. Now that stock waits, and the others are read.
    facts = Facts()
    bought(facts, 1, ACME)
    bought(facts, 2, ZETA, ticker="ZETA", on=SESSIONS[SESSIONS.index(BOUGHT) + 1])
    opportunistic(facts)
    today = NOW.date()
    routes = {
        LIST_URL: Recorded(body=listing_zip([("ACME", "2010-01-04", "2026-10-09")])),
        price_url("ACME", BOUGHT - collect_module.LOOKBACK, today): Recorded(body=b"[]"),
    }
    with capture_logs() as logs:
        _, replay = run(
            settings, store, facts,
            broker_for(ACME=_empty("ACME"), ZETA=history("ZETA")), routes,
        )  # fmt: skip
    assert checks(store)["broker"][0] == "OK"
    assert store.bars_of(ZETA, "BROKER") and not store.bars_of(ACME, "BROKER")
    (timed_out,) = [e for e in logs if e["event"] == "broker_history_timed_out"]
    assert (timed_out["ticker"], timed_out["attempts"]) == ("ACME", 2)
    (step,) = [e for e in logs if e["event"] == "broker_prices_collected"]
    assert (step["finished"], step["read"], step["timed_out"]) == (True, 1, 1)
    # Not sent to the free source, whose symbols are counted: the broker is asked again tomorrow.
    assert price_url("ACME", BOUGHT - collect_module.LOOKBACK, today) not in sent(replay)


def test_stocks_in_a_row_empty_twice_each_fail_the_broker(
    settings: Settings, store: DisclosureStore
) -> None:
    limit = collect_module.TIMED_OUT_IN_A_ROW
    facts = Facts()
    tickers = [f"T{n}" for n in range(1, limit + 1)]
    for n, ticker in enumerate(tickers, 1):
        bought(facts, n, f"00000004{n:02d}", ticker=ticker)
    opportunistic(facts)
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    run(quiet, store, facts, broker_for(**{t: _empty(t) for t in tickers}))
    outcome, _, reason = checks(store)["broker"]
    assert outcome == "FAILED" and reason is not None
    assert f"{limit} stocks in a row came back empty, twice each" in reason


def test_any_answer_from_the_broker_starts_the_empty_count_again(
    settings: Settings, store: DisclosureStore
) -> None:
    short = collect_module.TIMED_OUT_IN_A_ROW - 1
    facts = Facts()
    tickers = [f"T{n}" for n in range(1, 2 * short + 2)]
    for n, ticker in enumerate(tickers, 1):
        bought(facts, n, f"00000004{n:02d}", ticker=ticker)
    opportunistic(facts)
    answers: dict[str, DailyHistory | Exception | list[DailyHistory | Exception]] = {
        t: _empty(t) for t in tickers
    }
    middle = tickers[short]
    answers[middle] = HistoryRefused("no_history", f"{middle}: none")  # an answer, if a refusal
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    run(quiet, store, facts, broker_for(**answers))
    assert checks(store)["broker"][0] == "OK"


def test_an_index_fund_empty_twice_still_fails_the_broker(
    settings: Settings, store: DisclosureStore
) -> None:
    # The index funds are the calendar and the benchmark: an empty answer there is not waited out.
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    broker = broker_for(ACME=history("ACME"))
    broker.histories["SPY"] = _empty("SPY")
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="not this test's"))
    run(quiet, store, facts, broker)
    assert checks(store)["broker"][0] == "FAILED"


def test_companies_the_failed_broker_never_reached_are_not_sent_to_the_free_source(
    settings: Settings, store: DisclosureStore
) -> None:
    # On 17 October the broker stopped at one stock, and 1,640 living companies queued for the
    # free source's 500 symbols a month (t23). The refused ones may go; the unreached may not.
    limit = collect_module.NO_PERMISSION_IN_A_ROW
    facts = Facts()
    tickers = [f"T{n}" for n in range(1, limit + 2)]  # the last is never asked
    for n, ticker in enumerate(tickers, 1):
        bought(facts, n, f"00000003{n:02d}", ticker=ticker)
    opportunistic(facts)
    denied = {t: HistoryRefused("no_permission", f"{t}: no permissions") for t in tickers}
    today = NOW.date()
    routes = {
        LIST_URL: Recorded(body=listing_zip([(t, "2010-01-04", "2026-10-09") for t in tickers])),
        **{price_url(t, BOUGHT - collect_module.LOOKBACK, today): Recorded(body=b"[]")
           for t in tickers},
    }
    with capture_logs() as logs:
        _, replay = run(settings, store, facts, broker_for(**denied), routes)
    assert checks(store)["broker"][0] == "FAILED"
    (prices,) = [e for e in logs if e["event"] == "prices_collected"]
    assert prices["living"] == limit
    assert price_url(tickers[-1], BOUGHT - collect_module.LOOKBACK, today) not in sent(replay)


def test_the_limits_the_free_source_is_asked_under_are_logged_before_it_is_asked(
    settings: Settings, store: DisclosureStore
) -> None:
    # A limit the file sets stays beside a paid plan: the plan's name alone would not show that
    # the paid month is asked at the free plan's pace (t25).
    power = settings.model_copy(
        update={"prices": PricesConfig(plan="power", max_requests_per_hour=50)}
    )
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    with capture_logs() as logs:
        run(power, store, facts, broker_for(ACME=history("ACME")))
    (plan,) = [e for e in logs if e["event"] == "prices_plan"]
    assert (plan["plan"], plan["per_hour"], plan["per_day"], plan["symbols_per_month"]) == (
        "power", 50, 100_000, 110_328
    )
    events = [e["event"] for e in logs]
    assert events.index("prices_plan") < events.index("prices_collected")


def test_a_second_day_decides_nothing_twice(settings: Settings, store: DisclosureStore) -> None:
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    broker = broker_for(ACME=history("ACME"))
    run(settings, store, facts, broker)
    first = signals(store)
    ok, _ = run(settings, store, facts, broker)
    assert ok and signals(store) == first
    assert store.conn.execute("SELECT COUNT(*) FROM signal_purchases").fetchone()[0] == 1


@pytest.mark.parametrize(
    ("source", "inject"),
    [
        ("sec", lambda facts, broker: facts.fail.update(
            daily=Refused("sec", "https://www.sec.gov/x", 503))),
        ("sec", lambda facts, broker: facts.fail.update(shares=bulk.DataSetUnreadable("cut"))),
        ("sec", lambda facts, broker: facts.fail.update(
            daily=daily.DayUnreadable("580 of the 580 Form 4s fetched for 2026-10-23"))),
        ("broker", lambda facts, broker: setattr(broker, "fails", BrokerUnreachable("down"))),
    ],
)
def test_a_failed_source_leaves_the_others_running_and_the_day_failed(
    settings: Settings, store: DisclosureStore, source: str, inject: Callable[[Facts, FakeBroker], None]
) -> None:
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    broker = broker_for(ACME=history("ACME"))
    inject(facts, broker)
    with capture_logs() as logs:
        ok, _ = run(settings, store, facts, broker)
    assert not ok
    found = checks(store)
    assert found[source][0] == "FAILED" and found[source][2]
    assert all(outcome in ("OK", "OFF") for s, (outcome, _, _) in found.items() if s != source)
    assert {"sec", "broker", "prices", "earnings"} == set(found)
    assert any(e["event"] == "source_failed" and e["source"] == source for e in logs)
    assert store.conn.execute("SELECT status FROM collections").fetchone()[0] == "FAILED"
    # A failed check is never shown as an empty one (AC-06): it carries no count.
    assert found[source][1] is None


def test_a_day_that_could_not_be_read_is_asked_again_from_the_same_day(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    run(settings, store, facts, broker_for())
    facts.fail["daily"] = daily.DayUnreadable("580 of the 580 Form 4s listed for 2026-10-13")
    run(settings, store, facts, broker_for(), now=NOW + timedelta(days=1))
    del facts.fail["daily"]
    run(settings, store, facts, broker_for(), now=NOW + timedelta(days=2))
    # The failed collection moved no cursor: the third asks from where the first stopped.
    assert facts.afters[2] == facts.afters[1] > facts.afters[0]


def test_the_broker_down_leaves_no_held_mark(settings: Settings, store: DisclosureStore) -> None:
    facts = Facts()
    bought(facts, 1, ACME)
    broker = broker_for()
    broker.fails = BrokerUnreachable("down")
    run(settings, store, facts, broker)
    # Nothing claims to be held when the broker could not be read (PRD AC-08).
    assert facts.held == [None]


def test_a_source_that_is_off_is_never_called_and_shows_as_off_since_its_first_collection(
    settings: Settings, store: DisclosureStore
) -> None:
    quiet = switched(settings, sec=SourceSwitch(enabled=False, reason="owner's pause"))
    facts = Facts()
    ok, _ = run(quiet, store, facts, broker_for())
    assert ok
    assert not {"history", "daily", "tickers", "acceptance", "shares"} & set(facts.calls)
    assert checks(store)["sec"] == ("OFF", None, "owner's pause")
    first = store.off_since("sec")
    run(quiet, store, facts, broker_for(), now=NOW + timedelta(days=1))
    assert store.off_since("sec") == first


def test_the_broker_off_is_never_entered(settings: Settings, store: DisclosureStore) -> None:
    quiet = switched(settings, broker=SourceSwitch(enabled=False, reason="gateway moved"))
    broker = broker_for()
    ok, _ = run(quiet, store, Facts(), broker)
    assert ok and broker.entered == 0
    assert checks(store)["broker"] == ("OFF", None, "gateway moved")


def test_congressional_trades_are_no_longer_collected(
    settings: Settings, store: DisclosureStore
) -> None:
    # Retired 2026-10-24 (ADR 0019): no House or Senate check, no request to either chamber, and
    # the tables they filled — kept, with their rows — grow no more.
    ok, replay = run(settings, store, Facts(), broker_for())
    assert ok
    assert not {"house", "senate"} & set(checks(store))
    assert not any(host in r.url for r in replay.seen for host in ("house.gov", "senate.gov"))
    tables = ("congressional_reports", "congressional_trades")
    assert [store.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables] == [0, 0]


def test_a_day_still_reads_beside_the_checks_of_the_retired_chambers(
    settings: Settings, store: DisclosureStore
) -> None:
    # A file collected before the retirement holds House and Senate checks; nothing reads them by
    # name now, and they stop nothing — not the collection, not "N new since" of the sources left.
    old = store.start_collection()
    store.conn.execute(
        "INSERT INTO checks (collection_id, source, checked_at, outcome, reason, new_items) "
        "VALUES (?, 'house', '2026-10-20T03:40:00+00:00', 'FAILED', 'index refused', NULL), "
        "(?, 'senate', '2026-10-20T03:40:01+00:00', 'OFF', 'refuses automated access', NULL)",
        (old, old),
    )
    store.conn.commit()
    store.finish_collection(old, "FAILED")
    ok, _ = run(settings, store, Facts(), broker_for())
    assert ok
    [latest, earlier] = store.recent_collections(2)
    assert latest.status == "OK" and latest.failed == ()
    assert earlier.failed == (("house", "index refused"),)  # the Log tab words it as text


def test_an_index_fund_refused_fails_the_broker(settings: Settings, store: DisclosureStore) -> None:
    broker = broker_for()
    broker.histories["IWM"] = HistoryRefused("no_listing", "IWM on ARCA")
    ok, _ = run(settings, store, Facts(), broker)
    assert not ok and checks(store)["broker"][0] == "FAILED"


# ---------------------------------------------------------------------- the method's facts


def test_a_purchase_on_a_weekend_is_not_a_session(settings: Settings, store: DisclosureStore) -> None:
    facts = Facts()
    bought(facts, 1, ACME, on=date(2025, 3, 8))  # a Saturday
    opportunistic(facts)
    run(settings, store, facts, broker_for(ACME=history("ACME")))
    assert exclusions(store) == [(accession(1), "NOT_A_SESSION")]
    assert signals(store) == []


def test_a_price_outside_the_brokers_range_waits_for_prices_as_traded(
    settings: Settings, store: DisclosureStore
) -> None:
    # Filed at 12.50 on a day the broker's split-restated range is 9.80-10.20: a split since, or no
    # market price. The broker's bars cannot tell, so nothing is excluded on them (R-2).
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="owner's pause"))
    facts = Facts()
    bought(facts, 1, ACME, price=12.5)
    opportunistic(facts)
    run(quiet, store, facts, broker_for(ACME=history("ACME")))
    assert exclusions(store) == [] and signals(store) == []


def test_a_wide_day_is_not_settled_by_the_broker(settings: Settings, store: DisclosureStore) -> None:
    # High 1.3 times the low: a 5-for-4 split could hide inside it (SPLIT_GUARD).
    quiet = switched(settings, prices=SourceSwitch(enabled=False, reason="owner's pause"))
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    run(quiet, store, facts, broker_for(ACME=history("ACME", spread=0.13)))
    assert exclusions(store) == [] and signals(store) == []


def test_an_unclassified_purchase_is_counted_and_never_priced(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    bought(facts, 1, ACME, price=12.5)  # no trade months: unclassified
    broker = broker_for(ACME=history("ACME"))
    ok, replay = run(settings, store, facts, broker)
    assert ok
    assert [a for a in broker.asked if a[0] == "ACME"] == []
    assert sent(replay) == []
    left = store.left_out_purchases(1)
    assert [(x.reason, x.purchases) for x in left] == [("UNCLASSIFIED", 1)]


def test_a_purchase_dated_after_its_filing_is_counted_and_never_priced(
    settings: Settings, store: DisclosureStore
) -> None:
    # O19: filed in 2026, typed ten years on — no day's prices could check it.
    facts = Facts()
    bought(facts, 1, ACME, transacted=BOUGHT.replace(year=BOUGHT.year + 10))
    opportunistic(facts)
    broker = broker_for(ACME=history("ACME"))
    ok, replay = run(settings, store, facts, broker)
    assert ok
    assert exclusions(store) == [(accession(1), "DATED_AFTER_FILING")]
    assert [a for a in broker.asked if a[0] == "ACME"] == []
    assert sent(replay) == []
    left = {x.reason: x.purchases for x in store.left_out_purchases(1)}
    assert left["DATED_AFTER_FILING"] == 1 and signals(store) == []


def test_a_purchase_the_scoring_code_refuses_does_not_stop_the_others(
    settings: Settings, store: DisclosureStore
) -> None:
    # Dated before the calendar's first session: the calendar refuses it, and only it.
    facts = Facts()
    bought(facts, 1, ACME, on=date(2024, 6, 3))
    bought(facts, 2, ACME)
    opportunistic(facts)
    facts.months.append(TradeMonth(owner_cik=INSIDER, year=2021, month=4))
    with capture_logs() as logs:
        ok, _ = run(settings, store, facts, broker_for(ACME=history("ACME")))
    assert ok
    assert [e["accession"] for e in logs if e["event"] == "purchase_unscorable"] == [accession(1)]
    assert len(signals(store)) == 1


# ------------------------------------------------------------------------ the free source


def listing_zip(rows: Sequence[tuple[str, str, str]]) -> bytes:
    """The free source's list of tickers; a row still trading dates it, as the real one does."""
    rows = [*rows, ("FILL", "2000-01-03", "2026-10-09")]
    text = "ticker,exchange,assetType,priceCurrency,startDate,endDate\n" + "".join(
        f"{t},PINK,Stock,USD,{a},{b}\n" for t, a, b in rows
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("supported_tickers.csv", text)
    return buffer.getvalue()


def tiingo_bars(price: Callable[[date], float], sessions: Sequence[date]) -> bytes:
    return json.dumps([
        {"date": f"{d.isoformat()}T00:00:00.000Z", "open": price(d), "high": price(d) * 1.02,
         "low": price(d) * 0.98, "close": price(d), "adjOpen": price(d), "adjClose": price(d)}
        for d in sessions
    ]).encode()


def price_url(ticker: str, first: date, last: date) -> str:
    return (f"https://api.tiingo.com/tiingo/daily/{ticker}/prices"
            f"?startDate={first.isoformat()}&endDate={last.isoformat()}")


def sent(replay: Replay) -> list[str]:
    return [r.url for r in replay.seen if r.url != LIST_URL]


def test_a_vanished_company_is_priced_by_the_free_source_and_scored(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    bought(facts, 1, GONE, ticker=None, filed_ticker="GONE")
    opportunistic(facts)
    # Delisted on 2025-03-20 at 5.00, inside its window: an early exit (O12).
    last = date(2025, 3, 20)
    sessions = [d for d in SESSIONS if d <= last]
    routes = {
        LIST_URL: Recorded(body=listing_zip([("GONEQ", "2010-01-04", last.isoformat())])),
        price_url("GONEQ", BOUGHT - collect_module.LOOKBACK, last): Recorded(
            body=tiingo_bars(lambda d: 10.0 if d <= date(2025, 3, 4) else 5.0, sessions)
        ),
    }
    ok, replay = run(settings, store, facts, broker_for(), routes)
    assert ok
    assert sent(replay) == [price_url("GONEQ", BOUGHT - collect_module.LOOKBACK, last)]
    [(cik, _, _, size, exit_session, early, outcome, reason, first)] = signals(store)
    assert (cik, size, exit_session, early, reason, first) == (
        GONE, "SMALL", "2025-03-20", 1, None, 10.0
    )
    assert outcome < -0.4


def test_vanished_pricing_stops_three_months_after_the_first_collection(
    settings: Settings, store: DisclosureStore
) -> None:
    store.conn.execute(
        "INSERT INTO collections (started_at, finished_at, status) VALUES (?, ?, 'OK')",
        ((NOW - timedelta(days=95)).isoformat(), (NOW - timedelta(days=95)).isoformat()),
    )
    store.conn.commit()
    facts = Facts()
    bought(facts, 1, GONE, ticker=None, filed_ticker="GONE")
    opportunistic(facts)
    ok, replay = run(settings, store, facts, broker_for())
    assert ok and replay.seen == []
    # Reported as missing, never waited for (PRD N5): a signal with no price at all.
    [row] = signals(store)
    assert (row[0], row[7]) == (GONE, "NO_PRICE")


def test_the_free_source_serves_vanished_and_living_companies_in_turn(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    bought(facts, 1, GONE, ticker=None, filed_ticker="GONE")
    bought(facts, 2, LOST, ticker=None, filed_ticker="LOST", on=date(2025, 3, 5))
    bought(facts, 3, ZETA, ticker="ZETA", exchange="OTC", on=date(2025, 3, 4))
    opportunistic(facts)
    today = NOW.date()
    routes = {
        LIST_URL: Recorded(body=listing_zip([("GONE", "2010-01-04", "2025-12-31"),
                                             ("LOST", "2010-01-04", "2025-12-31"),
                                             ("ZETA", "2010-01-04", "2026-10-09")])),
        price_url("GONE", BOUGHT - collect_module.LOOKBACK, date(2025, 12, 31)): Recorded(body=b"[]"),
        price_url("LOST", date(2025, 3, 5) - collect_module.LOOKBACK, date(2025, 12, 31)): Recorded(body=b"[]"),
        price_url("ZETA", date(2025, 3, 4) - collect_module.LOOKBACK, today): Recorded(body=b"[]"),
    }
    _, replay = run(settings, store, facts, broker_for(), routes)
    # Vanished, living, vanished (tracker O14); ZETA trades over the counter, which the broker is
    # not asked about, so the free source prices it as traded (R-2).
    assert [u.split("/")[5] for u in sent(replay)] == ["GONE", "ZETA", "LOST"]


def test_a_company_the_broker_refuses_goes_to_the_free_source(
    settings: Settings, store: DisclosureStore
) -> None:
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    broker = broker_for(ACME=HistoryRefused("no_listing", "ACME on NYSE"))
    today = NOW.date()
    routes = {
        LIST_URL: Recorded(body=listing_zip([("ACME", "2010-01-04", "2026-10-09")])),
        price_url("ACME", BOUGHT - collect_module.LOOKBACK, today): Recorded(
            body=tiingo_bars(lambda d: 10.0, SESSIONS)
        ),
    }
    with capture_logs() as logs:
        ok, replay = run(settings, store, facts, broker, routes)
    assert ok
    assert any(e["event"] == "broker_history_refused" for e in logs)
    assert sent(replay) == [price_url("ACME", BOUGHT - collect_module.LOOKBACK, today)]
    # Priced as traded by the free source, and its adjusted prices score it: the broker has none.
    [row] = signals(store)
    assert row[0] == ACME and row[6] is not None


# --------------------------------------------------------------------- the command itself


def test_main_exits_non_zero_when_a_source_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = Facts()
    facts.fail["daily"] = daily.DayUnreadable("580 of the 580 Form 4s fetched for 2026-10-23")
    broker = broker_for()
    names: list[str] = []
    # A file that still holds the keys retired with congressional trades (ADR 0019).
    old_file = settings.model_copy()
    old_file._retired_keys = ("congress", "sources.house")  # as the loader sets it
    monkeypatch.setattr(collect_module, "load_settings", lambda: old_file)
    monkeypatch.setattr(
        collect_module, "setup_logging", lambda _d, _l, process: names.append(process)
    )
    real = collect_module.collect

    def recorded(settings: Settings, store: DisclosureStore, *, fetcher: Fetcher) -> bool:
        return real(settings, store, fetcher=fetcher, steps=facts.steps(), broker=broker,
                    now=lambda: NOW)

    monkeypatch.setattr(collect_module, "collect", recorded)
    with capture_logs() as logs:
        assert collect_module.main() == EXIT_SOURCE_FAILED
    assert names == ["collect"]  # its own file, apart from the cycle's (Iter 6 t06)
    # It never opens the position state file (PRD N7).
    assert not settings.paths.state_db.exists()
    assert settings.paths.disclosures_db.exists()
    # The retired keys are named once the log is set up, before the collection begins.
    events = [e["event"] for e in logs]
    assert events.index("settings_keys_retired") < events.index("collection_started")
    [retired] = [e for e in logs if e["event"] == "settings_keys_retired"]
    assert retired["keys"] == ["congress", "sources.house"]


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(("." * node.level) + node.module)
        elif isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
    return found


def test_the_collection_never_imports_the_position_state() -> None:
    found = _imports(ROOT / "src" / "trading_agent" / "collect.py")
    assert not {".state.store", "trading_agent.state.store", ".main", "trading_agent.main"} & found
    assert ".state.migrations" in found  # for its own chain only: apply_disclosures_migrations


def test_main_imports_none_of_the_collections_modules() -> None:
    found = _imports(ROOT / "src" / "trading_agent" / "main.py")
    new = {"collect", "sec", "prices", "scoring", "fetch", "verdicts", "scorecard",
           "set_line", "state.disclosure_store"}
    assert not {f for f in found if f.lstrip(".").removeprefix("trading_agent.") in new}


def test_nothing_reads_pdfs_any_more() -> None:
    # The PDF reader came with the House's reports and left with them (ADR 0019): no module imports
    # it, and the project does not depend on it.
    src = ROOT / "src" / "trading_agent"
    assert not list((src / "congress").glob("*.py"))
    importers = [
        p for p in src.rglob("*.py") if any(m.split(".")[0] == "pypdf" for m in _imports(p))
    ]
    assert importers == []
    assert "pypdf" not in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


# ------------------------------------------------------------------- the review of PR #66


def test_a_company_priced_by_the_free_source_alone_is_asked_again_until_its_window_passed(
    settings: Settings, store: DisclosureStore
) -> None:
    # The broker refuses ACME. Day one is 2025-03-20, after the entry and before the exit: the
    # free source's bars end that day, which must not read as "no price" (NO_PRICE is final).
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    broker = broker_for(ACME=HistoryRefused("no_listing", "ACME on NYSE"))
    first = BOUGHT - collect_module.LOOKBACK
    early = datetime(2025, 3, 20, 22, tzinfo=timezone.utc)
    routes = {
        LIST_URL: Recorded(body=listing_zip([("ACME", "2010-01-04", "2026-10-09")])),
        price_url("ACME", first, early.date()): Recorded(body=tiingo_bars(lambda d: 10.0, SESSIONS)),
        price_url("ACME", first, NOW.date()): Recorded(body=tiingo_bars(lambda d: 10.0, SESSIONS)),
    }
    run(settings, store, facts, broker, routes, now=early)
    [row] = signals(store)
    assert (row[6], row[7], row[8]) == (None, None, 10.0)  # open, its first price recorded
    _, replay = run(settings, store, facts, broker, routes, now=NOW)
    assert sent(replay) == [price_url("ACME", first, NOW.date())]
    [row] = signals(store)
    assert row[6] is not None and row[4] == "2025-04-03"


def test_an_unpriced_purchase_joining_a_decided_signal_leaves_its_outcome(
    settings: Settings, store: DisclosureStore
) -> None:
    # ACME's signal is scored from the broker's bars while it trades; it then vanishes, and past
    # the free source's three months a second purchase for the same entry has no price at all.
    store.conn.execute(
        "INSERT INTO collections (started_at, finished_at, status) VALUES (?, ?, 'OK')",
        ((NOW - timedelta(days=95)).isoformat(), (NOW - timedelta(days=95)).isoformat()),
    )
    store.conn.commit()
    facts = Facts()
    bought(facts, 1, ACME)
    opportunistic(facts)
    broker = broker_for(ACME=history("ACME"))
    run(settings, store, facts, broker)
    [scored] = signals(store)
    assert scored[6] is not None
    facts.issuers = [i.model_copy(update={"ticker": None, "exchange": None}) for i in facts.issuers]
    # Filed with its old ticker, so it is not NO_COMPANY; outside the broker's range, so unsettled.
    bought(facts, 2, ACME, ticker=None, filed_ticker="ACME", price=12.5)
    run(settings, store, facts, broker, now=NOW + timedelta(days=1))
    [after] = signals(store)
    assert after[6] == scored[6] and after[7] is None
    # The second purchase did join it, as unpriced: the case the review of PR #66 found.
    assert store.conn.execute("SELECT COUNT(*) FROM signal_purchases").fetchone()[0] == 2


def test_a_refused_model_is_a_fault_not_an_outage(settings: Settings, store: DisclosureStore) -> None:
    # A ValueError — a model or a store invariant refusing — stops the collection, recorded failed.
    facts = Facts()
    facts.fail["daily"] = ValueError("a field the model refuses")
    with pytest.raises(ValueError, match="model refuses"):
        run(settings, store, facts, broker_for())
    assert store.conn.execute("SELECT status FROM collections").fetchone()[0] == "FAILED"


def test_a_stop_by_systemd_is_recorded_and_logged_not_left_running(
    settings: Settings, store: DisclosureStore
) -> None:
    # `systemctl stop` or the unit's time limit sends SIGTERM, which shutdown turns into SystemExit.
    facts = Facts()
    facts.fail["daily"] = SystemExit(128 + signal.SIGTERM)
    with capture_logs() as logs, pytest.raises(SystemExit):
        run(settings, store, facts, broker_for())
    assert store.conn.execute("SELECT status FROM collections").fetchone()[0] == "FAILED"
    [stopped] = [e for e in logs if e["event"] == "collection_stopped"]
    assert stopped["signal"] == "SystemExit" and stopped["log_level"] == "warning"


def test_main_exits_3_when_the_settings_do_not_load(monkeypatch: pytest.MonkeyPatch) -> None:
    # Uncaught, Python would exit 1 — which the unit and the runbook read as a source failing.
    def refused() -> Settings:
        raise ConfigError("paths.logs_dir: not writable")

    monkeypatch.setattr(collect_module, "load_settings", refused)
    with capture_logs() as logs:
        assert collect_module.main() == collect_module.EXIT_FATAL
    assert [e["event"] for e in logs] == ["fatal"]


FIXTURES_AV = Path(__file__).parent / "fixtures" / "alphavantage"
AV_SENT = "https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=3month&apikey=***"


def _with_earnings_key(settings: Settings) -> Settings:
    secrets = settings.secrets.model_copy(update={"alphavantage_api_key": SecretStr("AVKEY")})
    sources = settings.sources.model_copy(update={"earnings": SourceSwitch()})
    return settings.model_copy(update={"secrets": secrets, "sources": sources})


def test_the_earnings_calendar_is_read_and_kept_with_its_day(
    settings: Settings, store: DisclosureStore
) -> None:
    body = (FIXTURES_AV / "earnings_calendar_3month.csv").read_bytes()
    with capture_logs() as logs:
        ok, replay = run(_with_earnings_key(settings), store, Facts(), broker_for(),
                         {AV_SENT: Recorded(body=body)})
    assert ok
    outcome, new_items, _reason = checks(store)["earnings"]
    assert (outcome, new_items) == ("OK", 27)  # all new: no calendar was kept before
    assert store.earnings_read_on() == NOW.astimezone(NEW_YORK).date()
    assert any(r.symbol == "BRK.B" for r in store.earnings_calendar())
    assert [seen.sent_url.endswith("apikey=AVKEY") for seen in replay.seen] == [True]
    assert any(e["event"] == "earnings_calendar_read" and e["rows"] == 27 for e in logs)


def test_the_same_calendar_the_next_day_brings_nothing_new(
    settings: Settings, store: DisclosureStore
) -> None:
    body = (FIXTURES_AV / "earnings_calendar_3month.csv").read_bytes()
    keyed = _with_earnings_key(settings)
    run(keyed, store, Facts(), broker_for(), {AV_SENT: Recorded(body=body)})
    run(keyed, store, Facts(), broker_for(), {AV_SENT: Recorded(body=body)},
        now=NOW + timedelta(days=1))
    assert checks(store)["earnings"][:2] == ("OK", 0)


def test_a_source_down_fails_the_check_and_keeps_the_calendar(
    settings: Settings, store: DisclosureStore
) -> None:
    good = (FIXTURES_AV / "earnings_calendar_3month.csv").read_bytes()
    keyed = _with_earnings_key(settings)
    run(keyed, store, Facts(), broker_for(), {AV_SENT: Recorded(body=good)})
    ok, _ = run(keyed, store, Facts(), broker_for(), {AV_SENT: Recorded(status=503)},
                now=NOW + timedelta(days=1))
    assert not ok
    assert checks(store)["earnings"][0] == "FAILED"
    assert len(store.earnings_calendar()) == 27


def test_a_refusal_sent_as_a_calendar_fails_the_check_and_keeps_the_calendar(
    settings: Settings, store: DisclosureStore
) -> None:
    good = (FIXTURES_AV / "earnings_calendar_3month.csv").read_bytes()
    refused = (FIXTURES_AV / "error_no_key.csv").read_bytes()
    keyed = _with_earnings_key(settings)
    run(keyed, store, Facts(), broker_for(), {AV_SENT: Recorded(body=good)})
    kept = store.earnings_calendar()
    ok, _ = run(keyed, store, Facts(), broker_for(), {AV_SENT: Recorded(body=refused)},
                now=NOW + timedelta(days=1))
    assert not ok
    outcome, _, reason = checks(store)["earnings"]
    assert outcome == "FAILED" and reason is not None and "E,r,r,o,r" in reason
    assert store.earnings_calendar() == kept
    assert store.earnings_read_on() == NOW.astimezone(NEW_YORK).date()


def test_a_collection_shows_a_sign_of_life_from_its_start(
    settings: Settings, store: DisclosureStore
) -> None:
    run(settings, store, Facts(), broker_for())
    assert store.conn.execute("SELECT alive_at IS NOT NULL FROM collections").fetchall() == [(1,)]


def test_a_collection_marks_itself_alive_at_most_once_a_minute(
    settings: Settings, store: DisclosureStore
) -> None:
    moments = iter([NOW + timedelta(seconds=s) for s in (0, 30, 61, 62)])
    collection = store.start_collection()
    started = store.conn.execute("SELECT alive_at FROM collections").fetchone()[0]
    assert started is not None  # alive from its first moment
    beats = collect_module._Run(  # noqa: SLF001 -- the beat's own rule, apart from a whole day
        settings, store, Fetcher(settings), Steps(), broker_for, lambda: next(moments), collection
    )
    seen = []
    for _ in range(4):
        beats.alive()
        seen.append(store.conn.execute("SELECT alive_at FROM collections").fetchone()[0])
    assert seen[0] != started and seen[1] == seen[0] and seen[2] != seen[1] and seen[3] == seen[2]


def test_a_beat_that_cannot_be_written_is_let_go_and_logged(
    settings: Settings, store: DisclosureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    collection = store.start_collection()
    beats = collect_module._Run(  # noqa: SLF001
        settings, store, Fetcher(settings), Steps(), broker_for, lambda: NOW, collection
    )

    def busy(_collection_id: int) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "touch_collection", busy)
    with capture_logs() as logs:
        beats.alive()
    assert [e["event"] for e in logs] == ["collection_alive_missed"]


def test_every_request_a_collection_sends_is_a_sign_of_life(
    settings: Settings, store: DisclosureStore
) -> None:
    body = (FIXTURES_AV / "earnings_calendar_3month.csv").read_bytes()
    calls: list[str] = []
    replay = Replay({AV_SENT: Recorded(body=body)})
    fetcher = paced_fetcher(_with_earnings_key(settings), replay)
    fetcher.on_send(lambda: calls.append("beat"))
    from trading_agent.earnings.calendar import read_calendar

    read_calendar(fetcher)
    assert calls == ["beat"]
