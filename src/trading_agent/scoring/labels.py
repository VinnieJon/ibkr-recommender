"""Insider labels (CONTEXT.md: opportunistic / routine / unclassified insider).

A label belongs to an insider for one calendar year and is set only from the months in which they
traded in the years before it — never from that year itself, so a label cannot know of a trade it
is meant to precede.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

from .method import LABEL_YEARS

if TYPE_CHECKING:
    # For annotations only, so the store can import this package's names without a cycle.
    from trading_agent.state.disclosure_store import TradeMonth

Label = Literal["OPPORTUNISTIC", "ROUTINE", "UNCLASSIFIED"]


def insider_label(year: int, months: Iterable[TradeMonth]) -> Label:
    """The label one insider carries for ``year``, from the months in which they traded.

    ``months`` are one insider's, from any years; only the three before ``year`` count. Unclassified
    without a trade in each of those years; routine with a trade in the same calendar month in each
    of them; opportunistic otherwise.
    """
    window: dict[int, set[int]] = {y: set() for y in range(year - LABEL_YEARS, year)}
    owners: set[str] = set()
    for traded in months:
        owners.add(traded.owner_cik)
        if traded.year in window:
            window[traded.year].add(traded.month)
    if len(owners) > 1:
        raise ValueError(f"trade months of {len(owners)} insiders given; a label is one insider's")

    if not all(window.values()):
        return "UNCLASSIFIED"
    if set.intersection(*window.values()):
        return "ROUTINE"
    return "OPPORTUNISTIC"
