"""The monthly selection command (candidates t11; PRD AC-01, AC-09 - AC-11, N1 - N4; sad.md §4,
§6, §7) and its units (t15).

The SEC is the real fetcher on recorded answers: the two bulk files are zips the tests pack from the
recorded entries of tests/fixtures/candidates/, the ticker map is the recorded cut padded to the
size the reader requires, and each 10-K a page with no doubt in it. The broker and the free source
are fakes with the connector's and ``FreePrices``' reads, and the clock is a fixed moment. No
network, no gateway.
"""

from __future__ import annotations

import ast
import io
import json
import re
import signal
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from structlog.testing import capture_logs

from trading_agent import selection as command
from trading_agent.candidates import figures as fig
from trading_agent.candidates import universe as uni
from trading_agent.candidates.schedule import KYIV, SELECTION_HOUR_KYIV, due
from trading_agent.config import (
    ConfigError,
    PathsConfig,
    Settings,
    SourceSwitch,
    build_settings,
)
from trading_agent.fetch import Fetcher, Recorded, Replay
from trading_agent.ibkr import BrokerUnreachable, DailyHistory, HistoryBar, HistoryRefused
from trading_agent.prices import NotPriced, Traded, TradedBar
from trading_agent.sec import bulk_facts, tickers
from trading_agent.sec.bulk_facts import read_submissions
from trading_agent.state.candidate_store import CandidateStore
from trading_agent.state.migrations import apply_candidates_migrations

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "candidates"
UNITS = ROOT / "deploy" / "systemd"


def kyiv(day: date, hour: int = 10) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=KYIV).astimezone(UTC)


# The first Saturday of November 2026, and the days around it.
SATURDAY = date(2026, 11, 7)
FRIDAY = date(2026, 11, 6)  # the last session before it
ITW = "0000049826"
# The universe's members among the recorded companies (t05's fixtures): Kenvue has five fiscal
# years, the rest of the map is a bank, a utility, foreign, not operating, without a 10-K, or with
# no submissions recorded.
MEMBERS = 9


# --------------------------------------------------------------------------------- settings


@pytest.fixture
def settings(valid_yaml: Path, tmp_path: Path) -> Settings:
    env = tmp_path / ".env"
    env.write_text("IBKR_ACCOUNT_ID=DU1000001\nLOG_LEVEL=INFO\n", encoding="utf-8")
    base = build_settings(valid_yaml, env)
    data = tmp_path / "data"
    paths = PathsConfig(
        state_db=data / "state.db",
        disclosures_db=data / "disclosures.db",
        candidates_db=data / "candidates.db",
        logs_dir=tmp_path / "logs",
    )
    return base.model_copy(update={"paths": paths})


def with_candidates(settings: Settings, **change: object) -> Settings:
    return settings.model_copy(update={"candidates": settings.candidates.model_copy(update=change)})


@pytest.fixture
def store(settings: Settings) -> Iterator[CandidateStore]:
    apply_candidates_migrations(settings.paths.candidates_db)
    with CandidateStore(settings.paths.candidates_db) as s:
        yield s


# ------------------------------------------------------------------------------ the SEC


def _zip(kind: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for entry in sorted((FIXTURES / kind).glob("CIK*.json")):
            archive.writestr(entry.name, entry.read_bytes())
    return buffer.getvalue()


FACTS_ZIP = _zip("companyfacts")
SUBMISSIONS_ZIP = _zip("submissions")


def _ticker_map() -> bytes:
    """The recorded cut, and enough companies over the counter to be read as the whole map: the
    reader refuses a map of fewer than 5,000 companies, as a truncated answer."""
    document = json.loads((FIXTURES / "company_tickers_exchange-cut.json").read_bytes())
    document["data"] += [[9_000_000 + n, f"Pad {n}", f"PD{n}", "OTC"] for n in range(5000)]
    return json.dumps(document).encode()


TICKER_MAP = _ticker_map()
NO_DOUBT = b"<html><body><p>The company has had a good year.</p></body></html>"


def _annual_reports() -> dict[str, str]:
    """Each recorded filer's latest 10-K, by ticker: the documents going concern reads."""
    found: dict[str, str] = {}
    for entry in sorted((FIXTURES / "submissions").glob("CIK*.json")):
        cik = entry.stem.removeprefix("CIK")
        filed = read_submissions(entry.read_bytes(), cik)
        report = uni.annual_report(filed)
        if report is not None and report.primary_document:
            found[cik] = bulk_facts.document_url(cik, report.accession, report.primary_document)
    return found


TEN_KS = _annual_reports()


def sec_routes(
    **override: Recorded | Sequence[Recorded],
) -> dict[str, Recorded | Sequence[Recorded]]:
    zipped = {"content-type": "application/zip"}
    routes: dict[str, Recorded | Sequence[Recorded]] = {
        bulk_facts.FACTS_URL: Recorded(body=FACTS_ZIP, headers=zipped),
        bulk_facts.SUBMISSIONS_URL: Recorded(body=SUBMISSIONS_ZIP, headers=zipped),
        tickers.MAP_URL: Recorded(body=TICKER_MAP, headers={"content-type": "application/json"}),
    }
    for url in TEN_KS.values():
        routes[url] = Recorded(body=NO_DOUBT, headers={"content-type": "text/html"})
    # A candidate's current filings, for the watch: as recorded, nothing new since.
    for entry in (FIXTURES / "submissions").glob("CIK*.json"):
        cik = entry.stem.removeprefix("CIK")
        routes[command.SUBMISSIONS_API.format(cik=cik)] = Recorded(body=entry.read_bytes())
    routes.update(override)
    return routes


class FakeClock:
    """Monotonic time that moves only when the fetcher sleeps for its pace."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def fetcher_for(settings: Settings, routes: Mapping[str, Recorded | Sequence[Recorded]]) -> Fetcher:
    clock = FakeClock()
    return Fetcher(settings, replay=Replay(routes), clock=clock, sleep=clock.sleep)


# ----------------------------------------------------------------- the broker, the free source


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return [d for d in days if d.weekday() < 5]


SESSIONS = weekdays(date(2026, 8, 3), FRIDAY)


def history(close: float = 50.0, volume: float = 1e6) -> DailyHistory:
    return DailyHistory(
        instrument_id=1,
        symbol="T",
        primary_exchange="NYSE",
        fetched_at=kyiv(SATURDAY),
        bars=tuple(
            HistoryBar(
                session=d, adj_open=close, adj_close=close, split_close=close, split_volume=volume
            )
            for d in SESSIONS
        ),
    )


@dataclass
class FakeBroker:
    """The connector's reads stage 2 uses; by ticker, a history or what asking it raises."""

    histories: dict[str, DailyHistory | BaseException] = field(default_factory=dict)
    fail_on_enter: BaseException | None = None
    fail_on_health: BaseException | None = None
    asked: list[str] = field(default_factory=list)
    entered: int = 0

    def __enter__(self) -> FakeBroker:
        if self.fail_on_enter is not None:
            raise self.fail_on_enter
        self.entered += 1
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def health_check(self) -> None:
        if self.fail_on_health is not None:
            raise self.fail_on_health

    def get_daily_history(self, symbol: str, primary_exchange: str, since: date) -> DailyHistory:
        self.asked.append(symbol)
        got = self.histories.get(symbol, HistoryRefused("no_listing", f"{symbol}: 0 found"))
        if isinstance(got, BaseException):
            raise got
        return got


def every_ticker(close: float = 50.0) -> dict[str, DailyHistory | BaseException]:
    return {
        t: history(close)
        for t in ("ITW", "FAST", "MANH", "AOS", "MPWR", "DECK", "AVAV", "EMBC", "MNTS")
    }


@dataclass
class FakeFree:
    """The free source's sessions as traded; by ticker, or refused."""

    answers: dict[str, Traded] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)

    def traded(self, instrument: str, ticker: str, first: date, last: date) -> Traded:
        self.asked.append(ticker)
        if ticker not in self.answers:
            raise NotPriced(ticker, "unknown here", symbol_spent=False)
        return self.answers[ticker]


def traded(ticker: str, close: float = 50.0, volume: float = 1e6) -> Traded:
    return Traded(
        instrument="0000000000",
        ticker=ticker,
        filed_ticker=ticker,
        bars=tuple(TradedBar(session=d, close=close, volume=volume) for d in SESSIONS),
        skipped=0,
    )


def sources(broker: FakeBroker, free: FakeFree | str | None = None) -> command.Sources:
    chosen: FakeFree | str = free if free is not None else FakeFree()
    return command.Sources(broker=lambda: broker, free=lambda: nullcontext(chosen))


def run_on(
    day: date,
    settings: Settings,
    store: CandidateStore,
    *,
    broker: FakeBroker | None = None,
    free: FakeFree | str | None = None,
    routes: Mapping[str, Recorded | Sequence[Recorded]] | None = None,
    began: list[int] | None = None,
) -> bool:
    return command.run(
        settings,
        store,
        fetcher=fetcher_for(settings, routes if routes is not None else sec_routes()),
        sources=sources(broker or FakeBroker(every_ticker()), free),
        now=lambda: kyiv(day),
        began=began,
    )


def tmp_files(settings: Settings) -> list[str]:
    tmp = command.tmp_dir(settings)
    return sorted(p.name for p in tmp.iterdir()) if tmp.exists() else []


def statuses(store: CandidateStore) -> list[tuple[str, str]]:
    return [(a.month, a.status) for a in reversed(store.recent_attempts(50))]


# ----------------------------------------------------------------------------- a happy run


def test_on_the_first_saturday_the_selection_is_formed_and_stored_whole(
    settings: Settings, store: CandidateStore
) -> None:
    broker = FakeBroker(every_ticker())
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, broker=broker)
    latest = store.latest_selection()
    assert latest is not None and latest.month == "2026-11"
    # AC-01: every member checked; stage 1 leaves ITW, FAST, MANH and A. O. Smith, whose shares are
    # too old to value it (t06); ITW alone is below a median, cheapest first.
    assert latest.funnel.model_dump(exclude={"median_pe", "median_pfcf"}) == {
        "universe": MEMBERS,
        "healthy": 4,
        "priced": 3,
        "reasonable": 1,
        "shown": 1,
    }
    assert latest.funnel.median_pe is not None and latest.funnel.median_pfcf is not None
    [itw] = latest.candidates
    assert (itw.rank, itw.cik, itw.ticker) == (1, ITW, "ITW")
    assert (itw.price, itw.price_session, itw.price_source) == (50.0, FRIDAY, "BROKER")
    assert itw.pe is not None and itw.pe < latest.funnel.median_pe
    assert itw.tenk_url == TEN_KS[ITW]
    assert latest.method == settings.candidates.method()
    # The failures by check, stage 1's and the two floors of stage 2, every one named.
    names = {f.check_name for f in latest.failures}
    assert names == {*command.checks.STAGE_ONE, "market_value", "trading"}
    # Every company of the universe, with its industry, for the portfolio column (t14).
    companies = store.latest_companies()
    assert len(companies) == MEMBERS and all(c.sic is not None for c in companies)
    # The bulk files are gone, and the selection's broker connection was the one stage 2 used.
    assert tmp_files(settings) == []
    assert broker.entered == 1 and sorted(broker.asked) == ["FAST", "ITW", "MANH"]
    events = [e["event"] for e in logs]
    assert events[:2] == ["selection_due", "selection_started"]
    assert events[-1] == "selection_finished"
    stages = [e["stage"] for e in logs if e["event"] == "selection_stage"]
    assert stages == [
        "downloaded", "universe", "stage_one", "going_concern", "stage_two", "additions",
        "conclusions",
    ]  # fmt: skip
    # It never opens the position state file, nor the dashboard.
    assert not settings.paths.state_db.exists()


def test_every_figure_of_a_candidate_names_the_filing_it_came_from(
    settings: Settings, store: CandidateStore
) -> None:
    # PRD N5: a figure without its filing never reaches the tab.
    assert run_on(SATURDAY, settings, store)
    latest = store.latest_selection()
    assert latest is not None
    [itw] = latest.candidates
    names = {f.name for f in itw.figures}
    assert {
        "revenue",
        "operating_income",
        "equity",
        "debt",
        "cash",
        "depreciation",
        "free_cash_flow",
        "weighted_shares",
        "shares",
        "trailing_net_income",
        "trailing_free_cash_flow",
    } <= names
    facts = json.loads((FIXTURES / "companyfacts" / f"CIK{ITW}.json").read_bytes())
    filed = {
        (fact["accn"], fact["form"], fact["filed"])
        for taxonomy in facts["facts"].values()
        for concept in taxonomy.values()
        for unit in concept["units"].values()
        for fact in unit
    }
    assert all((f.accession, f.form, f.filed.isoformat()) in filed for f in itw.figures)
    assert itw.newest_filed == max(f.filed for f in itw.figures)
    # Twelve months of net income come from the 10-K and the 10-Q after it: both are named.
    trailing = {f.form for f in itw.figures if f.name == "trailing_net_income"}
    assert {"10-K", "10-Q"} <= trailing


def test_a_month_in_which_nothing_passes_is_still_a_selection(
    settings: Settings, store: CandidateStore
) -> None:
    # AC-09: with a return on capital no company reaches, the selection is stored, OK, empty — the
    # tab then reads "No company passed this month's checks" with the funnel — and no broker is
    # asked for nothing.
    strict = with_candidates(settings, min_return_on_capital=1.0)
    broker = FakeBroker(every_ticker())
    assert run_on(SATURDAY, strict, store, broker=broker)
    latest = store.latest_selection()
    assert latest is not None and latest.candidates == ()
    assert latest.funnel.model_dump() == {
        "universe": MEMBERS,
        "healthy": 0,
        "priced": 0,
        "reasonable": 0,
        "shown": 0,
        "median_pe": None,
        "median_pfcf": None,
    }
    assert broker.entered == 0


def test_debt_no_filing_reports_is_named_with_the_10k_that_shows_none(
    settings: Settings, store: CandidateStore
) -> None:
    # Manhattan Associates has no debt tag and no interest: "no debt reported" (AC-03 as amended)
    # travels with the 10-K whose balance sheet shows none, and so reaches the tab's Figures from.
    # Priced cheap, and ITW dear, so that MANH is below the median and a candidate.
    histories = every_ticker()
    histories["MANH"], histories["ITW"] = history(10.0), history(500.0)
    assert run_on(SATURDAY, settings, store, broker=FakeBroker(histories))
    latest = store.latest_selection()
    assert latest is not None
    [manh] = [c for c in latest.candidates if c.ticker == "MANH"]
    [marked] = [f for f in manh.figures if f.name == "no_debt_reported"]
    assert (marked.form, marked.value) == ("10-K", 0.0)
    assert not [f for f in manh.figures if f.name == "debt"]
    assert manh.net_debt_to_ebitda is not None and manh.net_debt_to_ebitda < 0  # net cash


# ------------------------------------------------------- candidates-additions drop 1 (t04)
MANH = "0001056696"


def recorded_figures(cik: str) -> fig.Figures:
    """A recorded company's figures, as stage 1 reads them: the hand calculation's inputs."""
    body = (FIXTURES / "companyfacts" / f"CIK{cik}.json").read_bytes()
    return fig.figures(bulk_facts.read_facts(body, cik, fig.CONCEPTS))


def revenue(year: fig.FiscalYear) -> float:
    assert isinstance(year.revenue, fig.Known)
    return year.revenue.value


def both_shown() -> FakeBroker:
    """Two candidates of the three priced: at $25 Manhattan Associates is the cheapest by P/FCF and
    ITW, at $50, by P/E — each below that median — and Fastenal dearest by both."""
    histories = every_ticker()
    histories["MANH"] = history(25.0)
    return FakeBroker(histories)


def test_each_candidate_is_stored_with_its_dividend_and_growth_and_their_filings(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PRD AC-01, AC-04, N7: worked out on selection day from the figures stage 1 read, each figure
    # with the filing it came from.
    framed: list[str] = []
    quarters = command.fig.latest_report_quarters

    def latest_quarters(entry: Any) -> Any:
        framed.append(entry.cik)
        return quarters(entry)

    monkeypatch.setattr(command.fig, "latest_report_quarters", latest_quarters)
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, broker=both_shown())
    # The latest report's quarters, which the cut mark and the conclusion read, are framed once for
    # each candidate (candidates-additions t10).
    assert sorted(framed) == sorted([ITW, MANH])
    latest = store.latest_selection()
    assert latest is not None
    shown = {c.ticker: c for c in latest.candidates}
    assert set(shown) == {"ITW", "MANH"}
    itw, manh = shown["ITW"], shown["MANH"]

    # ITW pays: twelve months' dividends over the market value on the row, no mark.
    recorded = recorded_figures(ITW)
    paid = recorded.dividends
    assert isinstance(paid, fig.Known) and paid.value > 0
    assert (itw.dividend, itw.dividend_mark) == ("YES", None)
    assert itw.dividend_yield == pytest.approx(paid.value / itw.market_value)
    # Growth by hand from the 10-Ks' revenue: last year, and the compound three-year average.
    years = recorded.years
    latest_year, year_before, three_before = (revenue(y) for y in (years[-1], years[-2], years[-4]))
    assert itw.revenue_growth1 == pytest.approx(latest_year / year_before - 1)
    assert itw.revenue_cagr3 == pytest.approx((latest_year / three_before) ** (1 / 3) - 1)
    assert itw.growth_label == "STEADY"  # under 10% a year
    assert (itw.revenue_growth1_why, itw.revenue_cagr3_why) == (None, None)
    # Every filing of the twelve months is named, with the twelve months' value (N7).
    dividends = [f for f in itw.figures if f.name == "dividends_paid"]
    assert {f.accession for f in dividends} == {s.accession for s in paid.sources}
    assert {f.form for f in dividends} == {"10-K", "10-Q"}
    assert all(f.value == paid.value and f.period_end == paid.end for f in dividends)
    # Growth's revenues join those the five-year check read, each (end, filing) once.
    revenues = [(f.period_end, f.accession) for f in itw.figures if f.name == "revenue"]
    assert len(revenues) == len(set(revenues))
    assert {y.end for y in (years[-1], years[-2], years[-4])} <= {end for end, _ in revenues}
    assert itw.newest_filed == max(f.filed for f in itw.figures)

    # Manhattan Associates pays none: "no", read from its filings, citing the report that ends the
    # twelve months (AC-02) — and it grows: +12% a year over three years.
    none = recorded_figures(MANH).dividends
    assert isinstance(none, fig.NoDividend)
    assert (manh.dividend, manh.dividend_yield, manh.dividend_mark) == ("NO", None, None)
    [reported] = [f for f in manh.figures if f.name == "no_dividend_reported"]
    assert (reported.value, reported.accession, reported.form, reported.period_end) == (
        0.0, none.accession, none.form, none.end,
    )  # fmt: skip
    assert not [f for f in manh.figures if f.name == "dividends_paid"]
    assert manh.growth_label == "GROWING"

    [stage] = [e for e in logs if e["event"] == "selection_stage" and e["stage"] == "additions"]
    assert {k: v for k, v in stage.items() if k not in ("event", "log_level", "stage")} == {
        "candidates": 2, "dividend_yes": 1, "dividend_no": 1, "dividend_unknown": 0,
        "unknown_why": {}, "growing": 1, "steady": 1, "shrinking": 0, "no_label": 0, "failed": 0,
    }  # fmt: skip


@pytest.mark.parametrize(
    "addition", ["facts gone", "facts refused", "facts unreadable", "dividend rule", "growth"]
)
def test_one_candidates_failing_addition_leaves_only_that_part_and_the_rest_stand(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch, addition: str
) -> None:
    # PRD N5: quarters that cannot be read again leave the dividend and its yield with no mark, as
    # the rule has it without them; a rule that refuses its figures leaves that addition "unknown" —
    # the dividend never "no". Each with a warning; the other addition, the other candidate and the
    # selection go on.
    entries = command.bulk_facts.facts
    quarters = command.fig.latest_report_quarters
    rule = command.div.dividend
    grown = command.grow.growth
    itw = recorded_figures(ITW)
    reads: list[str] = []

    def facts(archive: Any, cik: str, concepts: Any = None) -> Any:
        reads.append(cik)
        if cik == ITW and reads.count(ITW) > 1:  # read again, after stage 1
            if addition == "facts gone":
                return None
            if addition == "facts unreadable":
                raise OSError(5, "Input/output error")
        return entries(archive, cik, concepts)

    def latest_quarters(entry: Any) -> Any:
        if addition == "facts refused" and entry.cik == ITW:
            raise ValueError("two spans that do not meet")
        return quarters(entry)

    def dividend(twelve_months: Any, *args: Any, **kwargs: Any) -> Any:
        if addition == "dividend rule" and twelve_months == itw.dividends:
            raise ValueError("a yield or a mark comes with a dividend paid only")
        return rule(twelve_months, *args, **kwargs)

    def growth(years: Any, floor: float) -> Any:
        if addition == "growth" and years == itw.years:
            raise ValueError("a growth figure is given, or why it is not, never both")
        return grown(years, floor)

    monkeypatch.setattr(command.bulk_facts, "facts", facts)
    monkeypatch.setattr(command.fig, "latest_report_quarters", latest_quarters)
    monkeypatch.setattr(command.div, "dividend", dividend)
    monkeypatch.setattr(command.grow, "growth", growth)
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, broker=both_shown())

    latest = store.latest_selection()
    assert latest is not None and latest.month == "2026-11"
    shown = {c.ticker: c for c in latest.candidates}
    row, manh = shown["ITW"], shown["MANH"]
    failed = [e for e in logs if e["event"] == "candidate_addition_failed"]
    [warned] = [e for e in failed if e["addition"] != "conclusion"]
    assert (warned["log_level"], warned["issuer_cik"], warned["ticker"]) == ("warning", ITW, "ITW")
    # Quarters that cannot be read cost ITW its conclusion too, left for the watch (t10).
    reading = addition.startswith("facts")
    assert [e["ticker"] for e in failed if e["addition"] == "conclusion"] == ["ITW"] * reading
    paid = itw.dividends
    assert isinstance(paid, fig.Known)
    if addition == "growth":
        assert warned["addition"] == "growth"
        assert (row.revenue_growth1, row.revenue_cagr3, row.growth_label) == (None, None, None)
        assert (row.revenue_growth1_why, row.revenue_cagr3_why) == ("UNKNOWN", "UNKNOWN")
        assert row.dividend == "YES"  # the other addition stands
    elif addition == "dividend rule":
        assert warned["addition"] == "dividend"
        assert (row.dividend, row.dividend_yield, row.dividend_mark) == ("UNKNOWN", None, None)
        assert not [f for f in row.figures if f.name.startswith("dividend")]
        assert row.growth_label == "STEADY"  # the other addition stands
    else:
        # Only the cut mark needs the quarters: the dividend and its yield stand, with no mark.
        assert warned["addition"] == "dividend_mark"
        assert (row.dividend, row.dividend_mark) == ("YES", None)
        assert row.dividend_yield == pytest.approx(paid.value / row.market_value)
        assert {f.name for f in row.figures if f.name.startswith("dividend")} == {"dividends_paid"}
        assert row.growth_label == "STEADY"
    # The rest of the row and the other candidate are as on any day.
    assert row.pe is not None and row.figures
    assert (manh.dividend, manh.growth_label) == ("NO", "GROWING")
    [stage] = [e for e in logs if e["event"] == "selection_stage" and e["stage"] == "additions"]
    assert stage["failed"] == 1


def test_facts_that_cannot_be_opened_again_cost_only_the_cut_mark(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N5: companyfacts.zip gone between stage 1 and the additions — a disk, a hand — fails no
    # selection and turns no dividend unknown: the payer keeps its dividend and yield with no mark,
    # said once; the one paying none never needed the quarters; growth, read at stage 1, stands.
    opened: list[str] = []
    real = command.BulkArchive

    def archive(path: Path) -> Any:
        opened.append(path.name)
        if path.name == command.FACTS_FILE and opened.count(command.FACTS_FILE) > 1:
            raise FileNotFoundError(f"No such file or directory: '{path}'")
        return real(path)

    monkeypatch.setattr(command, "BulkArchive", archive)
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, broker=both_shown())
    latest = store.latest_selection()
    assert latest is not None
    shown = {c.ticker: (c.dividend, c.dividend_mark, c.growth_label) for c in latest.candidates}
    assert shown == {"ITW": ("YES", None, "STEADY"), "MANH": ("NO", None, "GROWING")}
    failed = [e for e in logs if e["event"] == "candidate_addition_failed"]
    # Neither conclusion can be worked out; both are left for the watch (t10).
    assert sorted(e["ticker"] for e in failed if e["addition"] == "conclusion") == ["ITW", "MANH"]
    [warned] = [e for e in failed if e["addition"] != "conclusion"]
    assert (warned["ticker"], warned["addition"]) == ("ITW", "dividend_mark")
    assert warned["reason"].startswith("BulkUnreadable: companyfacts.zip could not be opened again")
    [stage] = [e for e in logs if e["event"] == "selection_stage" and e["stage"] == "additions"]
    assert (stage["dividend_unknown"], stage["failed"]) == (0, 1)


def test_a_facts_file_that_will_not_open_again_is_tried_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every payer after the first is told the same reason, without the file being tried again.
    opened: list[Path] = []

    def archive(path: Path) -> Any:
        opened.append(path)
        raise FileNotFoundError(f"No such file or directory: '{path}'")

    monkeypatch.setattr(command, "BulkArchive", archive)
    with ExitStack() as stack:
        reread = command._Reread(
            tmp_path / command.FACTS_FILE, tmp_path / command.SUBMISSIONS_FILE, stack
        )
        for cik in (ITW, MANH):
            with pytest.raises(command.BulkUnreadable, match="could not be opened again"):
                reread.latest_quarters(cik)
    assert opened == [tmp_path / command.FACTS_FILE]


# ------------------------------------------------------------------------------ what is due


@pytest.mark.parametrize(
    ("today", "succeeded", "expected"),
    [
        (date(2026, 11, 6), False, "BEFORE_ITS_DAY"),  # the Friday before
        (date(2026, 11, 1), False, "BEFORE_ITS_DAY"),
        (SATURDAY, False, "DUE"),
        (date(2026, 11, 8), False, "DUE"),  # the first retry
        (date(2026, 11, 13), False, "DUE"),  # the sixth, the last
        (date(2026, 11, 14), False, "PAST_ITS_RETRIES"),
        (date(2026, 11, 30), False, "PAST_ITS_RETRIES"),
        (SATURDAY, True, "SUCCEEDED"),
        (date(2026, 11, 9), True, "SUCCEEDED"),
        (date(2026, 8, 1), False, "DUE"),  # a month that begins on a Saturday
        (date(2026, 8, 7), False, "DUE"),
        (date(2026, 8, 8), False, "PAST_ITS_RETRIES"),
    ],
)
def test_a_months_selection_is_due_on_its_day_and_six_days_after(
    today: date, succeeded: bool, expected: str
) -> None:
    assert due(today, weekday=5, succeeded=succeeded) == expected


def test_what_the_tab_says_is_due_is_what_the_command_forms() -> None:
    # The Candidates tab's "next due" and the command decide by one rule (schedule.py).
    from trading_agent.candidates.schedule import next_due

    for offset in range(-10, 30):
        today = SATURDAY + timedelta(days=offset)
        before = kyiv(today, SELECTION_HOUR_KYIV) - timedelta(minutes=1)
        at = next_due(before, weekday=5, succeeded_month=None)
        expected = due(today, weekday=5, succeeded=False) == "DUE"
        assert (at.astimezone(KYIV).date() == today) is expected, today


def test_before_its_day_no_selection_runs_only_the_watch(
    settings: Settings, store: CandidateStore
) -> None:
    with capture_logs() as logs:
        assert run_on(FRIDAY, settings, store)
    assert statuses(store) == []
    [not_due] = [e for e in logs if e["event"] == "selection_not_due"]
    assert (not_due["why"], not_due["day"]) == ("BEFORE_ITS_DAY", "2026-11-07")
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["selection_id"] is None and watched["new"] == 0  # no selection yet


def test_a_failed_selection_is_tried_again_up_to_the_sixth_day_after(
    settings: Settings, store: CandidateStore
) -> None:
    down = sec_routes(**{bulk_facts.FACTS_URL: Recorded(status=404)})
    for day in (SATURDAY, date(2026, 11, 8), date(2026, 11, 13)):
        assert not run_on(day, settings, store, routes=down)
    with capture_logs() as logs:
        assert run_on(date(2026, 11, 14), settings, store, routes=down)
    assert statuses(store) == [("2026-11", "FAILED")] * 3
    [not_due] = [e for e in logs if e["event"] == "selection_not_due"]
    assert not_due["why"] == "PAST_ITS_RETRIES"


def test_a_retry_that_succeeds_ends_the_months_retries(
    settings: Settings, store: CandidateStore
) -> None:
    down = sec_routes(**{bulk_facts.FACTS_URL: Recorded(status=404)})
    assert not run_on(SATURDAY, settings, store, routes=down)
    with capture_logs() as logs:
        assert run_on(date(2026, 11, 9), settings, store)
    [started] = [e for e in logs if e["event"] == "selection_due"]
    assert started["attempt"] == 2
    assert run_on(date(2026, 11, 10), settings, store)
    assert statuses(store) == [("2026-11", "FAILED"), ("2026-11", "OK")]


def test_after_a_success_the_month_is_not_due_again(
    settings: Settings, store: CandidateStore
) -> None:
    assert run_on(SATURDAY, settings, store)
    with capture_logs() as logs:
        assert run_on(date(2026, 11, 8), settings, store)
    assert statuses(store) == [("2026-11", "OK")]
    [not_due] = [e for e in logs if e["event"] == "selection_not_due"]
    assert not_due["why"] == "SUCCEEDED"
    assert any(e["event"] == "selection_watch" for e in logs)


# ------------------------------------------------------------------------- a source failing


def test_a_failed_download_fails_the_selection_keeps_the_last_and_deletes_tmp(
    settings: Settings, store: CandidateStore
) -> None:
    # October's selection succeeds; November's second download is refused (AC-10).
    assert run_on(date(2026, 10, 3), settings, store)
    down = sec_routes(**{bulk_facts.SUBMISSIONS_URL: Recorded(status=404)})
    with capture_logs() as logs:
        assert not run_on(SATURDAY, settings, store, routes=down)
    attempt = store.latest_attempt()
    assert attempt is not None and (attempt.month, attempt.status) == ("2026-11", "FAILED")
    assert attempt.reason == f"the SEC: refused with HTTP 404 ({bulk_facts.SUBMISSIONS_URL})"
    # The one before stays what the tab shows; the first file downloaded is gone with the part.
    latest = store.latest_selection()
    assert latest is not None and latest.month == "2026-10"
    assert tmp_files(settings) == []
    [failed] = [e for e in logs if e["event"] == "selection_failed"]
    assert failed["log_level"] == "error" and failed["funnel"] == {}


def test_a_failed_selection_stores_its_funnel_so_far_and_no_candidate(
    settings: Settings, store: CandidateStore
) -> None:
    # The 10-K of ITW, due for going concern, is not served: the selection fails with the universe
    # known and stage 1's failures counted, going concern left out as not finished.
    down = sec_routes(**{TEN_KS[ITW]: Recorded(status=503)})
    assert not run_on(SATURDAY, settings, store, routes=down)
    attempt = store.latest_attempt()
    assert attempt is not None and attempt.reason is not None
    assert attempt.reason.startswith("the SEC: the latest 10-K of ITW could not be read: ")
    funnel, failures = _stored_funnel(store, attempt.id)
    assert funnel == {"universe": MEMBERS}
    assert {name for name, _, _ in failures} == set(command.checks.STAGE_ONE) - {
        "warning:going_concern"
    }
    assert store.conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 0
    assert store.conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 0


def _stored_funnel(
    store: CandidateStore, selection_id: int
) -> tuple[dict[str, Any], list[tuple[str, int, int]]]:
    columns = ("universe", "healthy", "priced", "reasonable", "shown", "median_pe", "median_pfcf")
    row = store.conn.execute(
        f"SELECT {', '.join(columns)} FROM selections WHERE id = ?", (selection_id,)
    ).fetchone()
    failures = store.conn.execute(
        "SELECT check_name, failed, unknown FROM selection_failures WHERE selection_id = ?",
        (selection_id,),
    ).fetchall()
    return {k: v for k, v in zip(columns, row) if v is not None}, failures


def test_a_bulk_entry_not_as_the_sec_publishes_it_fails_the_selection(
    settings: Settings, store: CandidateStore
) -> None:
    # sad §11 R3: a selection fails whole rather than half-reads a company.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for entry in sorted((FIXTURES / "submissions").glob("CIK*.json")):
            body = b'{"cik": "0000049826"}' if entry.stem.endswith(ITW) else entry.read_bytes()
            archive.writestr(entry.name, body)
    broken = sec_routes(**{bulk_facts.SUBMISSIONS_URL: Recorded(body=buffer.getvalue())})
    assert not run_on(SATURDAY, settings, store, routes=broken)
    attempt = store.latest_attempt()
    assert attempt is not None and attempt.reason is not None
    assert attempt.reason.startswith(f"the SEC's bulk files: the submissions of CIK {ITW}: ")
    assert tmp_files(settings) == []


def test_the_ticker_map_cut_short_fails_the_selection(
    settings: Settings, store: CandidateStore
) -> None:
    cut = (FIXTURES / "company_tickers_exchange-cut.json").read_bytes()
    assert not run_on(
        SATURDAY, settings, store, routes=sec_routes(**{tickers.MAP_URL: Recorded(body=cut)})
    )
    attempt = store.latest_attempt()
    assert attempt is not None and attempt.reason is not None
    assert attempt.reason.startswith("the SEC's ticker map: the map lists ")


def test_a_10k_with_no_text_fails_its_company_alone(
    settings: Settings, store: CandidateStore
) -> None:
    # Unreadable for want of text is the company's unknown (t08), not the SEC failing.
    pdf = sec_routes(
        **{TEN_KS[ITW]: Recorded(body=b"%PDF", headers={"content-type": "application/pdf"})}
    )
    assert run_on(SATURDAY, settings, store, routes=pdf)
    latest = store.latest_selection()
    assert latest is not None and latest.funnel.healthy == 3
    assert ITW not in {c.cik for c in latest.candidates}
    unknown = {f.check_name: f.unknown for f in latest.failures}
    assert unknown["warning:going_concern"] == 1


def test_a_10k_the_sec_says_is_not_there_fails_its_company_alone(
    settings: Settings, store: CandidateStore
) -> None:
    # A 404 is the document's, not the SEC failing: day after day it would fail every retry.
    gone = sec_routes(**{TEN_KS[ITW]: Recorded(status=404)})
    assert run_on(SATURDAY, settings, store, routes=gone)
    latest = store.latest_selection()
    assert latest is not None and latest.funnel.healthy == 3
    assert {f.check_name: f.unknown for f in latest.failures}["warning:going_concern"] == 1


def test_one_companys_figures_a_check_refuses_leave_it_unchecked_and_the_rest_go_on(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read, but refused by a figure's own rule: that company alone, counted, logged.
    real = command.checks.stage_one

    def refusing(member: Any, *args: Any) -> Any:
        if member.cik == ITW:
            raise ValueError(
                "2025-01-01–2025-12-31 and 2025-01-01–2025-09-30 are not the same span"
            )
        return real(member, *args)

    monkeypatch.setattr(command.checks, "stage_one", refusing)
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store)
    latest = store.latest_selection()
    assert latest is not None
    assert (latest.funnel.universe, latest.funnel.healthy) == (MEMBERS, 3)
    assert ITW in {c.cik for c in store.latest_companies()}  # still in the universe
    unchecked = {f.check_name: (f.failed, f.unknown) for f in latest.failures}["unchecked"]
    assert unchecked == (0, 1)
    [line] = [e for e in logs if e["event"] == "company_unchecked"]
    assert (line["issuer_cik"], line["stage"], line["log_level"]) == (ITW, "stage_one", "warning")
    assert line["reason"].startswith("ValueError: ")


def test_a_reading_of_another_address_leaves_its_company_unchecked(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = command.checks.with_going_concern

    def refusing(health: Any, reading: Any) -> Any:
        if health.cik == ITW:
            raise ValueError(f"{ITW}: a reading of another address")
        return real(health, reading)

    monkeypatch.setattr(command.checks, "with_going_concern", refusing)
    assert run_on(SATURDAY, settings, store)
    latest = store.latest_selection()
    assert latest is not None and latest.funnel.healthy == 3
    assert {f.check_name: f.unknown for f in latest.failures}["unchecked"] == 1


@pytest.mark.parametrize(("net_debt", "stored"), [(0.0, 0.0), (-5e8, None)])
def test_no_ratio_to_show_is_net_cash_and_no_net_debt_is_nought(
    settings: Settings,
    store: CandidateStore,
    monkeypatch: pytest.MonkeyPatch,
    net_debt: float,
    stored: float | None,
) -> None:
    # T4 passes on net cash, or on debt equal to cash, whatever the earnings: with none above zero
    # there is no ratio, and debt equal to cash is none at all (the review of PR #112).
    real = command.checks.net_debt

    def no_earnings(years: Any, config: Any) -> Any:
        found = real(years, config)
        return found.model_copy(
            update={"value": None, "parts": {**found.parts, "net_debt": net_debt}}
        )

    monkeypatch.setattr(command.checks, "net_debt", no_earnings)
    assert run_on(SATURDAY, settings, store)
    latest = store.latest_selection()
    assert latest is not None
    [itw] = latest.candidates
    assert itw.net_debt_to_ebitda == stored


def test_a_10k_the_submissions_name_no_document_for_fails_its_company_alone(
    settings: Settings, store: CandidateStore
) -> None:
    # Its link is the filing's folder, which is no document to read: unknown, as no text is.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for entry in sorted((FIXTURES / "submissions").glob("CIK*.json")):
            document = json.loads(entry.read_bytes())
            if entry.stem.endswith(ITW):
                recent = document["filings"]["recent"]
                recent["primaryDocument"] = [
                    "" if form == "10-K" else name
                    for form, name in zip(recent["form"], recent["primaryDocument"])
                ]
            archive.writestr(entry.name, json.dumps(document))
    routes = sec_routes(**{bulk_facts.SUBMISSIONS_URL: Recorded(body=buffer.getvalue())})
    assert run_on(SATURDAY, settings, store, routes=routes)
    latest = store.latest_selection()
    assert latest is not None and latest.funnel.healthy == 3
    assert {f.check_name: f.unknown for f in latest.failures}["warning:going_concern"] == 1


def test_fewer_than_half_priced_fails_stage_two_and_keeps_the_funnel(
    settings: Settings, store: CandidateStore
) -> None:
    # The broker refuses every stock and the free source knows none: 0 of 4 priced (AC-10).
    with capture_logs() as logs:
        assert not run_on(SATURDAY, settings, store, broker=FakeBroker())
    attempt = store.latest_attempt()
    assert attempt is not None and attempt.status == "FAILED"
    assert attempt.reason == "0 of 4 healthy companies priced, fewer than half"
    funnel, failures = _stored_funnel(store, attempt.id)
    assert funnel == {"universe": MEMBERS, "healthy": 4, "priced": 0}
    assert {name for name, _, _ in failures} == set(command.checks.STAGE_ONE)
    assert store.latest_selection() is None
    [failed] = [e for e in logs if e["event"] == "selection_failed"]
    assert failed["funnel"] == {"universe": MEMBERS, "healthy": 4, "priced": 0}


def test_a_broker_that_cannot_be_reached_leaves_the_free_source_to_price(
    settings: Settings, store: CandidateStore
) -> None:
    broker = FakeBroker(fail_on_enter=BrokerUnreachable("connection refused"))
    free = FakeFree({t: traded(t) for t in ("ITW", "FAST", "MANH")})
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, broker=broker, free=free)
    latest = store.latest_selection()
    assert latest is not None and [c.price_source for c in latest.candidates] == ["TIINGO"]
    assert sorted(free.asked) == ["FAST", "ITW", "MANH"]
    [two] = [e for e in logs if e.get("stage") == "stage_two"]
    assert two["broker_off"] == "BrokerUnreachable: connection refused"


def test_a_broker_switched_off_is_not_entered(settings: Settings, store: CandidateStore) -> None:
    off = settings.model_copy(
        update={
            "sources": settings.sources.model_copy(
                update={"broker": SourceSwitch(enabled=False, reason="maintenance")}
            )
        }
    )
    broker = FakeBroker(every_ticker())
    free = FakeFree({t: traded(t) for t in ("ITW", "FAST", "MANH")})
    assert run_on(SATURDAY, off, store, broker=broker, free=free)
    assert broker.entered == 0


def test_the_free_source_is_asked_for_at_most_its_cap(
    settings: Settings, store: CandidateStore
) -> None:
    # A broker that refuses every stock, as one that lost its market data permissions would: the
    # free source is asked for two companies, the third is "free cap", and 2 of 4 is enough.
    free = FakeFree({t: traded(t) for t in ("ITW", "FAST", "MANH")})
    capped = with_candidates(settings, max_free_symbols=2)
    with capture_logs() as logs:
        assert run_on(SATURDAY, capped, store, broker=FakeBroker(), free=free)
    assert len(free.asked) == 2
    [priced] = [e for e in logs if e["event"] == "selection_priced"]
    assert priced["not_priced"] == {"NO_SHARES": 1, "FREE_CAP": 1}
    latest = store.latest_selection()
    assert latest is not None and latest.funnel.priced == 2


def test_the_free_source_not_to_be_had_says_why(settings: Settings, store: CandidateStore) -> None:
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, free="no TIINGO_API_KEY in the secrets")
    [two] = [e for e in logs if e.get("stage") == "stage_two"]
    assert two["free_off"] == "no TIINGO_API_KEY in the secrets"


# ----------------------------------------------------------------------- a stop, a crash


def test_a_stop_by_systemd_is_recorded_and_logged_not_left_running(
    settings: Settings, store: CandidateStore
) -> None:
    # `systemctl stop` or the unit's two hours send SIGTERM, which shutdown turns into SystemExit.
    broker = FakeBroker(every_ticker(), fail_on_health=SystemExit(128 + signal.SIGTERM))
    with capture_logs() as logs, pytest.raises(SystemExit):
        run_on(SATURDAY, settings, store, broker=broker)
    attempt = store.latest_attempt()
    assert attempt is not None and attempt.status == "FAILED"
    assert attempt.reason == "stopped before it finished (SystemExit)"
    [stopped] = [e for e in logs if e["event"] == "selection_stopped"]
    assert stopped["signal"] == "SystemExit" and stopped["log_level"] == "warning"
    assert not any(e["event"] == "selection_failed" for e in logs)
    assert tmp_files(settings) == []


def test_an_unexpected_error_is_recorded_as_failed_and_raised(
    settings: Settings, store: CandidateStore
) -> None:
    broker = FakeBroker(every_ticker(), fail_on_health=RuntimeError("a fault of the code"))
    began: list[int] = []
    with capture_logs() as logs, pytest.raises(RuntimeError):
        run_on(SATURDAY, settings, store, broker=broker, began=began)
    attempt = store.latest_attempt()
    assert attempt is not None and attempt.status == "FAILED"
    # The run's last step knows the crash was inside this try, told by its key (Iter 7 t13).
    assert began == [attempt.id]
    assert attempt.reason == "an unexpected error: RuntimeError: a fault of the code"
    assert [e["log_level"] for e in logs if e["event"] == "selection_failed"] == ["error"]


def test_the_files_a_killed_run_left_are_deleted_at_the_next_start(
    settings: Settings, store: CandidateStore
) -> None:
    tmp = command.tmp_dir(settings)
    (tmp / "kept").mkdir(parents=True)
    (tmp / "companyfacts.zip.partial").write_bytes(b"cut short")
    with capture_logs() as logs:
        assert run_on(FRIDAY, settings, store)
    [not_due] = [e for e in logs if e["event"] == "selection_not_due"]
    assert not_due["cleared"] == 1
    assert tmp_files(settings) == ["kept"]  # a directory is not the selection's


# ------------------------------------------------------------------------------- the watch


def submissions_of(cik: str, filings: Sequence[tuple[str, str, str]]) -> Recorded:
    """A company's current filings, as data.sec.gov serves them: (form, filed, items) each."""
    n = len(filings)
    recent = {
        "accessionNumber": [f"{int(cik):010d}-26-{900 + i:06d}" for i in range(n)],
        "form": [form for form, _, _ in filings],
        "filingDate": [filed for _, filed, _ in filings],
        "reportDate": [""] * n,
        "items": [items for _, _, items in filings],
        "primaryDocument": [f"doc{i}.htm" for i in range(n)],
    }
    document = {
        "cik": cik,
        "entityType": "operating",
        "sic": "3571",
        "sicDescription": "Electronic Computers",
        "name": "Test Co",
        "tickers": ["T"],
        "exchanges": ["NYSE"],
        "fiscalYearEnd": "1231",
        "filings": {"recent": recent, "files": []},
    }
    return Recorded(
        body=json.dumps(document).encode(), headers={"content-type": "application/json"}
    )


def _a_selection_made_on(store: CandidateStore, settings: Settings, day: date) -> int:
    from tests.candidates_data import write_selection

    selection_id = write_selection(settings.paths.candidates_db, (1, 2))
    store.conn.execute(
        "UPDATE selections SET started_at = ? WHERE id = ?",
        (kyiv(day).isoformat(), selection_id),
    )
    store.conn.commit()
    return selection_id


def watch_routes() -> dict[str, Recorded | Sequence[Recorded]]:
    first = submissions_of(
        "0000000001",
        [
            ("8-K", "2026-11-10", "4.02,9.01"),  # a restatement after the selection
            ("NT 10-Q", "2026-11-11", ""),  # a notice of late filing
            ("8-K", "2026-11-06", "4.01"),  # the day before it: not in the bulk file it read
            ("8-K", "2026-11-05", "4.01"),  # earlier: the bulk file had it, and the company passed
            ("8-K", "2026-11-09", "2.02,9.01"),  # results: no sign
        ],
    )
    second = submissions_of("0000000002", [("10-Q", "2026-11-09", "")])
    return {
        command.SUBMISSIONS_API.format(cik="0000000001"): first,
        command.SUBMISSIONS_API.format(cik="0000000002"): second,
    }


def test_the_watch_records_a_new_warning_sign_once(
    settings: Settings, store: CandidateStore
) -> None:
    selection_id = _a_selection_made_on(store, settings, SATURDAY)
    routes = watch_routes()
    with capture_logs() as logs:
        assert run_on(date(2026, 11, 12), settings, store, routes=routes)
    latest = store.latest_selection()
    assert latest is not None and latest.id == selection_id
    found = [(f.cik, f.kind, f.what, f.filed.isoformat()) for f in latest.findings]
    assert found == [
        ("0000000001", "WARNING", "a restatement: 8-K item 4.02", "2026-11-10"),
        ("0000000001", "WARNING", "an auditor change: 8-K item 4.01", "2026-11-06"),
        ("0000000001", "WARNING", "a notice of late filing: NT 10-Q", "2026-11-11"),
    ]
    assert all(
        f.filing_url.startswith("https://www.sec.gov/Archives/edgar/data/1/")
        for f in latest.findings
    )
    signs = [e for e in logs if e["event"] == "candidate_warning_sign"]
    assert len(signs) == 3 and {e["log_level"] for e in signs} == {"warning"}
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert (watched["read"], watched["unread"], watched["new"]) == (2, 0, 3)
    assert watched["since"] == "2026-11-06"
    # The next day finds the same filings: nothing more is recorded.
    with capture_logs() as again:
        assert run_on(date(2026, 11, 13), settings, store, routes=routes)
    latest = store.latest_selection()
    assert latest is not None and len(latest.findings) == 3
    assert not [e for e in again if e["event"] == "candidate_warning_sign"]


def test_the_watch_asks_the_sec_as_the_sec_asks_to_be_asked(
    settings: Settings, store: CandidateStore
) -> None:
    # data.sec.gov is the SEC's: paced and declared as every request to it is (Iter 4 sad.md §8).
    _a_selection_made_on(store, settings, SATURDAY)
    replay = Replay(watch_routes())
    clock = FakeClock()
    fetcher = Fetcher(settings, replay=replay, clock=clock, sleep=clock.sleep)
    command.watch(
        store, fetcher=fetcher, config=settings.candidates, now=lambda: kyiv(date(2026, 11, 12))
    )
    assert [r.url for r in replay.seen] == [
        "https://data.sec.gov/submissions/CIK0000000001.json",
        "https://data.sec.gov/submissions/CIK0000000002.json",
    ]
    assert all(settings.sec.contact_email in r.headers["user-agent"] for r in replay.seen)
    assert fetcher.sent()["sec"] == 2


def test_a_candidate_the_sec_does_not_answer_for_is_counted_and_left(
    settings: Settings, store: CandidateStore
) -> None:
    _a_selection_made_on(store, settings, SATURDAY)
    routes = watch_routes()
    routes[command.SUBMISSIONS_API.format(cik="0000000002")] = Recorded(status=404)
    with capture_logs() as logs:
        assert run_on(date(2026, 11, 12), settings, store, routes=routes)
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert (watched["read"], watched["unread"], watched["new"]) == (1, 1, 3)
    assert watched["unread_why"]["T2"].startswith("Refused: ")


def test_the_watch_reads_the_latest_successful_selection_not_a_failed_one(
    settings: Settings, store: CandidateStore
) -> None:
    selection_id = _a_selection_made_on(store, settings, SATURDAY)
    failed = store.start_selection("2026-12", settings.candidates)
    store.fail_selection(failed, "the SEC: refused with HTTP 503")
    command.watch(
        store,
        fetcher=fetcher_for(settings, watch_routes()),
        config=settings.candidates,
        now=lambda: kyiv(date(2026, 12, 9)),
    )
    latest = store.latest_selection()
    assert latest is not None and latest.id == selection_id and len(latest.findings) == 3


# ---------------------------------------------------------------------------- the command


@pytest.mark.parametrize(
    ("outcome", "code"),
    [(True, command.EXIT_OK), (False, command.EXIT_FAILED)],
    ids=["done-or-watched", "selection-failed"],
)
def test_main_exits_by_what_the_day_did(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, outcome: bool, code: int
) -> None:
    names: list[str] = []
    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "setup_logging", lambda _d, _l, process: names.append(process))
    monkeypatch.setattr(command, "run", lambda *a, **k: outcome)
    assert command.main([]) == code
    assert names == ["select"]  # its own log file (Iter 6 t06)
    assert settings.paths.candidates_db.exists()  # migrated by the selection, its only writer
    assert not settings.paths.state_db.exists()


def test_now_forms_the_months_selection_on_a_day_that_is_not_due(
    settings: Settings, store: CandidateStore
) -> None:
    # A run by hand (t16, t17): 25 October is past October's retries, and the selection is formed.
    day = date(2026, 10, 25)
    with capture_logs() as logs:
        assert command.run(
            settings,
            store,
            fetcher=fetcher_for(settings, sec_routes()),
            sources=sources(FakeBroker(every_ticker())),
            now=lambda: kyiv(day),
            at_once=True,
        )
    assert statuses(store) == [("2026-10", "OK")]
    [started] = [e for e in logs if e["event"] == "selection_due"]
    assert started["at_once"] is True


def test_main_passes_now_and_refuses_what_it_does_not_take(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []
    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "setup_logging", lambda *a: None)
    monkeypatch.setattr(command, "run", lambda *a, **k: asked.append(k["at_once"]) or True)
    assert command.main(["--now"]) == command.EXIT_OK
    assert command.main([]) == command.EXIT_OK
    assert asked == [True, False]
    with pytest.raises(SystemExit) as refused:
        command.main(["--force"])
    assert refused.value.code == 2  # argparse's usage error, before anything is opened
    assert asked == [True, False]


def test_main_exits_3_on_an_unexpected_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("a fault of the code")

    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "setup_logging", lambda *a: None)
    monkeypatch.setattr(command, "run", broken)
    with capture_logs() as logs:
        assert command.main([]) == command.EXIT_FATAL
    # Then the last step, which with notifications off only says so (Iter 7 t13, AC-19).
    assert [(e["event"], e["log_level"]) for e in logs] == [
        ("fatal", "critical"),
        ("notifications_off", "info"),
    ]


def test_main_exits_3_when_the_settings_do_not_load(monkeypatch: pytest.MonkeyPatch) -> None:
    # Uncaught, Python would exit 1 — which the unit and the runbook read as a failed selection.
    def refused() -> Settings:
        raise ConfigError("ibkr_selection_client_id must differ from ibkr_client_id")

    monkeypatch.setattr(command, "load_settings", refused)
    with capture_logs() as logs:
        assert command.main([]) == command.EXIT_FATAL
    assert [e["event"] for e in logs] == ["fatal"]


def test_main_lets_a_stop_through_as_its_signals_exit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped(*args: object, **kwargs: object) -> bool:
        raise SystemExit(143)

    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "setup_logging", lambda *a: None)
    monkeypatch.setattr(command, "run", stopped)
    with pytest.raises(SystemExit) as exc:
        command.main([])
    assert exc.value.code == 143


def test_the_real_sources_connect_as_the_selections_own_client(settings: Settings) -> None:
    real = command.real_sources(settings, Fetcher(settings))
    broker = real.broker()
    assert isinstance(broker, command.IbkrConnector)
    assert broker._client_id == settings.secrets.selection_client_id == 44


def test_the_free_source_is_not_asked_without_its_key_or_its_file(settings: Settings) -> None:
    fetcher = Fetcher(settings)
    now = lambda: kyiv(SATURDAY)  # noqa: E731
    with command.free_prices(settings, fetcher, now) as free:
        assert free == "no TIINGO_API_KEY in the secrets"
    from pydantic import SecretStr

    keyed = settings.model_copy(
        update={
            "secrets": settings.secrets.model_copy(update={"tiingo_api_key": SecretStr("k" * 40)})
        }
    )
    with command.free_prices(keyed, fetcher, now) as free:
        assert free == "no disclosures.db yet: nothing has been collected"
    off = keyed.model_copy(
        update={
            "sources": keyed.sources.model_copy(
                update={"prices": SourceSwitch(enabled=False, reason="the owner's")}
            )
        }
    )
    with command.free_prices(off, fetcher, now) as free:
        assert free == "switched off: the owner's"
    from trading_agent.state.migrations import apply_disclosures_migrations

    apply_disclosures_migrations(keyed.paths.disclosures_db)
    with command.free_prices(keyed, fetcher, now) as free:
        assert isinstance(free, command._Patient)


def test_a_disclosures_db_the_collection_holds_leaves_the_free_source_out(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from pydantic import SecretStr

    from trading_agent.state import migrations
    from trading_agent.state.migrations import apply_disclosures_migrations

    keyed = settings.model_copy(
        update={
            "secrets": settings.secrets.model_copy(update={"tiingo_api_key": SecretStr("k" * 40)})
        }
    )
    apply_disclosures_migrations(keyed.paths.disclosures_db)
    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.1)
    writer = sqlite3.connect(keyed.paths.disclosures_db)
    writer.execute("BEGIN EXCLUSIVE")  # the collection, mid-transaction
    try:
        with command.free_prices(keyed, Fetcher(keyed), lambda: kyiv(SATURDAY)) as free:
            assert free == "disclosures.db held busy past the wait: database is locked"
    finally:
        writer.rollback()
        writer.close()


def test_a_busy_disclosures_db_pauses_the_free_source(settings: Settings) -> None:
    import sqlite3

    def refusal(message: str, name: str) -> sqlite3.OperationalError:
        exc = sqlite3.OperationalError(message)
        exc.sqlite_errorname = name  # as SQLite's own carry it
        return exc

    class Busy:
        def traded(self, *args: object) -> Traded:
            raise refusal("database is locked", "SQLITE_BUSY")

    patient = command._Patient(Busy(), "disclosures.db")  # type: ignore[arg-type]
    with pytest.raises(command.PricingPaused, match="held busy"):
        patient.traded("0000000001", "T", FRIDAY, FRIDAY)

    class Broken:
        def traded(self, *args: object) -> Traded:
            raise refusal("no such table: price_symbol_months", "SQLITE_ERROR")

    with pytest.raises(sqlite3.OperationalError):
        command._Patient(Broken(), "disclosures.db").traded(  # type: ignore[arg-type]
            "0000000001", "T", FRIDAY, FRIDAY
        )


def test_the_selection_never_imports_the_position_state_or_the_dashboard() -> None:
    tree = ast.parse((ROOT / "src" / "trading_agent" / "selection.py").read_text())
    found = {
        ("." * n.level) + (n.module or "") for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
    }
    assert not {".state.store", ".main", ".publish", ".sheets", ".dashboard"} & found


# ---------------------------------------------------------------------------- the units (t15)


def _unit(name: str) -> dict[str, list[str]]:
    lines: dict[str, list[str]] = {}
    for line in (UNITS / name).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith(("#", "[")):
            key, _, value = line.partition("=")
            lines.setdefault(key, []).append(value)
    return lines


def test_the_timer_starts_the_command_at_the_hour_the_code_shows_as_due() -> None:
    [calendar] = _unit("trading-select.timer")["OnCalendar"]
    match = re.fullmatch(r"\*-\*-\* (\d\d):(\d\d):00 Europe/Berlin", calendar)
    assert match, calendar
    hour, minute = int(match.group(1)), int(match.group(2))
    berlin = ZoneInfo("Europe/Berlin")
    # Every day of two years, the weeks the clocks change among them: 10:00 Kyiv each time.
    for offset in range(730):
        day = date(2026, 1, 1) + timedelta(days=offset)
        at = datetime.combine(day, time(hour, minute), tzinfo=berlin).astimezone(KYIV)
        assert (at.hour, at.minute, at.date()) == (SELECTION_HOUR_KYIV, 0, day), day
    assert _unit("trading-select.timer")["Persistent"] == ["true"]


def test_the_service_runs_the_module_within_its_limits() -> None:
    unit = _unit("trading-select.service")
    assert unit["Type"] == ["oneshot"]
    assert unit["User"] == unit["Group"] == ["tagent"]
    assert unit["ExecStart"] == [
        "/opt/trading-agent/app/.venv/bin/python -m trading_agent.selection"
    ]
    assert unit["TimeoutStartSec"] == ["2h"]  # PRD N2
    assert unit["MemoryMax"] == ["768M"] and unit["MemorySwapMax"] == ["512M"]  # sad §7


def test_the_service_has_the_collections_walls() -> None:
    walls = (
        "NoNewPrivileges",
        "ProtectSystem",
        "ProtectHome",
        "PrivateTmp",
        "ReadWritePaths",
        "InaccessiblePaths",
    )
    select, collect = _unit("trading-select.service"), _unit("trading-collect.service")
    assert {k: select[k] for k in walls} == {k: collect[k] for k in walls}
    assert select["ReadWritePaths"] == ["/opt/trading-agent/data"]
    assert "-/opt/trading-agent/keys" in select["InaccessiblePaths"][0].split()


def test_tmp_is_inside_the_one_directory_the_unit_may_write(settings: Settings) -> None:
    assert command.tmp_dir(settings) == settings.paths.candidates_db.parent / "tmp"


# ------------------------------------------------------------- the conclusions (drop 2, t10)
AV = "https://www.alphavantage.co/query?function=EARNINGS&symbol={}&apikey=***"
LIMIT_NOTE = {
    "Information": "Thank you for using Alpha Vantage! Our standard API rate limit is 25 requests "
    "per day. Please subscribe to any of the premium plans."
}


def keyed(settings: Settings) -> Settings:
    """Settings with the estimate's source on, as the host's are."""
    from pydantic import SecretStr

    secrets = settings.secrets.model_copy(update={"alphavantage_api_key": SecretStr("AVKEY")})
    sources = settings.sources.model_copy(update={"earnings": SourceSwitch()})
    return settings.model_copy(update={"secrets": secrets, "sources": sources})


def earnings(*quarters: tuple[str, str, str, str]) -> Recorded:
    """An EARNINGS answer: (fiscal end, reported day, reported EPS, estimated EPS) each."""
    rows = [
        {"fiscalDateEnding": end, "reportedDate": day, "reportedEPS": eps, "estimatedEPS": est}
        for end, day, eps, est in quarters
    ]
    body = {"symbol": "T", "annualEarnings": [], "quarterlyEarnings": rows}
    return Recorded(body=json.dumps(body).encode(), headers={"content-type": "application/json"})


# Both candidates' latest report is the 10-Q for the quarter to 30 June 2026.
ITW_Q2 = earnings(
    ("2026-06-30", "2026-07-28", "2.68", "2.60"), ("2026-03-31", "2026-04-30", "2.4", "2.5")
)
MANH_Q2 = earnings(("2026-06-30", "2026-07-28", "1.10", "1.12"))
JUNE = date(2026, 6, 30)


def answered(**answers: Recorded) -> dict[str, Recorded | Sequence[Recorded]]:
    return sec_routes(**{AV.format(ticker): answer for ticker, answer in answers.items()})


def stage_of(logs: Sequence[Mapping[str, Any]], name: str) -> Mapping[str, Any]:
    [stage] = [e for e in logs if e["event"] == "selection_stage" and e["stage"] == name]
    return stage


def test_each_candidates_latest_report_is_concluded_on_selection_day(
    settings: Settings, store: CandidateStore
) -> None:
    # AC-07: no row waits for its next report. Worked out as AC-06 by hand from the 10-Q's figures:
    # ITW revenue 4,301M against 4,053M (+6.1%), margin 26.7% against 26.4% (+0.3 points), EPS 2.68
    # against 2.60 (+3.1%) — 2 of 3; Manhattan Associates revenue +9.3%, margin 22.2% against
    # 27.1%, EPS 1.10 against 1.12 (−1.8%, within 2%) — 1 of 3.
    with capture_logs() as logs:
        assert run_on(
            SATURDAY,
            keyed(settings),
            store,
            broker=both_shown(),
            routes=answered(ITW=ITW_Q2, MANH=MANH_Q2),
        )
    found = store.latest_conclusions([ITW, MANH])
    itw, manh = found[ITW], found[MANH]
    assert (itw.quarter, itw.form, itw.accession, itw.filed) == (
        "Q2 FY2026", "10-Q", "0000049826-26-000049", date(2026, 8, 6),
    )  # fmt: skip
    assert (itw.announced, itw.announced_from) == (date(2026, 7, 28), "8-K")
    assert (itw.revenue_state, itw.margin_state, itw.eps_state, itw.improved) == (
        "IMPROVED", "UNCHANGED", "IMPROVED", 2,
    )  # fmt: skip
    assert (itw.eps_reported, itw.eps_estimate) == (2.68, 2.60)
    assert (manh.revenue_state, manh.margin_state, manh.eps_state, manh.improved) == (
        "IMPROVED", "WORSE", "UNCHANGED", 1,
    )  # fmt: skip
    # Shown with the selection, not news: no day summary names them (AC-10).
    assert all(c.news is False and c.change == "NEW" for c in (itw, manh))
    assert itw.shown_at == kyiv(SATURDAY)
    # Each request recorded, the quarters kept for the next run (N3).
    assert store.requests_since(kyiv(SATURDAY) - timedelta(days=1)) == 2
    assert [e.fiscal_end for e in store.estimates("ITW")] == [JUNE, date(2026, 3, 31)]
    stage = stage_of(logs, "conclusions")
    assert {k: stage[k] for k in ("worked_out", "kept", "requests", "requests_left")} == {
        "worked_out": 2, "kept": 0, "requests": 2, "requests_left": 20,
    }  # fmt: skip


def test_a_kept_estimate_is_not_asked_again_and_a_concluded_quarter_is_the_watchs(
    settings: Settings, store: CandidateStore
) -> None:
    from trading_agent.state.candidate_store import Estimate

    earlier = kyiv(SATURDAY) - timedelta(days=3)
    store.record_estimate_request(
        "ITW",
        "ANSWERED",
        earlier,
        [Estimate(fiscal_end=JUNE, reported_on=None, reported_eps=2.68, estimated_eps=2.60)],
    )
    routes = answered(ITW=ITW_Q2, MANH=MANH_Q2)
    with capture_logs() as logs:
        assert run_on(SATURDAY, keyed(settings), store, broker=both_shown(), routes=routes)
    # ITW's quarter was kept with its result: only Manhattan Associates was asked.
    assert store.requests_since(earlier - timedelta(seconds=1)) == 2
    assert stage_of(logs, "conclusions")["requests"] == 1
    assert store.latest_conclusions([ITW])[ITW].eps_state == "IMPROVED"
    # The month's selection made again by hand: both quarters are concluded already, left as stored.
    with capture_logs() as logs:
        assert command.select(
            keyed(settings),
            store,
            fetcher=fetcher_for(keyed(settings), routes),
            sources=sources(both_shown()),
            now=lambda: kyiv(SATURDAY, 12),
        )
    stage = stage_of(logs, "conclusions")
    assert (stage["worked_out"], stage["kept"], stage["requests"]) == (0, 2, 0)
    assert store.latest_conclusions([ITW])[ITW].shown_at == kyiv(SATURDAY)


def test_the_requests_stop_at_the_days_count_and_the_rest_wait(
    settings: Settings, store: CandidateStore
) -> None:
    # 21 asked since midnight Kyiv — by a run by hand: one left of the 22. Those of the evening
    # before are yesterday's, and count no more (t10's review: a day, not 24 hours).
    store.record_estimate_request("OTHER", "ANSWERED", kyiv(FRIDAY, 23), sent=5)
    for minutes in range(1, 22):
        moment = kyiv(SATURDAY) - timedelta(minutes=minutes)
        store.record_estimate_request("OTHER", "ANSWERED", moment)
    with capture_logs() as logs:
        assert run_on(
            SATURDAY,
            keyed(settings),
            store,
            broker=both_shown(),
            routes=answered(ITW=ITW_Q2, MANH=MANH_Q2),
        )
    stage = stage_of(logs, "conclusions")
    assert (stage["requests"], stage["requests_left"], stage["eps_pending"]) == (1, 0, 1)
    states = {c.ticker: c for c in store.latest_conclusions([ITW, MANH]).values()}
    waiting = [c for c in states.values() if c.eps_state == "PENDING"]
    [pending] = waiting
    # Not asked: pending from now, no day missed (AC-11).
    assert (pending.eps_pending_since, pending.eps_misses) == (kyiv(SATURDAY), 0)


def test_a_source_that_does_not_answer_is_asked_no_more_and_every_attempt_counts(
    settings: Settings, store: CandidateStore
) -> None:
    # Alpha Vantage down on selection day: the first ask's five attempts are each counted (N3), and
    # no other candidate is asked — the selection does not spend its two hours on retries.
    down = Recorded(body=b"", fails="network")
    with capture_logs() as logs:
        assert run_on(
            SATURDAY,
            keyed(settings),
            store,
            broker=both_shown(),
            routes=answered(ITW=down, MANH=down),
        )
    stage = stage_of(logs, "conclusions")
    assert (stage["requests"], stage["requests_left"]) == (5, 17)
    assert stage["source_stopped"].startswith("FAILED: ")
    assert store.requests_since(kyiv(SATURDAY) - timedelta(days=1)) == 5
    concluded = store.latest_conclusions([ITW, MANH]).values()
    assert [(c.eps_state, c.eps_misses) for c in concluded] == [("PENDING", 0)] * 2


def test_a_limit_note_stops_the_asking(settings: Settings, store: CandidateStore) -> None:
    note = Recorded(body=json.dumps(LIMIT_NOTE).encode())
    with capture_logs() as logs:
        assert run_on(
            SATURDAY,
            keyed(settings),
            store,
            broker=both_shown(),
            routes=answered(ITW=note, MANH=note),
        )
    assert stage_of(logs, "conclusions")["requests"] == 1
    concluded = store.latest_conclusions([ITW, MANH]).values()
    # A limit note is never "no estimate" (AC-11): both wait, neither with a day missed.
    assert [(c.eps_state, c.eps_misses) for c in concluded] == [("PENDING", 0)] * 2


def test_no_quarters_is_no_estimate_and_an_answer_without_the_results_is_a_day_missed(
    settings: Settings, store: CandidateStore
) -> None:
    unknown = Recorded(body=b"{}")  # a ticker the source knows no quarters for
    older = earnings(("2026-03-31", "2026-04-21", "0.95", "0.90"))
    assert run_on(
        SATURDAY,
        keyed(settings),
        store,
        broker=both_shown(),
        routes=answered(ITW=unknown, MANH=older),
    )
    found = store.latest_conclusions([ITW, MANH])
    assert (found[ITW].eps_state, found[ITW].eps_pending_since) == ("NO_ESTIMATE", None)
    assert (found[MANH].eps_state, found[MANH].eps_misses) == ("PENDING", 1)
    # Without an 8-K the source's day would be named; here the 10-Q's results 8-K is.
    assert found[MANH].announced_from == "8-K"


def test_without_its_key_the_source_is_not_asked_and_every_estimate_waits(
    settings: Settings, store: CandidateStore
) -> None:
    # The settings as tests have them: no key, the source switched off. Nothing leaves the host, so
    # nothing is counted against the day's 22; it is tried once and then left alone.
    with capture_logs() as logs:
        assert run_on(SATURDAY, settings, store, broker=both_shown())
    stage = stage_of(logs, "conclusions")
    assert (stage["requests"], stage["requests_left"]) == (0, 22)
    assert stage["source_stopped"].startswith("REFUSED: ")
    assert store.requests_since(kyiv(SATURDAY) - timedelta(days=1)) == 0
    concluded = store.latest_conclusions([ITW, MANH]).values()
    assert sorted(c.eps_state for c in concluded) == ["PENDING", "PENDING"]
    # The two facts from the filings stand without it.
    assert {c.revenue_state for c in concluded} == {"IMPROVED"}


def test_a_conclusion_the_store_refuses_is_its_companys_alone(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A quarter stored with other states — read again as if new — moves with nothing to move it:
    # refused, logged, and the selection and Manhattan Associates' conclusion stand (N5).
    routes = answered(ITW=ITW_Q2, MANH=MANH_Q2)
    assert run_on(SATURDAY, keyed(settings), store, broker=both_shown(), routes=routes)
    itw = store.latest_conclusions([ITW])[ITW]
    store.conn.execute(
        "UPDATE report_conclusions SET revenue_state = 'WORSE', improved = 1 WHERE cik = ?", (ITW,)
    )
    store.conn.execute("DELETE FROM report_conclusions WHERE cik = ?", (MANH,))
    store.conn.commit()
    monkeypatch.setattr(store, "conclusion", lambda cik, period_end: None)
    with capture_logs() as logs:
        assert command.select(
            keyed(settings),
            store,
            fetcher=fetcher_for(keyed(settings), answered(ITW=ITW_Q2, MANH=MANH_Q2)),
            sources=sources(both_shown()),
            now=lambda: kyiv(SATURDAY, 12),
        )
    [refused] = [e for e in logs if e["event"] == "conclusion_refused"]
    assert refused["ticker"] == "ITW" and "nothing pending" in refused["reason"]
    assert store.latest_conclusions([ITW])[ITW].revenue_state == "WORSE"  # as it was
    assert store.latest_conclusions([MANH])[MANH].shown_at == kyiv(SATURDAY, 12)
    assert itw.revenue_state == "IMPROVED"
    latest = store.latest_selection()
    assert latest is not None and latest.started_at > itw.shown_at


@pytest.mark.parametrize("missing", ["no report", "figures", "filings"])
def test_a_candidate_whose_report_cannot_be_read_yet_waits(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    # Manhattan Associates' filings list no report and its facts frame none; or its latest 10-Q is
    # filed but the facts hold none of its figures yet (AC-12); or ITW's filings list is gone when
    # read again (N5). The other candidate's conclusion stands each time.
    quarters = command.fig.latest_report_quarters
    one_report = command.fig.report_quarters
    latest_filed = command.report.latest_filed
    filings = command.bulk_facts.submissions
    reads: list[str] = []

    def latest_quarters(entry: Any) -> Any:
        return None if missing != "filings" and entry.cik == MANH else quarters(entry)

    def report_quarters(entry: Any, accession: str) -> Any:
        return None if entry.cik == MANH else one_report(entry, accession)

    def newest(found: Any) -> Any:
        return None if missing == "no report" and found.cik == MANH else latest_filed(found)

    def submissions(archive: Any, cik: str) -> Any:
        reads.append(cik)
        if missing == "filings" and cik == ITW and reads.count(ITW) > 1:
            return None
        return filings(archive, cik)

    monkeypatch.setattr(command.fig, "latest_report_quarters", latest_quarters)
    monkeypatch.setattr(command.fig, "report_quarters", report_quarters)
    monkeypatch.setattr(command.report, "latest_filed", newest)
    monkeypatch.setattr(command.bulk_facts, "submissions", submissions)
    with capture_logs() as logs:
        assert run_on(
            SATURDAY,
            keyed(settings),
            store,
            broker=both_shown(),
            routes=answered(ITW=ITW_Q2, MANH=MANH_Q2),
        )
    stage = stage_of(logs, "conclusions")
    found = store.latest_conclusions([ITW, MANH])
    if missing == "no report":
        assert (stage["worked_out"], stage["unframed"]) == (1, 1)
        assert set(found) == {ITW}
    elif missing == "figures":
        # "Report filed, figures not readable yet": its quarter from the filing, the facts pending
        # from now with today's read missed, EPS as the source gives it.
        manh = found[MANH]
        assert (manh.quarter, manh.period_end, manh.days) == ("Q2 FY2026", JUNE, None)
        assert (manh.revenue_state, manh.margin_state) == ("PENDING", "PENDING")
        assert (manh.facts_pending_since, manh.facts_misses) == (kyiv(SATURDAY), 1)
        assert manh.eps_state == "UNCHANGED"
    else:
        [failed] = [e for e in logs if e["event"] == "candidate_addition_failed"]
        assert (failed["ticker"], failed["addition"]) == ("ITW", "conclusion")
        assert "no submissions for CIK" in failed["reason"]
        assert set(found) == {MANH}
        # Read before the source is asked: no request spent on a conclusion that cannot be.
        assert stage["requests"] == 1


def test_a_later_report_the_facts_hold_is_the_one_concluded(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The facts' twelve months end with the March quarter — the June 10-Q not counted in them yet —
    # but the filings list the June 10-Q, whose figures the facts do hold: June is concluded (AC-07).
    quarters = command.fig.latest_report_quarters

    def older(entry: Any) -> Any:
        latest = quarters(entry)
        march = latest.model_copy(
            update={"quarter": latest.quarter.model_copy(update={"end": date(2026, 3, 31)})}
        )
        return march if entry.cik == ITW else latest

    monkeypatch.setattr(command.fig, "latest_report_quarters", older)
    assert run_on(
        SATURDAY,
        keyed(settings),
        store,
        broker=both_shown(),
        routes=answered(ITW=ITW_Q2, MANH=MANH_Q2),
    )
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.period_end, itw.accession, itw.improved) == (JUNE, "0000049826-26-000049", 2)


# ------------------------------------------------------------- the watch's conclusions (t11)
FACTS_API = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
ITW_FACTS = (FIXTURES / "companyfacts" / f"CIK{ITW}.json").read_bytes()
ITW_JUNE = "0000049826-26-000049"
AUGUST = date(2026, 8, 10)  # four days after ITW's June 10-Q


def itw_selected(settings: Settings, store: CandidateStore, began: date = date(2026, 8, 1)) -> None:
    """ITW the one candidate of a selection begun on ``began``, with no conclusion yet — as on the
    host when drop 2 is deployed mid-month."""
    assert run_on(SATURDAY, settings, store, routes=answered(ITW=ITW_Q2))
    store.conn.execute("DELETE FROM report_conclusions")
    store.conn.execute("DELETE FROM estimates")
    store.conn.execute("DELETE FROM estimate_requests")
    store.conn.execute("UPDATE selections SET started_at = ?", (kyiv(began).isoformat(),))
    store.conn.commit()


def watch_on(
    day: date,
    settings: Settings,
    store: CandidateStore,
    *,
    eps: Recorded | Sequence[Recorded] = ITW_Q2,
    facts: Recorded | None = None,
    extra: Mapping[str, Recorded | Sequence[Recorded]] | None = None,
    retry_days: int = 5,
) -> list[Mapping[str, Any]]:
    routes = answered(ITW=eps)  # type: ignore[arg-type]
    routes[FACTS_API.format(cik=ITW)] = facts or Recorded(body=ITW_FACTS)
    routes.update(extra or {})
    config = settings.candidates.model_copy(update={"report_retry_days": retry_days})
    with capture_logs() as logs:
        command.watch(
            store, fetcher=fetcher_for(settings, routes), config=config, now=lambda: kyiv(day)
        )
    return logs


def told(store: CandidateStore) -> list[str]:
    latest = store.latest_selection()
    assert latest is not None
    return [f.what for f in latest.findings if f.kind == "REPORT"]


def test_a_report_filed_since_the_selection_is_concluded_and_told_once(
    settings: Settings, store: CandidateStore
) -> None:
    # AC-06, AC-15: the June 10-Q, filed four days ago, after the selection began: news — a
    # Findings line with its count and filing, in AC-06's words.
    itw_selected(keyed(settings), store)
    logs = watch_on(AUGUST, keyed(settings), store)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.quarter, itw.accession, itw.improved, itw.news, itw.change) == (
        "Q2 FY2026", ITW_JUNE, 2, True, "NEW",
    )  # fmt: skip
    assert told(store) == ["Q2 FY2026: 2 of 3 improved · not a recommendation"]
    latest = store.latest_selection()
    assert latest is not None
    [line] = [f for f in latest.findings if f.kind == "REPORT"]
    assert (line.filing_url, line.filed) == (itw.report_url, date(2026, 8, 6))
    [reported] = [e for e in logs if e["event"] == "candidate_report"]
    assert (reported["change"], reported["told"]) == ("NEW", told(store)[0])
    # The next day: nothing pending, nothing new — nothing asked, nothing told again.
    logs = watch_on(AUGUST + timedelta(days=1), keyed(settings), store)
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["reports"]["moved"] == {} and watched["reports"]["requests"] == 0
    assert len(told(store)) == 1


def test_a_report_filed_before_the_selection_is_caught_up_not_told(
    settings: Settings, store: CandidateStore
) -> None:
    # Drop 2 deployed mid-month: every candidate's latest report gets its conclusion, as a
    # catch-up — not news, so no line and no day summary names it (sad.md §6).
    itw_selected(keyed(settings), store, began=SATURDAY)
    watch_on(date(2026, 11, 12), keyed(settings), store)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.quarter, itw.news, itw.change) == ("Q2 FY2026", False, "NEW")
    assert told(store) == []


def march_before_june(store: CandidateStore, *, news: bool) -> None:
    """ITW's stored June conclusion moved back to an earlier quarter, March, with ``news`` as that
    quarter's flag, and no line on Findings: the June 10-Q is then a new report to the watch."""
    store.conn.execute(
        "UPDATE report_conclusions SET period_end = '2026-03-31', quarter = 'Q1 FY2026', "
        "accession = '0000049826-26-000020', filed = '2026-04-24', announced = '2026-04-23', "
        "news = ? WHERE cik = ?",
        (int(news), ITW),
    )
    store.conn.execute("DELETE FROM findings")
    store.conn.commit()


def test_a_new_report_after_a_caught_up_quarter_is_news_of_its_own(
    settings: Settings, store: CandidateStore
) -> None:
    # As on the host from 19 Nov 2026: every candidate's quarter was caught up, not news; the next
    # report, filed since the selection began, is news by its own filing date — never the caught-up
    # quarter's flag carried over — so it reaches Findings and the day summary (sad.md §6).
    itw_selected(keyed(settings), store)
    watch_on(AUGUST, keyed(settings), store)
    march_before_june(store, news=False)
    logs = watch_on(AUGUST + timedelta(days=1), keyed(settings), store)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.quarter, itw.accession, itw.news, itw.change) == ("Q2 FY2026", ITW_JUNE, True, "NEW")
    assert told(store) == ["Q2 FY2026: 2 of 3 improved · not a recommendation"]
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["reports"]["told"] == 1


def test_a_new_report_found_past_its_week_is_not_news_after_a_quarter_that_was(
    settings: Settings, store: CandidateStore
) -> None:
    # The other way round: March was news, and the June 10-Q is first seen two weeks after it was
    # filed (the host down, say). June's own filing decides: past the week, a catch-up, not told.
    itw_selected(keyed(settings), store)
    watch_on(AUGUST, keyed(settings), store)
    march_before_june(store, news=True)
    watch_on(date(2026, 8, 20), keyed(settings), store)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.quarter, itw.news, itw.change) == ("Q2 FY2026", False, "NEW")
    assert told(store) == []


def test_a_new_report_whose_figures_wait_is_not_told_on_the_last_quarters_line(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # March was news and told. The June 10-Q's figures are not readable yet (AC-12): June has had no
    # line of its own, so nothing is told until they come — March's "told" is not June's.
    itw_selected(keyed(settings), store)
    watch_on(AUGUST, keyed(settings), store)
    march_before_june(store, news=True)
    monkeypatch.setattr(command.fig, "report_quarters", lambda entry, accession: None)
    watch_on(AUGUST + timedelta(days=1), keyed(settings), store)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.quarter, itw.news, itw.revenue_state) == ("Q2 FY2026", True, "PENDING")
    assert told(store) == []
    monkeypatch.undo()
    watch_on(AUGUST + timedelta(days=2), keyed(settings), store)
    assert told(store) == ["Q2 FY2026: 2 of 3 improved (figures came) · not a recommendation"]


def test_figures_not_readable_yet_wait_and_are_told_when_they_come(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # AC-12: the facts hold none of the June 10-Q on the first day — "figures not readable yet",
    # not told; read the next day, the conclusion is told with why it moved.
    itw_selected(keyed(settings), store)
    real = command.fig.report_quarters
    monkeypatch.setattr(command.fig, "report_quarters", lambda entry, accession: None)
    watch_on(AUGUST, keyed(settings), store)
    waiting = store.latest_conclusions([ITW])[ITW]
    assert (waiting.revenue_state, waiting.facts_misses, waiting.days) == ("PENDING", 1, None)
    assert told(store) == []
    monkeypatch.setattr(command.fig, "report_quarters", real)
    watch_on(AUGUST + timedelta(days=1), keyed(settings), store)
    came = store.latest_conclusions([ITW])[ITW]
    assert (came.change, came.improved, came.days) == ("FIGURES_CAME", 2, 91)
    assert told(store) == ["Q2 FY2026: 2 of 3 improved (figures came) · not a recommendation"]


def test_an_estimate_that_comes_late_is_told_and_one_that_never_comes_settles(
    settings: Settings, store: CandidateStore
) -> None:
    # AC-11: answered without the June quarter's results: pending, a day missed; answered with them
    # the next day: told "(estimate came)".
    itw_selected(keyed(settings), store)
    older = earnings(("2026-03-31", "2026-04-30", "2.4", "2.5"))
    watch_on(AUGUST, keyed(settings), store, eps=older)
    first = store.latest_conclusions([ITW])[ITW]
    assert (first.eps_state, first.eps_misses, first.improved) == ("PENDING", 1, 1)
    assert told(store) == ["Q2 FY2026: 1 of 3 improved · not a recommendation"]
    watch_on(AUGUST + timedelta(days=1), keyed(settings), store)
    came = store.latest_conclusions([ITW])[ITW]
    assert (came.change, came.eps_state, came.improved) == ("ESTIMATE_CAME", "IMPROVED", 2)
    assert told(store)[-1] == "Q2 FY2026: 2 of 3 improved (estimate came) · not a recommendation"


def test_an_estimate_missed_past_its_days_reads_no_estimate_and_tells_nothing(
    settings: Settings, store: CandidateStore
) -> None:
    itw_selected(keyed(settings), store)
    older = earnings(("2026-03-31", "2026-04-30", "2.4", "2.5"))
    for days in range(3):
        watch_on(AUGUST + timedelta(days=days), keyed(settings), store, eps=older, retry_days=1)
    settled = store.latest_conclusions([ITW])[ITW]
    assert (settled.change, settled.eps_state, settled.eps_misses) == ("SETTLED", "NO_ESTIMATE", 2)
    # Settled, it is asked no more: the third day sent nothing.
    assert store.requests_since(kyiv(AUGUST) - timedelta(days=1)) == 2
    assert told(store) == ["Q2 FY2026: 1 of 3 improved · not a recommendation"]


def test_a_refusal_counts_no_day_and_a_failed_facts_read_changes_nothing(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    itw_selected(keyed(settings), store)
    note = Recorded(body=json.dumps(LIMIT_NOTE).encode())
    monkeypatch.setattr(command.fig, "report_quarters", lambda entry, accession: None)
    watch_on(AUGUST, keyed(settings), store, eps=note)
    first = store.latest_conclusions([ITW])[ITW]
    assert (first.eps_state, first.eps_misses, first.facts_misses) == ("PENDING", 0, 1)
    # The SEC failing the next day: the stored conclusion stands, no day missed (sad.md §6).
    logs = watch_on(AUGUST + timedelta(days=1), keyed(settings), store, eps=note,
                    facts=Recorded(status=503))
    again = store.latest_conclusions([ITW])[ITW]
    assert again == first
    [unread] = [e for e in logs if e["event"] == "candidate_report_unread"]
    assert unread["ticker"] == "ITW"


def test_a_new_report_whose_facts_cannot_be_read_waits_from_its_filing(
    settings: Settings, store: CandidateStore
) -> None:
    itw_selected(keyed(settings), store)
    watch_on(AUGUST, keyed(settings), store, facts=Recorded(status=404))
    waiting = store.latest_conclusions([ITW])[ITW]
    # Not read, so no day missed: pending from now, its quarter named from the filing.
    assert (waiting.quarter, waiting.revenue_state, waiting.facts_misses) == (
        "Q2 FY2026", "PENDING", 0,
    )  # fmt: skip


def _with_amendment(filed: str) -> Recorded:
    document = json.loads((FIXTURES / "submissions" / f"CIK{ITW}.json").read_bytes())
    recent = document["filings"]["recent"]
    for key, value in (
        ("accessionNumber", "0000049826-26-000077"),
        ("form", "10-Q/A"),
        ("filingDate", filed),
        ("reportDate", "2026-06-30"),
        ("items", ""),
        ("primaryDocument", "itw-20260630a.htm"),
    ):
        recent[key].insert(0, value)
    return Recorded(body=json.dumps(document).encode())


@pytest.mark.parametrize("changes", [True, False])
def test_an_amendment_replaces_the_quarters_conclusion_once_if_it_changes_a_fact(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch, changes: bool
) -> None:
    # AC-13: an amended 10-Q changing a fact replaces the conclusion and is told "(amended)"; one
    # changing none is kept quietly — but it is the quarter's report from then on.
    itw_selected(keyed(settings), store)
    watch_on(AUGUST, keyed(settings), store)
    real = command.fig.report_quarters

    def amended(entry: Any, accession: str) -> Any:
        quarters = real(entry, ITW_JUNE)
        if not changes:
            return quarters.model_copy(update={"accession": accession, "form": "10-Q/A"})
        lower = quarters.quarter.model_copy(
            update={"revenue": quarters.year_before.revenue}  # flat on a year ago
        )
        return quarters.model_copy(update={"accession": accession, "form": "10-Q/A",
                                           "quarter": lower})

    monkeypatch.setattr(command.fig, "report_quarters", amended)
    routes = {command.SUBMISSIONS_API.format(cik=ITW): _with_amendment("2026-08-12")}
    watch_on(AUGUST + timedelta(days=3), keyed(settings), store, extra=routes)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.accession, itw.form) == ("0000049826-26-000077", "10-Q/A")
    if changes:
        assert (itw.change, itw.revenue_state) == ("AMENDED", "UNCHANGED")
        assert told(store)[-1].endswith("(amended) · not a recommendation")
    else:
        assert (itw.change, itw.revenue_state) == ("NEW", "IMPROVED")
        assert len(told(store)) == 1
    # Read once: the next day the amendment is the quarter's report, nothing to do.
    logs = watch_on(AUGUST + timedelta(days=4), keyed(settings), store, extra=routes)
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["reports"]["moved"] == {}


def test_a_conclusion_that_cannot_be_is_logged_and_the_warning_signs_stand(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N5: a rule refusing its figures leaves the company's conclusion as it was; the watch goes on.
    itw_selected(keyed(settings), store)

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("two spans that do not meet")

    monkeypatch.setattr(command.report, "read_report", refused)
    logs = watch_on(AUGUST, keyed(settings), store)
    [failed] = [e for e in logs if e["event"] == "candidate_report_failed"]
    assert failed["ticker"] == "ITW" and "two spans" in failed["reason"]
    assert store.latest_conclusions([ITW]) == {}
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["read"] == 1 and watched["reports"]["failed"] == ["ITW"]


def test_conclusions_that_cannot_be_read_back_move_none_and_the_signs_stand(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    itw_selected(keyed(settings), store)

    def unreadable(ciks: Any) -> Any:
        raise ValueError("a stored row its model refuses")

    monkeypatch.setattr(store, "latest_conclusions", unreadable)
    logs = watch_on(AUGUST, keyed(settings), store)
    [failed] = [e for e in logs if e["event"] == "candidate_report_failed"]
    assert failed["ticker"] is None and "refuses" in failed["reason"]
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["read"] == 1 and watched["reports"]["moved"] == {}


def test_news_first_decided_stands_when_its_figures_come_past_the_week(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Filed 6 August and first shown on the 10th — news; its figures readable only on the 20th,
    # past the week: still told, as the day summary will name it (the review of PR #170).
    itw_selected(keyed(settings), store)
    real = command.fig.report_quarters
    monkeypatch.setattr(command.fig, "report_quarters", lambda entry, accession: None)
    watch_on(AUGUST, keyed(settings), store)
    monkeypatch.setattr(command.fig, "report_quarters", real)
    watch_on(date(2026, 8, 20), keyed(settings), store)
    assert told(store) == ["Q2 FY2026: 2 of 3 improved (figures came) · not a recommendation"]
    assert store.latest_conclusions([ITW])[ITW].news is True


def test_a_second_run_the_same_day_misses_no_second_day(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    itw_selected(keyed(settings), store)
    monkeypatch.setattr(command.fig, "report_quarters", lambda entry, accession: None)
    older = earnings(("2026-03-31", "2026-04-30", "2.4", "2.5"))
    watch_on(AUGUST, keyed(settings), store, eps=older)
    watch_on(AUGUST, keyed(settings), store, eps=older)  # a run by hand beside the timer's
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.facts_misses, itw.eps_misses) == (1, 1)
    watch_on(AUGUST + timedelta(days=1), keyed(settings), store, eps=older)
    itw = store.latest_conclusions([ITW])[ITW]
    assert (itw.facts_misses, itw.eps_misses) == (2, 2)


def test_an_amendment_the_facts_hold_none_of_yet_waits_for_the_next_day(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    itw_selected(keyed(settings), store)
    watch_on(AUGUST, keyed(settings), store)
    before = store.latest_conclusions([ITW])[ITW]
    real = command.fig.report_quarters
    monkeypatch.setattr(
        command.fig,
        "report_quarters",
        lambda entry, accession: None if accession != ITW_JUNE else real(entry, accession),
    )
    routes = {command.SUBMISSIONS_API.format(cik=ITW): _with_amendment("2026-08-12")}
    watch_on(AUGUST + timedelta(days=3), keyed(settings), store, extra=routes)
    assert store.latest_conclusions([ITW])[ITW] == before


def test_a_report_with_nothing_to_store_today_leaves_the_conclusion_as_it_was(
    settings: Settings, store: CandidateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    itw_selected(keyed(settings), store)
    monkeypatch.setattr(command.report, "revisit", lambda todo, **kwargs: None)
    logs = watch_on(AUGUST, keyed(settings), store)
    assert store.latest_conclusions([ITW]) == {}
    [watched] = [e for e in logs if e["event"] == "selection_watch"]
    assert watched["reports"]["moved"] == {} and watched["reports"]["failed"] == []
