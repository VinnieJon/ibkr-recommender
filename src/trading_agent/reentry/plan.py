"""One cycle's plan for the watches after a sale (PRD AC-01 - AC-13; sad.md §6; ADR 0024, amended
by ADR 0027; portfolio progress AC-02, AC-06 - AC-08).

The cycle hands in what it read — `Mine`'s `Sold at` cells, the holdings, the open watches, the
agent's own listings, the stocks' latest full sales from the broker, the watches ended, the broker's
prices of each watched stock — and stores what comes back in one transaction: the watches that end,
every open one as it now stands, and what is told once. Pure: no spreadsheet, no store, no broker.

The order within a cycle:

1. A watch whose stock is held again ends (AC-09); one with `no` in its `Sold at` is switched off;
   one begun from a typed price ends when the price is cleared — each only when `Mine`'s `Sold at`
   was read at all: unread, every watch stays.
2. Each stock with a full sale the broker reported since it was last listed begins a watch from the
   broker's price and cost, unless `no` stands or the most stocks are watched; a different price
   typed is told once as not used (AC-07). A stock with only a price typed is judged as before
   (:func:`.rules.judge`), set against the broker's cost (AC-06).
3. Each watch the broker priced this cycle takes its history — a split first (AC-08), then the
   session lows (AC-05) — and its quote; a quote at the level, with no signal at this low, signals.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from trading_agent.reentry.rules import (
    UNPRICED_SESSIONS,
    Keep,
    Known,
    PassOver,
    Refuse,
    SoldCells,
    SoldRow,
    Suggestion,
    Take,
    Typed,
    Wait,
    judge,
    level,
    parse_price,
    profit_per_share,
    same_price,
    session_low,
    sessions_since,
    signal_due,
    split_ratio,
    suggest,
)
from trading_agent.reentry.state import BrokerSale, EndedWatch, EndWhy, Listing, WatchState
from trading_agent.trailing.percent import normalize_symbol

_NEW_YORK = ZoneInfo("America/New_York")

# What a waiting value is kept as among the told-once refusals (AC-07b).
STILL_HELD = "still_held"
# A broker's sale begins a watch on its own within this many days of it; later only to reopen the
# watch a `no` switched off (AC-08). Older sales — a statement's, months back — begin none.
BEGIN_WITHIN_DAYS = 7


class Limits(BaseModel):
    """The settings the plan reads: the default trailing percent and the `sold:` section."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rebound_pct: float = Field(gt=0)
    profit_floor_pct: float = Field(gt=0)
    typo_pct: float = Field(gt=0)
    split_tolerance_pct: float = Field(gt=0)
    max_watches: int = Field(ge=1)


class History(BaseModel):
    """What one daily history gives a watch: the broker's id, and each session's split-restated
    low and close (never dividend-adjusted: a dividend is no split)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instrument_id: int
    fetched_on: date  # New York date
    lows: tuple[tuple[date, float | None], ...]
    closes: tuple[tuple[date, float | None], ...]


class Pricing(BaseModel):
    """What the broker gave one watched stock this cycle; an error when it gave nothing usable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quote: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    quote_at: AwareDatetime | None = None
    history: History | None = None
    # The broker's id for a watch that had none, or in place of a stale one: kept on the watch.
    instrument_id: int | None = None
    error: str | None = None


class Begun(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    # On the current basis, as the low and the level are: a new watch's ratio is 1, so as typed.
    sale_price: float
    avg_cost: float  # what the shares sold cost, which the message weighs the sale by
    low: float
    level: float


class Signal(BaseModel):
    """A re-entry level reached (AC-02 - AC-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    sold_on: date
    low: float
    level: float
    price: float
    price_at: AwareDatetime
    profit: float  # per share, on the current basis
    # The sale price and the cost on the current basis, a split allowed for: the sale's result and
    # the price's move since it, which the message gives (owner, 2026-12-12).
    sale_price: float
    avg_cost: float
    suggestion: Suggestion
    # The first price the watch has had, already at the level: passed before the watch began.
    before_watch: bool


class SplitFound(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    ratio: float  # typed values ÷ this


class Unpriced(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    since: AwareDatetime


class Ended(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    why: EndWhy


class Waiting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    typed: Typed


class Refused(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    refusal: Refuse


class Plan(BaseModel):
    """What the cycle stores, logs and tells of the watches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ended: tuple[Ended, ...] = ()
    open: tuple[WatchState, ...] = ()
    # Each symbol with a refused or waiting value, as "why: value"; None when `Mine`'s sale prices
    # were not read, which keeps the stored ones as they were.
    refusals: dict[str, str] | None = None
    begun: tuple[Begun, ...] = ()
    changed: tuple[str, ...] = ()
    signals: tuple[Signal, ...] = ()
    splits: tuple[SplitFound, ...] = ()
    unpriced: tuple[Unpriced, ...] = ()
    waiting: tuple[Waiting, ...] = ()
    refused: tuple[Refused, ...] = ()
    # The stocks with `no` standing in their `Sold at` (AC-08), for the holdings message.
    switched_off: tuple[str, ...] = ()

    @property
    def ended_pairs(self) -> list[tuple[str, EndWhy]]:
        return [(e.symbol, e.why) for e in self.ended]


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def sold_rows(cells: Sequence[SoldCells]) -> dict[str, list[SoldRow]]:
    """The rows with a sale price, by normalized symbol: a row without a symbol or a sale price
    says nothing about a watch."""
    rows: dict[str, list[SoldRow]] = {}
    for c in cells:
        if _blank(c.symbol) or _blank(c.sold_at):
            continue
        symbol = normalize_symbol(str(c.symbol))
        rows.setdefault(symbol, []).append(SoldRow(symbol=symbol, sold_at=c.sold_at))
    return rows


def watched_symbols(
    cells: Sequence[SoldCells] | None,
    open_watches: Collection[str],
    sales: Collection[str] = (),
) -> set[str]:
    """Every symbol the plan may need the agent's own listings and ended watches of."""
    typed = set(sold_rows(cells)) if cells is not None else set()
    return set(open_watches) | typed | set(sales)


def _typed_beside(row: SoldRow, sale: BrokerSale) -> Refuse | None:
    """Whatever is typed beside the broker's sale but `no`: None when a price the same to the cent,
    used without a word; else not used, told once with the broker's price, which the watch follows
    (AC-07)."""
    typed = parse_price(row.sold_at)
    if typed is not None and same_price(typed, sale.net_price):
        return None
    return Refuse(
        reason="broker_price_used", value=str(row.sold_at).strip(), instead=sale.net_price
    )


def _backed(watch: WatchState, sale: BrokerSale | None) -> bool:
    """Whether an open watch is the broker's sale's: begun from it, or begun from a price typed for
    the same exit, which the sale has since confirmed. A typed watch is dated by the last reading
    that listed the stock, the sale by its own day, on or after it; an open watch means the stock
    has not been held since, so a sale that late is of its exit."""
    return sale is not None and sale.sold_on >= watch.sold_on


def relevant_sales(
    sales: Mapping[str, BrokerSale],
    open_watches: Collection[str],
    ended: Mapping[str, Sequence[EndedWatch]],
    today: date,
) -> dict[str, BrokerSale]:
    """The sales the plan may act on: within :data:`BEGIN_WITHIN_DAYS`, of a stock watched now,
    or reopening a watch a `no` switched off — not every exit the statement ever gave."""
    return {
        symbol: sale
        for symbol, sale in sales.items()
        if (today - sale.sold_on).days <= BEGIN_WITHIN_DAYS
        or symbol in open_watches
        or any(e.why == "SWITCHED_OFF" and e.sold_on == sale.sold_on for e in ended.get(symbol, ()))
    }


def _beginning(
    sale: BrokerSale | None,
    listing: Listing | None,
    earlier: Sequence[EndedWatch],
    today: date,
) -> BrokerSale | None:
    """The sale a watch begins from, or None: a full sale since the stock was last listed — its
    latest exit — with the broker's cost, within :data:`BEGIN_WITHIN_DAYS` or reopening a watch a
    `no` switched off; never one whose watch ended any other way."""
    if sale is None or listing is None or sale.avg_cost is None:
        return None
    if sale.sold_on < listing.last_listed_on:
        return None  # an earlier exit: the stock was held again after it
    same = [e for e in earlier if e.sold_on == sale.sold_on]
    if same:
        return sale if same[0].why == "SWITCHED_OFF" else None
    return sale if (today - sale.sold_on).days <= BEGIN_WITHIN_DAYS else None


def plan(
    *,
    cells: Sequence[SoldCells] | None,
    held: Collection[str],
    open_watches: Mapping[str, WatchState],
    listings: Mapping[str, Listing],
    ended: Mapping[str, Sequence[EndedWatch]],
    pricing: Mapping[str, Pricing],
    exchanges: Mapping[str, str],
    limits: Limits,
    now: datetime,
    sales: Mapping[str, BrokerSale] | None = None,
) -> Plan:
    """One cycle's watches, decided (module docstring). ``held`` is normalized, as the store's
    symbols are; ``ended`` newest first; ``sales`` each stock's latest full sale, by normalized
    symbol."""
    today = now.astimezone(_NEW_YORK).date()
    held_now = {normalize_symbol(s) for s in held}
    rows = sold_rows(cells) if cells is not None else None
    broker = dict(sales or {})
    current = dict(open_watches)
    ended_now: list[Ended] = []
    rebought: dict[str, float] = {}
    switched_off = sorted(
        s for s, found in (rows or {}).items() if any(r.switched_off for r in found)
    )

    # 1. Watches that end.
    for symbol, watch in sorted(open_watches.items()):
        sale = broker.get(symbol)
        if symbol in held_now:
            ended_now.append(Ended(symbol=symbol, why="HELD_AGAIN"))
            rebought[symbol] = watch.sale_price
            del current[symbol]
        elif symbol in switched_off:
            ended_now.append(Ended(symbol=symbol, why="SWITCHED_OFF"))
            del current[symbol]
        elif rows is not None and symbol not in rows and not _backed(watch, sale):
            # Begun from a price typed, now cleared; one begun from the broker's sale stays.
            ended_now.append(Ended(symbol=symbol, why="CLEARED"))
            del current[symbol]

    # 2. The broker's sales, and the rows with a sale price typed.
    refusals: dict[str, str] | None = None if rows is None else {}
    begun: list[Begun] = []
    changed: list[str] = []
    waiting: list[Waiting] = []
    refused: list[Refused] = []
    for symbol in sorted(set(rows or {}) | set(broker)):
        found = (rows or {}).get(symbol, [])
        listing = listings.get(symbol)
        earlier = list(ended.get(symbol, ()))
        if len(found) > 1:
            assert refusals is not None
            refusal = Refuse(reason="listed_twice", value=str(found[0].sold_at).strip())
            refusals[symbol] = f"{refusal.reason}: {refusal.value}"
            refused.append(Refused(symbol=symbol, refusal=refusal))
            continue
        if symbol in switched_off or (rows is None and symbol not in current):
            # `no` stands; or `Mine` unread, and nothing to begin or end blind.
            continue
        row = found[0] if found else None
        open_watch = current.get(symbol)
        raw = None if symbol in held_now else broker.get(symbol)
        # A watch the broker's sale backs follows it however long open; else a sale may begin one.
        backed = open_watch is not None and _backed(open_watch, raw)
        sale = raw if backed else _beginning(raw, listing, earlier, today)
        if sale is not None:
            if row is not None and refusals is not None:
                not_used = _typed_beside(row, sale)
                if not_used is not None:
                    refusals[symbol] = f"{not_used.reason}: {not_used.value}"
                    refused.append(Refused(symbol=symbol, refusal=not_used))
            if open_watch is not None:
                if backed and sale.avg_cost is not None and not (
                    same_price(open_watch.sale_price, sale.net_price)
                    and same_price(open_watch.avg_cost, sale.avg_cost)
                ):
                    # Begun from a price typed before the broker's came: the broker's is used.
                    current[symbol] = open_watch.model_copy(
                        update={"sale_price": sale.net_price, "avg_cost": sale.avg_cost}
                    )
                    changed.append(symbol)
                continue  # the broker's watch, or one of another exit, carries on
            assert sale.avg_cost is not None and listing is not None  # _beginning's
            if len(current) >= limits.max_watches:
                if refusals is not None:
                    refusal = Refuse(
                        reason="too_many", value=f"{sale.net_price:.2f}", broker_sale=True
                    )
                    refusals[symbol] = f"too_many: {refusal.value}"
                    refused.append(Refused(symbol=symbol, refusal=refusal))
                continue
            watch = WatchState(
                symbol=symbol,
                sold_on=sale.sold_on,
                sale_price=sale.net_price,
                avg_cost=sale.avg_cost,
                instrument_id=listing.instrument_id,
                exchange=exchanges.get(symbol),
                started_at=now,
            )
            begun.append(
                Begun(
                    symbol=symbol,
                    sale_price=watch.current_sale_price,
                    avg_cost=watch.current_avg_cost,
                    low=watch.low,
                    level=level(watch.low, limits.rebound_pct),
                )
            )
            current[symbol] = watch
            continue
        if row is None:
            continue
        assert refusals is not None
        held_again = symbol in held_now
        last_rebuy = next((e for e in earlier if e.why == "HELD_AGAIN"), None)
        rebought_price = rebought.get(symbol) or (
            last_rebuy.sale_price if held_again and last_rebuy else None
        )
        previous = next(
            (
                e.sale_price
                for e in earlier
                if listing is not None and e.sold_on < listing.last_listed_on
            ),
            None,
        )
        open_watch = current.get(symbol)
        known = Known(
            held=held_again,
            ever_held=listing is not None,
            cost=None if listing is None else listing.avg_cost,
            last_price=None if held_again or listing is None else listing.last_price,
            open=None if open_watch is None else open_watch.typed,
            previous_sale_price=previous,
            rebought_sale_price=rebought_price if held_again else None,
        )
        judged = judge(
            row,
            known,
            open_count=len(current),
            max_watches=limits.max_watches,
            typo_pct=limits.typo_pct,
        )
        if isinstance(judged, Take):
            assert listing is not None  # judge refuses a stock never held
            if open_watch is None:
                watch = WatchState(
                    symbol=symbol,
                    sold_on=listing.last_listed_on,
                    sale_price=judged.typed.sale_price,
                    avg_cost=judged.typed.avg_cost,
                    instrument_id=listing.instrument_id,
                    exchange=exchanges.get(symbol),
                    started_at=now,
                )
                begun.append(
                    Begun(
                        symbol=symbol,
                        sale_price=watch.current_sale_price,
                        avg_cost=watch.current_avg_cost,
                        low=watch.low,
                        level=level(watch.low, limits.rebound_pct),
                    )
                )
            else:
                watch = open_watch.model_copy(
                    update={
                        "sale_price": judged.typed.sale_price,
                        "avg_cost": judged.typed.avg_cost,
                    }
                )
                changed.append(symbol)
            current[symbol] = watch
        elif isinstance(judged, Wait):
            refusals[symbol] = f"{STILL_HELD}: {str(row.sold_at).strip()}"
            waiting.append(Waiting(symbol=symbol, typed=judged.typed))
        elif isinstance(judged, Refuse):
            refusals[symbol] = f"{judged.reason}: {judged.value}"
            refused.append(Refused(symbol=symbol, refusal=judged))
        else:
            assert isinstance(judged, Keep | PassOver)

    # 3. Prices.
    signals: list[Signal] = []
    splits: list[SplitFound] = []
    unpriced: list[Unpriced] = []
    new = {b.symbol for b in begun}
    for symbol, watch in sorted(current.items()):
        priced = pricing.get(symbol)
        if priced is None or symbol in new:
            continue  # begun this cycle, after the broker was read: priced from the next
        updated, split, signal, gone = _priced(watch, priced, listings.get(symbol), limits, now)
        if split is not None:
            splits.append(split)
        if signal is not None:
            signals.append(signal)
        if gone is not None and sessions_since(gone.since.astimezone(_NEW_YORK).date(), today) >= (
            UNPRICED_SESSIONS
        ):
            unpriced.append(gone)
        current[symbol] = updated

    return Plan(
        ended=tuple(ended_now),
        open=tuple(current[s] for s in sorted(current)),
        refusals=refusals,
        begun=tuple(begun),
        changed=tuple(changed),
        signals=tuple(signals),
        splits=tuple(splits),
        unpriced=tuple(unpriced),
        waiting=tuple(waiting),
        refused=tuple(refused),
        switched_off=tuple(switched_off),
    )


def _priced(
    watch: WatchState,
    priced: Pricing,
    listing: Listing | None,
    limits: Limits,
    now: datetime,
) -> tuple[WatchState, SplitFound | None, Signal | None, Unpriced | None]:
    """One watch with what the broker gave it this cycle: the watch as it now stands, a split
    found, a signal, and how long it has gone unpriced."""
    update: dict[str, object] = {}
    split: SplitFound | None = None
    ratio = watch.split_ratio
    if priced.instrument_id is not None:  # one the watch lacked, or a stale one replaced
        update["instrument_id"] = priced.instrument_id
    if priced.history is not None:
        history = priced.history
        update["instrument_id"] = history.instrument_id
        update["history_on"] = history.fetched_on
        close = dict(history.closes).get(watch.sold_on)
        own = None if listing is None else listing.last_price
        if own is not None and close is not None:
            found = split_ratio(own, close, limits.split_tolerance_pct)
            if not math.isclose(found, watch.split_ratio, rel_tol=1e-9):
                # Everything stored on the old basis moves to the new one.
                factor = watch.split_ratio / found
                for name in ("quote_low", "signalled_low", "last_price"):
                    value = getattr(watch, name)
                    update[name] = None if value is None else value * factor
                update["split_ratio"] = found
                ratio = found
                split = SplitFound(symbol=watch.symbol, ratio=found)
        lowest = session_low(history.lows, watch.sold_on)
        update["history_low"] = None if lowest is None else lowest[0]
        update["history_low_on"] = None if lowest is None else lowest[1]

    signal: Signal | None = None
    gone: Unpriced | None = None
    if priced.quote is not None:
        price = priced.quote
        at = priced.quote_at or now
        quote_low = update.get("quote_low", watch.quote_low)
        assert quote_low is None or isinstance(quote_low, float)
        update.update(
            {
                "last_price": price,
                "last_price_at": at,
                "quote_low": price if quote_low is None else min(quote_low, price),
                "quote_low_at": at
                if quote_low is None or price < quote_low
                else watch.quote_low_at,
                "unpriced_since": None,
            }
        )
        stood = watch.model_copy(update=update)
        low = stood.low
        at_level = level(low, limits.rebound_pct)
        if signal_due(price, at_level, low, stood.signalled_low):
            profit = profit_per_share(stood.typed, ratio)
            signal = Signal(
                symbol=watch.symbol,
                sold_on=watch.sold_on,
                low=low,
                level=at_level,
                price=price,
                price_at=at,
                profit=profit,
                sale_price=stood.current_sale_price,
                avg_cost=stood.current_avg_cost,
                suggestion=suggest(profit, at_level, limits.rebound_pct, limits.profit_floor_pct),
                before_watch=watch.last_price is None,
            )
            update["signalled_low"] = low
    else:
        since = watch.unpriced_since or now
        update["unpriced_since"] = since
        gone = Unpriced(symbol=watch.symbol, since=since)
    return watch.model_copy(update=update), split, signal, gone
