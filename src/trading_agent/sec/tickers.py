"""Living or vanished, from the SEC's current ticker map (Iter 4 t10; CONTEXT.md: living /
vanished company; sad.md §4 *Which company is which*).

The map lists every company the SEC currently associates with a ticker, by CIK. A stored company the
map lists is living, with the map's ticker and exchange; one it no longer lists is vanished — its
ticker is cleared, so it is priced from the free source by the ticker it traded under at the time.
The map is dated by the day it was read: it says what is listed now, not since when.
"""

from __future__ import annotations

import json
from datetime import date

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trading_agent.fetch import Fetcher
from trading_agent.sec.edgar import SITE
from trading_agent.sec.filing import owner_cik, why
from trading_agent.state.disclosure_store import DisclosureStore, Issuer

log = structlog.get_logger(__name__)

MAP_URL = f"{SITE}/files/company_tickers_exchange.json"
# The map lists about 8,000 companies under 10,000 tickers. One far shorter is not the map — a
# truncated or emptied answer — and applying it would mark every stored company vanished at once.
_MIN_COMPANIES = 5000


class MapUnreadable(Exception):
    """The ticker map could not be read, or is too short to be the whole map."""


class Listing(BaseModel):
    """A company as the map lists it."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=r"^\d{10}$")
    name: str
    ticker: str
    exchange: str | None


class TickerMap(BaseModel):
    """The map by CIK, and how many of its rows were not a company."""

    model_config = ConfigDict(frozen=True)

    listed: dict[str, Listing]
    skipped: int = Field(ge=0)


class Listings(BaseModel):
    """Every row of the map in the SEC's order — a company once per ticker — and how many of its
    rows were not a company."""

    model_config = ConfigDict(frozen=True)

    rows: tuple[Listing, ...]
    skipped: int = Field(ge=0)


class Applied(BaseModel):
    """What applying one map changed: the counts its check and the log are made of."""

    model_config = ConfigDict(frozen=True)

    living: int = Field(ge=0, description="Stored companies the map lists")
    vanished: int = Field(ge=0, description="Stored companies it does not")
    newly_vanished: int = Field(
        ge=0, description="Living by the previous map, vanished by this one"
    )
    newly_living: int = Field(ge=0, description="Vanished or unjudged before, listed now")
    # Judged by a later map already — a replay, a clock stepped back — and left as they are.
    newer: int = Field(ge=0, description="Stored companies a later map already judged")
    skipped_rows: int = Field(ge=0, description="Rows of the map that were not a company")


def read_map(body: bytes) -> TickerMap:
    """The map by CIK. A company with several tickers — share classes, warrants, units — is listed
    once per ticker; the first, which the SEC puts first, is kept: GOOGL, not GOOG. A row that is
    not a company — no ticker, no name — is skipped and counted; it does not cost the map."""
    every = read_listings(body)
    listed: dict[str, Listing] = {}
    for row in every.rows:
        listed.setdefault(row.cik, row)
    return TickerMap(listed=listed, skipped=every.skipped)


def read_listings(body: bytes) -> Listings:
    """Every row of the map, in its order: what the candidates' universe chooses a company's common
    stock from (``candidates.universe``). Refused as :func:`read_map` refuses it."""
    try:
        document = json.loads(body)
        fields = document["fields"]
        at = {name: fields.index(name) for name in ("cik", "name", "ticker", "exchange")}
        data = list(document["data"])
    except (ValueError, KeyError, TypeError) as exc:
        raise MapUnreadable(why(exc)) from exc
    rows: list[Listing] = []
    skipped = 0
    for row in data:
        try:
            rows.append(
                Listing(
                    cik=owner_cik(str(row[at["cik"]])),
                    name=row[at["name"]],
                    ticker=row[at["ticker"]],
                    exchange=row[at["exchange"]],
                )
            )
        except (ValueError, KeyError, TypeError, IndexError, ValidationError):
            skipped += 1
    companies = len({r.cik for r in rows})
    if companies < _MIN_COMPANIES:
        raise MapUnreadable(f"the map lists {companies} companies; the whole map lists about 8,000")
    return Listings(rows=tuple(rows), skipped=skipped)


def refresh(fetcher: Fetcher, store: DisclosureStore, today: date) -> Applied:
    """Apply the current map, dated ``today`` (a New York date), to every stored company.

    Read and written in one transaction, so the counts are of what was stored. A company a later
    map has already judged keeps that judgement, and is counted apart.
    """
    current = read_map(fetcher.get(MAP_URL).body)
    judged: list[Issuer] = []
    newly_vanished = newly_living = newer = 0
    with store.transaction():
        for issuer in store.issuers():
            if issuer.map_date > today:
                newer += 1
                continue
            now = _judged(issuer, current.listed.get(issuer.cik), today)
            newly_vanished += issuer.ticker is not None and now.ticker is None
            newly_living += issuer.ticker is None and now.ticker is not None
            judged.append(now)
        store.store_issuers(judged)
    applied = Applied(
        living=sum(1 for i in judged if i.ticker is not None),
        vanished=sum(1 for i in judged if i.ticker is None),
        newly_vanished=newly_vanished,
        newly_living=newly_living,
        newer=newer,
        skipped_rows=current.skipped,
    )
    log.info("ticker_map_applied", map_date=today.isoformat(), **applied.model_dump())
    return applied


def _judged(issuer: Issuer, listing: Listing | None, today: date) -> Issuer:
    """A stored company as this map judges it: living with its listing, or vanished."""
    if listing is None:
        return issuer.model_copy(update={"ticker": None, "exchange": None, "map_date": today})
    return Issuer(
        cik=issuer.cik,
        name=listing.name,
        ticker=listing.ticker,
        exchange=listing.exchange,
        map_date=today,
    )
