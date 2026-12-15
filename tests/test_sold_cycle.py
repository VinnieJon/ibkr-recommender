"""The cycle's steps for the watches (post-sale watch t04b; sad.md §6): pricing at the broker within
its time, the exchange from ``disclosures.db``, and what the Log tab records. Synthetic values."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from trading_agent.config import Settings, build_settings
from trading_agent.ibkr import (
    BrokerNotReady,
    DailyHistory,
    HistoryBar,
    HistoryRefused,
    HistoryTimedOut,
    Quote,
)
from trading_agent.reentry import SoldCells
from trading_agent.reentry.state import WatchState
from trading_agent.sold import (
    NO_ID,
    OUT_OF_TIME,
    decide,
    exchanges_for,
    history_symbol,
    price_watches,
)
from trading_agent.state.disclosure_store import DisclosureStore, Issuer
from trading_agent.state.migrations import apply_disclosures_migrations, apply_migrations
from trading_agent.state.sold_store import SoldWatches
from trading_agent.state.store import Holding, StateStore

ACCOUNT = "DU1000001"
NOW = datetime(2026, 11, 20, 15, 45, tzinfo=UTC)  # Friday 10:45 New York
SOLD_ON = date(2026, 11, 16)


def _watch(**change: object) -> WatchState:
    base: dict[str, object] = {
        "symbol": "RUNE",
        "sold_on": SOLD_ON,
        "sale_price": 225.0,
        "avg_cost": 205.0,
        "instrument_id": 10079,
        "exchange": "NASDAQ",
        "started_at": NOW - timedelta(days=3),
    }
    return WatchState(**{**base, **change})  # type: ignore[arg-type]


def _bar(day: date, low: float, close: float) -> HistoryBar:
    return HistoryBar(
        session=day, adj_open=close, adj_close=close, split_low=low, split_close=close
    )


class Broker:
    """Two reads, each answer or failure by symbol or id; every call kept."""

    def __init__(self) -> None:
        self.quotes: dict[int, float | None] = {10079: 221.0}
        self.histories: dict[str, DailyHistory | Exception] = {}
        self.quote_error: Exception | None = None
        self.calls: list[tuple[str, object]] = []

    def get_quote(self, instrument_id: int, *, previous_close: bool = False) -> Quote:
        self.calls.append(("quote", instrument_id))
        if self.quote_error is not None:
            raise self.quote_error
        price = self.quotes.get(instrument_id)
        return Quote(instrument_id=instrument_id, price=price, as_of=NOW if price else None)

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        self.calls.append(("history", (symbol, primary_exchange, since)))
        found = self.histories[symbol]
        if isinstance(found, Exception):
            raise found
        return found


def _history(symbol: str = "RUNE", instrument_id: int = 10079) -> DailyHistory:
    return DailyHistory(
        instrument_id=instrument_id,
        symbol=symbol,
        primary_exchange="NASDAQ",
        fetched_at=NOW,
        bars=(_bar(SOLD_ON, 219.0, 225.0), _bar(date(2026, 11, 17), 210.0, 214.0)),
    )


def test_a_share_class_is_asked_for_as_the_sec_spells_it() -> None:
    assert history_symbol("BRK B") == "BRK-B" and history_symbol("RUNE") == "RUNE"


def test_the_first_pricing_of_a_day_asks_the_quote_then_the_history() -> None:
    # The quote first: a slow history would use up the read budget the quote is asked within
    # (RUNE, 17 Nov 2026: a year of bars timed out at 60 s, then the quote had no time left).
    broker = Broker()
    broker.histories["RUNE"] = _history()
    priced = price_watches(broker, {"RUNE": _watch()}, now=NOW, budget_s=60)
    assert broker.calls == [("quote", 10079), ("history", ("RUNE", "NASDAQ", SOLD_ON))]
    p = priced["RUNE"]
    assert (p.quote, p.quote_at, p.error) == (221.0, NOW, None)
    assert p.history is not None and p.history.fetched_on == date(2026, 11, 20)
    assert dict(p.history.lows)[date(2026, 11, 17)] == 210.0


def test_once_read_today_the_history_is_not_read_again() -> None:
    broker = Broker()
    priced = price_watches(
        broker, {"RUNE": _watch(history_on=date(2026, 11, 20))}, now=NOW, budget_s=60
    )
    assert broker.calls == [("quote", 10079)] and priced["RUNE"].history is None


def test_a_watch_holding_the_secs_spelling_is_asked_in_the_brokers() -> None:
    # Watches begun before the fix stored "Nasdaq", on which the broker found no listing and RUNE
    # went unpriced (17 Nov 2026); the broker is asked on "NASDAQ" all the same.
    broker = Broker()
    broker.histories["RUNE"] = _history()
    priced = price_watches(
        broker, {"RUNE": _watch(exchange="Nasdaq", instrument_id=None)}, now=NOW, budget_s=60
    )
    assert broker.calls == [("history", ("RUNE", "NASDAQ", SOLD_ON)), ("quote", 10079)]
    assert priced["RUNE"].quote == 221.0


def test_an_exchange_the_broker_is_not_asked_on_gives_the_quote_only() -> None:
    broker = Broker()
    price_watches(broker, {"RUNE": _watch(exchange="OTC")}, now=NOW, budget_s=60)
    assert [name for name, _ in broker.calls] == ["quote"]


def test_a_history_that_times_out_after_its_listing_still_gives_the_quote() -> None:
    # RUNE, 17 Nov 2026: its holding predates the recorded ids, the listing was found (200039),
    # and the bars timed out. The quote is asked by the listing's id, and the id is kept.
    broker = Broker()
    failed = HistoryTimedOut("an empty ADJUSTED_LAST answer for RUNE")
    failed.instrument_id = 200039
    broker.histories["RUNE"] = failed
    broker.quotes[200039] = 219.5
    priced = price_watches(
        broker, {"RUNE": _watch(exchange="Nasdaq", instrument_id=None)}, now=NOW, budget_s=60
    )
    assert broker.calls == [("history", ("RUNE", "NASDAQ", SOLD_ON)), ("quote", 200039)]
    p = priced["RUNE"]
    assert (p.quote, p.instrument_id, p.history) == (219.5, 200039, None)
    assert p.error is not None and "HistoryTimedOut" in p.error


def test_a_stale_id_with_no_price_gives_way_to_the_historys() -> None:
    broker = Broker()
    broker.quotes = {111: None, 10079: 221.0}
    broker.histories["RUNE"] = _history()  # its listing: 10079
    p = price_watches(broker, {"RUNE": _watch(instrument_id=111)}, now=NOW, budget_s=60)["RUNE"]
    assert broker.calls == [
        ("quote", 111), ("history", ("RUNE", "NASDAQ", SOLD_ON)), ("quote", 10079),
    ]  # fmt: skip
    assert (p.quote, p.instrument_id) == (221.0, 10079)


def test_a_watch_with_its_id_does_not_take_one_from_a_failure() -> None:
    broker = Broker()
    failed = HistoryTimedOut("empty")
    failed.instrument_id = 999
    broker.histories["RUNE"] = failed
    p = price_watches(broker, {"RUNE": _watch()}, now=NOW, budget_s=60)["RUNE"]
    assert broker.calls == [("quote", 10079), ("history", ("RUNE", "NASDAQ", SOLD_ON))]
    assert p.quote == 221.0 and p.instrument_id is None


def test_without_an_exchange_only_the_quote() -> None:
    broker = Broker()
    price_watches(broker, {"RUNE": _watch(exchange=None)}, now=NOW, budget_s=60)
    assert broker.calls == [("quote", 10079)]


def test_a_refused_history_leaves_the_quote() -> None:
    broker = Broker()
    broker.histories["RUNE"] = HistoryRefused("no_data", "the broker has no adjusted history")
    p = price_watches(broker, {"RUNE": _watch()}, now=NOW, budget_s=60)["RUNE"]
    assert p.quote == 221.0 and p.error is not None and "HistoryRefused" in p.error


def test_with_no_broker_id_and_no_history_it_waits_for_one() -> None:
    broker = Broker()
    p = price_watches(
        broker, {"RUNE": _watch(exchange=None, instrument_id=None)}, now=NOW, budget_s=60
    )["RUNE"]
    assert (p.quote, p.error) == (None, NO_ID) and broker.calls == []


def test_the_history_gives_the_broker_id_a_quote_is_asked_by() -> None:
    broker = Broker()
    broker.histories["RUNE"] = _history()
    price_watches(broker, {"RUNE": _watch(instrument_id=None)}, now=NOW, budget_s=60)
    assert broker.calls[-1] == ("quote", 10079)


def test_no_price_from_the_broker_says_so() -> None:
    broker = Broker()
    broker.quotes = {10079: None}
    p = price_watches(broker, {"RUNE": _watch(exchange=None)}, now=NOW, budget_s=60)["RUNE"]
    assert (p.quote, p.error) == (None, "the broker gave no price")


def test_a_lost_connection_stops_the_pricing_of_every_watch_after_it() -> None:
    broker = Broker()
    broker.quote_error = BrokerNotReady("connection lost")
    watches = {"AMD": _watch(symbol="AMD", exchange=None), "RUNE": _watch(exchange=None)}
    priced = price_watches(broker, watches, now=NOW, budget_s=60)
    assert len(broker.calls) == 1  # AMD's quote only: nothing asked after the loss
    assert all(p.error and "BrokerNotReady" in p.error for p in priced.values())


def test_a_lost_connection_while_reading_a_history_stops_too() -> None:
    broker = Broker()
    broker.histories["RUNE"] = BrokerNotReady("connection lost")
    p = price_watches(broker, {"RUNE": _watch()}, now=NOW, budget_s=60)["RUNE"]
    assert p.error is not None and p.error.startswith("not priced: the broker stopped")


def test_out_of_time_the_rest_are_not_priced() -> None:
    ticks = iter([0.0, 0.0, 61.0, 61.0])
    broker = Broker()
    watches = {"AMD": _watch(symbol="AMD", exchange=None), "RUNE": _watch(exchange=None)}
    priced = price_watches(broker, watches, now=NOW, budget_s=60, clock=lambda: next(ticks))
    assert priced["AMD"].quote == 221.0
    assert priced["RUNE"].error == OUT_OF_TIME


# ------------------------------------------------------------------------ the exchange
def test_the_exchange_comes_from_the_secs_map_and_a_shared_ticker_is_left_out(
    tmp_path: Path,
) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    day = date(2026, 11, 16)
    with DisclosureStore(db) as store:
        store.store_issuers(
            [
                Issuer(
                    cik="0000745732", name="Ross", ticker="RUNE", exchange="Nasdaq", map_date=day
                ),
                Issuer(
                    cik="0001067983",
                    name="Berkshire",
                    ticker="BRK-B",
                    exchange="NYSE",
                    map_date=day,
                ),
                Issuer(cik="0000000001", name="One", ticker="TWIN", exchange="NYSE", map_date=day),
                Issuer(
                    cik="0000000002", name="Two", ticker="TWIN", exchange="Nasdaq", map_date=day
                ),
            ]
        )
    # In the broker's words: asked on the SEC's "Nasdaq", the broker finds no listing (17 Nov 2026).
    assert exchanges_for(db, {"RUNE", "BRK B", "TWIN", "NONE"}) == {
        "RUNE": "NASDAQ",
        "BRK B": "NYSE",
    }
    assert exchanges_for(db, set()) == {}
    assert exchanges_for(tmp_path / "missing.db", {"RUNE"}) == {}


# ------------------------------------------------------------------------ deciding and the Log tab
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
        run = s.start_run()
        s.apply_reading(
            ACCOUNT,
            [Holding(symbol="RUNE", quantity=0.5, average_cost=205, price=225.42, instrument_id=7)],
            run_id=run,
        )
        yield s


def _events(store: StateStore) -> list[tuple[str, str | None, str]]:
    return store.conn.execute(
        "SELECT event, symbol, detail FROM cycle_events ORDER BY id"
    ).fetchall()


def _cells(*rows: tuple[str, object, object]) -> tuple[SoldCells, ...]:
    """Rows of `Mine` as (symbol, the cost once typed — no longer read, ADR 0027 — sale price)."""
    return tuple(SoldCells(symbol=s, sold_at=p) for s, _, p in rows)


def test_every_kind_of_outcome_is_recorded_for_the_log_tab(
    settings: Settings, store: StateStore
) -> None:
    run = store.start_run()
    # A refusal and a begun watch, with the columns read.
    decided = decide(
        store, run, settings,
        cells=_cells(("RUNE", 205, 225), ("NUKO", 100, 140)),
        unread=None, held=[], open_watches={}, pricing={}, now=NOW,
    )  # fmt: skip
    assert decided is not None and decided.new_refusals == ("NUKO",)
    # The sale price corrected.
    watches = SoldWatches(store).open(ACCOUNT)
    decide(
        store, run, settings,
        cells=_cells(("RUNE", None, 224.5), ("NUKO", 100, 140)),
        unread=None, held=[], open_watches=watches, pricing={}, now=NOW,
    )  # fmt: skip
    events = [(e, s) for e, s, _ in _events(store)]
    assert events == [
        ("watch_begun", "RUNE"),
        ("watch_value_refused", "NUKO"),
        ("watch_changed", "RUNE"),
    ]  # NUKO's refusal is told once while its value stays
    refused = next(d for e, _, d in _events(store) if e == "watch_value_refused")
    assert refused == "Sold at 140: never held in the account"


def test_the_brokers_sale_begins_the_watch_and_a_price_typed_beside_it_is_told_not_used(
    settings: Settings, store: StateStore
) -> None:
    from trading_agent.progress.sales import Sale
    from trading_agent.state.progress_store import ProgressStore

    listing_day = SoldWatches(store).listings(ACCOUNT, {"RUNE"})["RUNE"].last_listed_on
    sale = Sale(
        symbol="RUNE", sold_on=listing_day, source="BROKER", kind="FULL", quantity=0.5,
        net_price=225.0, commission=1.0, realized=10.0, avg_cost=205.0, held_before=0.5,
    )  # fmt: skip
    ProgressStore(store).save_sale(ACCOUNT, sale, today=listing_day)
    run = store.start_run()
    decided = decide(
        store, run, settings, cells=_cells(("RUNE", None, 224)),
        unread=None, held=[], open_watches={}, pricing={}, now=NOW,
    )  # fmt: skip
    assert decided is not None
    (watch,) = decided.plan.open
    assert (watch.sold_on, watch.sale_price, watch.avg_cost) == (listing_day, 225.0, 205.0)
    (detail,) = [d for e, _, d in _events(store) if e == "watch_value_refused"]
    assert detail == "Sold at 224 not used: the broker's own sale price 225.00 is"


def test_ended_split_and_unread_are_recorded(settings: Settings, store: StateStore) -> None:
    from trading_agent.reentry.plan import History, Pricing

    run = store.start_run()
    history = History(
        instrument_id=7,
        fetched_on=date(2026, 11, 20),
        lows=((date(2026, 11, 17), 106.0),),
        closes=((date(2026, 11, 16), 112.7),),
    )
    # The listing's own New York day dates the watch, as the cycle's plan dates it.
    listing_day = SoldWatches(store).listings(ACCOUNT, {"RUNE"})["RUNE"].last_listed_on
    watch = _watch(sold_on=listing_day, instrument_id=7)
    history = history.model_copy(update={"closes": ((listing_day, 112.7),)})
    decide(
        store, run, settings, cells=_cells(("RUNE", 205, 225)),
        unread=None, held=[], open_watches={"RUNE": watch},
        pricing={"RUNE": Pricing(quote=108.0, quote_at=NOW, history=history)}, now=NOW,
    )  # fmt: skip
    decide(
        store, run, settings, cells=(), unread='no column headed "Avg Cost" in row 1 of Mine',
        held=[], open_watches=SoldWatches(store).open(ACCOUNT), pricing={}, now=NOW,
    )  # fmt: skip
    events = [(e, s) for e, s, _ in _events(store)]
    assert ("watch_split", "RUNE") in events
    assert ("watch_ended", "RUNE") in events
    assert ("watch_columns_unread", None) in events


def test_a_damaged_disclosures_file_gives_no_exchange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    import trading_agent.sold as sold_module

    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)

    def _damaged(self: DisclosureStore, symbols: object) -> dict[str, str]:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(sold_module.DisclosureStore, "exchanges", _damaged)
    assert exchanges_for(db, {"RUNE"}) == {}


def test_a_watch_unpriced_for_five_sessions_is_logged(
    settings: Settings, store: StateStore
) -> None:
    from structlog.testing import capture_logs

    from trading_agent.reentry.plan import Pricing

    run = store.start_run()
    listing_day = SoldWatches(store).listings(ACCOUNT, {"RUNE"})["RUNE"].last_listed_on
    since = NOW - timedelta(days=10)
    watch = _watch(sold_on=listing_day, instrument_id=7, unpriced_since=since)
    with capture_logs() as logs:
        decide(
            store, run, settings, cells=_cells(("RUNE", 205, 225)),
            unread=None, held=[], open_watches={"RUNE": watch},
            pricing={"RUNE": Pricing(error="the broker gave no price")}, now=NOW,
        )  # fmt: skip
    assert [e["symbol"] for e in logs if e["event"] == "watch_unpriced"] == ["RUNE"]


def test_the_latest_full_sale_of_each_stock_is_what_a_watch_begins_from(
    store: StateStore,
) -> None:
    from trading_agent.progress.sales import Sale
    from trading_agent.sold import latest_sales
    from trading_agent.state.progress_store import ProgressStore

    def sale(day: int, kind: str, source: str = "BROKER") -> Sale:
        return Sale(
            symbol="RUNE", sold_on=date(2026, 12, day), source=source, kind=kind, quantity=0.5,
            net_price=200.0 + day, commission=1.0, realized=1.0, avg_cost=205.0,
        )  # type: ignore[arg-type]  # fmt: skip

    progress = ProgressStore(store)
    for s in (sale(3, "FULL", "STATEMENT"), sale(8, "PART"), sale(9, "FULL", "TYPED")):
        progress.save_sale(ACCOUNT, s, today=date(2026, 12, 20))
    (found,) = latest_sales(store, ACCOUNT).values()
    # A part sold begins nothing, and a typed price is no sale of the broker's.
    assert (found.sold_on, found.net_price, found.avg_cost) == (date(2026, 12, 3), 203.0, 205.0)
