"""One ownership filing as reported, and the facts the store keeps from it.

Two sources report the same filing: the quarterly data sets (history, t08) and the Form 4 itself
(new filings, t09). Both are read into a :class:`Reported`, and :func:`facts` alone decides what is
kept, so the rules below hold for either source:

- only directors and officers count (CONTEXT.md: insider purchase); an owner of more than 10% who is
  neither is never stored;
- a purchase is a non-derivative line coded ``P`` that acquired shares, on a Form 4 or 4/A — an
  amended one is stored as 4/A, for the method to exclude and count;
- every line coded ``P`` or ``S`` — an open-market trade, either way — marks its month for each
  director or officer filing it, which is all the labels need (data-model.md, ``trade_months``);
- a line is numbered by its place among the filing's non-derivative transactions, every code
  counted, so the two sources number one filing's lines alike;
- a date in a year no trade month can name — a filer's '0013' for 2013 — reads as no date, as a
  garbled one does, and is logged: it costs that line, never the batch;
- a date after the filing's own — a typo'd year, '2033' in a filing of 2022 — marks no month and is
  logged; a purchase so dated is still stored, for the method to exclude and count (tracker O19);
- a filing whose values a fact model refuses is left out and logged: it costs only itself, never
  the quarter or the day it came with.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final, Literal

import structlog
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from trading_agent.state.disclosure_store import (
    FIRST_TRADE_YEAR,
    LAST_TRADE_YEAR,
    DisclosureStore,
    Filing,
    Insider,
    Issuer,
    Purchase,
    TradeMonth,
)
from trading_agent.trailing import normalize_symbol

log = structlog.get_logger(__name__)

Role = Literal["DIRECTOR", "OFFICER", "BOTH"]

# The map date of a company no ticker map has judged yet: earlier than any map, so the first one
# replaces it (DisclosureStore.store_issuers updates a row whose map date is not later).
UNJUDGED = date.min

_OPEN_MARKET = frozenset({"P", "S"})
_FORMS_WITH_PURCHASES = frozenset({"4", "4/A"})


class Owner(BaseModel):
    """A reporting owner, with the two relationships that matter here."""

    model_config = ConfigDict(frozen=True)

    cik: str = Field(pattern=r"^\d{10}$")
    name: str
    director: bool
    officer: bool

    @property
    def counts(self) -> bool:
        return self.director or self.officer


class Line(BaseModel):
    """One non-derivative transaction line, as filed. A value the filing left blank is None."""

    model_config = ConfigDict(frozen=True)

    line_no: int = Field(ge=1)
    code: str
    transaction_date: date | None
    shares: float | None
    price: float | None
    # A = acquired, D = disposed; None when the filing left it blank.
    acquired: bool | None
    # The text of the footnotes on the line's own fields — the title, the date, the coding, the
    # amounts — not those on the holdings after it or the nature of the ownership: those describe
    # the holding, and a trust's note there would read as the purchase's own (t15).
    footnotes: tuple[str, ...] = ()


class Reported(BaseModel):
    """One Form 3, 4 or 5, or an amendment, as one of the two sources reports it."""

    model_config = ConfigDict(frozen=True)

    accession: str = Field(pattern=r"^\d{10}-\d{2}-\d{6}$")
    document_type: str
    filed_date: date
    # The quarterly sets have none (research.md §3); a Form 4's own header has it.
    accepted_at: AwareDatetime | None
    issuer_cik: str = Field(pattern=r"^\d{10}$")
    issuer_name: str
    ticker: str | None
    owners: tuple[Owner, ...]
    lines: tuple[Line, ...]


class Facts(BaseModel):
    """What the store keeps from a batch of filings, and what it left out and why."""

    model_config = ConfigDict(frozen=True)

    issuers: tuple[Issuer, ...]
    insiders: tuple[Insider, ...]
    filings: tuple[Filing, ...]
    purchases: tuple[Purchase, ...]
    trade_months: tuple[TradeMonth, ...]
    # Open-market lines by directors and officers: what a quarter's trade_rows counts.
    trade_lines: int = Field(ge=0)
    # Filings with a P or S line but no director or officer among their owners.
    no_insider: int = Field(ge=0)
    # Lines coded P that could not be a purchase: no date, no shares, or disposed.
    malformed: int = Field(ge=0)
    # Filings left out whole because a fact model refused one of their values; each is logged.
    refused: int = Field(ge=0)


@dataclass
class _Batch:
    issuers: dict[str, Issuer] = field(default_factory=dict)
    insiders: dict[str, Insider] = field(default_factory=dict)
    filings: list[Filing] = field(default_factory=list)
    purchases: list[Purchase] = field(default_factory=list)
    trade_months: set[TradeMonth] = field(default_factory=set)
    trade_lines: int = 0
    no_insider: int = 0
    malformed: int = 0

    def merge(self, other: _Batch) -> None:
        # The first filing to name a company or an insider names it, as when added directly.
        for cik, issuer in other.issuers.items():
            self.issuers.setdefault(cik, issuer)
        for cik, insider in other.insiders.items():
            self.insiders.setdefault(cik, insider)
        self.filings.extend(other.filings)
        self.purchases.extend(other.purchases)
        self.trade_months |= other.trade_months
        self.trade_lines += other.trade_lines
        self.no_insider += other.no_insider
        self.malformed += other.malformed


def ordered_footnotes(ids: Iterable[str], notes: Mapping[str, str]) -> tuple[str, ...]:
    """The text of the footnotes ``ids`` names, by footnote number — F2 before F10 — whitespace
    collapsed, so the quarterly sets and the Form 4 give one line the same text: the sets list a
    field's ids in any order ('F4, F3') and keep line breaks the Form 4 does not."""
    unique = {fn for fn in ids if fn in notes}
    return tuple(" ".join(notes[fn].split()) for fn in sorted(unique, key=lambda fn: (len(fn), fn)))


class Stored(BaseModel):
    """How many of a batch's rows were new."""

    model_config = ConfigDict(frozen=True)

    new_filings: int = Field(ge=0)
    new_purchases: int = Field(ge=0)
    new_trade_months: int = Field(ge=0)


def save(store: DisclosureStore, got: Facts) -> Stored:
    """Store one batch of facts, parents first, and count what was new. Joins the caller's
    transaction, so a quarter or a day is stored whole."""
    store.add_issuers(got.issuers)
    store.store_insiders(got.insiders)
    return Stored(
        new_filings=store.store_filings(got.filings),
        new_purchases=store.store_purchases(got.purchases),
        new_trade_months=store.store_trade_months(got.trade_months),
    )


def why(exc: BaseException) -> str:
    """An exception as a check's reason: its type and the first line of its message."""
    first = next(iter(str(exc).splitlines()), "")
    return f"{type(exc).__name__}: {first}" if first else type(exc).__name__


def number(text: str) -> float | None:
    """A number as either source writes it; None for a blank, unreadable or infinite one."""
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def acquired(code: str) -> bool | None:
    """The acquired-or-disposed code: A, D, or None when the filing left it blank."""
    return True if code == "A" else False if code == "D" else None


def owner_cik(text: str) -> str:
    """A CIK as the store keys it: ten digits, zero-padded."""
    digits = text.strip()
    if not digits.isdigit() or len(digits) > 10:
        raise ValueError(f"not a CIK: {text!r}")
    return digits.zfill(10)


def facts(reported: Sequence[Reported], *, held: frozenset[str] | None = None) -> Facts:
    """The rows to store from ``reported``.

    ``held`` is the set of symbols the broker reports as held in the account at this record
    (PRD AC-08), matched against the ticker as filed with both read as :func:`normalize_symbol`
    reads them — the broker's `BRK B` is a filing's `BRK-B` or `BRK.B` (Candidates t20); None when
    the broker could not be read, or for history, where "at first record" says nothing about the
    purchase.
    """
    held = None if held is None else frozenset(normalize_symbol(symbol) for symbol in held)
    out = _Batch()
    refused = 0
    for filing in reported:
        # Into a batch of its own, merged only whole: a value a fact model refuses costs its filing,
        # not the quarter or the day — 2013Q2's year 0013 stopped the first collection on the host.
        one = _Batch()
        try:
            _add(one, filing, held)
        except ValueError as exc:  # pydantic's ValidationError is one
            log.warning("insider_filing_unreadable", accession=filing.accession, why=why(exc))
            refused += 1
            continue
        out.merge(one)
    return Facts(
        issuers=tuple(out.issuers.values()),
        insiders=tuple(out.insiders.values()),
        filings=tuple(out.filings),
        purchases=tuple(out.purchases),
        trade_months=tuple(sorted(out.trade_months, key=lambda m: (m.owner_cik, m.year, m.month))),
        trade_lines=out.trade_lines,
        no_insider=out.no_insider,
        malformed=out.malformed,
        refused=refused,
    )


# A filing is machine-written: none of the 6,392 Form 4s read for 1-16 October 2026 failed to read
# (t23), and none of the 55 quarterly sets lost a filing once the year 0013 was handled. When most
# of a day's or a quarter's filings cannot be read, the SEC changed its format or served errors —
# and stored as read, that would pass for a quiet day, or for a quarter loaded for good. So the day
# or the quarter fails instead, is stored not at all, and is read again next time (the owner's
# decision, 2026-10-17; ARCHITECTURE.md §11 R6). Below this many, a few odd filings are no pattern.
UNREAD_MIN: Final = 20


def mostly_unread(listed: int, unread: int) -> bool:
    """Whether ``unread`` of ``listed`` filings is more than half of enough to judge by."""
    return listed >= UNREAD_MIN and 2 * unread > listed


def _add(out: _Batch, filing: Reported, held: frozenset[str] | None) -> None:
    insiders = sorted((o for o in filing.owners if o.counts), key=lambda o: o.cik)
    trades = [line for line in filing.lines if line.code in _OPEN_MARKET]
    if not trades:
        return
    if not insiders:
        out.no_insider += 1
        return
    out.trade_lines += len(trades)
    dated = [(line, _dated(filing, line)) for line in trades]
    used: set[str] = set()
    for line, day in dated:
        if day is None:
            continue
        if day > filing.filed_date:
            # A month that never happened would skew the insider's labels for three years.
            log.warning(
                "insider_line_misdated",
                accession=filing.accession,
                line_no=line.line_no,
                code=line.code,
                transaction_date=day.isoformat(),
                filed_date=filing.filed_date.isoformat(),
            )
            continue
        for owner in insiders:
            out.trade_months.add(TradeMonth(owner_cik=owner.cik, year=day.year, month=day.month))
            used.add(owner.cik)
    purchases = _purchases(out, filing, dated, insiders[0], held)
    if purchases:
        used.add(insiders[0].cik)
        out.purchases.extend(purchases)
        out.filings.append(
            Filing(
                accession=filing.accession,
                issuer_cik=filing.issuer_cik,
                form_type="4/A" if filing.document_type == "4/A" else "4",
                filed_date=filing.filed_date,
                accepted_at=filing.accepted_at,
            )
        )
        # No ticker yet: the SEC's current map decides living or vanished (t10). Stored only when
        # the company is new, so a filing never undoes a map's judgement, and dated before any map,
        # so the first map to list it — of whatever date — replaces it.
        out.issuers.setdefault(
            filing.issuer_cik,
            Issuer(
                cik=filing.issuer_cik,
                name=filing.issuer_name,
                ticker=None,
                exchange=None,
                map_date=UNJUDGED,
            ),
        )
    for owner in insiders:
        if owner.cik in used:
            out.insiders.setdefault(owner.cik, Insider(cik=owner.cik, name=owner.name))


def _dated(filing: Reported, line: Line) -> date | None:
    # 2013Q2 holds a sale on '08-MAY-0013': read as the year 13, it would have refused its trade
    # month. A date no trade month can name is no date — logged, since a sale leaves no other trace.
    day = line.transaction_date
    if day is None or FIRST_TRADE_YEAR <= day.year <= LAST_TRADE_YEAR:
        return day
    log.warning(
        "insider_line_misdated",
        accession=filing.accession,
        line_no=line.line_no,
        code=line.code,
        transaction_date=day.isoformat(),
    )
    return None


def _purchases(
    out: _Batch,
    filing: Reported,
    dated: Sequence[tuple[Line, date | None]],
    owner: Owner,
    held: frozenset[str] | None,
) -> list[Purchase]:
    if filing.document_type not in _FORMS_WITH_PURCHASES:
        return []
    # One line, one owner. A joint filing lists one transaction under every owner who reports it —
    # a fund and the director it deputises, say — so the line goes to the director or officer with
    # the lowest CIK: the same one whichever source reports the filing.
    role: Role = (
        "BOTH" if owner.director and owner.officer else "DIRECTOR" if owner.director else "OFFICER"
    )
    ticker = filing.ticker.strip() if filing.ticker and filing.ticker.strip() else None
    kept: list[Purchase] = []
    for line, day in dated:
        if line.code != "P":
            continue
        if (
            day is None
            or line.shares is None
            or line.shares <= 0
            or line.acquired is False
        ):
            out.malformed += 1
            continue
        kept.append(
            Purchase(
                accession=filing.accession,
                line_no=line.line_no,
                owner_cik=owner.cik,
                role=role,
                transaction_date=day,
                shares=line.shares,
                price=line.price,
                ticker_as_filed=ticker,
                footnotes="\n".join(line.footnotes) or None,
                held_in_paper=None if held is None else normalize_symbol(ticker or "") in held,
            )
        )
    return kept
