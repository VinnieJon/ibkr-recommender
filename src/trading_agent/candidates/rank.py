"""Stage 2 of the selection: priced, reasonably priced, in order (Candidates t10; PRD AC-04, AC-10,
§8 T1 and T8; candidates sad §4, §6 and §8 *Prices*).

The healthy companies of stage 1 are priced and valued, held to the two floors and compared with
the two medians; the first N of those kept, cheapest first, are the candidates. Two parts:

- :func:`price`, the thin step that asks the sources one company at a time, through the clients it
  is given: the broker's daily history, an existing read (ADR 0012; no method is added), and the
  free source's sessions as traded (:meth:`trading_agent.prices.FreePrices.traded`);
- :func:`rank`, everything after it, pure: on the prices found and the figures of t06.

**One source per company** — a design decision of t10, from t09's finding (t10's findings). A
company's price and its sessions of traded value come from one source, and its result says which:

1. **The broker first**, asked by the SEC's ticker and the broker's name for its exchange, from
   :func:`lookback` before the day. Price and volume both from its ``TRADES`` bars.
2. **The free source only when the broker cannot price the company**: the broker refuses the
   stock; its bars do not give the last N sessions before the day each with a close and a volume;
   its last session is more than :data:`MAX_PRICE_AGE` before the day; it left the company
   unanswered twice (that stock's, until :data:`TIMED_OUT_IN_A_ROW` in a row or
   :data:`TIMED_OUT_IN_A_STAGE` in all); or the broker failed earlier in the stage, and is not asked
   again. Then price and volume both come from the free source —
   for at most the settings' ``max_free_symbols`` companies of the stage: those after them are
   not priced, ``FREE_CAP`` (t11), so a broker that lost its permissions cannot spend the month's
   symbols the daily collection shares.

Never the price from one source and the volume from the other, and never the free source as a
second chance for a company the broker prices below the trading floor. Every company is held to
the same floor over the same N sessions. The broker counts regular hours only, and counted 55–81%
of the free source's volume on the six sessions both hold (t09): for a company the free source
prices, the trading floor errs lax by about 1.2–1.8×. Its source says so on each result.

**The price** is the close of the last session before the selection day: the broker's split-
restated close (``split_close``), or the free source's close as traded. For the last session the
two are the same number — a session is restated only for the splits after it — and so is the
dividend-adjusted close, until an ex-dividend date passes after it. The sessions before it differ,
and the trading floor reads those: a split-restated close × a split-restated volume, or a close ×
a volume as traded, is what the session traded, in dollars; a dividend-adjusted close lowers every
session before an ex-dividend date. So the dividend-adjusted close (``adj_close``) is not used at
all, and the price is taken from the same kind of bar as the volume.

**Market value** is the price × the latest share count filed (t06's ``Figures.shares``). A count
unknown leaves the company not priced, ``NO_SHARES``, and neither source is asked: a symbol of the
free source's month is not spent on a company that cannot be valued.

**P/E and P/FCF** are the market value ÷ the trailing twelve months' net income, and ÷ their free
cash flow (t06). A figure unknown, zero or negative gives no ratio (None): a negative P/E is not a
cheap one. A company with neither ratio is not reasonably priced.

**The floors** (T1): a market value of at least ``min_market_value_usd``, and an average of close
× volume over ``traded_sessions`` sessions of at least ``min_traded_per_day_usd``. A company below
both is counted under each.

**The medians** are of the priced healthy companies above both floors: the P/E median over those
of them with a P/E, the P/FCF median over those with a P/FCF — the middle value, or the mean of
the two middle ones. The PRD says "the priced healthy companies" (AC-04); those below a floor are
left out because they can never be shown, so the median is that of the companies a row is compared
with. A company is reasonably priced when its P/E, or its P/FCF, is strictly below its median: a
company alone, or exactly at the median, is not.

**The order**: P/E ascending, then the companies without a P/E by P/FCF ascending; equal P/Es by
P/FCF, then by CIK. The first ``rows`` (T8) are the candidates.

**AC-10**: the stage fails when fewer than half the healthy companies were priced. Its result still
counts what was priced and why the rest were not, and goes no further: no floors, no medians, no
candidates.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from typing import Final, Literal, NamedTuple, Protocol, Self, get_args

import structlog
from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_agent import prices
from trading_agent.candidates.figures import Figure, Figures, Known
from trading_agent.candidates.universe import Member
from trading_agent.config import CandidatesConfig
from trading_agent.fetch import FetchError
from trading_agent.ibkr import BrokerError, DailyHistory, HistoryRefused, HistoryTimedOut
from trading_agent.ibkr.models import BROKER_EXCHANGES

log = structlog.get_logger(__name__)

Source = Literal["BROKER", "TIINGO"]
SOURCES: Final[tuple[Source, ...]] = get_args(Source)

# Why one source did not price a company:
# - NOT_ASKED: no such client in this selection, or an exchange the broker is not asked about;
# - REFUSED: the source has nothing for this stock (the broker's HistoryRefused, the free source's
#   NotPriced);
# - FAILED: the source failed in this stage, for this company or an earlier one, and is not asked
#   again;
# - TIMED_OUT: the broker left this company unanswered twice — its history empty, or its listing —
#   and is asked about the next;
# - BUDGET: the free source's month, hour or day is spent (PricingPaused): not asked again;
# - FREE_CAP: the free source was asked for the settings' `max_free_symbols` companies already in
#   this selection — "free cap" (t11), which keeps the shared month's symbols for the collection;
# - TOO_FEW_SESSIONS: fewer sessions before the day than the floor reads;
# - INCOMPLETE: one of those sessions without a close or a volume;
# - STALE: the last session before the day is more than MAX_PRICE_AGE before it.
Miss = Literal[
    "NOT_ASKED",
    "REFUSED",
    "FAILED",
    "TIMED_OUT",
    "BUDGET",
    "FREE_CAP",
    "TOO_FEW_SESSIONS",
    "INCOMPLETE",
    "STALE",
]
# Why a company is not priced: its shares unknown, or what the free source, asked last, gave.
NotPricedReason = Literal["NO_SHARES", Miss]
NOT_PRICED: Final[tuple[NotPricedReason, ...]] = get_args(NotPricedReason)
Floor = Literal["MARKET_VALUE", "TRADING"]
FLOORS: Final[tuple[Floor, ...]] = get_args(Floor)

# The SEC's spelling of an exchange to the broker's: the broker's own map (ibkr.models), shared with
# the post-sale watch. The map writes NYSE American's companies as NYSE (t05): the broker, asked on
# NYSE, refuses them as no listing, and the free source prices them.
# The last close is the price only when it is this recent: a weekend and a holiday, with room to
# spare. A stock that has not traded for longer is halted or gone, and its close no price of today.
MAX_PRICE_AGE: Final = timedelta(days=7)
# One company left unanswered — its history empty, the client library's time-out, or its listing —
# is that stock's trouble, not the broker's: AAPL's, first asked, on the live gateway on 5 and
# 6 Dec 2026 stopped the broker for the stage and left 100 of 258 priced. As in the collection
# (collect.TIMED_OUT_IN_A_ROW) it is asked again once; unanswered twice, the free source prices it
# and the broker is asked about the next. This many in a row, with no history answered between
# them, is the gateway's trouble; and this many in the stage bound the minutes spent waiting
# (60 s each, twice) well inside the selection's two hours. Either stops the broker for the stage.
TIMED_OUT_IN_A_ROW: Final = 3
TIMED_OUT_IN_A_STAGE: Final = 5


def lookback(sessions: int) -> timedelta:
    """How far before the day the sources are asked from: twice the sessions in calendar days, plus
    five — 45 days for 20 sessions. A session falls every 1.4 calendar days; twice that leaves room
    for any season's holidays."""
    return timedelta(days=2 * sessions + 5)


class HistorySource(Protocol):
    """The broker's read stage 2 uses: daily history, the fourth of its four reads (ADR 0012)."""

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        ...


class TradedSource(Protocol):
    """The free source's read stage 2 uses, counted against its month."""

    def traded(self, instrument: str, ticker: str, first: date, last: date) -> prices.Traded:
        ...


# --- the models -----------------------------------------------------------------------------------


class Healthy(BaseModel):
    """A company that passed stage 1, with its figures."""

    model_config = ConfigDict(frozen=True)

    member: Member
    figures: Figures

    @model_validator(mode="after")
    def _one_company(self) -> Self:
        if self.member.cik != self.figures.cik:
            raise ValueError(f"the figures of {self.figures.cik} passed for {self.member.cik}")
        return self


class Price(BaseModel):
    """A company's price and its trading, both from one source."""

    model_config = ConfigDict(frozen=True)

    source: Source
    # The last session before the selection day, New York, and its close: split-restated from the
    # broker, as traded from the free source.
    session: date
    close: float = Field(gt=0, allow_inf_nan=False)
    # Close × volume, averaged over the sessions from ``first`` to ``session``.
    traded_per_day: float = Field(ge=0, allow_inf_nan=False)
    sessions: int = Field(ge=1)
    first: date


class Missed(BaseModel):
    """Why one source did not price a company."""

    model_config = ConfigDict(frozen=True)

    source: Source
    reason: Miss
    detail: str


class Priced(BaseModel):
    """A company priced, and why the broker did not price it when the free source did."""

    model_config = ConfigDict(frozen=True)

    cik: str
    price: Price
    missed: tuple[Missed, ...] = ()


class Unpriced(BaseModel):
    """A company not priced: counted, and left out (AC-10). ``missed`` holds each source's reason,
    in the order asked; none when its shares are unknown."""

    model_config = ConfigDict(frozen=True)

    cik: str
    reason: NotPricedReason
    missed: tuple[Missed, ...]


Pricing = Priced | Unpriced


class Valued(BaseModel):
    """A priced company's market value and ratios, each with what it was made of."""

    model_config = ConfigDict(frozen=True)

    cik: str
    ticker: str
    price: Price
    # The latest share count filed, with its filing.
    shares: Known
    market_value: float = Field(gt=0, allow_inf_nan=False)
    # The trailing twelve months, with their filings; unknown is kept, as t06 gives it.
    net_income: Figure
    free_cash_flow: Figure
    # None: the figure is unknown, zero or negative.
    pe: float | None
    pfcf: float | None


class Candidate(Valued):
    """A company kept, in its place: rank 1 is the cheapest by P/E."""

    rank: int = Field(ge=1)


class Ranked(BaseModel):
    """What followed the prices, when enough were found (AC-04)."""

    model_config = ConfigDict(frozen=True)

    # Priced companies below each floor; one below both is under each.
    below_floor: dict[Floor, int]
    above_floors: int = Field(ge=0)
    # Above both floors with neither ratio: never reasonably priced.
    no_ratio: int = Field(ge=0)
    # Of the companies above both floors; None when none of them has the ratio.
    median_pe: float | None
    median_pfcf: float | None
    reasonable: int = Field(ge=0)
    # The first ``rows`` of the reasonably priced, cheapest first.
    candidates: tuple[Candidate, ...]


class StageTwo(BaseModel):
    """The stage's result: its counts, and the candidates unless it failed (AC-10)."""

    model_config = ConfigDict(frozen=True)

    healthy: int = Field(ge=0)
    priced: int = Field(ge=0)
    priced_by: dict[Source, int]
    not_priced: dict[NotPricedReason, int]
    # Why the stage failed: fewer than half the healthy companies priced. None when it did not.
    failure: str | None
    # None when the stage failed.
    ranked: Ranked | None

    @property
    def shown(self) -> int:
        return 0 if self.ranked is None else len(self.ranked.candidates)


# --- pricing: the thin step -----------------------------------------------------------------------


class _Session(NamedTuple):
    session: date
    close: float | None
    volume: float | None


def measure(
    source: Source,
    bars: Iterable[tuple[date, float | None, float | None]],
    day: date,
    sessions: int,
) -> Price | Missed:
    """A price and its trading from one source's sessions: the close of the last session before
    ``day``, and the average of close × volume over the last ``sessions`` before it, each of which
    must have both; otherwise why the source does not price the company."""
    before = sorted((_Session(*b) for b in bars if b[0] < day), key=lambda b: b.session)
    if not before:
        return Missed(source=source, reason="TOO_FEW_SESSIONS", detail=f"no session before {day}")
    last = before[-1].session
    if day - last > MAX_PRICE_AGE:
        return Missed(
            source=source,
            reason="STALE",
            detail=f"its last session before {day} is {last}, {(day - last).days} days before",
        )
    window = before[-sessions:]
    if len(window) < sessions:
        return Missed(
            source=source,
            reason="TOO_FEW_SESSIONS",
            detail=f"{len(window)} sessions before {day}, {sessions} needed",
        )
    complete = [
        (b.session, b.close, b.volume)
        for b in window
        if b.close is not None and b.close > 0 and b.volume is not None
    ]
    if len(complete) < sessions:
        kept = {s for s, _, _ in complete}
        lacking = [b.session for b in window if b.session not in kept]
        return Missed(
            source=source,
            reason="INCOMPLETE",
            detail=f"{len(lacking)} of the last {sessions} sessions without a close or a volume, "
            f"the latest {lacking[-1]}",
        )
    return Price(
        source=source,
        session=last,
        close=complete[-1][1],
        traded_per_day=math.fsum(close * volume for _, close, volume in complete) / sessions,
        sessions=sessions,
        first=complete[0][0],
    )


class _Pricer:
    """One stage's asking: which source is still asked, and why not."""

    def __init__(
        self,
        day: date,
        broker: HistorySource | None,
        free: TradedSource | None,
        sessions: int,
        free_cap: int,
    ) -> None:
        self.day = day
        self.sessions = sessions
        self.since = day - lookback(sessions)
        self.broker = broker
        self.free = free
        # The most companies the free source is asked for in this stage, and how many it was.
        self.free_cap = free_cap
        self.free_asked = 0
        # Why a source is not asked any more in this stage: its failure, or the free source's
        # budget spent.
        self.broker_down: str | None = None
        self.free_down: tuple[Miss, str] | None = None
        # Companies the broker left unanswered twice: in a row, with no history answered between
        # them, and in all in this stage.
        self.timed_out = 0
        self.timed_out_all = 0

    def price(self, company: Healthy) -> Pricing:
        cik = company.member.cik
        if not isinstance(company.figures.shares, Known):
            return Unpriced(cik=cik, reason="NO_SHARES", missed=())
        by_broker = self._broker(company.member)
        if isinstance(by_broker, Price):
            return Priced(cik=cik, price=by_broker)
        by_free = self._free(company.member)
        if isinstance(by_free, Price):
            return Priced(cik=cik, price=by_free, missed=(by_broker,))
        return Unpriced(cik=cik, reason=by_free.reason, missed=(by_broker, by_free))

    def _broker(self, member: Member) -> Price | Missed:
        def missed(reason: Miss, detail: str) -> Missed:
            return Missed(source="BROKER", reason=reason, detail=detail)

        if self.broker is None:
            return missed("NOT_ASKED", "no broker in this selection")
        if self.broker_down is not None:
            return missed("FAILED", f"the broker failed earlier in this stage: {self.broker_down}")
        exchange = BROKER_EXCHANGES.get(member.exchange)
        if exchange is None:
            return missed("NOT_ASKED", f"the broker is not asked about {member.exchange}")
        try:
            try:
                history = self.broker.get_daily_history(member.ticker, exchange, self.since)
            except HistoryTimedOut:
                history = self.broker.get_daily_history(member.ticker, exchange, self.since)
        except HistoryRefused as exc:
            if exc.reason in ("no_history", "no_permission"):
                self.timed_out = 0  # the history service answered; a listing's refusal is not it
            return missed("REFUSED", str(exc))
        except HistoryTimedOut as exc:
            self.timed_out += 1
            self.timed_out_all += 1
            if self.timed_out >= TIMED_OUT_IN_A_ROW:
                self.broker_down = (
                    f"{self.timed_out} stocks in a row unanswered twice, the last "
                    f"{member.ticker}: the gateway's trouble, not theirs"
                )
            elif self.timed_out_all >= TIMED_OUT_IN_A_STAGE:
                self.broker_down = (
                    f"{self.timed_out_all} stocks in this stage unanswered twice, the last "
                    f"{member.ticker}: not waited for again"
                )
            return missed("TIMED_OUT", f"unanswered twice: {exc}")
        except BrokerError as exc:
            # Its own trouble, not the stock's (the connector's HistoryFailed, a lost connection):
            # nothing more is asked of it in this stage, as in the collection.
            self.broker_down = f"{type(exc).__name__}: {exc}"
            return missed("FAILED", self.broker_down)
        self.timed_out = 0
        bars = ((b.session, b.split_close, b.split_volume) for b in history.bars)
        return measure("BROKER", bars, self.day, self.sessions)

    def _free(self, member: Member) -> Price | Missed:
        def missed(reason: Miss, detail: str) -> Missed:
            return Missed(source="TIINGO", reason=reason, detail=detail)

        if self.free is None:
            return missed("NOT_ASKED", "no free source in this selection")
        if self.free_down is not None:
            reason, why = self.free_down
            return missed(reason, f"not asked since earlier in this stage: {why}")
        if self.free_asked >= self.free_cap:
            return missed(
                "FREE_CAP",
                f"free cap: the selection asks the free source for {self.free_cap} companies "
                "at most (candidates.max_free_symbols)",
            )
        self.free_asked += 1
        try:
            traded = self.free.traded(
                member.cik, member.ticker, self.since, self.day - timedelta(days=1)
            )
        except prices.NotPriced as exc:
            return missed("REFUSED", exc.reason)
        except prices.PricingPaused as exc:
            # The month's symbols spent, or the hour's or the day's requests: counted as not
            # priced, not a failure of the stage.
            self.free_down = ("BUDGET", exc.reason)
            return missed("BUDGET", exc.reason)
        except (FetchError, prices.ListingsUnreadable) as exc:
            why = f"{type(exc).__name__}: {exc}"
            self.free_down = ("FAILED", why)
            return missed("FAILED", why)
        bars = ((b.session, b.close, b.volume) for b in traded.bars)
        return measure("TIINGO", bars, self.day, self.sessions)


def price(
    healthy: Sequence[Healthy],
    day: date,
    *,
    broker: HistorySource | None,
    free: TradedSource | None,
    config: CandidatesConfig,
) -> tuple[Pricing, ...]:
    """Each healthy company's price, in their order: the broker first, the free source when the
    broker cannot price it (see the module's docstring). ``day`` is the selection's date; only
    sessions before it count. A client passed as None is not asked, and its companies count so.

    The broker paces its own history requests (the connector's ``HISTORY_PAUSE_S``) and the free
    source its own, within its plan; neither source's refusal or failure is raised from here: the
    company is counted as not priced, and :func:`rank` judges whether enough were priced.
    """
    pricer = _Pricer(day, broker, free, config.traded_sessions, config.max_free_symbols)
    found = tuple(pricer.price(company) for company in healthy)
    priced = [f for f in found if isinstance(f, Priced)]
    log.info(
        "selection_priced",
        healthy=len(found),
        by_broker=sum(1 for f in priced if f.price.source == "BROKER"),
        by_free=sum(1 for f in priced if f.price.source == "TIINGO"),
        not_priced=dict(Counter(f.reason for f in found if isinstance(f, Unpriced))),
        broker_missed=dict(
            Counter(m.reason for f in found for m in f.missed if m.source == "BROKER")
        ),
        broker_timed_out=pricer.timed_out_all,
        broker_stopped=pricer.broker_down,
        free_stopped=None if pricer.free_down is None else pricer.free_down[1],
    )
    return found


# --- ranking: pure --------------------------------------------------------------------------------


def value(company: Healthy, found: Price) -> Valued:
    """The company's market value at ``found``, and its two ratios."""
    shares = company.figures.shares
    if not isinstance(shares, Known):
        raise ValueError(f"{company.member.cik}: no market value without a share count")
    market_value = found.close * shares.value
    net_income = company.figures.trailing_net_income
    free_cash_flow = company.figures.trailing_free_cash_flow
    return Valued(
        cik=company.member.cik,
        ticker=company.member.ticker,
        price=found,
        shares=shares,
        market_value=market_value,
        net_income=net_income,
        free_cash_flow=free_cash_flow,
        pe=_ratio(market_value, net_income),
        pfcf=_ratio(market_value, free_cash_flow),
    )


def _ratio(market_value: float, figure: Figure) -> float | None:
    """The market value over a positive figure; None for one unknown, zero or negative."""
    return market_value / figure.value if isinstance(figure, Known) and figure.value > 0 else None


def below_floors(valued: Valued, config: CandidatesConfig) -> tuple[Floor, ...]:
    """The floors of T1 the company is below; none when it clears both."""
    below: list[Floor] = []
    if valued.market_value < config.min_market_value_usd:
        below.append("MARKET_VALUE")
    if valued.price.traded_per_day < config.min_traded_per_day_usd:
        below.append("TRADING")
    return tuple(below)


def median(ratios: Iterable[float | None]) -> float | None:
    """The median of the ratios given, None left out; None when there are none."""
    known = [r for r in ratios if r is not None]
    return float(statistics.median(known)) if known else None


def _below(ratio: float | None, middle: float | None) -> bool:
    return ratio is not None and middle is not None and ratio < middle


def _cheapest_first(valued: Valued) -> tuple[int, float, float, str]:
    pfcf = valued.pfcf if valued.pfcf is not None else math.inf
    if valued.pe is not None:
        return 0, valued.pe, pfcf, valued.cik
    return 1, pfcf, math.inf, valued.cik


def rank(
    healthy: Sequence[Healthy], pricings: Sequence[Pricing], config: CandidatesConfig
) -> StageTwo:
    """The stage's result from each healthy company's pricing, given in the same order."""
    ciks = [company.member.cik for company in healthy]
    if len(set(ciks)) != len(ciks):
        raise ValueError("a healthy company is given twice")
    if [p.cik for p in pricings] != ciks:
        raise ValueError("one pricing per healthy company, in their order")
    priced = [
        (company, found.price)
        for company, found in zip(healthy, pricings, strict=True)
        if isinstance(found, Priced)
    ]
    for _, found in priced:
        if found.sessions != config.traded_sessions:
            raise ValueError(
                f"a price over {found.sessions} sessions, where the floor reads "
                f"{config.traded_sessions}"
            )
    by_source = Counter(found.source for _, found in priced)
    reasons = Counter(p.reason for p in pricings if isinstance(p, Unpriced))
    counts = {
        "healthy": len(healthy),
        "priced": len(priced),
        "priced_by": {source: by_source.get(source, 0) for source in SOURCES},
        "not_priced": {reason: reasons.get(reason, 0) for reason in NOT_PRICED},
    }
    if 2 * len(priced) < len(healthy):
        return StageTwo.model_validate(
            {
                **counts,
                "failure": f"{len(priced)} of {len(healthy)} healthy companies priced, fewer than "
                "half",
                "ranked": None,
            }
        )
    valued = [value(company, found) for company, found in priced]
    below: Counter[Floor] = Counter()
    above: list[Valued] = []
    for company in valued:
        floors = below_floors(company, config)
        below.update(floors)
        if not floors:
            above.append(company)
    median_pe = median(v.pe for v in above)
    median_pfcf = median(v.pfcf for v in above)
    kept = sorted(
        (v for v in above if _below(v.pe, median_pe) or _below(v.pfcf, median_pfcf)),
        key=_cheapest_first,
    )
    candidates = tuple(
        Candidate(rank=place, **dict(v)) for place, v in enumerate(kept[: config.rows], start=1)
    )
    ranked = Ranked(
        below_floor={floor: below.get(floor, 0) for floor in FLOORS},
        above_floors=len(above),
        no_ratio=sum(1 for v in above if v.pe is None and v.pfcf is None),
        median_pe=median_pe,
        median_pfcf=median_pfcf,
        reasonable=len(kept),
        candidates=candidates,
    )
    return StageTwo.model_validate({**counts, "failure": None, "ranked": ranked})


def stage_two(
    healthy: Sequence[Healthy],
    day: date,
    *,
    broker: HistorySource | None,
    free: TradedSource | None,
    config: CandidatesConfig,
) -> StageTwo:
    """Stage 2 whole: :func:`price`, then :func:`rank`."""
    return rank(healthy, price(healthy, day, broker=broker, free=free, config=config), config)
