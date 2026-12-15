"""Signals and their outcomes (sad.md §6 *One purchase*, §8 method v1; data-model.md R-1, R-2).

A purchase the facts kept (:mod:`.exclusions`) still faces the day-range check once its day's
prices exist. Those inside it are grouped into signals — one company, one entry session, one
label — and a signal whose 30 days have passed is scored from one fetch, or left unscored with a
reason. Nothing here reads or writes the database: the collection passes the facts in and stores
what comes out through ``DisclosureStore``.

Choices method version 1 makes where sad.md §8 is silent:

- The day range includes its ends: a price equal to the day's low or high is inside it.
- A purchase dated on a day that was no session has no range to be inside. It is excluded as
  ``NOT_A_SESSION``, apart from ``OUTSIDE_DAY_RANGE``: a weekend or holiday date is more likely a
  wrong date than an offering's price (owner's decision, tracker O13).
- A signal's size class is judged at its earliest purchase: every count and close it uses is then
  from before every purchase it groups.
- The first price is the entry session's open as traded, and only that: an adjusted open is
  restated by every later split, and a first price is written once.
- Rule R-1 holds per instrument: the stock's entry and exit come from one fetch, and so do the
  index's. Each change is a ratio of one instrument's own prices, so the stock and the index need
  not come from the same fetch as each other.
- A vanished company with no bar on its exit session is scored at the close of its last session
  before it, and the index over the same span: delisted, merged or bankrupt inside the 30 days, it
  is a result, not a gap, and dropping it would leave only the survivors (owner's decision, tracker
  O12). ``early_exit`` marks it. A living company, or one with any bar after its exit, traded on:
  its missing exit bar is a gap in the fetch, ``NO_PRICE``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.scoring.exclusions import SignalExclusion
from trading_agent.scoring.labels import Label
from trading_agent.scoring.method import LARGE_INDEX, NEW_YORK, SMALL_INDEX
from trading_agent.scoring.sessions import SessionCalendar
from trading_agent.scoring.size import size_class
from trading_agent.state.disclosure_store import (
    DailyBar,
    Filing,
    Issuer,
    Purchase,
    PurchaseKey,
    ScoredLabel,
    SharesOutstanding,
    Signal,
    SignalScore,
    SizeClass,
)

# A fetch tells that a vanished stock stopped trading before its exit only once its source has had
# time to publish the exit session's bar: from the second calendar day after it, in New York.
_SETTLED: Final = timedelta(days=2)

# Whether a purchase's price lies within its day's range as traded; NOT_A_SESSION for a day on which
# no session was held; NOT_YET until that day's raw low and high are in hand. The caller stores
# OUTSIDE as OUTSIDE_DAY_RANGE and NOT_A_SESSION under its own name.
DayRange = Literal["INSIDE", "OUTSIDE", "NOT_A_SESSION", "NOT_YET"]


def _by_session(bars: Sequence[DailyBar], instrument: str) -> dict[date, DailyBar]:
    """One instrument's bars by session. Another instrument's bar, or two bars for one session, is
    refused: either would be a price from the wrong series."""
    found: dict[date, DailyBar] = {}
    for b in bars:
        if b.instrument != instrument:
            raise ValueError(f"a bar of {b.instrument} passed as {instrument}'s")
        if b.session in found:
            raise ValueError(f"two bars of {instrument} for {b.session}")
        found[b.session] = b
    return found


def day_range(
    issuer_cik: str, purchase: Purchase, bars: Sequence[DailyBar], calendar: SessionCalendar
) -> DayRange:
    """Whether ``purchase``'s price lies within the low-high range of its transaction day, as
    traded (PRD AC-04, rule R-2): outside it, the price was set by something other than the market.

    ``bars`` are the company's, ``issuer_cik``. ``NOT_A_SESSION`` for a day that was no session —
    a weekend or a holiday: there was no range to be inside, and the date is more likely wrong than
    the price. ``NOT_YET``: the calendar has not reached the day, no bar for it yet, or one without
    prices as traded — never answered from adjusted prices, which a later split restates. A day
    before the calendar's first session is refused, as by the calendar itself.
    """
    if purchase.price is None or purchase.price <= 0:
        raise ValueError("a purchase without a usable price is NOT_A_PRICE, before any range")
    day = purchase.transaction_date
    found = _by_session(bars, issuer_cik).get(day)
    session = calendar.is_session(day)
    if session is False:
        return "NOT_A_SESSION"
    if session is None or found is None or found.raw_low is None or found.raw_high is None:
        return "NOT_YET"
    return "INSIDE" if found.raw_low <= purchase.price <= found.raw_high else "OUTSIDE"


class Candidate(BaseModel):
    """A purchase every check has kept, with what grouping needs: its filing, its company as the
    latest ticker map lists it, and its insider's label for the year of its transaction date."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purchase: Purchase
    filing: Filing
    issuer: Issuer
    label: Label

    @model_validator(mode="after")
    def _belong_together(self) -> Self:
        if self.purchase.accession != self.filing.accession or (
            self.filing.issuer_cik != self.issuer.cik
        ):
            raise ValueError("the purchase, its filing and its company do not belong together")
        return self

    @property
    def key(self) -> PurchaseKey:
        return PurchaseKey(accession=self.purchase.accession, line_no=self.purchase.line_no)


class Grouping(BaseModel):
    """Signals formed from candidates, and what was left out of them.

    ``unclassified``: counted, never priced (PRD AC-11). ``waiting``: no entry session yet — the
    filing's acceptance time is not fetched, or the calendar has not reached its entry.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    signals: tuple[Signal, ...]
    unclassified: tuple[PurchaseKey, ...]
    waiting: tuple[PurchaseKey, ...]


def form_signals(candidates: Iterable[Candidate], calendar: SessionCalendar) -> Grouping:
    """Group candidates into signals: one company, one entry session, one label (sad.md §8).

    Five directors of one company whose filings became public before the same open make one signal
    of five purchases, not five signals. In order of entry session, company and label. A candidate
    given twice counts once; one purchase given in two different ways is refused.
    """
    groups: dict[tuple[str, date, ScoredLabel], list[PurchaseKey]] = {}
    living: dict[str, bool] = {}
    unclassified: list[PurchaseKey] = []
    waiting: list[PurchaseKey] = []
    seen: dict[tuple[str, int], Candidate] = {}
    for c in candidates:
        identity = (c.purchase.accession, c.purchase.line_no)
        if identity in seen:
            if seen[identity] != c:
                raise ValueError(f"purchase {identity[0]} line {identity[1]} given two ways")
            continue
        seen[identity] = c
        alive = c.issuer.ticker is not None
        if living.setdefault(c.issuer.cik, alive) != alive:
            raise ValueError(f"{c.issuer.cik} given as both living and vanished")
        if c.label == "UNCLASSIFIED":
            unclassified.append(c.key)
            continue
        accepted = c.filing.accepted_at
        entry = None if accepted is None else calendar.entry_session(accepted)
        if entry is None:
            waiting.append(c.key)
            continue
        label: ScoredLabel = "ROUTINE" if c.label == "ROUTINE" else "OPPORTUNISTIC"
        groups.setdefault((c.issuer.cik, entry, label), []).append(c.key)
    signals = tuple(
        Signal(
            issuer_cik=cik,
            label=label,
            entry_session=entry,
            living=living[cik],
            purchases=tuple(sorted(keys, key=lambda k: (k.accession, k.line_no))),
        )
        for (cik, entry, label), keys in sorted(
            groups.items(), key=lambda group: (group[0][1], group[0][0], group[0][2])
        )
    )
    return Grouping(signals=signals, unclassified=tuple(unclassified), waiting=tuple(waiting))


def signal_size_class(
    signal: Signal,
    purchases: Sequence[Purchase],
    reports: Sequence[SharesOutstanding],
    bars: Sequence[DailyBar],
    calendar: SessionCalendar,
) -> SizeClass | None:
    """A signal's size class, judged at its earliest purchase. ``None`` is ``NO_SIZE_CLASS``."""
    keys = {(k.accession, k.line_no) for k in signal.purchases}
    grouped = [p for p in purchases if (p.accession, p.line_no) in keys]
    if len(grouped) != len(keys):
        raise ValueError("the purchases given are not the signal's")
    earliest = min(p.transaction_date for p in grouped)
    return size_class(signal.issuer_cik, reports, bars, calendar, earliest)


def first_price(signal: Signal, bars: Sequence[DailyBar]) -> float | None:
    """The first price anyone could trade at after the filing became public: the entry session's
    open as traded (PRD US-04). ``None`` while the company's bars do not include that session, or
    give no open as traded — an adjusted one is restated by every later split.

    Record it once, from the first collection after the entry session (``record_first_price``
    writes once): a later reading is a backfill, not the price as first seen.
    """
    entry = _by_session(bars, signal.issuer_cik).get(signal.entry_session)
    return None if entry is None else entry.raw_open


def benchmark(size: SizeClass) -> str:
    """The index fund a signal of this size class is measured against."""
    return LARGE_INDEX if size == "LARGE" else SMALL_INDEX


def decide(
    signal: Signal,
    calendar: SessionCalendar,
    size: SizeClass | None,
    stock_bars: Sequence[DailyBar],
    index_bars: Sequence[DailyBar],
    *,
    vanished: bool,
) -> SignalScore | SignalExclusion | None:
    """A signal's outcome, the reason it has none, or ``None`` while it cannot be decided yet.

    Call it with one fetch of the company's bars and one of its benchmark's, each covering the entry
    and exit sessions. The outcome is the stock's change from the entry open to the exit close
    minus the index's over the same days, from adjusted prices (sad.md §8). Each instrument's entry
    and exit must come from one fetch — they share ``fetched_at`` — because adjusted prices are
    restated after every split: an entry from before a 2-for-1 split against an exit from after it
    reads as a 50% loss (rule R-1).

    ``vanished``: whether the SEC's latest ticker map no longer lists the company — by the map now,
    not as the signal was formed, since a company delisted inside its window was living then. A
    vanished company with no bar on its exit session stopped trading: it is scored at its last
    close — entry $10, delisted on day 20 at $1, is −90% minus the index from the entry to that
    same session — with ``early_exit`` set (owner's decision, tracker O12). Read so only from a
    fetch made two days or more after the exit session, so that its source has published the
    exit's bar if there was one, and only without any bar after the exit, which would show the
    stock trading on.

    ``None``: the 30 days have not passed, or a vanished company's fetch is too recent to tell.
    ``NO_SIZE_CLASS``: no size class — decided at once, since the size class is fixed at the
    signal's earliest purchase and waiting cannot give it one. ``NO_PRICE``: no price on the entry
    session, or none on the exit session for a company that is living or traded on past it.
    """
    if size is None:
        return "NO_SIZE_CLASS"
    exit_session = calendar.exit_session(signal.entry_session)
    if exit_session is None:
        return None
    fund = benchmark(size)
    if any(b.instrument != fund for b in index_bars):
        raise ValueError(f"a {size} company is measured against {fund}, and only {fund}")

    stock = _pair(stock_bars, signal.issuer_cik, signal.entry_session, exit_session, early=vanished)
    if stock == "NOT_YET":
        return None
    if stock == "MISSING":
        return "NO_PRICE"
    entry, exit_ = stock
    index = _pair(index_bars, fund, signal.entry_session, exit_.session, early=False)
    if isinstance(index, str):
        # The calendar is an index fund's own history: a missing session is a short fetch.
        raise ValueError(f"{fund} has no bar on {signal.entry_session} or {exit_.session}")
    index_entry, index_exit = index
    outcome = (exit_.adj_close / entry.adj_open) - (index_exit.adj_close / index_entry.adj_open)
    return SignalScore(
        size_class=size,
        exit_session=exit_.session,
        early_exit=exit_.session < exit_session,
        entry_adj=entry.adj_open,
        exit_adj=exit_.adj_close,
        index_entry_adj=index_entry.adj_open,
        index_exit_adj=index_exit.adj_close,
        outcome=outcome,
    )


def _pair(
    bars: Sequence[DailyBar], instrument: str, entry: date, exit_session: date, *, early: bool
) -> tuple[DailyBar, DailyBar] | Literal["MISSING", "NOT_YET"]:
    """The entry and exit bars of one instrument, from one fetch (rule R-1).

    ``early``: without an exit bar, take the last bar before it from the entry's own fetch (O12) —
    ``MISSING`` if any bar shows the stock trading after its exit, ``NOT_YET`` if that fetch is too
    recent to tell. A bar from another fetch where the exit is taken from is refused.
    """
    by_session = _by_session(bars, instrument)
    first = by_session.get(entry)
    if first is None:
        return "MISSING"
    last = by_session.get(exit_session)
    if last is None:
        if not early or any(b.session > exit_session for b in by_session.values()):
            return "MISSING"
        last = max(
            (b for b in by_session.values()
             if b.fetched_at == first.fetched_at and b.session <= exit_session),
            key=lambda b: b.session,
        )
        later = sorted(
            (b for b in by_session.values() if last.session < b.session <= exit_session),
            key=lambda b: b.session,
        )
        if later:
            _one_fetch(first, later[0])
        if first.fetched_at.astimezone(NEW_YORK).date() < exit_session + _SETTLED:
            return "NOT_YET"
    _one_fetch(first, last)
    return first, last


def _one_fetch(first: DailyBar, other: DailyBar) -> None:
    if first.fetched_at != other.fetched_at:
        raise ValueError(
            f"{first.instrument}'s entry and exit come from two fetches "
            f"({first.fetched_at} and {other.fetched_at}): fetch them together"
        )
