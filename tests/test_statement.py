"""The activity statement's import (portfolio-progress t10; PRD AC-09, AC-10, N4).

The statement here is synthetic, laid out as the broker's CSV of 5 December 2026: a byte-order mark,
the Statement and Account Information sections, two Trades sections — stocks, then forex, each with
its own header — subtotals and totals, and sections the import passes over. No real figures.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from trading_agent import statement as command
from trading_agent.config import Settings, build_settings
from trading_agent.progress.statement import StatementRefused, read_statement
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.progress_store import ProgressStore
from trading_agent.state.store import Holding, StateStore

LIVE = "U7654321"
NY = ZoneInfo("America/New_York")

STOCKS_HEADER = (
    "Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,"
    "C. Price,Proceeds,Comm/Fee,Basis,Realized P/L,MTM P/L,Code"
)
FOREX_HEADER = (
    "Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,,"
    "Proceeds,Comm in USD,,,MTM in USD,Code"
)


def statement(
    trades: list[str],
    *,
    account: str = LIVE,
    stocks_header: str = STOCKS_HEADER,
    held: tuple[tuple[str, float], ...] = (("WEBO", 1.0),),
) -> str:
    return "\n".join(
        [
            "﻿Statement,Header,Field Name,Field Value",
            "Statement,Data,Title,Activity Statement",
            'Statement,Data,Period,"November 1, 2026 - December 4, 2026"',
            "Account Information,Header,Field Name,Field Value",
            "Account Information,Data,Name,Test Owner",
            f"Account Information,Data,Account,{account}",
            "Net Asset Value,Header,Asset Class,Prior Total,Current Long",
            "Net Asset Value,Data,Stock,100,200",
            stocks_header,
            *trades,
            "Trades,SubTotal,,Stocks,USD,XYZ,,1,,,-50,-1,51,0,0,",
            "Trades,Total,,Stocks,USD,,,,,,-50,-1,51,0,0, ",
            FOREX_HEADER,
            'Trades,Data,Order,Forex,USD,EUR.USD,"2026-11-16, 04:00:00",-100,1.1,,110,0,,,0.1,',
            "Trades,Total,,Forex,USD,,,,,,110,0,,,0.1, ",
            "Open Positions,Header,DataDiscriminator,Asset Category,Currency,Symbol,Quantity,Mult,"
            "Cost Price,Cost Basis,Close Price,Value,Unrealized P/L,Code",
            *[f"Open Positions,Data,Summary,Stocks,USD,{s},{q},1,1,1,1,1,0," for s, q in held],
            "Open Positions,Total,,Stocks,USD,,,,,1,,1,0,",
            "Codes,Header,Code,Meaning",
            "Codes,Data,O,Opening Trade",
        ]
    )


BUY_XYZ = 'Trades,Data,Order,Stocks,USD,XYZ,"2026-11-17, 09:30:01",1,50,49,-50,-1.000003,51.000003,0,-1,O'
SELL_XYZ = 'Trades,Data,Order,Stocks,USD,XYZ,"2026-12-01, 10:15:00",-1,55,55.5,55,-1.000004,-51.000003,2.999993,0,C'


# ------------------------------------------------------------------------ reading
def test_a_statement_gives_its_account_period_and_stock_trades_only() -> None:
    read = read_statement(statement([BUY_XYZ, SELL_XYZ]))
    assert (read.account, read.period) == (LIVE, "November 1, 2026 - December 4, 2026")
    buy, sell = read.fills
    assert (buy.symbol, buy.side, buy.quantity, buy.price, buy.realized) == (
        "XYZ", "BUY", 1.0, 50.0, None)
    assert buy.filled_at == datetime(2026, 11, 17, 9, 30, 1, tzinfo=NY)
    assert (sell.side, sell.commission, sell.realized, sell.key) == (
        "SELL", 1.000004, 2.999993, None)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Trades,Header,A\n", "no account named"),
        (statement([]).replace(STOCKS_HEADER, "").replace(FOREX_HEADER, "")
         .replace("Trades,", "Other,"), "no trades section"),
        (statement([BUY_XYZ.replace("USD,XYZ", "EUR,XYZ")]), "not US dollars"),
        (statement([BUY_XYZ], stocks_header=STOCKS_HEADER.replace("Realized P/L", "Gain")),
         "no column 'Realized P/L'"),
        (statement([BUY_XYZ.replace(",1,50,", ",one,50,")]), "the quantity 'one'"),
        (statement([BUY_XYZ.replace("2026-11-17, 09:30:01", "17/11/2026")]), "the trade's time"),
        (statement([BUY_XYZ.replace(",1,50,", ",0,50,")]), "a trade of no shares"),
    ],
    ids=["no account", "no trades", "euros", "a column gone", "a word", "a time", "no shares"],
)
def test_a_statement_it_cannot_read_whole_is_refused(text: str, reason: str) -> None:
    with pytest.raises(StatementRefused, match=reason):
        read_statement(text)


def test_a_trade_before_its_header_is_refused() -> None:
    with pytest.raises(StatementRefused, match="before the trades' header"):
        read_statement("Account Information,Data,Account,U1\n" + BUY_XYZ + "\n")


def test_a_trades_header_without_the_asset_category_is_refused() -> None:
    header = STOCKS_HEADER.replace("Asset Category", "Kind")
    with pytest.raises(StatementRefused, match="'Asset Category'"):
        read_statement(statement([BUY_XYZ], stocks_header=header))


# ------------------------------------------------------------------------ the command
@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path) -> Settings:
    env = tmp_path / "live.env"
    env.write_text(f"IBKR_ACCOUNT_ID={LIVE}\nIBKR_GATEWAY_PORT=4001\n", encoding="utf-8")
    s = build_settings(valid_yaml, env)
    db = tmp_path / "state.db"
    apply_migrations(db)
    paths = s.paths.model_copy(update={"state_db": db, "logs_dir": tmp_path / "logs"})
    return s.model_copy(update={"paths": paths})


def _reading(settings: Settings, holdings: list[Holding], at: str) -> None:
    with StateStore(settings.paths.state_db) as store:
        run = store.start_run()
        store.apply_reading(LIVE, holdings, run_id=run)
        with store.conn:
            store.conn.execute(
                "UPDATE positions_history SET captured_at = ? WHERE captured_at = "
                "(SELECT MAX(captured_at) FROM positions_history)",
                (at,),
            )


def _file(tmp_path: Path, text: str) -> str:
    path = tmp_path / "statement.csv"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_the_import_stores_the_trades_and_sales_once(tmp_path: Path, settings: Settings) -> None:
    _reading(settings, [Holding(symbol="XYZ", quantity=1.0, average_cost=51.0, price=54.0)],
             "2026-12-01T14:45:00.000000+00:00")
    _reading(settings, [Holding(symbol="CEZ", quantity=1.0, average_cost=110.0, price=118.0)],
             "2026-12-01T16:45:00.000000+00:00")
    path = _file(tmp_path, statement([BUY_XYZ, SELL_XYZ]))
    assert command.run([path], settings=settings) == command.EXIT_DONE
    with StateStore(settings.paths.state_db) as store:
        (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
        fills = store.conn.execute("SELECT COUNT(*), MIN(source) FROM fills").fetchone()
    assert (sale.symbol, sale.sold_on, sale.kind, sale.source) == (
        "XYZ", date(2026, 12, 1), "FULL", "STATEMENT")
    # The broker's cost basis, from the statement; not the agent's reading's.
    assert sale.avg_cost == pytest.approx(51.000003)
    assert sale.realized == 2.999993
    assert fills == (2, "STATEMENT")
    # A second run, the same file: nothing new.
    assert command.run([path], settings=settings) == command.EXIT_DONE
    with StateStore(settings.paths.state_db) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (2,)
        assert store.conn.execute("SELECT COUNT(*) FROM sales").fetchone() == (1,)


def test_a_sale_the_next_reading_still_holds_is_a_part(tmp_path: Path, settings: Settings) -> None:
    _reading(settings, [Holding(symbol="XYZ", quantity=2.0, average_cost=51.0, price=54.0)],
             "2026-12-01T14:45:00.000000+00:00")
    _reading(settings, [Holding(symbol="XYZ", quantity=1.0, average_cost=51.0, price=54.0)],
             "2026-12-01T15:45:00.000000+00:00")
    path = _file(tmp_path, statement([SELL_XYZ], held=(("XYZ", 1.0),)))
    assert command.run([path], settings=settings) == 0
    with StateStore(settings.paths.state_db) as store:
        (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    assert (sale.kind, sale.held_before) == ("PART", 2.0)


def test_another_accounts_statement_is_refused(tmp_path: Path, settings: Settings) -> None:
    path = _file(tmp_path, statement([SELL_XYZ], account="U1111111"))
    assert command.run([path], settings=settings) == command.EXIT_REFUSED
    with StateStore(settings.paths.state_db) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM fills").fetchone() == (0,)


def test_a_file_that_is_no_statement_or_not_there_is_refused(
    tmp_path: Path, settings: Settings
) -> None:
    assert command.run([_file(tmp_path, "hello")], settings=settings) == command.EXIT_REFUSED
    assert command.run([str(tmp_path / "gone.csv")], settings=settings) == command.EXIT_REFUSED
    assert command.run([], settings=settings) == command.EXIT_USAGE


def test_a_sale_whose_commission_is_its_whole_value_is_told_not_stored(
    tmp_path: Path, settings: Settings
) -> None:
    tiny = SELL_XYZ.replace(",-1,55,", ",-0.001,55,").replace("-1.000004", "-1")
    assert command.run([_file(tmp_path, statement([tiny]))], settings=settings) == 0
    with StateStore(settings.paths.state_db) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM sales").fetchone() == (0,)



def test_a_sale_the_paper_mirror_missed_is_still_full(tmp_path: Path, settings: Settings) -> None:
    # Before 5 December the readings were the paper account's, which did not always follow the
    # live sale: the reading after it still lists the stock. The statement's own holdings decide.
    _reading(settings, [Holding(symbol="XYZ", quantity=1.0, average_cost=40.0, price=54.0)],
             "2026-12-01T14:45:00.000000+00:00")
    with StateStore(settings.paths.state_db) as store:
        ProgressStore(store).record_published_stops(LIVE, {"XYZ": 56.0})
    _reading(settings, [Holding(symbol="XYZ", quantity=1.0, average_cost=40.0, price=54.0)],
             "2026-12-01T16:45:00.000000+00:00")
    assert command.run([_file(tmp_path, statement([SELL_XYZ]))], settings=settings) == 0
    with StateStore(settings.paths.state_db) as store:
        (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    assert (sale.kind, sale.held_before) == ("FULL", 1.0)
    assert sale.avg_cost == pytest.approx(51.000003)  # the broker's basis, not the paper 40
    # The stop follows prices alone: the agent's, even from a paper reading. 54 is below 56.
    assert (sale.rec_stop, sale.stop_sale) == (56.0, True)


def test_the_holdings_around_each_trade_count_back_from_the_end() -> None:
    read = read_statement(statement([BUY_XYZ, SELL_XYZ], held=(("WEBO", 1.0),)))
    assert (read.held_at_end, read.period_end) == ({"WEBO": 1.0}, date(2026, 12, 4))
    assert [(t.held_before, t.held_after) for t in read.trades] == [(0.0, 1.0), (1.0, 0.0)]


def test_a_stock_bought_and_sold_in_a_day_is_set_against_the_morning_buy(
    tmp_path: Path, settings: Settings
) -> None:
    buy = BUY_XYZ.replace("2026-11-17, 09:30:01", "2026-12-01, 09:40:00")
    assert command.run([_file(tmp_path, statement([buy, SELL_XYZ]))], settings=settings) == 0
    with StateStore(settings.paths.state_db) as store:
        (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    # Held before the sell: the share bought that morning, at the broker's basis.
    assert (sale.kind, sale.held_before) == ("FULL", 1.0)
    assert sale.avg_cost == pytest.approx(51.000003)


def test_without_the_brokers_basis_a_sale_has_no_cost(tmp_path: Path, settings: Settings) -> None:
    # The readings before 5 December were the paper account's: their cost is not the live one.
    no_basis = SELL_XYZ.replace(",-51.000003,", ",,")
    _reading(settings, [Holding(symbol="XYZ", quantity=1.0, average_cost=50.5, price=54.0)],
             "2026-12-01T14:45:00.000000+00:00")
    assert command.run([_file(tmp_path, statement([no_basis]))], settings=settings) == 0
    with StateStore(settings.paths.state_db) as store:
        (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    assert (sale.avg_cost, sale.held_before, sale.realized) == (None, None, 2.999993)



# ------------------------------------------------------------------------ the review of t10
CLOSED_LOT = 'Trades,Data,ClosedLot,Stocks,USD,XYZ,"2026-11-17, 09:30:01",1,50,,,,51.000003,,,'


def test_detail_rows_under_an_order_are_not_trades() -> None:
    lot = "Open Positions,Data,Lot,Stocks,USD,WEBO,1,1,1,1,1,1,0,"
    text = statement([BUY_XYZ, SELL_XYZ, CLOSED_LOT]).replace(
        "Open Positions,Total", lot + "\nOpen Positions,Total"
    )
    read = read_statement(text)
    assert [t.fill.side for t in read.trades] == ["BUY", "SELL"]
    assert read.held_at_end == {"WEBO": 1.0}  # the Summary row, not the lot beside it


SPLIT = (
    "Corporate Actions,Header,Asset Category,Currency,Description\n"
    "Corporate Actions,Data,Stocks,USD,XYZ split 2 for 1\n"
    "Codes,Header,Code,Meaning"
)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("Trades,Data,Order,Stocks", "Trades,Data,Odd,Stocks", "a trade row of kind 'Odd'"),
        (",1,50,49,", ",1,0,49,", "a trade at no price"),
        (",-1.000003,", ",0.35,", "a commission credited"),
        ('"November 1, 2026 - December 4, 2026"', '"last month"', "the statement's period"),
        ("Codes,Header,Code,Meaning", SPLIT, "corporate actions change a holding"),
    ],
    ids=["an unknown row", "no price", "a credit", "a period", "a split"],
)
def test_what_would_be_read_wrong_is_refused(old: str, new: str, reason: str) -> None:
    text = statement([BUY_XYZ, SELL_XYZ]).replace(old, new, 1)
    with pytest.raises(StatementRefused, match=reason):
        read_statement(text)


def test_the_holding_before_a_sale_is_the_one_before_its_first_sell(
    tmp_path: Path, settings: Settings
) -> None:
    morning_buy = (
        BUY_XYZ.replace("2026-11-17, 09:30:01", "2026-12-01, 09:40:00")
        .replace(",1,50,", ",5,50,")
        .replace("-1.000003,51.000003", "-1.000003,251.000003")
    )
    sell_ten = SELL_XYZ.replace(",-1,55,", ",-10,55,").replace("-51.000003", "-505")
    text = statement([morning_buy, sell_ten], held=(("WEBO", 1.0),))
    assert command.run([_file(tmp_path, text)], settings=settings) == 0
    with StateStore(settings.paths.state_db) as store:
        (sale,) = ProgressStore(store).sales(LIVE, stop_within_pct=1.0)
    # Five held before the day, five bought that morning: ten before the sell, all of it sold.
    assert (sale.held_before, sale.kind, sale.avg_cost) == (10.0, "FULL", 50.5)


def test_a_statement_reaching_into_the_brokers_record_is_refused(
    tmp_path: Path, settings: Settings
) -> None:
    from trading_agent.progress.sales import Fill

    broker_fill = Fill(
        key="e1",
        symbol="CEZ",
        side="BUY",
        filled_at=datetime(2026, 12, 4, 10, 0, tzinfo=NY),
        quantity=1.0,
        price=118.0,
        commission=1.0,
    )
    with StateStore(settings.paths.state_db) as store:
        ProgressStore(store).store_fills(
            LIVE, [broker_fill], source="BROKER", seen_at=datetime(2026, 12, 4, 15, 45, tzinfo=NY)
        )
    path = _file(tmp_path, statement([BUY_XYZ, SELL_XYZ]))
    assert command.run([path], settings=settings) == command.EXIT_REFUSED
    with StateStore(settings.paths.state_db) as store:
        assert store.conn.execute(
            "SELECT COUNT(*) FROM fills WHERE source = 'STATEMENT'"
        ).fetchone() == (0,)
