"""Stage 2 of the selection: priced, reasonably priced, in order (candidates t10; PRD AC-04, AC-10,
§8 T1 and T8).

Fake clients stand for the broker and the free source: the connector's own replay is tested in
test_ibkr_connector.py and the free source's in test_prices.py. Every company, ticker and figure
here is made up (data-model.md § Test fixtures).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import pytest
from structlog.testing import capture_logs

from trading_agent.candidates import rank as stage
from trading_agent.candidates.figures import Figures, Known, Source, Unknown
from trading_agent.candidates.rank import (
    Healthy,
    Missed,
    Price,
    Priced,
    Unpriced,
    measure,
    price,
    rank,
    stage_two,
)
from trading_agent.candidates.universe import Member
from trading_agent.config import CandidatesConfig
from trading_agent.fetch import Unreachable
from trading_agent.ibkr import (
    DailyHistory,
    HistoryBar,
    HistoryFailed,
    HistoryRefused,
    HistoryTimedOut,
)
from trading_agent.prices import NotPriced, PricingPaused, Traded, TradedBar
from trading_agent.sec.bulk_facts import Filing

# Saturday 7 November 2026, the month's selection day; the last session before it, Friday the 6th.
DAY = date(2026, 11, 7)
FRIDAY = date(2026, 11, 6)
FETCHED = datetime(2026, 11, 7, 8, 0, tzinfo=UTC)
CONFIG = CandidatesConfig()
SESSIONS = CONFIG.traded_sessions


def weekdays_before(day: date, count: int) -> list[date]:
    found: list[date] = []
    d = day - timedelta(days=1)
    while len(found) < count:
        if d.weekday() < 5:
            found.append(d)
        d -= timedelta(days=1)
    return sorted(found)


# Thirty sessions before the day, weekdays: more than the floor's twenty.
WEEKDAYS = weekdays_before(DAY, 30)


def cik(n: int) -> str:
    return f"{n:010d}"


def source(concept: str, value: float, end: date, start: date | None = None) -> Source:
    return Source(
        concept=concept,
        value=value,
        accession="0000000001-26-000001",
        form="10-Q",
        filed=date(2026, 10, 30),
        start=start,
        end=end,
    )


def known(concept: str, value: float, *, span: bool = True) -> Known:
    end, start = date(2026, 9, 30), date(2025, 10, 1) if span else None
    return Known(value=value, start=start, end=end, sources=(source(concept, value, end, start),))


def unknown(*tried: str) -> Unknown:
    return Unknown(reason="NOT_FOR_PERIOD", tried=tried or ("us-gaap:NetIncomeLoss",))


def company(
    n: int,
    *,
    net_income: float | None = 1e9,
    fcf: float | None = 1e9,
    shares: float | None = 100e6,
    ticker: str | None = None,
    exchange: str = "NYSE",
) -> Healthy:
    """A healthy company: 100 million shares; at the default price of 100, a market value of $10
    billion, so P/E = 10e9 ÷ net income."""
    member = Member(
        cik=cik(n),
        name=f"Test Co {n}",
        ticker=ticker or f"T{n}",
        exchange=exchange,
        sic=3571,
        industry="Electronic Computers",
        annual_report=Filing(
            accession="0000000001-26-000002",
            form="10-K",
            filed=date(2026, 2, 20),
            report_date=date(2025, 12, 31),
            items=(),
            primary_document="t10k.htm",
        ),
    )
    figures = Figures(
        cik=cik(n),
        years=(),
        trailing_net_income=(
            unknown() if net_income is None else known("us-gaap:NetIncomeLoss", net_income)
        ),
        trailing_free_cash_flow=(
            unknown("us-gaap:NetCashProvidedByUsedInOperatingActivities")
            if fcf is None
            else known("us-gaap:NetCashProvidedByUsedInOperatingActivities", fcf)
        ),
        shares=(
            unknown("dei:EntityCommonStockSharesOutstanding")
            if shares is None
            else known("dei:EntityCommonStockSharesOutstanding", shares, span=False)
        ),
        # The ranking reads none of the row's additions.
        dividends=unknown("us-gaap:PaymentsOfDividendsCommonStock"),
        dividends_before=unknown("us-gaap:PaymentsOfDividendsCommonStock"),
    )
    return Healthy(member=member, figures=figures)


def history(
    close: float = 100.0,
    volume: float | None = 1e6,
    *,
    sessions: Sequence[date] = WEEKDAYS,
    adjusted: float | None = None,
    split: bool = True,
) -> DailyHistory:
    """A broker history: each session at ``close``, split-restated, with ``volume``; the
    dividend-adjusted close at ``adjusted``, or the same."""
    return DailyHistory(
        instrument_id=1,
        symbol="T",
        primary_exchange="NYSE",
        fetched_at=FETCHED,
        bars=tuple(
            HistoryBar(
                session=d,
                adj_open=adjusted or close,
                adj_close=adjusted or close,
                split_close=close if split else None,
                split_volume=volume if split else None,
            )
            for d in sessions
        ),
    )


def traded(
    close: float = 100.0, volume: float = 1e6, *, sessions: Sequence[date] = WEEKDAYS
) -> Traded:
    return Traded(
        instrument="0000000000",
        ticker="T",
        filed_ticker="T",
        bars=tuple(TradedBar(session=d, close=close, volume=volume) for d in sessions),
        skipped=0,
    )


@dataclass
class FakeBroker:
    """The connector's daily history; by ticker, a history or what asking it raises."""

    histories: dict[str, DailyHistory | Exception] = field(default_factory=dict)
    asked: list[tuple[str, str, date]] = field(default_factory=list)

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        self.asked.append((symbol, primary_exchange, since))
        got = self.histories.get(symbol, HistoryRefused("no_listing", f"{symbol}: 0 found"))
        if isinstance(got, Exception):
            raise got
        return got


@dataclass
class FakeFree:
    """The free source's sessions as traded; by ticker, the sessions or what asking raises."""

    answers: dict[str, Traded | Exception] = field(default_factory=dict)
    asked: list[tuple[str, str, date, date]] = field(default_factory=list)

    def traded(self, instrument: str, ticker: str, first: date, last: date) -> Traded:
        self.asked.append((instrument, ticker, first, last))
        got = self.answers.get(ticker, NotPriced(ticker, "unknown here", symbol_spent=False))
        if isinstance(got, Exception):
            raise got
        return got


def priced_at(close: float = 100.0, *, traded_per_day: float = 1e8) -> Price:
    return Price(
        source="BROKER",
        session=FRIDAY,
        close=close,
        traded_per_day=traded_per_day,
        sessions=SESSIONS,
        first=WEEKDAYS[-SESSIONS],
    )


def run(
    companies: Sequence[Healthy], broker: FakeBroker | None, free: FakeFree | None
) -> stage.StageTwo:
    return stage_two(companies, DAY, broker=broker, free=free, config=CONFIG)


def by_broker(companies: Sequence[Healthy], **histories: DailyHistory) -> stage.StageTwo:
    return run(companies, FakeBroker(dict(histories)), FakeFree())


# --- the medians, the floors and the order (AC-04) ------------------------------------------------


def test_a_company_below_either_median_is_kept_and_both_medians_are_shown() -> None:
    # Market value $10 billion each. P/E 10, 20, 25, 40, 50 — the median 25; P/FCF 30, 8, 20, 10,
    # 40 — the median 20.
    pe = {1: 10, 2: 20, 3: 25, 4: 40, 5: 50}
    pfcf = {1: 30, 2: 8, 3: 20, 4: 10, 5: 40}
    companies = [company(n, net_income=10e9 / pe[n], fcf=10e9 / pfcf[n]) for n in pe]
    result = by_broker(companies, **{f"T{n}": history() for n in pe})
    assert result.ranked is not None
    assert (result.ranked.median_pe, result.ranked.median_pfcf) == (25, 20)
    # 1 and 2 below the P/E median, 4 below the P/FCF one only; 3 at both medians, 5 above both.
    assert [c.ticker for c in result.ranked.candidates] == ["T1", "T2", "T4"]
    assert result.ranked.reasonable == 3
    assert result.shown == 3
    assert result.failure is None


def test_an_even_count_has_the_mean_of_the_two_middle_ratios_for_its_median() -> None:
    assert stage.median([10.0, 30.0, None, 20.0, 40.0]) == 25.0
    assert stage.median([None, None]) is None


def test_the_cheapest_p_e_comes_first_and_a_company_without_one_after_by_p_fcf() -> None:
    # Market value $10 billion each; figures chosen so that every ratio is exact.
    companies = [
        company(1, net_income=625e6, fcf=156.25e6),  # P/E 16, P/FCF 64: at the P/E median
        company(2, net_income=-5e8, fcf=2e9),  # no P/E; P/FCF 5
        company(3, net_income=1.25e9, fcf=250e6),  # P/E 8, P/FCF 40
        company(4, net_income=None, fcf=2.5e9),  # no P/E; P/FCF 4
        company(5, net_income=156.25e6, fcf=156.25e6),  # P/E 64, P/FCF 64: kept by neither
        company(6, net_income=312.5e6, fcf=312.5e6),  # P/E 32, P/FCF 32: at the P/FCF median
        company(7, net_income=1.25e9, fcf=312.5e6),  # P/E 8 as 3's, a lower P/FCF, 32
    ]
    result = by_broker(companies, **{f"T{n}": history() for n in range(1, 8)})
    assert result.ranked is not None
    # P/E median of 16, 8, 64, 32, 8 is 16; P/FCF median of 64, 5, 40, 4, 64, 32, 32 is 32.
    assert (result.ranked.median_pe, result.ranked.median_pfcf) == (16, 32)
    shown = [(c.rank, c.ticker, c.pe, c.pfcf) for c in result.ranked.candidates]
    assert shown == [
        (1, "T7", 8, 32),
        (2, "T3", 8, 40),
        (3, "T4", None, 4),
        (4, "T2", None, 5),
    ]


def test_only_the_first_rows_are_shown() -> None:
    config = CONFIG.model_copy(update={"rows": 2})
    companies = [company(n, net_income=10e9 / n) for n in range(1, 8)]
    pricings = [Priced(cik=c.member.cik, price=priced_at()) for c in companies]
    result = rank(companies, pricings, config)
    assert result.ranked is not None
    # P/E 1 to 7, the median 4: three below it, two shown.
    assert result.ranked.reasonable == 3
    assert [(c.rank, c.ticker) for c in result.ranked.candidates] == [(1, "T1"), (2, "T2")]


def test_the_floors_leave_out_the_small_and_the_thinly_traded_before_the_medians() -> None:
    companies = [
        company(1, net_income=10e9 / 10),
        company(2, net_income=10e9 / 20),
        company(3, net_income=10e9 / 30),
        company(4, shares=2e6, net_income=200e6 / 5),  # $200 million: below the market value floor
        company(5, net_income=10e9 / 6),  # $999,000 a day: below the trading floor
        company(6, shares=2e6, net_income=200e6 / 4),  # below both
    ]
    result = by_broker(
        companies,
        T1=history(),
        T2=history(),
        T3=history(),
        T4=history(),
        T5=history(volume=9_990),
        T6=history(volume=100),
    )
    assert result.ranked is not None
    assert result.ranked.below_floor == {"MARKET_VALUE": 2, "TRADING": 2}
    assert result.ranked.above_floors == 3
    # The median is of the three above both floors, 10, 20 and 30: not pulled down by 4, 5 and 6.
    assert result.ranked.median_pe == 20
    assert [c.ticker for c in result.ranked.candidates] == ["T1"]


def test_a_floor_is_met_at_its_value() -> None:
    at = company(1)
    exactly = Price(
        source="BROKER", session=FRIDAY, close=3.0, traded_per_day=1_000_000, sessions=20,
        first=WEEKDAYS[-20],
    )
    valued = stage.value(at, exactly)
    assert valued.market_value == 300e6
    assert stage.below_floors(valued, CONFIG) == ()


def test_non_positive_or_unknown_earnings_give_no_p_e() -> None:
    for net_income in (0.0, -1e8, None):
        valued = stage.value(company(1, net_income=net_income, fcf=5e8), priced_at())
        assert valued.pe is None
        assert valued.pfcf == 20
    valued = stage.value(company(1, net_income=2e9, fcf=-1.0), priced_at())
    assert (valued.pe, valued.pfcf) == (5, None)


def test_a_company_with_neither_ratio_is_never_reasonably_priced() -> None:
    companies = [
        company(1, net_income=10e9 / 10),
        company(2, net_income=10e9 / 30),
        company(3, net_income=-1e9, fcf=None),
    ]
    pricings = [Priced(cik=c.member.cik, price=priced_at()) for c in companies]
    result = rank(companies, pricings, CONFIG)
    assert result.ranked is not None
    assert result.ranked.no_ratio == 1
    assert [c.ticker for c in result.ranked.candidates] == ["T1"]


def test_every_value_of_a_candidate_carries_its_source() -> None:
    result = by_broker(
        [company(1, net_income=1e9), company(2, net_income=1e8)], T1=history(), T2=history()
    )
    assert result.ranked is not None
    (first,) = result.ranked.candidates
    assert (first.price.source, first.price.session, first.price.close) == ("BROKER", FRIDAY, 100)
    assert first.market_value == 10e9
    assert first.shares.sources[0].concept == "dei:EntityCommonStockSharesOutstanding"
    assert isinstance(first.net_income, Known)
    assert first.net_income.sources[0].accession == "0000000001-26-000001"
    assert first.pe == 10


def test_no_healthy_company_gives_an_empty_stage_not_a_failed_one() -> None:
    result = run([], FakeBroker(), FakeFree())
    assert (result.healthy, result.priced, result.failure, result.shown) == (0, 0, None, 0)
    assert result.ranked is not None
    assert (result.ranked.median_pe, result.ranked.median_pfcf) == (None, None)


# --- the prices: one source per company -----------------------------------------------------------


def test_the_broker_answers_so_the_free_source_is_never_asked() -> None:
    broker, free = FakeBroker({"T1": history(), "T2": history()}), FakeFree()
    result = run([company(1), company(2, exchange="Nasdaq")], broker, free)
    assert broker.asked == [("T1", "NYSE", DAY - timedelta(days=45)),
                            ("T2", "NASDAQ", DAY - timedelta(days=45))]
    assert free.asked == []
    assert result.priced_by == {"BROKER": 2, "TIINGO": 0}


def test_the_broker_refuses_so_the_free_source_prices_it_and_says_so() -> None:
    broker = FakeBroker({"T1": HistoryRefused("no_listing", "T1 on NYSE: 0 found")})
    free = FakeFree({"T1": traded(close=50.0, volume=2e6)})
    (found,) = price([company(1)], DAY, broker=broker, free=free, config=CONFIG)
    assert isinstance(found, Priced)
    assert (found.price.source, found.price.session, found.price.close) == ("TIINGO", FRIDAY, 50)
    assert found.price.traded_per_day == 100e6
    assert found.missed == (
        Missed(source="BROKER", reason="REFUSED", detail="no_listing: T1 on NYSE: 0 found"),
    )
    assert free.asked == [(cik(1), "T1", DAY - timedelta(days=45), FRIDAY)]


def test_neither_answers_so_the_company_is_not_priced_and_counted() -> None:
    broker = FakeBroker(
        {"T1": HistoryRefused("no_history", "T1: no usable adjusted bar"), "T2": history()}
    )
    free = FakeFree({"T1": NotPriced("T1", "the free source does not know it", symbol_spent=True)})
    (found,) = price([company(1)], DAY, broker=broker, free=free, config=CONFIG)
    assert found == Unpriced(
        cik=cik(1),
        reason="REFUSED",
        missed=(
            Missed(source="BROKER", reason="REFUSED", detail="no_history: T1: no usable adjusted bar"),
            Missed(source="TIINGO", reason="REFUSED", detail="the free source does not know it"),
        ),
    )
    result = run([company(1), company(2)], broker, free)
    assert result.priced == 1
    assert result.not_priced["REFUSED"] == 1
    assert sum(result.not_priced.values()) == 1


def test_a_price_and_its_volume_never_come_from_two_sources() -> None:
    # The broker's bars carry no volume — no TRADES bar at all — so the free source gives both.
    broker = FakeBroker({"T1": history(split=False)})
    free = FakeFree({"T1": traded(close=80.0, volume=1e6)})
    (found,) = price([company(1)], DAY, broker=broker, free=free, config=CONFIG)
    assert isinstance(found, Priced)
    assert (found.price.source, found.price.close, found.price.traded_per_day) == (
        "TIINGO", 80, 80e6
    )
    assert found.missed[0].reason == "INCOMPLETE"


def test_a_company_the_broker_prices_below_the_floor_is_not_asked_again_elsewhere() -> None:
    broker, free = FakeBroker({"T1": history(volume=10), "T2": history()}), FakeFree()
    result = run([company(1), company(2)], broker, free)
    assert free.asked == []
    assert result.ranked is not None
    assert result.ranked.below_floor["TRADING"] == 1


def test_the_price_is_the_split_restated_close_and_never_the_dividend_adjusted_one() -> None:
    sessions = WEEKDAYS
    bars = history(adjusted=97.5)
    found = measure(
        "BROKER",
        ((b.session, b.split_close, b.split_volume) for b in bars.bars),
        DAY,
        SESSIONS,
    )
    assert isinstance(found, Price)
    assert (found.close, found.traded_per_day) == (100, 100e6)
    assert (found.first, found.session, found.sessions) == (sessions[-20], FRIDAY, 20)


def test_only_sessions_before_the_day_count_and_the_floor_is_their_average() -> None:
    sessions = weekdays_before(date(2026, 11, 10), 30)  # through Monday the 9th
    bars = [(d, 10.0 + i, 1000.0) for i, d in enumerate(sessions)]
    found = measure("TIINGO", bars, date(2026, 11, 9), 20)
    assert isinstance(found, Price)
    # The 9th itself is left out: the last session is the 6th, the 29th bar, at 38.
    assert (found.session, found.close) == (FRIDAY, 38)
    assert found.traded_per_day == pytest.approx(sum(1000 * (10 + i) for i in range(9, 29)) / 20)


def test_too_few_stale_or_incomplete_sessions_are_no_price() -> None:
    def miss(bars: list[tuple[date, float | None, float | None]]) -> str:
        found = measure("BROKER", bars, DAY, 20)
        assert isinstance(found, Missed)
        return found.reason

    full = [(d, 10.0, 100.0) for d in WEEKDAYS]
    assert miss([]) == "TOO_FEW_SESSIONS"
    assert miss(full[-19:]) == "TOO_FEW_SESSIONS"
    assert miss(full[:-6]) == "STALE"  # the last session eight days before the day
    gap: list[tuple[date, float | None, float | None]] = [*full]
    gap[-3] = (gap[-3][0], 10.0, None)
    assert miss(gap) == "INCOMPLETE"
    # A gap older than the twenty sessions read does not matter.
    gap = [*full]
    gap[0] = (gap[0][0], None, 100.0)
    assert isinstance(measure("BROKER", gap, DAY, 20), Price)


def test_unknown_shares_mean_not_priced_and_no_source_is_asked() -> None:
    broker, free = FakeBroker({"T1": history()}), FakeFree()
    (found,) = price([company(1, shares=None)], DAY, broker=broker, free=free, config=CONFIG)
    assert found == Unpriced(cik=cik(1), reason="NO_SHARES", missed=())
    assert (broker.asked, free.asked) == ([], [])


def test_an_exchange_the_broker_is_not_asked_about_goes_to_the_free_source() -> None:
    broker, free = FakeBroker(), FakeFree({"T1": traded()})
    (found,) = price([company(1, exchange="OTC")], DAY, broker=broker, free=free, config=CONFIG)
    assert broker.asked == []
    assert isinstance(found, Priced)
    assert found.missed[0].reason == "NOT_ASKED"


def test_a_failed_broker_is_not_asked_again_and_the_rest_go_to_the_free_source() -> None:
    broker = FakeBroker({"T1": HistoryFailed("ADJUSTED_LAST for T1: 162 farm down"),
                         "T2": history()})
    free = FakeFree({"T1": traded(), "T2": traded()})
    with capture_logs() as logs:
        found = price([company(1), company(2)], DAY, broker=broker, free=free, config=CONFIG)
    assert [a[0] for a in broker.asked] == ["T1"]
    assert [f.price.source for f in found if isinstance(f, Priced)] == ["TIINGO", "TIINGO"]
    assert found[1].missed[0].reason == "FAILED"
    (line,) = [e for e in logs if e["event"] == "selection_priced"]
    assert line["broker_stopped"] == "HistoryFailed: ADJUSTED_LAST for T1: 162 farm down"
    assert line["broker_missed"] == {"FAILED": 2}


def empty(ticker: str) -> HistoryTimedOut:
    return HistoryTimedOut(f"an empty ADJUSTED_LAST answer for {ticker}")


def test_one_stock_unanswered_twice_goes_to_the_free_source_and_the_broker_is_asked_on() -> None:
    # AAPL, first asked, came back empty on the live gateway on 5 and 6 Dec 2026: the broker was
    # stopped for the stage, 100 of 258 were priced, and the selection failed. That stock's: asked
    # again once, then the free source; the broker is asked about the next.
    broker = FakeBroker({"T1": empty("T1"), "T2": history()})
    free = FakeFree({"T1": traded(), "T2": traded()})
    with capture_logs() as logs:
        found = price([company(1), company(2)], DAY, broker=broker, free=free, config=CONFIG)
    assert [a[0] for a in broker.asked] == ["T1", "T1", "T2"]
    assert [f.price.source for f in found if isinstance(f, Priced)] == ["TIINGO", "BROKER"]
    assert found[0].missed[0].reason == "TIMED_OUT"
    (line,) = [e for e in logs if e["event"] == "selection_priced"]
    assert (line["broker_stopped"], line["broker_timed_out"]) == (None, 1)
    assert line["broker_missed"] == {"TIMED_OUT": 1}


def test_a_stock_answered_on_the_second_ask_is_the_brokers() -> None:
    # A first request lost while the history farm wakes is asked again, not sent away.
    class OnceEmpty(FakeBroker):
        def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
            if not self.asked:
                self.asked.append((symbol, primary_exchange, since))
                raise empty(symbol)
            return super().get_daily_history(symbol, primary_exchange, since)

    broker = OnceEmpty({"T1": history()})
    (found,) = price([company(1)], DAY, broker=broker, free=FakeFree(), config=CONFIG)
    assert isinstance(found, Priced) and found.price.source == "BROKER"
    assert [a[0] for a in broker.asked] == ["T1", "T1"]


def test_three_in_a_row_stop_the_broker_a_history_answered_between_them_resets_the_row() -> None:
    # T1, T2 unanswered; T3 priced — the history service answered; T4, T5 unanswered; T6 still
    # asked: two in a row. Then T7 unanswered: three in a row, and T8 goes to the free source.
    answers: dict[str, DailyHistory | Exception] = {
        "T1": empty("T1"), "T2": empty("T2"), "T3": history(), "T4": empty("T4"),
        "T5": empty("T5"), "T6": HistoryRefused("no_history", "T6: no data"), "T7": empty("T7"),
        "T8": history(),
    }  # fmt: skip
    broker = FakeBroker(answers)
    free = FakeFree({f"T{i}": traded() for i in range(1, 9)})
    with capture_logs() as logs:
        found = price([company(i) for i in range(1, 9)], DAY, broker=broker, free=free,
                      config=CONFIG)
    assert sorted({a[0] for a in broker.asked}) == [f"T{i}" for i in range(1, 8)]
    assert found[2].price.source == "BROKER"  # type: ignore[union-attr]
    assert found[7].missed[0].reason == "FAILED"
    (line,) = [e for e in logs if e["event"] == "selection_priced"]
    # T6's "no data" is the history service answering: the row after it starts again at T7, so the
    # stop is the stage's five, not three in a row.
    assert line["broker_stopped"].startswith("5 stocks in this stage unanswered twice, the last T7")


def test_a_listings_refusal_does_not_reset_the_row() -> None:
    # "No listing" is the contract lookup answering, not the history service: it says nothing of
    # whether history is answered.
    answers: dict[str, DailyHistory | Exception] = {
        "T1": empty("T1"), "T2": empty("T2"),
        "T3": HistoryRefused("no_listing", "T3 on NYSE: 0 found"), "T4": empty("T4"),
        "T5": history(),
    }  # fmt: skip
    broker = FakeBroker(answers)
    free = FakeFree({f"T{i}": traded() for i in range(1, 6)})
    with capture_logs() as logs:
        price([company(i) for i in range(1, 6)], DAY, broker=broker, free=free, config=CONFIG)
    assert "T5" not in {a[0] for a in broker.asked}
    (line,) = [e for e in logs if e["event"] == "selection_priced"]
    assert line["broker_stopped"].startswith("3 stocks in a row unanswered twice, the last T4")


def test_the_free_sources_budget_spent_counts_as_not_priced_and_stops_asking_it() -> None:
    free = FakeFree({"T1": PricingPaused("the 500 symbols of 2026-11 are spent"), "T2": traded()})
    with capture_logs() as logs:
        result = run([company(1), company(2), company(3)], FakeBroker({"T3": history()}), free)
    assert [a[1] for a in free.asked] == ["T1"]
    assert result.not_priced["BUDGET"] == 2
    assert result.priced == 1
    (line,) = [e for e in logs if e["event"] == "selection_priced"]
    assert line["free_stopped"] == "the 500 symbols of 2026-11 are spent"
    assert line["not_priced"] == {"BUDGET": 2}


def test_the_free_source_is_asked_for_at_most_the_selections_cap() -> None:
    # t11: a broker that lost its permissions sends every company to the free source, whose month
    # the collection shares; past the cap a company is "free cap", not priced, and nothing is asked.
    capped = CONFIG.model_copy(update={"max_free_symbols": 2})
    free = FakeFree({f"T{n}": traded() for n in range(1, 5)})
    with capture_logs() as logs:
        found = price([company(n) for n in range(1, 5)], DAY, broker=FakeBroker(), free=free,
                      config=capped)
    assert [a[1] for a in free.asked] == ["T1", "T2"]
    assert [f.reason for f in found if isinstance(f, Unpriced)] == ["FREE_CAP", "FREE_CAP"]
    third = found[2]
    assert isinstance(third, Unpriced) and third.missed[-1].source == "TIINGO"
    assert third.missed[-1].detail.startswith("free cap: ")
    (line,) = [e for e in logs if e["event"] == "selection_priced"]
    assert line["not_priced"] == {"FREE_CAP": 2}
    # Companies the broker prices cost the cap nothing.
    found = price([company(1), company(2), company(3)], DAY,
                  broker=FakeBroker({"T1": history(), "T2": history()}), free=free, config=capped)
    assert all(isinstance(f, Priced) for f in found)


def test_a_cap_of_none_never_asks_the_free_source() -> None:
    none = CONFIG.model_copy(update={"max_free_symbols": 0})
    free = FakeFree({"T1": traded()})
    found = price([company(1)], DAY, broker=FakeBroker(), free=free, config=none)
    assert free.asked == [] and [f.reason for f in found if isinstance(f, Unpriced)] == ["FREE_CAP"]


def test_a_failed_free_source_is_not_asked_again() -> None:
    free = FakeFree({"T1": Unreachable("tiingo", "https://api.tiingo.com/x", 3, "timed out")})
    found = price([company(1), company(2)], DAY, broker=FakeBroker(), free=free, config=CONFIG)
    assert len(free.asked) == 1
    assert [f.reason for f in found if isinstance(f, Unpriced)] == ["FAILED", "FAILED"]


def test_no_clients_price_nothing() -> None:
    found = price([company(1)], DAY, broker=None, free=None, config=CONFIG)
    assert found == (
        Unpriced(
            cik=cik(1),
            reason="NOT_ASKED",
            missed=(
                Missed(source="BROKER", reason="NOT_ASKED", detail="no broker in this selection"),
                Missed(source="TIINGO", reason="NOT_ASKED",
                       detail="no free source in this selection"),
            ),
        ),
    )


def test_the_stage_logs_its_counts() -> None:
    broker = FakeBroker({"T1": history(), "T2": HistoryRefused("no_listing", "T2: 0 found")})
    free = FakeFree({"T2": traded()})
    with capture_logs() as logs:
        price(
            [company(1), company(2), company(3), company(4, shares=None)],
            DAY, broker=broker, free=free, config=CONFIG,
        )
    assert [e for e in logs if e["event"] == "selection_priced"] == [
        {
            "event": "selection_priced",
            "log_level": "info",
            "healthy": 4,
            "by_broker": 1,
            "by_free": 1,
            "not_priced": {"REFUSED": 1, "NO_SHARES": 1},
            "broker_missed": {"REFUSED": 2},
            "broker_timed_out": 0,
            "broker_stopped": None,
            "free_stopped": None,
        }
    ]


# --- AC-10: fewer than half priced ----------------------------------------------------------------


def test_fewer_than_half_the_healthy_companies_priced_fails_the_stage() -> None:
    companies = [company(n) for n in range(1, 6)]
    result = by_broker(companies, T1=history(), T2=history())
    assert (result.healthy, result.priced) == (5, 2)
    assert result.failure == "2 of 5 healthy companies priced, fewer than half"
    assert result.ranked is None
    assert result.shown == 0
    assert result.not_priced["REFUSED"] == 3


def test_half_priced_is_enough() -> None:
    companies = [company(n, net_income=10e9 / n) for n in range(1, 5)]
    result = by_broker(companies, T1=history(), T2=history())
    assert result.failure is None
    assert result.ranked is not None
    assert [c.ticker for c in result.ranked.candidates] == ["T1"]


# --- what rank is given ---------------------------------------------------------------------------


def test_pricings_must_match_the_healthy_companies() -> None:
    one, two = company(1), company(2)
    pricing = Priced(cik=one.member.cik, price=priced_at())
    with pytest.raises(ValueError, match="one pricing per healthy company"):
        rank([one, two], [pricing], CONFIG)
    with pytest.raises(ValueError, match="given twice"):
        rank([one, one], [pricing, pricing], CONFIG)
    other = priced_at().model_copy(update={"sessions": 10})
    with pytest.raises(ValueError, match="over 10 sessions, where the floor reads 20"):
        rank([one], [Priced(cik=one.member.cik, price=other)], CONFIG)
    with pytest.raises(ValueError, match="no market value without a share count"):
        stage.value(company(3, shares=None), priced_at())


def test_a_companys_figures_are_its_own() -> None:
    with pytest.raises(ValueError, match="the figures of 0000000002 passed for 0000000001"):
        Healthy(member=company(1).member, figures=company(2).figures)


def test_the_sources_are_asked_from_twice_the_sessions_and_five_days_back() -> None:
    assert stage.lookback(20) == timedelta(days=45)
    assert stage.lookback(60) == timedelta(days=125)
