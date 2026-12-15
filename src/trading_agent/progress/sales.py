"""Sales from fills (PRD AC-02 - AC-06, AC-14's mark, N2, N4; sad.md §6; data-model.md).

A sale is one stock's sell fills on one New York day, set against the last reading that listed the
stock — not the previous cycle's, so a failed read or parts filled across two cycles still make one
sale. Its kind is decided again each time while its day lasts: a part while the account holds fewer
shares, full once it holds none, bought back when a buy follows the sale that day and the account
holds the stock again, no fewer shares than before. The broker's realized profit is summed, never
recomputed (N2); a sale whose fills still lack their commission reports waits for the next read.

Every fill also gets its natural key, which finds one fill in both the broker's record and the
statement (N4): ``SYMBOL|UTC second|quantity|price|#n``, ``#n`` its place among the fills of that
source alike in the first four parts.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from trading_agent.config import CYCLE_ZONE
from trading_agent.trailing.percent import normalize_symbol

Side = Literal["BUY", "SELL"]
SaleKind = Literal["PART", "FULL", "BOUGHT_BACK"]
SaleSource = Literal["BROKER", "STATEMENT", "TYPED"]

_NEW_YORK = ZoneInfo(CYCLE_ZONE)

# Shares the broker reports as left over by rounding: a full sale of a fractional holding may leave
# 1e-9 of it, a buy-back come to 0.4999999999 of 0.5.
SHARE_EPSILON = 1e-6


class Fill(BaseModel):
    """One execution, as the broker's record or the statement gives it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str | None  # the broker's execution id; None for a statement row
    symbol: str
    side: Side
    filled_at: AwareDatetime
    quantity: float = Field(gt=0, allow_inf_nan=False)
    price: float = Field(gt=0, allow_inf_nan=False)
    # None until the broker's commission report arrives, which may be a cycle after the fill.
    commission: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # The broker's realized profit; a buy has none, and a sell has none until its report arrives.
    realized: float | None = Field(default=None, allow_inf_nan=False)

    @property
    def complete(self) -> bool:
        """Whether its report is in: a commission, and for a sell the realized profit."""
        return self.commission is not None and (self.side == "BUY" or self.realized is not None)


class Listing(BaseModel):
    """The last reading that listed a stock before the day's first sell: what a sale of it is set
    against. A later one — taken after a part sold, or after a buy-back — would set it against
    the wrong quantity and stop, so ``sales_of`` refuses it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    listed_at: AwareDatetime
    quantity: float = Field(gt=0, allow_inf_nan=False)
    avg_cost: float = Field(gt=0, allow_inf_nan=False)
    rec_stop: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class Sale(BaseModel):
    """One stock's sale of one New York day (data-model.md ``sales``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    sold_on: date
    source: SaleSource
    kind: SaleKind
    quantity: float = Field(gt=0)
    net_price: float = Field(gt=0)
    commission: float = Field(ge=0)
    realized: float
    avg_cost: float | None = None
    held_before: float | None = None
    rec_stop: float | None = None
    rebuy_price: float | None = None
    # At or below the recommended stop plus its margin; None when no stop was published.
    stop_sale: bool | None = None
    fill_keys: tuple[str, ...] = ()


class SalesOfDay(BaseModel):
    """What one read of fills makes: the sales; each stock and day whose reports are not all in
    yet; and each stock and day that makes no sale, with why — one odd fill never stops the rest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sales: tuple[Sale, ...]
    waiting: tuple[tuple[str, date], ...]
    refused: tuple[tuple[str, date, str], ...] = ()


def session_of(moment: datetime) -> date:
    """The New York date a moment falls on: the session a fill belongs to."""
    return moment.astimezone(_NEW_YORK).date()


def _number(value: float) -> str:
    # At most six decimals, trailing zeros dropped: 0.5, 158.74, 206.
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _utc_second(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def natural_keys(fills: Sequence[Fill]) -> list[str]:
    """Each fill's natural key, in the order given: the broker's fills in execution-id order, the
    statement's in row order, so two real fills alike in the first four parts are ``#1`` and ``#2``
    in either source (data-model.md)."""
    seen: dict[str, int] = defaultdict(int)
    keys: list[str] = []
    for f in fills:
        base = "|".join(
            (
                normalize_symbol(f.symbol),
                _utc_second(f.filled_at),
                _number(f.quantity),
                _number(f.price),
            )
        )
        seen[base] += 1
        keys.append(f"{base}|#{seen[base]}")
    return keys


def is_stop_sale(net_price: float, rec_stop: float | None, within_pct: float) -> bool | None:
    """At or below the recommended stop plus ``within_pct`` of it (owner, 2026-12-05); unknown
    without a stop."""
    if rec_stop is None:
        return None
    return net_price <= rec_stop * (1 + within_pct / 100)


def _weighted(fills: Sequence[Fill]) -> tuple[float, float, float]:
    quantity = sum(f.quantity for f in fills)
    gross = sum(f.quantity * f.price for f in fills)
    commission = sum(f.commission or 0.0 for f in fills)
    return quantity, gross, commission


def sales_of(
    fills: Sequence[Fill],
    listings: Mapping[str, Listing],
    held_now: Mapping[str, float],
    *,
    source: Literal["BROKER", "STATEMENT"],
    stop_within_pct: float,
) -> SalesOfDay:
    """The sales the fills make, one per stock and New York day, by symbol and day.

    ``fills`` come in their source's order — the broker's by execution id, the statement's by row —
    which their natural keys are numbered in. ``listings`` and ``held_now`` are keyed by normalized
    symbol: the last reading that listed each stock before its first sell that day, and what the
    account holds now (a stock not held is absent or 0)."""
    keyed = list(zip(fills, natural_keys(fills), strict=True))
    by_stock: dict[tuple[str, date], list[tuple[Fill, str]]] = defaultdict(list)
    for f, natural in keyed:
        by_stock[(normalize_symbol(f.symbol), session_of(f.filled_at))].append((f, natural))
    sales: list[Sale] = []
    waiting: list[tuple[str, date]] = []
    refused: list[tuple[str, date, str]] = []
    for (symbol, day), group in sorted(by_stock.items()):
        sells = sorted(((f, k) for f, k in group if f.side == "SELL"), key=lambda p: p[0].filled_at)
        if not sells:
            continue
        last_sell = sells[-1][0].filled_at
        # A buy in the same second as the last sell is taken as after it: the record's seconds
        # cannot order them, and a stop and its buy-back can share one.
        buys_after = [(f, k) for f, k in group if f.side == "BUY" and f.filled_at >= last_sell]
        own = sells + buys_after
        if not all(f.complete for f, _ in own):
            waiting.append((symbol, day))
            continue
        listing = listings.get(symbol)
        if listing is not None and listing.listed_at >= sells[0][0].filled_at:
            refused.append((symbol, day, "the reading given was taken after the day's first sell"))
            continue
        quantity, gross, commission = _weighted([f for f, _ in sells])
        net_price = (gross - commission) / quantity
        if net_price <= 0:
            refused.append((symbol, day, "the commissions are at least what the sale brought"))
            continue
        realized = sum(f.realized or 0.0 for f, _ in sells)
        held = held_now.get(symbol, 0.0)
        rebuy_price: float | None = None
        if held <= SHARE_EPSILON:
            kind: SaleKind = "FULL"
        elif buys_after and (listing is None or held >= listing.quantity - SHARE_EPSILON):
            kind = "BOUGHT_BACK"
            b_quantity, b_gross, b_commission = _weighted([f for f, _ in buys_after])
            rebuy_price = (b_gross + b_commission) / b_quantity
        else:
            kind = "PART"
        rec_stop = listing.rec_stop if listing else None
        sales.append(
            Sale(
                symbol=symbol,
                sold_on=day,
                source=source,
                kind=kind,
                quantity=quantity,
                net_price=net_price,
                commission=commission,
                realized=realized,
                avg_cost=listing.avg_cost if listing else None,
                held_before=listing.quantity if listing else None,
                rec_stop=rec_stop,
                rebuy_price=rebuy_price,
                stop_sale=is_stop_sale(net_price, rec_stop, stop_within_pct),
                # The sale's own fills — its sells and, bought back, the buys after them — by their
                # natural keys, which find a fill whichever source stored it first (N4).
                fill_keys=tuple(k for _, k in (own if kind == "BOUGHT_BACK" else sells)),
            )
        )
    return SalesOfDay(sales=tuple(sales), waiting=tuple(waiting), refused=tuple(refused))


def typed_sale(
    symbol: str, left_on: date, price: float, listing: Listing, *, stop_within_pct: float
) -> Sale:
    """A sale the broker's record no longer showed, from the price typed on ``Mine`` (AC-06): the
    whole holding of the last reading, its profit computed from the broker's average cost and
    marked by its source."""
    return Sale(
        symbol=normalize_symbol(symbol),
        sold_on=left_on,
        source="TYPED",
        kind="FULL",
        quantity=listing.quantity,
        net_price=price,
        commission=0.0,
        realized=(price - listing.avg_cost) * listing.quantity,
        avg_cost=listing.avg_cost,
        held_before=listing.quantity,
        rec_stop=listing.rec_stop,
        stop_sale=is_stop_sale(price, listing.rec_stop, stop_within_pct),
    )
