"""Shares outstanding, as companies report them to the SEC, for the size class (Iter 4 t10; sad.md
§8 *Size class*; the owner's decision O9).

The count is the one on a 10-K's or 10-Q's cover page — the SEC's ``dei:EntityCommonStockShares
Outstanding`` — read from the SEC's per-company JSON for that one concept. Each value carries its
cover date (``end``) and the date its report was filed (``filed``); the method uses a count only from
its filing date on.

A report with no cover-page count — most often from a company that reports a count per share class
only, like Alphabet — is read from its balance sheet instead, ``us-gaap:CommonStockSharesOutstanding``,
dated at the period's end and public from the same filing date (the owner's decision, 2026-10-12,
tracker O16). The choice is made per report, not per company: a company that gave a cover-page count
until 2021 and only per-class ones since is sized from its balance sheets after 2021, not from a
stale 2021 count. Each row says which of the two it is. A company with neither — a fund, say —
stores nothing, and its purchases have no size class.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from datetime import date

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from trading_agent.fetch import Fetcher, RateRefused, Refused
from trading_agent.sec.filing import why
from trading_agent.state.disclosure_store import DisclosureStore, ShareBasis, SharesOutstanding

log = structlog.get_logger(__name__)

_CONCEPT = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/{concept}.json"
_COVER = "dei/EntityCommonStockSharesOutstanding"
_BALANCE_SHEET = "us-gaap/CommonStockSharesOutstanding"
# The SEC answers a company without the concept with 404.
_NOT_REPORTED = 404


class SharesUnreadable(Exception):
    """A company's answer is not the SEC's JSON for the concept."""


class Read(BaseModel):
    """One company's counts of one kind, and the count dates and filing dates that disagree."""

    model_config = ConfigDict(frozen=True)

    rows: tuple[SharesOutstanding, ...]
    # One (count date, filing date) with two different counts: which is right cannot be told, so
    # neither is kept.
    conflicting: tuple[tuple[date, date], ...] = ()
    # Facts left out as they stand: no positive count, or filed before their own date.
    unusable: int = Field(default=0, ge=0)


class Collected(BaseModel):
    """What one shares step brought: the counts its check and the log are made of."""

    model_config = ConfigDict(frozen=True)

    companies: int = Field(ge=0, description="Asked")
    new_counts: int = Field(ge=0)
    balance_sheet: int = Field(
        ge=0, description="Companies with a report read from its balance sheet: no cover-page count"
    )
    not_reported: int = Field(ge=0, description="Companies with no usable count of either kind")
    conflicting: int = Field(ge=0, description="Counts left out because two disagreed")
    unusable: int = Field(ge=0, description="Facts with no positive count or swapped dates")


def _a_count(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def concept_url(issuer_cik: str) -> str:
    """The company's cover-page counts."""
    return _CONCEPT.format(cik=issuer_cik, concept=_COVER)


def balance_sheet_url(issuer_cik: str) -> str:
    """The company's balance-sheet counts, asked only when it has no cover-page count."""
    return _CONCEPT.format(cik=issuer_cik, concept=_BALANCE_SHEET)


def read_shares(body: bytes, issuer_cik: str, basis: ShareBasis) -> Read:
    """The company's counts of one kind, one per count date and filing date."""
    try:
        document = json.loads(body)
        if f"{int(document['cik']):010d}" != issuer_cik:
            raise ValueError(f"the answer is for CIK {document['cik']}")
        facts = list(document["units"].get("shares", []))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SharesUnreadable(why(exc)) from exc
    # One count per cover date and filing date; the report it came from is the first that gave it.
    seen: dict[tuple[date, date], dict[float, SharesOutstanding]] = defaultdict(dict)
    unusable = 0
    for fact in facts:
        # A boolean is a JSON number to float(), and `true` would be one share outstanding.
        if isinstance(fact, dict) and not _a_count(fact.get("val")):
            unusable += 1
            continue
        try:
            row = SharesOutstanding(
                issuer_cik=issuer_cik,
                as_of=date.fromisoformat(fact["end"]),
                shares=float(fact["val"]),
                accession=fact.get("accn"),
                filed_date=date.fromisoformat(fact["filed"]),
                basis=basis,
            )
        except (ValueError, KeyError, TypeError, AttributeError, ValidationError):
            unusable += 1
            continue
        seen[(row.as_of, row.filed_date)].setdefault(row.shares, row)
    rows = tuple(next(iter(c.values())) for _, c in sorted(seen.items()) if len(c) == 1)
    conflicting = tuple(key for key, c in sorted(seen.items()) if len(c) > 1)
    return Read(rows=rows, conflicting=conflicting, unusable=unusable)


def collect(fetcher: Fetcher, store: DisclosureStore, issuer_ciks: Iterable[str]) -> Collected:
    """The share counts of each company in ``issuer_ciks`` — the ones whose purchases are to be
    sized — stored by count date and filing date. Asking again stores only counts not seen before.

    Two requests a company: the cover-page counts, and the balance-sheet ones, which stand in for
    every report that has no usable cover-page count (tracker O16). A report is told by its
    accession number, or by its filing date where a fact gives none.

    A count that disagrees with one already stored for the same dates is left out, and the stored
    one kept; the company's other counts are stored as usual. A refusal other than "not reported",
    or an answer that is not the concept's JSON, propagates for the caller to record as a failed
    check, after the counts so far are logged.
    """
    tally = {
        "companies": 0,
        "new_counts": 0,
        "balance_sheet": 0,
        "not_reported": 0,
        "conflicting": 0,
        "unusable": 0,
    }
    try:
        for cik in issuer_ciks:
            tally["companies"] += 1
            cover = _read(fetcher, concept_url(cik), cik, "COVER")
            balance = _read(fetcher, balance_sheet_url(cik), cik, "BALANCE_SHEET")
            found: list[SharesOutstanding] = []
            conflicting: list[tuple[date, date]] = []
            covered: set[str] = set()
            if cover is not None:
                tally["unusable"] += cover.unusable
                found.extend(cover.rows)
                conflicting.extend(cover.conflicting)
                covered = {_report(r) for r in cover.rows}
            if balance is not None:
                tally["unusable"] += balance.unusable
                # Nor where a cover count holds the same dates: the store keeps one count per dates.
                taken = {(r.as_of, r.filed_date) for r in found}
                standing_in = [
                    r
                    for r in balance.rows
                    if _report(r) not in covered and (r.as_of, r.filed_date) not in taken
                ]
                found.extend(standing_in)
                covered_on = {r.filed_date for r in cover.rows} if cover is not None else set()
                conflicting.extend(k for k in balance.conflicting if k[1] not in covered_on)
                if standing_in:
                    tally["balance_sheet"] += 1
            if not found:
                tally["not_reported"] += 1
            stored = {(s.as_of, s.filed_date): s.shares for s in store.shares_of(cik)}
            kept: list[SharesOutstanding] = []
            for row in found:
                if stored.get((row.as_of, row.filed_date), row.shares) == row.shares:
                    kept.append(row)
                    continue
                tally["conflicting"] += 1
                _conflict(cik, row.as_of, row.filed_date, "differs from the count stored")
            for as_of, filed in conflicting:
                tally["conflicting"] += 1
                _conflict(cik, as_of, filed, "two counts for one count date and filing date")
            tally["new_counts"] += store.store_shares(kept)
    except Exception:
        log.info("shares_outstanding_collected", finished=False, **tally)
        raise
    collected = Collected(**tally)
    log.info("shares_outstanding_collected", finished=True, **collected.model_dump())
    return collected


def _report(row: SharesOutstanding) -> str:
    """The report a count came from: its accession number, or its filing date if it has none."""
    return row.accession if row.accession is not None else row.filed_date.isoformat()


def _read(fetcher: Fetcher, url: str, cik: str, basis: ShareBasis) -> Read | None:
    """One concept's counts, or ``None`` when the SEC answers that the company reports none."""
    try:
        body = fetcher.get(url).body
    except RateRefused:
        raise
    except Refused as exc:
        if exc.status != _NOT_REPORTED:
            raise
        return None
    return read_shares(body, cik, basis)


def _conflict(cik: str, as_of: date, filed: date, reason: str) -> None:
    log.warning(
        "shares_outstanding_conflict",
        issuer_cik=cik,
        as_of=as_of.isoformat(),
        filed_date=filed.isoformat(),
        why=reason,
    )
