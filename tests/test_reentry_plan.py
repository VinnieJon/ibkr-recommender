"""One cycle's plan for the watches (post-sale watch t04; PRD AC-01 - AC-13). RUNE, bought at 205,
sold at 225 on Monday 16 November, the agent's last price 225.42; the default 8%."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from trading_agent.reentry import SoldCells, Typed
from trading_agent.reentry.plan import (
    History,
    Limits,
    Plan,
    Pricing,
    plan,
    sold_rows,
    watched_symbols,
)
from trading_agent.reentry.state import BrokerSale, EndedWatch, Listing, WatchState

LIMITS = Limits(
    rebound_pct=8.0, profit_floor_pct=4.0, typo_pct=20.0, split_tolerance_pct=10.0, max_watches=20
)
SOLD_ON = date(2026, 11, 16)
# Tuesday 17 November, 10:45 New York.
NOW = datetime(2026, 11, 17, 15, 45, tzinfo=timezone.utc)
# The broker's cost at the last reading that listed it is what a typed price is set against.
RUNE_LISTED = Listing(
    symbol="RUNE", last_listed_on=SOLD_ON, last_price=225.42, instrument_id=10079, avg_cost=205.0
)


def _cells(*rows: tuple[Any, Any, Any]) -> tuple[SoldCells, ...]:
    """Rows of `Mine` as (symbol, the cost once typed — no longer read, ADR 0027 — sale price)."""
    return tuple(SoldCells(symbol=s, sold_at=p) for s, _, p in rows)


def _watch(**change: Any) -> WatchState:
    base: dict[str, Any] = {
        "symbol": "RUNE",
        "sold_on": SOLD_ON,
        "sale_price": 225.0,
        "avg_cost": 205.0,
        "instrument_id": 10079,
        "exchange": "NASDAQ",
        "started_at": NOW - timedelta(hours=1),
    }
    return WatchState(**{**base, **change})


def _plan(**given: Any) -> Plan:
    args: dict[str, Any] = {
        "cells": _cells(("RUNE", 205, 225)),
        "held": set(),
        "open_watches": {},
        "listings": {"RUNE": RUNE_LISTED},
        "ended": {},
        "pricing": {},
        "exchanges": {"RUNE": "NASDAQ"},
        "limits": LIMITS,
        "now": NOW,
    }
    return plan(**{**args, **given})


# ------------------------------------------------------------------------ beginning and ending
def test_a_sale_price_typed_begins_a_watch_from_the_sale_price() -> None:
    result = _plan()
    (watch,) = result.open
    assert watch == WatchState(
        symbol="RUNE",
        sold_on=SOLD_ON,
        sale_price=225.0,
        avg_cost=205.0,
        instrument_id=10079,
        exchange="NASDAQ",
        started_at=NOW,
    )
    (begun,) = result.begun
    assert (begun.symbol, begun.low, begun.level) == ("RUNE", 225.0, pytest.approx(243.0))
    assert (begun.sale_price, begun.avg_cost) == (225.0, 205.0)
    assert result.refusals == {} and result.ended == ()


def test_symbols_are_matched_as_mines_are() -> None:
    result = _plan(cells=_cells((" rune ", "205", "225,00")))
    assert [w.symbol for w in result.open] == ["RUNE"]


def test_rows_without_a_sale_price_or_a_symbol_say_nothing() -> None:
    cells = _cells(("WEBO", 120, ""), ("", 205, 225), ("NUKO", None, None))
    assert sold_rows(cells) == {}
    result = _plan(cells=cells)
    assert (result.open, result.refusals) == ((), {})


def test_a_cleared_sale_price_ends_the_watch() -> None:
    result = _plan(cells=(), open_watches={"RUNE": _watch()})
    assert result.ended_pairs == [("RUNE", "CLEARED")]
    assert result.open == ()


def test_unread_sale_prices_keep_every_watch_and_every_refusal() -> None:
    result = _plan(cells=None, open_watches={"RUNE": _watch()})
    assert result.ended == () and [w.symbol for w in result.open] == ["RUNE"]
    assert result.refusals is None


def test_bought_back_the_watch_ends_and_its_price_is_passed_over() -> None:
    result = _plan(held={"RUNE"}, open_watches={"RUNE": _watch()})
    assert result.ended_pairs == [("RUNE", "HELD_AGAIN")]
    # The old sale price still in its cell: no watch, no refusal, nothing waiting.
    assert (result.open, result.refusals, result.waiting) == ((), {}, ())


def test_still_held_the_value_waits_for_the_paper_sale() -> None:
    result = _plan(held={"RUNE"})
    assert result.open == ()
    assert result.refusals == {"RUNE": "still_held: 225"}
    assert [w.typed for w in result.waiting] == [Typed(sale_price=225, avg_cost=205)]


def test_held_again_later_the_old_price_is_still_passed_over() -> None:
    earlier = EndedWatch(
        symbol="RUNE", sold_on=SOLD_ON, sale_price=225.0, why="HELD_AGAIN", ended_at=NOW
    )
    result = _plan(held={"RUNE"}, ended={"RUNE": [earlier]})
    assert (result.refusals, result.waiting) == ({}, ())


def test_sold_again_the_previous_sale_price_is_refused() -> None:
    earlier = EndedWatch(
        symbol="RUNE", sold_on=SOLD_ON, sale_price=225.0, why="HELD_AGAIN", ended_at=NOW
    )
    later = RUNE_LISTED.model_copy(
        update={"last_listed_on": date(2026, 12, 1), "last_price": 230.0}
    )
    result = _plan(listings={"RUNE": later}, ended={"RUNE": [earlier]})
    assert result.refusals == {"RUNE": "same_as_before: 225"}
    # This sale's own price begins a watch dated by the new sale.
    result = _plan(
        cells=_cells(("RUNE", 226, 231)), listings={"RUNE": later}, ended={"RUNE": [earlier]}
    )
    assert [(w.sold_on, w.sale_price) for w in result.open] == [(date(2026, 12, 1), 231.0)]


def test_cleared_and_typed_again_for_the_same_sale_begins_again() -> None:
    earlier = EndedWatch(
        symbol="RUNE", sold_on=SOLD_ON, sale_price=225.0, why="CLEARED", ended_at=NOW
    )
    result = _plan(ended={"RUNE": [earlier]})
    assert [w.symbol for w in result.open] == ["RUNE"] and len(result.begun) == 1


def test_a_corrected_value_changes_the_open_watch_and_keeps_its_lows() -> None:
    open_watch = _watch(history_low=210.0, history_low_on=date(2026, 11, 17))
    result = _plan(cells=_cells(("RUNE", None, 224.5)), open_watches={"RUNE": open_watch})
    assert result.changed == ("RUNE",) and result.begun == ()
    (watch,) = result.open
    assert (watch.sale_price, watch.avg_cost, watch.history_low) == (224.5, 205.0, 210.0)


def test_refusals_carry_reason_and_value() -> None:
    cells = _cells(("RUNE", 205, 22.5), ("NUKO", 100, 140), ("AMD", "", 150))
    # AMD was held, but no reading gave the broker's cost for it.
    amd = Listing(symbol="AMD", last_listed_on=SOLD_ON, last_price=150.0)
    listings = {"RUNE": RUNE_LISTED, "AMD": amd}
    result = _plan(cells=cells, listings=listings)
    assert result.refusals == {
        "AMD": "no_cost: 150",
        "NUKO": "never_held: 140",
        "RUNE": "far_from_last: 22.5",
    }
    assert [r.symbol for r in result.refused] == ["AMD", "NUKO", "RUNE"]
    assert result.open == ()


def test_two_rows_with_a_sale_price_for_one_stock_are_refused() -> None:
    result = _plan(cells=_cells(("RUNE", 205, 225), ("rune", 205, 226)))
    assert result.refusals == {"RUNE": "listed_twice: 225"}
    assert result.open == ()


def test_the_most_watches_at_once() -> None:
    limits = LIMITS.model_copy(update={"max_watches": 1})
    webo = _watch(symbol="WEBO", sale_price=130.0, avg_cost=120.0)
    webo_listed = Listing(symbol="WEBO", last_listed_on=SOLD_ON, last_price=130.5)
    result = _plan(
        limits=limits,
        open_watches={"WEBO": webo},
        listings={"RUNE": RUNE_LISTED, "WEBO": webo_listed},
        cells=_cells(("RUNE", 205, 225), ("WEBO", 120, 130)),
    )
    assert result.refusals == {"RUNE": "too_many: 225"}


def test_watched_symbols_are_the_open_ones_and_those_with_a_sale_price() -> None:
    cells = _cells(("RUNE", 205, 225), ("WEBO", 120, ""))
    assert watched_symbols(cells, {"NUKO"}) == {"RUNE", "NUKO"}
    assert watched_symbols(None, {"NUKO"}) == {"NUKO"}


# ------------------------------------------------------------------------ prices and signals
def _quoted(price: float, **history: Any) -> Pricing:
    return Pricing(quote=price, quote_at=NOW, **history)


def test_a_watch_begun_this_cycle_is_priced_from_the_next() -> None:
    result = _plan(pricing={"RUNE": _quoted(230.0)})
    (watch,) = result.open
    assert watch.last_price is None and result.signals == ()


def test_a_quote_below_the_level_lowers_the_low_and_signals_nothing() -> None:
    result = _plan(open_watches={"RUNE": _watch()}, pricing={"RUNE": _quoted(212.0)})
    (watch,) = result.open
    assert (watch.last_price, watch.quote_low, watch.low) == (212.0, 212.0, 212.0)
    assert result.signals == ()


def test_the_level_reached_signals_once_with_the_suggestion() -> None:
    watch = _watch(quote_low=210.0, quote_low_at=NOW, last_price=220.0, last_price_at=NOW)
    result = _plan(open_watches={"RUNE": watch}, pricing={"RUNE": _quoted(227.10)})
    (signal,) = result.signals
    assert (signal.low, signal.level, signal.price) == (210.0, pytest.approx(226.80), 227.10)
    assert signal.profit == pytest.approx(20.0)
    assert (signal.sale_price, signal.avg_cost) == (225.0, 205.0)
    # +20 at 226.80 is 8.8%: the default 8% is smaller, so it is the one suggested.
    assert (signal.suggestion.kind, signal.suggestion.pct) == ("CAPPED", 8.0)
    assert signal.before_watch is False
    (after,) = result.open
    assert after.signalled_low == 210.0

    # Next cycle, about the level at the same low: nothing more.
    again = _plan(open_watches={"RUNE": after}, pricing={"RUNE": _quoted(228.0)})
    assert again.signals == ()


def test_a_new_low_after_a_signal_signals_once_more() -> None:
    watch = _watch(quote_low=210.0, signalled_low=210.0, last_price=227.0, last_price_at=NOW)
    lower = _plan(open_watches={"RUNE": watch}, pricing={"RUNE": _quoted(200.0)})
    (watch,) = lower.open
    assert watch.low == 200.0 and lower.signals == ()
    up = _plan(open_watches={"RUNE": watch}, pricing={"RUNE": _quoted(216.5)})
    (signal,) = up.signals
    assert signal.level == pytest.approx(216.0)


def test_already_above_the_level_at_the_first_price_says_so() -> None:
    history = History(
        instrument_id=10079,
        fetched_on=date(2026, 11, 20),
        lows=((SOLD_ON, 219.0), (date(2026, 11, 17), 205.0), (date(2026, 11, 18), 211.0)),
        closes=((SOLD_ON, 225.0),),
    )
    result = _plan(
        open_watches={"RUNE": _watch()}, pricing={"RUNE": _quoted(230.0, history=history)}
    )
    (signal,) = result.signals
    assert signal.low == 205.0 and signal.before_watch is True
    (watch,) = result.open
    assert (watch.history_low, watch.history_low_on, watch.history_on) == (
        205.0,
        date(2026, 11, 17),
        date(2026, 11, 20),
    )


def test_an_id_found_without_a_history_is_kept_on_the_watch() -> None:
    # RUNE, 17 Nov 2026: priced by the listing's id while its history timed out.
    quoted = _quoted(219.5).model_copy(update={"instrument_id": 200039})
    result = _plan(open_watches={"RUNE": _watch(instrument_id=None)}, pricing={"RUNE": quoted})
    (watch,) = result.open
    assert (watch.instrument_id, watch.last_price, watch.history_on) == (200039, 219.5, None)


def test_the_sale_days_own_low_never_counts() -> None:
    history = History(
        instrument_id=10079,
        fetched_on=date(2026, 11, 17),
        lows=((SOLD_ON, 190.0),),
        closes=((SOLD_ON, 225.0),),
    )
    result = _plan(
        open_watches={"RUNE": _watch()}, pricing={"RUNE": _quoted(224.0, history=history)}
    )
    (watch,) = result.open
    assert watch.history_low is None and watch.low == 224.0


def test_with_too_little_profit_the_signal_shows_the_own_money() -> None:
    watch = _watch(avg_cost=220.0, quote_low=210.0, last_price=212.0, last_price_at=NOW)
    (signal,) = _plan(
        cells=_cells(("RUNE", 220, 225)),
        open_watches={"RUNE": watch},
        pricing={"RUNE": _quoted(227.0)},
    ).signals
    assert signal.suggestion.kind == "TOO_SMALL"
    assert signal.suggestion.own == pytest.approx(18.144 - 5.0)


# ------------------------------------------------------------------------ a split
def test_a_split_moves_every_price_to_the_new_basis_and_is_no_crash() -> None:
    # A 2-for-1 split: the history now reads the sale's day at 112.70, half the agent's 225.42.
    watch = _watch(quote_low=210.0, signalled_low=None, last_price=212.0, last_price_at=NOW)
    history = History(
        instrument_id=10079,
        fetched_on=date(2026, 11, 24),
        lows=((date(2026, 11, 17), 106.0),),
        closes=((SOLD_ON, 112.70),),
    )
    result = _plan(open_watches={"RUNE": watch}, pricing={"RUNE": _quoted(108.0, history=history)})
    assert [(s.symbol, s.ratio) for s in result.splits] == [("RUNE", 2.0)]
    (after,) = result.open
    assert after.split_ratio == 2.0
    # 210 and 212 on the old basis are 105 and 106 on the new; the quote of 108 is the new basis's.
    assert (after.quote_low, after.history_low, after.low) == (105.0, 106.0, 105.0)
    assert after.typed == Typed(sale_price=225.0, avg_cost=205.0)  # typed values stay as typed
    assert result.signals == ()  # 108 is below 105 × 1.08 = 113.40

    # Read again the next day: the same ratio, nothing new.
    again = _plan(open_watches={"RUNE": after}, pricing={"RUNE": _quoted(110.0, history=history)})
    assert again.splits == ()

    # The level reached on the new basis: the sale and the cost come on it too, halved.
    up = _plan(open_watches={"RUNE": after}, pricing={"RUNE": _quoted(114.0, history=history)})
    (signal,) = up.signals
    assert (signal.sale_price, signal.avg_cost, signal.profit) == (112.5, 102.5, 10.0)


# ------------------------------------------------------------------------ unpriced
def test_unpriced_for_five_sessions_is_said() -> None:
    since = datetime(2026, 11, 10, 15, 45, tzinfo=timezone.utc)  # Tuesday the week before
    watch = _watch(unpriced_since=since)
    result = _plan(open_watches={"RUNE": watch}, pricing={"RUNE": Pricing(error="no price")})
    assert [(u.symbol, u.since) for u in result.unpriced] == [("RUNE", since)]
    (after,) = result.open
    assert after.unpriced_since == since


def test_unpriced_briefly_is_only_remembered() -> None:
    result = _plan(open_watches={"RUNE": _watch()}, pricing={"RUNE": Pricing(error="no price")})
    assert result.unpriced == ()
    (after,) = result.open
    assert after.unpriced_since == NOW
    # Priced again: forgotten.
    priced = _plan(open_watches={"RUNE": after}, pricing={"RUNE": _quoted(220.0)})
    assert priced.open[0].unpriced_since is None


# ------------------------------------------------------------------------ the broker's sales
# Portfolio progress t06 (ADR 0027): a watch begins from the broker's sale; Sold at is a fallback.
SALE = BrokerSale(symbol="RUNE", sold_on=SOLD_ON, net_price=225.0, avg_cost=205.0)


def test_the_brokers_sale_begins_a_watch_with_nothing_typed() -> None:
    result = _plan(cells=_cells(), sales={"RUNE": SALE})
    (watch,) = result.open
    assert (watch.sold_on, watch.sale_price, watch.avg_cost) == (SOLD_ON, 225.0, 205.0)
    assert (watch.instrument_id, watch.exchange, watch.started_at) == (10079, "NASDAQ", NOW)
    (begun,) = result.begun
    assert (begun.sale_price, begun.avg_cost, begun.low) == (225.0, 205.0, 225.0)
    assert result.refusals == {} and result.refused == ()


def test_a_price_typed_beside_the_brokers_is_used_only_when_the_same() -> None:
    same = _plan(cells=_cells(("RUNE", None, "225,00")), sales={"RUNE": SALE})
    assert same.refusals == {} and len(same.begun) == 1
    other = _plan(cells=_cells(("RUNE", None, 224)), sales={"RUNE": SALE})
    assert other.refusals == {"RUNE": "broker_price_used: 224"}
    (refused,) = other.refused
    assert (refused.refusal.reason, refused.refusal.instead) == ("broker_price_used", 225.0)
    # The broker's is the watch's.
    assert [w.sale_price for w in other.open] == [225.0]
    # Text beside it is not used either: the watch begins all the same, and the message says so.
    text = _plan(cells=_cells(("RUNE", None, "n/a")), sales={"RUNE": SALE})
    assert text.refusals == {"RUNE": "broker_price_used: n/a"}
    assert len(text.begun) == 1


def test_no_switches_a_watch_off_and_begins_none_while_it_stands() -> None:
    begins_none = _plan(cells=_cells(("RUNE", None, "no")), sales={"RUNE": SALE})
    assert (begins_none.open, begins_none.begun, begins_none.refusals) == ((), (), {})
    assert begins_none.switched_off == ("RUNE",)
    ends = _plan(
        cells=_cells(("RUNE", None, "No")), sales={"RUNE": SALE}, open_watches={"RUNE": _watch()}
    )
    assert ends.ended_pairs == [("RUNE", "SWITCHED_OFF")] and ends.open == ()


def test_no_cleared_reopens_the_watch_of_the_same_sale_however_old() -> None:
    later = NOW + timedelta(days=30)
    switched = EndedWatch(
        symbol="RUNE", sold_on=SOLD_ON, sale_price=225.0, why="SWITCHED_OFF", ended_at=NOW
    )
    result = _plan(cells=_cells(), sales={"RUNE": SALE}, ended={"RUNE": (switched,)}, now=later)
    assert [w.sold_on for w in result.open] == [SOLD_ON]
    # A watch the sale's exit ended any other way stays ended.
    cleared = switched.model_copy(update={"why": "CLEARED"})
    result = _plan(cells=_cells(), sales={"RUNE": SALE}, ended={"RUNE": (cleared,)})
    assert result.open == ()


@pytest.mark.parametrize(
    ("sale", "listing"),
    [
        # Eight days after the sale: a statement's old sale begins no watch on its own.
        (
            SALE.model_copy(update={"sold_on": date(2026, 11, 9)}),
            RUNE_LISTED.model_copy(update={"last_listed_on": date(2026, 11, 9)}),
        ),
        # An earlier exit: the stock was listed again after the sale.
        (SALE.model_copy(update={"sold_on": date(2026, 11, 13)}), RUNE_LISTED),
        # No cost from the broker to weigh the sale by.
        (SALE.model_copy(update={"avg_cost": None}), RUNE_LISTED),
    ],
)
def test_a_sale_that_is_not_the_latest_exit_or_has_no_cost_begins_none(
    sale: BrokerSale, listing: Listing
) -> None:
    result = _plan(cells=_cells(), sales={"RUNE": sale}, listings={"RUNE": listing})
    assert result.open == () and result.begun == ()


def test_a_watch_of_the_brokers_sale_stays_with_its_cell_empty() -> None:
    result = _plan(cells=_cells(), sales={"RUNE": SALE}, open_watches={"RUNE": _watch()})
    assert result.ended == () and [w.symbol for w in result.open] == ["RUNE"]
    # One begun from a price typed for another exit ends when the price is cleared, as before.
    old = SALE.model_copy(update={"sold_on": date(2026, 11, 13)})
    result = _plan(cells=_cells(), sales={"RUNE": old}, open_watches={"RUNE": _watch()})
    assert result.ended_pairs == [("RUNE", "CLEARED")]


def test_a_watch_begun_from_a_price_typed_takes_the_brokers_once_it_comes() -> None:
    typed = _watch(sale_price=224.0, avg_cost=206.0, history_low=210.0)
    result = _plan(
        cells=_cells(("RUNE", None, 224)), sales={"RUNE": SALE}, open_watches={"RUNE": typed}
    )
    assert result.changed == ("RUNE",)
    (watch,) = result.open
    assert (watch.sale_price, watch.avg_cost, watch.history_low) == (225.0, 205.0, 210.0)


def test_a_watch_of_the_brokers_sale_keeps_its_price_after_the_week() -> None:
    # Eight days on, the sale can begin no watch, but the one it began still follows it: a price
    # typed beside it is still not used.
    later = NOW + timedelta(days=8)
    result = _plan(
        cells=_cells(("RUNE", None, 224)),
        sales={"RUNE": SALE},
        open_watches={"RUNE": _watch()},
        now=later,
    )
    (watch,) = result.open
    assert (watch.sale_price, watch.avg_cost) == (225.0, 205.0) and result.changed == ()
    assert result.refusals == {"RUNE": "broker_price_used: 224"}


def test_a_watch_typed_the_day_before_its_sale_takes_the_brokers_sale() -> None:
    # A stop filled before the first cycle of its day: the typed watch is dated by the last reading
    # that listed it, the day before; the sale, by its own day, is of the same exit.
    typed = _watch(sold_on=date(2026, 11, 13), sale_price=224.0, avg_cost=206.0)
    result = _plan(cells=_cells(), sales={"RUNE": SALE}, open_watches={"RUNE": typed})
    assert result.ended == () and result.changed == ("RUNE",)
    (watch,) = result.open
    assert (watch.sold_on, watch.sale_price, watch.avg_cost) == (date(2026, 11, 13), 225.0, 205.0)


def test_only_the_sales_the_plan_may_act_on_are_handed_to_it() -> None:
    from trading_agent.reentry.plan import relevant_sales

    old = SALE.model_copy(update={"sold_on": date(2026, 10, 1)})
    switched = EndedWatch(
        symbol="AMD", sold_on=date(2026, 10, 1), sale_price=150.0, why="SWITCHED_OFF", ended_at=NOW
    )
    sales = {"RUNE": SALE, "OLD": old, "WEBO": old, "AMD": old}
    found = relevant_sales(sales, {"WEBO"}, {"AMD": (switched,)}, NOW.date())
    assert sorted(found) == ["AMD", "RUNE", "WEBO"]


def test_the_most_watches_at_once_for_a_brokers_sale() -> None:
    limits = LIMITS.model_copy(update={"max_watches": 1})
    webo = _watch(symbol="WEBO", sale_price=130.0, avg_cost=120.0)
    webo_sale = BrokerSale(symbol="WEBO", sold_on=SOLD_ON, net_price=130.0, avg_cost=120.0)
    result = _plan(
        cells=_cells(),
        sales={"RUNE": SALE, "WEBO": webo_sale},
        open_watches={"WEBO": webo},
        listings={"RUNE": RUNE_LISTED, "WEBO": RUNE_LISTED.model_copy(update={"symbol": "WEBO"})},
        limits=limits,
    )
    assert [w.symbol for w in result.open] == ["WEBO"]
    assert result.refusals == {"RUNE": "too_many: 225.00"}
    (refused,) = result.refused
    assert refused.refusal.broker_sale  # the sale itself, nothing typed


def test_with_mine_unread_no_sale_begins_a_watch_blind() -> None:
    # A `no` that could not be read might stand: nothing begins until Mine is read.
    result = _plan(cells=None, sales={"RUNE": SALE})
    assert result.open == () and result.refusals is None


def test_a_held_stock_begins_no_watch_from_its_old_sale() -> None:
    result = _plan(cells=_cells(), sales={"RUNE": SALE}, held={"RUNE"})
    assert result.open == ()


def test_watched_symbols_take_the_sales_too() -> None:
    assert watched_symbols(_cells(), {}, {"RUNE": SALE}) == {"RUNE"}


def test_a_watch_of_an_earlier_exit_carries_on_beside_a_new_sale() -> None:
    earlier = _watch(sold_on=date(2026, 11, 13))
    result = _plan(
        cells=_cells(("RUNE", None, 225)), sales={"RUNE": SALE}, open_watches={"RUNE": earlier}
    )
    assert [w.sold_on for w in result.open] == [date(2026, 11, 13)] and result.begun == ()
