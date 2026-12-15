"""Sales from fills (portfolio-progress t03; PRD AC-02 - AC-06, AC-14's mark, N2, N4). Synthetic
values only; one stock's figures run through the cases to keep them readable."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from trading_agent.progress.sales import (
    Fill,
    Listing,
    is_stop_sale,
    natural_keys,
    sales_of,
    session_of,
    typed_sale,
)

NY = ZoneInfo("America/New_York")
BEFORE = datetime(2026, 12, 3, 16, 15, tzinfo=ZoneInfo("America/New_York"))


def at(hh: int, mm: int, ss: int = 0, day: int = 4) -> datetime:
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=NY)


def sell(
    qty: float,
    price: float,
    when: datetime,
    *,
    key: str,
    comm: float | None = 1.0,
    realized: float | None = 0.0,
    symbol: str = "RUNE",
) -> Fill:
    return Fill(
        key=key,
        symbol=symbol,
        side="SELL",
        filled_at=when,
        quantity=qty,
        price=price,
        commission=comm,
        realized=realized,
    )


def buy(
    qty: float,
    price: float,
    when: datetime,
    *,
    key: str,
    comm: float | None = 1.0,
    symbol: str = "RUNE",
) -> Fill:
    return Fill(
        key=key,
        symbol=symbol,
        side="BUY",
        filled_at=when,
        quantity=qty,
        price=price,
        commission=comm,
    )


RUNE = Listing(listed_at=BEFORE, symbol="RUNE", quantity=0.5, avg_cost=180.46, rec_stop=205.5)


# ------------------------------------------------------------------------ natural keys
def test_the_natural_key_is_utc_to_the_second_and_numbers_without_trailing_zeros() -> None:
    f = sell(0.5, 158.74, at(14, 31, 7), key="e1")
    g = Fill(
        key=None,
        symbol="brk.b",
        side="BUY",
        filled_at=at(9, 45, 0),
        quantity=2.0,
        price=206.0,
        commission=1.0,
    )
    assert natural_keys([f, g]) == [
        "RUNE|2026-12-04T19:31:07Z|0.5|158.74|#1",
        "BRK B|2026-12-04T14:45:00Z|2|206|#1",
    ]


def test_two_real_fills_alike_in_one_second_are_numbered_apart() -> None:
    a = sell(0.25, 158.74, at(14, 31, 7), key="e1")
    b = sell(0.25, 158.74, datetime(2026, 12, 4, 19, 31, 7, 600_000, tzinfo=UTC), key="e2")
    assert natural_keys([a, b]) == [
        "RUNE|2026-12-04T19:31:07Z|0.25|158.74|#1",
        "RUNE|2026-12-04T19:31:07Z|0.25|158.74|#2",
    ]


def test_a_fill_belongs_to_its_new_york_day() -> None:
    late = datetime(2026, 12, 5, 1, 30, tzinfo=UTC)  # 20:30 in New York on the 4th
    assert session_of(late) == date(2026, 12, 4)


# ------------------------------------------------------------------------ one sale, its numbers
def test_parts_and_commissions_make_one_sale_with_the_brokers_realized_summed() -> None:
    fills = [
        sell(0.3, 207.0, at(14, 31), key="e1", comm=1.0, realized=-6.53),
        sell(0.2, 207.05, at(14, 32), key="e2", comm=0.35, realized=-4.33),
    ]
    day = sales_of(fills, {"RUNE": RUNE}, {}, source="BROKER", stop_within_pct=1.0)
    (sale,) = day.sales
    assert day.waiting == ()
    assert (sale.symbol, sale.sold_on, sale.kind, sale.source) == (
        "RUNE",
        date(2026, 12, 4),
        "FULL",
        "BROKER",
    )
    assert sale.quantity == pytest.approx(0.5)
    assert sale.commission == pytest.approx(1.35)
    assert sale.net_price == pytest.approx((0.3 * 207.0 + 0.2 * 207.05 - 1.35) / 0.5)
    # N2: the broker's figures, summed to the cent, never recomputed from cost and price.
    assert round(sale.realized, 2) == -10.86
    assert (sale.avg_cost, sale.held_before) == (180.46, 0.5)
    assert sale.fill_keys == (
        "RUNE|2026-12-04T19:31:00Z|0.3|207|#1",
        "RUNE|2026-12-04T19:32:00Z|0.2|207.05|#1",
    )


def test_a_sale_whose_report_is_not_in_waits_for_the_next_read() -> None:
    fills = [
        sell(0.3, 207.0, at(14, 31), key="e1"),
        sell(0.2, 207.05, at(14, 32), key="e2", comm=None, realized=None),
    ]
    day = sales_of(fills, {"RUNE": RUNE}, {}, source="BROKER", stop_within_pct=1.0)
    assert (day.sales, day.waiting) == ((), (("RUNE", date(2026, 12, 4)),))


def test_a_sell_with_its_commission_but_not_its_realized_profit_waits() -> None:
    fills = [sell(0.5, 158.74, at(14, 31), key="e1", realized=None)]
    assert sales_of(fills, {"RUNE": RUNE}, {}, source="BROKER", stop_within_pct=1.0).waiting == (
        ("RUNE", date(2026, 12, 4)),
    )


# ------------------------------------------------------------------------ the kind
def test_parts_filled_across_two_cycles_become_one_full_sale() -> None:
    held = Listing(listed_at=BEFORE, symbol="RUNE", quantity=4.0, avg_cost=200.0, rec_stop=190.0)
    first = [sell(1.0, 191.0, at(10, 5), key="e1")]
    early = sales_of(first, {"RUNE": held}, {"RUNE": 3.0}, source="BROKER", stop_within_pct=1.0)
    assert [(s.kind, s.quantity) for s in early.sales] == [("PART", 1.0)]
    # The next cycle reads the same day's record again, now with the rest; the account holds none.
    both = [*first, sell(3.0, 190.5, at(10, 40), key="e2")]
    later = sales_of(both, {"RUNE": held}, {}, source="BROKER", stop_within_pct=1.0)
    assert [(s.kind, s.quantity, s.held_before) for s in later.sales] == [("FULL", 4.0, 4.0)]


def test_a_sale_and_a_buy_back_the_same_day() -> None:
    held = Listing(listed_at=BEFORE, symbol="CEZ", quantity=1.0, avg_cost=110.0, rec_stop=118.0)
    fills = [
        sell(1.0, 119.0, at(11, 0), key="e1", symbol="CEZ", comm=1.0, realized=7.0),
        buy(1.0, 117.0, at(13, 0), key="e2", symbol="CEZ", comm=1.0),
    ]
    (sale,) = sales_of(fills, {"CEZ": held}, {"CEZ": 1.0}, source="BROKER", stop_within_pct=1.0).sales
    assert sale.kind == "BOUGHT_BACK"
    # What coming back cost a share, the commission included, as the broker counts its average.
    assert sale.rebuy_price == pytest.approx(118.0)


def test_a_buy_before_the_sale_is_not_a_buy_back() -> None:
    held = Listing(listed_at=BEFORE, symbol="CEZ", quantity=1.0, avg_cost=110.0, rec_stop=118.0)
    fills = [
        buy(1.0, 117.0, at(10, 0), key="e1", symbol="CEZ"),
        sell(1.0, 119.0, at(11, 0), key="e2", symbol="CEZ"),
    ]
    (sale,) = sales_of(fills, {"CEZ": held}, {"CEZ": 1.0}, source="BROKER", stop_within_pct=1.0).sales
    assert (sale.kind, sale.rebuy_price) == ("PART", None)


def test_a_stock_bought_and_sold_the_same_day_has_no_listing() -> None:
    fills = [
        buy(1.0, 50.0, at(10, 0), key="e1", symbol="XYZ"),
        sell(1.0, 51.0, at(12, 0), key="e2", symbol="XYZ", realized=-1.0),
    ]
    (sale,) = sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0).sales
    assert (sale.kind, sale.avg_cost, sale.held_before, sale.stop_sale) == (
        "FULL",
        None,
        None,
        None,
    )


def test_buys_alone_make_no_sale_and_each_stock_its_own() -> None:
    fills = [
        buy(1.0, 50.0, at(10, 0), key="e1", symbol="XYZ"),
        sell(0.5, 158.74, at(14, 31), key="e2"),
    ]
    day = sales_of(fills, {"RUNE": RUNE}, {}, source="STATEMENT", stop_within_pct=1.0)
    assert [(s.symbol, s.source) for s in day.sales] == [("RUNE", "STATEMENT")]


def test_one_stock_on_two_days_is_two_sales() -> None:
    fills = [sell(0.2, 207.0, at(15, 0, day=3), key="e1"), sell(0.3, 207.0, at(10, 0), key="e2")]
    day = sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0)
    assert [s.sold_on for s in day.sales] == [date(2026, 12, 3), date(2026, 12, 4)]


# ------------------------------------------------------------------------ the stop mark
@pytest.mark.parametrize(
    ("net", "expected"),
    [(205.5, True), (207.555, True), (207.56, False), (190.0, True)],
)
def test_a_stop_sale_is_at_or_below_the_stop_plus_one_percent(net: float, expected: bool) -> None:
    assert is_stop_sale(net, 205.5, 1.0) is expected


def test_no_stop_published_no_mark() -> None:
    assert is_stop_sale(200.0, None, 1.0) is None


# ------------------------------------------------------------------------ a typed sale
def test_a_typed_sale_takes_the_last_reading_and_computes_its_profit() -> None:
    sale = typed_sale("rune", date(2026, 12, 4), 156.74, RUNE, stop_within_pct=1.0)
    assert (sale.symbol, sale.source, sale.kind, sale.quantity, sale.commission) == (
        "RUNE",
        "TYPED",
        "FULL",
        0.5,
        0.0,
    )
    assert sale.realized == pytest.approx((156.74 - 180.46) * 0.5)
    assert sale.stop_sale is True


# ------------------------------------------------------------------------ the review of t03
def test_one_sale_that_cannot_be_stored_never_stops_the_others() -> None:
    fills = [
        sell(0.001, 5.0, at(10, 0), key="e1", symbol="XYZ", comm=1.0),
        sell(0.5, 158.74, at(14, 31), key="e2"),
    ]
    day = sales_of(fills, {"RUNE": RUNE}, {}, source="BROKER", stop_within_pct=1.0)
    assert [s.symbol for s in day.sales] == ["RUNE"]
    assert day.refused == (
        ("XYZ", date(2026, 12, 4), "the commissions are at least what the sale brought"),
    )


def test_a_statement_sale_names_its_fills_by_their_natural_keys() -> None:
    row = Fill(
        key=None,
        symbol="RUNE",
        side="SELL",
        filled_at=at(14, 31, 7),
        quantity=0.5,
        price=158.74,
        commission=1.0,
        realized=-11.86,
    )
    (sale,) = sales_of([row], {"RUNE": RUNE}, {}, source="STATEMENT", stop_within_pct=1.0).sales
    assert sale.fill_keys == ("RUNE|2026-12-04T19:31:07Z|0.5|158.74|#1",)


def test_a_buy_before_the_sale_is_neither_its_fill_nor_its_wait() -> None:
    held = Listing(listed_at=BEFORE, symbol="CEZ", quantity=2.0, avg_cost=110.0, rec_stop=118.0)
    fills = [
        buy(1.0, 117.0, at(10, 0), key="e1", symbol="CEZ", comm=None),  # its report not in yet
        sell(1.0, 119.0, at(11, 0), key="e2", symbol="CEZ"),
    ]
    (sale,) = sales_of(fills, {"CEZ": held}, {"CEZ": 2.0}, source="BROKER", stop_within_pct=1.0).sales
    assert (sale.kind, sale.fill_keys) == ("PART", ("CEZ|2026-12-04T16:00:00Z|1|119|#1",))


def test_a_buy_back_names_its_buy_and_may_share_the_sells_second() -> None:
    held = Listing(listed_at=BEFORE, symbol="CEZ", quantity=1.0, avg_cost=110.0, rec_stop=118.0)
    fills = [
        sell(1.0, 119.0, at(15, 59, 59), key="e1", symbol="CEZ"),
        buy(1.0, 117.0, at(15, 59, 59), key="e2", symbol="CEZ"),
    ]
    (sale,) = sales_of(fills, {"CEZ": held}, {"CEZ": 1.0}, source="BROKER", stop_within_pct=1.0).sales
    assert sale.kind == "BOUGHT_BACK"
    assert sale.fill_keys == (
        "CEZ|2026-12-04T20:59:59Z|1|119|#1",
        "CEZ|2026-12-04T20:59:59Z|1|117|#1",
    )


def test_a_reading_taken_after_the_first_sell_is_refused() -> None:
    late = Listing(
        listed_at=at(10, 45), symbol="RUNE", quantity=3.0, avg_cost=200.0, rec_stop=190.0
    )
    fills = [sell(1.0, 191.0, at(10, 5), key="e1"), sell(3.0, 190.5, at(10, 40), key="e2")]
    day = sales_of(fills, {"RUNE": late}, {}, source="BROKER", stop_within_pct=1.0)
    assert (day.sales, [r[2] for r in day.refused]) == (
        (),
        ["the reading given was taken after the day's first sell"],
    )


def test_a_rounding_leftover_is_no_holding() -> None:
    fills = [sell(0.5, 158.74, at(14, 31), key="e1")]
    (sale,) = sales_of(
        fills, {"RUNE": RUNE}, {"RUNE": 1e-9}, source="BROKER", stop_within_pct=1.0
    ).sales
    assert sale.kind == "FULL"
    back = [*fills, buy(0.5, 206.0, at(15, 0), key="e2")]
    (again,) = sales_of(
        back, {"RUNE": RUNE}, {"RUNE": 0.4999999999}, source="BROKER", stop_within_pct=1.0
    ).sales
    assert again.kind == "BOUGHT_BACK"


def test_waiting_names_each_stock_and_day_once() -> None:
    fills = [
        sell(0.2, 207.0, at(15, 0, day=3), key="e1", comm=None),
        sell(0.3, 207.0, at(10, 0), key="e2", comm=None),
        sell(0.1, 207.0, at(11, 0), key="e3", comm=None),
    ]
    day = sales_of(fills, {}, {}, source="BROKER", stop_within_pct=1.0)
    assert day.waiting == (("RUNE", date(2026, 12, 3)), ("RUNE", date(2026, 12, 4)))
