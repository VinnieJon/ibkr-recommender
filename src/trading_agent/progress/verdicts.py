"""A verdict on each full sale (portfolio progress PRD AC-14, AC-15; sad.md §6; data-model.md).

What the sale saved or cost against the price afterwards: its net price less the close of the 20th
session after it — or less the re-buy price, if the user bought the stock back sooner — times the
shares sold. Above zero it saved that much, below zero it cost it. Until then it is pending, with
the figure at the last close. A sale of part of a holding gets none. Once fixed, it never changes.

Every price is compared on the sale's own basis. A daily history is restated for every split up to
the day it was fetched, so its closes are multiplied by the split ratio — the sale's price that day
over the history's close that day, read as the watch reads it (``reentry.split_ratio``): 2 after a
2-for-1 split. A re-buy's price is as traded on its day, which is the history's basis while no split
came after it — the verdict is fixed the session it is seen — so it is multiplied by the ratio too.

Pure: no clock, no store, no broker.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.progress.sales import Sale
from trading_agent.progress.sessions import nth_session_after, sessions_between

ComparedWith = Literal["CLOSE", "REBUY"]


class ReBuy(BaseModel):
    """The stock bought again after a sale: the day and its price as traded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    on: date
    price: float = Field(gt=0, allow_inf_nan=False)


class Verdict(BaseModel):
    """A sale's verdict as it stands: fixed, or pending with the last close known."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fixed: bool
    # The price compared with, on the sale's basis; None while no close after the sale is known.
    price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    on: date | None = None  # the session of that price
    compared_with: ComparedWith | None = None
    # Sessions after the sale's day seen so far: at most the verdict's sessions.
    sessions: int = Field(default=0, ge=0)
    value: float | None = Field(default=None, allow_inf_nan=False)


def _value(sale: Sale, price: float) -> float:
    return (sale.net_price - price) * sale.quantity


def judge(
    sale: Sale,
    closes: Sequence[tuple[date, float | None]],
    *,
    sessions: int,
    split_ratio: float = 1.0,
    rebuy: ReBuy | None = None,
) -> Verdict | None:
    """The verdict on ``sale`` from the stock's daily ``closes`` — every session the history holds,
    split-restated, a close None where it gave none — and a re-buy on or after the sale's day, if
    any. None for a sale of part of a holding (AC-04).

    The session it is due at is the exchange's ``sessions``th after the sale's day, by its calendar,
    whatever the history holds: a re-buy after it is no re-buy within it. At that session the first
    close known on or after it fixes the verdict, so a session the history has no close for delays
    it, never stops it."""
    if sessions < 1:
        raise ValueError(f"a verdict is due after one session or more, not {sessions}")
    if sale.kind == "PART":
        return None
    if sale.kind == "BOUGHT_BACK":
        # Bought back the same day: the re-buy price, at once (AC-04, AC-14).
        if sale.rebuy_price is None:
            raise ValueError(f"{sale.symbol} bought back on {sale.sold_on} without its price")
        return Verdict(
            fixed=True,
            price=sale.rebuy_price,
            on=sale.sold_on,
            compared_with="REBUY",
            value=_value(sale, sale.rebuy_price),
        )
    due = nth_session_after(sale.sold_on, sessions)
    after = sorted((day, close) for day, close in closes if day > sale.sold_on)
    if rebuy is not None and sale.sold_on <= rebuy.on <= due:
        # As traded on its day, the history's basis while no split came after it: on the sale's.
        price = rebuy.price * split_ratio
        return Verdict(
            fixed=True,
            price=price,
            on=rebuy.on,
            compared_with="REBUY",
            sessions=sessions_between(sale.sold_on, rebuy.on),
            value=_value(sale, price),
        )
    fixing = next(((d, c) for d, c in after if d >= due and c is not None), None)
    if fixing is not None:
        day, close = fixing
        price = close * split_ratio
        return Verdict(
            fixed=True,
            price=price,
            on=day,
            compared_with="CLOSE",
            sessions=sessions,
            value=_value(sale, price),
        )
    known = [(d, c) for d, c in after if d < due and c is not None]
    seen = min(sessions_between(sale.sold_on, after[-1][0]), sessions) if after else 0
    if not known:
        return Verdict(fixed=False, sessions=seen)
    day, close = known[-1]
    price = close * split_ratio
    return Verdict(
        fixed=False,
        price=price,
        on=day,
        compared_with="CLOSE",
        sessions=seen,
        value=_value(sale, price),
    )


class SaleVerdict(BaseModel):
    """A full sale as stored, with its verdict as it stands — fixed, pending with the last close,
    or None before any close after it was seen — and the split ratio its prices are compared at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sale: Sale
    split_ratio: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    verdict: Verdict | None = None
