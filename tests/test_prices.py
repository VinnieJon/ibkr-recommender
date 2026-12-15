"""Prices from the free source (Iter 4 t14; PRD N5; sad.md §8; data-model.md R-2).

Runs on recorded answers of Tiingo (tests/fixtures/prices/README.md): an excerpt of its list of
tickers, and four price windows. No network; the store is a fresh ``disclosures.db`` per test.
Hand-built answers are used only for what a recording cannot show on demand — a refusal, a
malformed body, a bar with a zero in it — and say so where they are.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from trading_agent.config import PricesConfig, Settings, build_settings
from trading_agent.fetch import Fetcher, RateRefused, Recorded, Refused, Replay, Unreachable
from trading_agent.prices import (
    LIST_URL,
    FreePrices,
    Listings,
    ListingsUnreadable,
    NoListing,
    NotPriced,
    PricingPaused,
    read_bars,
    read_listings,
    read_traded,
)
from trading_agent.state.disclosure_store import DailyBar, DisclosureStore
from trading_agent.state.migrations import apply_disclosures_migrations

from .conftest import EXAMPLE_YAML, TEST_CONTACT

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "prices"
EXCERPT = (FIXTURES / "supported_tickers-excerpt.csv").read_text(encoding="utf-8")
NUKO_BODY = (FIXTURES / "NUKO-2024-06-05_2024-06-12.json").read_bytes()
BBBYQ_2022 = (FIXTURES / "BBBYQ-2022-08-15_2022-08-22.json").read_bytes()
BBBYQ_END = (FIXTURES / "BBBYQ-2023-09-22_2023-10-06.json").read_bytes()
AAC_2015 = (FIXTURES / "AAC-2015-01-02_2015-01-09.json").read_bytes()
# Not a real key: one shaped like it, so that a test can look for it in every log line and error.
KEY = "0123456789abcdef0123456789abcdef01234567"
KESTREL, BED_BATH = "0001045810", "0000886158"
NOW = datetime(2026, 10, 12, 14, 0, tzinfo=timezone.utc)
B = "https://api.tiingo.com/tiingo/daily"


def zipped(csv_text: str) -> bytes:
    """The list as the source serves it: a zip holding one CSV."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("supported_tickers.csv", csv_text)
    return buffer.getvalue()


LIST = zipped(EXCERPT)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    yaml = tmp_path / "settings.yaml"
    yaml.write_text(
        EXAMPLE_YAML.read_text(encoding="utf-8").replace("you@example.com", TEST_CONTACT),
        encoding="utf-8",
    )
    env = tmp_path / ".env"
    env.write_text(f"IBKR_ACCOUNT_ID=DU7654321\nTIINGO_API_KEY={KEY}\n", encoding="utf-8")
    return build_settings(yaml, env)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[DisclosureStore]:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as s:
        yield s


Routes = dict[str, Recorded | Sequence[Recorded]]
Make = Callable[..., tuple[FreePrices, Replay]]


@pytest.fixture
def prices(settings: Settings, store: DisclosureStore) -> Make:
    def _make(
        routes: Routes, use: Settings | None = None, at: datetime = NOW, listed: bytes = LIST
    ) -> tuple[FreePrices, Replay]:
        clock = FakeClock()
        replay = Replay({LIST_URL: Recorded(body=listed), **routes})
        chosen = use or settings
        fetcher = Fetcher(chosen, replay=replay, clock=clock, sleep=clock.sleep)
        return FreePrices(chosen, fetcher, store, now=lambda: at), replay

    return _make


def url(ticker: str, first: str, last: str) -> str:
    return f"{B}/{ticker}/prices?startDate={first}&endDate={last}"


def sent(replay: Replay) -> list[str]:
    return [r.url for r in replay.seen if r.url != LIST_URL]


def bars_in(store: DisclosureStore, instrument: str) -> list[tuple[object, ...]]:
    return [
        tuple(r)
        for r in store.conn.execute(
            "SELECT session, source, raw_open, raw_high, raw_low, raw_close, split_close, "
            "adj_open, adj_close FROM daily_bars WHERE instrument = ? ORDER BY session, source",
            (instrument,),
        ).fetchall()
    ]


# --- the list of tickers ------------------------------------------------------------------------


def test_the_list_keeps_every_listing_of_a_ticker_oldest_first() -> None:
    listings = read_listings(LIST)
    aac = listings.by_ticker["AAC"]
    assert [(x.start, x.end) for x in aac] == [
        (date(2014, 10, 2), date(2021, 4, 19)),
        (date(2021, 3, 25), date(2023, 11, 6)),
        (date(2026, 8, 27), date(2026, 10, 9)),
    ]
    # Funds and other currencies are kept: a fund's later listing makes a stock's one unreachable.
    assert {x.asset_type for x in listings.by_ticker["SHLD"]} == {"ETF"}
    assert listings.by_ticker["000001"][0].currency == "CNY"
    assert listings.stocks() == 5  # AAC, BBBYQ, NUKO, SHLDQ, TWTR; not 000001, in yuan
    assert listings.reused() == 1  # AAC
    assert listings.skipped == 0


def test_a_ticker_is_looked_up_whatever_its_case() -> None:
    assert read_listings(LIST).listing_for("nuko", date(2024, 6, 7)).ticker == "NUKO"


@pytest.mark.parametrize(
    "body, why",
    [
        (b"not a zip", "BadZipFile"),
        (zipped("ticker,exchange\nAAA,NYSE\n"), "lacks the columns"),
        (zipped("ticker,exchange,assetType,priceCurrency,startDate,endDate\n"), "no listing"),
        (
            zipped(
                "ticker,exchange,assetType,priceCurrency,startDate,endDate\n"
                "AAAAX,NMFQS,Mutual Fund,USD,2007-07-31,2026-10-09\n"
            ),
            "no US-dollar",
        ),
    ],
)
def test_an_answer_that_is_not_the_list_is_refused(body: bytes, why: str) -> None:
    with pytest.raises(ListingsUnreadable, match=why):
        read_listings(body)


def test_rows_without_dates_or_with_dates_backwards_are_skipped() -> None:
    # Hand-built: the recorded list has neither.
    text = (
        "ticker,exchange,assetType,priceCurrency,startDate,endDate\n"
        "GOOD,NYSE,Stock,USD,2010-01-04,2026-10-09\n"
        "NODATE,NYSE,Stock,USD,,\n"
        "BACK,NYSE,Stock,USD,2020-01-02,2019-01-02\n"
        "JUNK,NYSE,Stock,USD,someday,2019-01-02\n"
        ",NYSE,Stock,USD,2010-01-04,2026-10-09\n"
    )
    listings = read_listings(zipped(text))
    assert set(listings.by_ticker) == {"GOOD"}
    assert listings.skipped == 4


# --- which listing can be priced ------------------------------------------------------------------


@pytest.fixture
def listings() -> Listings:
    return read_listings(LIST)


def test_a_date_inside_the_latest_listing_is_priced(listings: Listings) -> None:
    assert listings.listing_for("AAC", date(2026, 9, 1)).start == date(2026, 8, 27)
    assert listings.listing_for("BBBYQ", date(2022, 8, 15)).end == date(2023, 9, 29)


def test_a_date_inside_an_earlier_listing_of_a_reused_ticker_is_refused(
    listings: Listings,
) -> None:
    # In 2015 AAC was AAC Holdings; asked for that window by ticker, the source answers with no
    # bars (AAC-2015-01-02_2015-01-09.json), and with a later company's if it answered at all.
    with pytest.raises(NoListing, match="reused: the listing of 2014-10-02..2021-04-19") as refused:
        listings.listing_for("AAC", date(2015, 1, 5))
    # A listing covers the day, so this is not a bankrupt company's later ticker: AACQ is not tried.
    assert refused.value.covered
    assert "AACQ" not in refused.value.reason


def test_a_date_between_listings_is_refused(listings: Listings) -> None:
    with pytest.raises(NoListing, match="no listing covers 2025-01-02"):
        listings.listing_for("AAC", date(2025, 1, 2))


def test_a_bankrupt_companys_filed_ticker_finds_its_later_q_ticker(listings: Listings) -> None:
    # O18. Bed Bath & Beyond's filings carried BBBY; the source lists the company as BBBYQ only,
    # 1992-06-05 to 2023-09-29, which covers the day.
    listing = listings.listing_for("BBBY", date(2022, 8, 15))
    assert (listing.ticker, listing.start, listing.end) == (
        "BBBYQ", date(1992, 6, 5), date(2023, 9, 29)
    )
    # SHLD was Sears's ticker until 2018 and is two funds' now; Sears is SHLDQ, 2003 to 2022.
    assert listings.listing_for("shld", date(2017, 3, 1)).ticker == "SHLDQ"


def test_a_q_ticker_that_does_not_cover_the_day_is_refused(listings: Listings) -> None:
    with pytest.raises(NoListing, match="nor does BBBYQ: no listing covers 2023-10-02"):
        listings.listing_for("BBBY", date(2023, 10, 2))
    # Before SHLDQ's listing began, SHLD is the funds' ticker and nothing covers Sears.
    with pytest.raises(
        NoListing,
        match="does not list it as a US-dollar stock; nor does SHLDQ: no listing covers 2002-06-03",
    ):
        listings.listing_for("SHLD", date(2002, 6, 3))


def test_an_unknown_ticker_is_refused(listings: Listings) -> None:
    with pytest.raises(NoListing, match="does not list it.*; nor does ZZZZQ: .*does not list it"):
        listings.listing_for("ZZZZ", date(2022, 8, 15))


def test_a_q_ticker_is_tried_after_any_filed_ticker_even_one_ending_in_q(
    listings: Listings,
) -> None:
    # Nothing is special about a filed ticker ending in Q: its bankruptcy ticker would end in QQ.
    with pytest.raises(NoListing, match="no listing covers 2023-10-02: .*; nor does BBBYQQ") as refused:
        listings.listing_for("bbbyq", date(2023, 10, 2))
    assert refused.value.ticker == "BBBYQ"


def test_a_q_listing_that_overlaps_the_filed_tickers_is_another_company() -> None:
    # Hand-built: ABC traded 2010-2015; an ABCQ traded 2005-2012, while ABC did. A company trades
    # under its bankruptcy ticker only after its own, so this ABCQ is someone else.
    text = (
        "ticker,exchange,assetType,priceCurrency,startDate,endDate\n"
        "ABC,NYSE,Stock,USD,2010-01-04,2015-06-30\n"
        "ABCQ,PINK,Stock,USD,2005-01-03,2012-12-31\n"
    )
    with pytest.raises(NoListing, match="overlaps ABC's of 2010-01-04..2015-06-30, so it is another"):
        read_listings(zipped(text)).listing_for("ABC", date(2008, 5, 1))


def test_a_q_listing_before_a_later_company_took_the_ticker_is_accepted() -> None:
    # Hand-built: XYZ went bankrupt and traded as XYZQ until 2019; another company has used XYZ
    # since 2021. A 2015 purchase filed as XYZ is the bankrupt company's.
    text = (
        "ticker,exchange,assetType,priceCurrency,startDate,endDate\n"
        "XYZ,NASDAQ,Stock,USD,2021-03-01,2026-10-09\n"
        "XYZQ,PINK,Stock,USD,2000-01-03,2019-11-29\n"
    )
    assert read_listings(zipped(text)).listing_for("XYZ", date(2015, 6, 1)).ticker == "XYZQ"


def test_a_listing_still_trading_covers_the_days_after_the_lists_date(
    listings: Listings,
) -> None:
    # The excerpt's newest end is 2026-10-12; NUKO's 2026-10-09 is the day it was last brought up to
    # date, not a last session. A purchase on 2026-10-12 is inside it.
    assert listings.newest == date(2026, 10, 12)
    nuko = listings.listing_for("NUKO", date(2026, 10, 12))
    assert listings.still_trading(nuko)
    # BBBYQ ended on 2023-09-29 for good.
    assert not listings.still_trading(listings.listing_for("BBBYQ", date(2023, 9, 29)))
    with pytest.raises(NoListing, match="no listing covers 2023-10-02"):
        listings.listing_for("BBBYQ", date(2023, 10, 2))


def test_the_latest_listing_is_the_one_that_ends_last() -> None:
    # Hand-built: a stock still trading, and a shorter listing of the same ticker that began later.
    # The later start is not the one served; the one still running is.
    text = (
        "ticker,exchange,assetType,priceCurrency,startDate,endDate\n"
        "XYZ,NYSE,Stock,USD,2000-01-03,2026-10-09\n"
        "XYZ,BATS,ETF,USD,2010-01-04,2015-06-30\n"
    )
    listing = read_listings(zipped(text)).listing_for("XYZ", date(2024, 5, 1))
    assert (listing.start, listing.asset_type) == (date(2000, 1, 3), "Stock")


def test_a_stock_whose_ticker_a_fund_took_later_is_refused() -> None:
    # Hand-built: a stock until 2015, a fund's ticker since 2018. Prices under the ticker are the
    # fund's, so the stock's years cannot be asked for by it.
    text = (
        "ticker,exchange,assetType,priceCurrency,startDate,endDate\n"
        "XYZ,NYSE,Stock,USD,2005-01-03,2015-06-30\n"
        "XYZ,NYSE,ETF,USD,2018-02-01,2026-10-09\n"
    )
    with pytest.raises(NoListing, match="ETF, from 2018-02-01"):
        read_listings(zipped(text)).listing_for("XYZ", date(2012, 5, 1))


# --- bars from one answer ---------------------------------------------------------------------


def test_a_recorded_answer_gives_prices_as_traded_beside_adjusted_ones() -> None:
    bars, skipped = read_bars(NUKO_BODY, KESTREL, NOW)
    assert skipped == 0
    by_day = {b.session: b for b in bars}
    assert sorted(by_day) == [
        date(2024, 6, 5), date(2024, 6, 6), date(2024, 6, 7),
        date(2024, 6, 10), date(2024, 6, 11), date(2024, 6, 12),
    ]
    before = by_day[date(2024, 6, 7)]
    # As traded before the 10-for-1 split, restated after it: the R-2 case the broker cannot settle.
    assert (before.raw_open, before.raw_high, before.raw_low, before.raw_close) == (
        1197.7, 1216.9171, 1180.22, 1208.88
    )
    assert before.adj_close == pytest.approx(120.5447, abs=1e-4)
    after = by_day[date(2024, 6, 10)]
    assert after.raw_close == 121.79
    assert after.adj_close == pytest.approx(121.4442, abs=1e-4)
    assert {b.source for b in bars} == {"TIINGO"}
    assert {b.instrument for b in bars} == {KESTREL}
    assert {b.fetched_at for b in bars} == {NOW}
    assert all(b.split_close is None for b in bars)


def test_a_repeated_session_is_kept_once_and_a_contradicted_one_refused() -> None:
    # Hand-built from the recorded bars: the recording repeats no session.
    rows = json.loads(NUKO_BODY)
    bars, skipped = read_bars(json.dumps([*rows, rows[0]]).encode(), KESTREL, NOW)
    assert (len(bars), skipped) == (6, 1)
    changed = {**rows[0], "close": rows[0]["close"] + 1}
    with pytest.raises(ValueError, match="two different bars for 2024-06-05"):
        read_bars(json.dumps([*rows, changed]).encode(), KESTREL, NOW)


def test_an_empty_answer_has_no_bars() -> None:
    assert read_bars(AAC_2015, "0001609258", NOW) == ([], 0)


@pytest.mark.parametrize(
    "change",
    [
        {"open": 0},
        {"low": -1.0},
        {"adjClose": None},
        {"close": "12.5"},
        {"high": True},
        {"date": None},
        {"date": "not a date"},
    ],
)
def test_a_session_with_a_missing_or_non_positive_price_is_left_out(
    change: dict[str, object],
) -> None:
    # Hand-built from the first recorded bar: the recording has no such session.
    rows = json.loads(NUKO_BODY)
    rows[0].update(change)
    bars, skipped = read_bars(json.dumps(rows).encode(), KESTREL, NOW)
    assert (len(bars), skipped) == (5, 1)


def test_an_answer_that_is_not_a_list_of_bars_is_an_error() -> None:
    with pytest.raises(ValueError, match="not JSON"):
        read_bars(b"<html>", KESTREL, NOW)
    with pytest.raises(ValueError, match="not a list of bars but a dict"):
        read_bars(b'{"detail": "Not found."}', KESTREL, NOW)


# --- pricing one company ----------------------------------------------------------------------


def test_a_vanished_company_is_priced_up_to_its_last_session(
    prices: Make, store: DisclosureStore
) -> None:
    # The window runs past the listing's end, 2023-09-29: the request ends there. The recording
    # asked to 2023-10-06 and got the same six bars, the last on 2023-09-29.
    free, replay = prices({url("BBBYQ", "2023-09-22", "2023-09-29"): Recorded(body=BBBYQ_END)})
    with capture_logs() as logs:
        priced = free.price(BED_BATH, "BBBYQ", date(2023, 9, 22), date(2023, 10, 6))
    assert sent(replay) == [url("BBBYQ", "2023-09-22", "2023-09-29")]
    assert (priced.sessions, priced.first, priced.last, priced.new) == (
        6, date(2023, 9, 22), date(2023, 9, 29), 6
    )
    rows = bars_in(store, BED_BATH)
    assert rows[-1] == ("2023-09-29", "TIINGO", 0.0999, 0.11, 0.067, 0.0789, None, 0.0999, 0.0789)
    assert store.price_symbols_in("2026-10") == 1
    read = [e for e in logs if e["event"] == "free_prices_read"]
    assert read == [
        {
            "event": "free_prices_read",
            "log_level": "info",
            "instrument": BED_BATH,
            "ticker": "BBBYQ",
            "filed_ticker": "BBBYQ",
            "sessions": 6,
            "first": "2023-09-22",
            "last": "2023-09-29",
            "new": 6,
            "skipped": 0,
        }
    ]


def test_a_living_companys_window_is_not_cut_at_the_lists_date(prices: Make) -> None:
    # The list says NUKO's listing ends 2026-10-09, the day it was last updated: the request runs to
    # the window's end. The answer is the recorded one, routed to this window.
    free, replay = prices({url("NUKO", "2026-09-15", "2026-10-12"): Recorded(body=NUKO_BODY)})
    with pytest.raises(NotPriced, match="no bars between 2026-09-15 and 2026-10-12"):
        free.price(KESTREL, "NUKO", date(2026, 9, 15), date(2026, 10, 12))
    assert sent(replay) == [url("NUKO", "2026-09-15", "2026-10-12")]


def test_bars_outside_the_window_asked_for_are_left_out(
    prices: Make, store: DisclosureStore
) -> None:
    # The recorded week of August 2022, answering a request for three of its days.
    free, _ = prices({url("BBBYQ", "2022-08-16", "2022-08-18"): Recorded(body=BBBYQ_2022)})
    priced = free.price(BED_BATH, "BBBYQ", date(2022, 8, 16), date(2022, 8, 18))
    assert (priced.sessions, priced.first, priced.last) == (3, date(2022, 8, 16), date(2022, 8, 18))
    assert priced.skipped == 3
    assert [r[0] for r in bars_in(store, BED_BATH)] == ["2022-08-16", "2022-08-17", "2022-08-18"]


def test_a_cik_that_cannot_be_stored_costs_no_request_and_no_symbol(
    prices: Make, store: DisclosureStore
) -> None:
    free, replay = prices({})
    with pytest.raises(ValueError, match="10-digit CIK, not '320193'"):
        free.price("320193", "BBBYQ", date(2022, 8, 15), date(2022, 8, 22))
    assert replay.seen == []
    assert store.price_symbols_in("2026-10") == 0


def test_the_list_is_read_once_per_collection(prices: Make) -> None:
    free, replay = prices(
        {
            url("BBBYQ", "2022-08-15", "2022-08-22"): Recorded(body=BBBYQ_2022),
            url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY),
        }
    )
    with capture_logs() as logs:
        free.price(BED_BATH, "BBBYQ", date(2022, 8, 15), date(2022, 8, 22))
        free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert [r.url for r in replay.seen].count(LIST_URL) == 1
    listed = [e for e in logs if e["event"] == "free_listings_read"]
    assert listed == [
        {"event": "free_listings_read", "log_level": "info", "stocks": 5, "reused": 1, "skipped": 0}
    ]


def test_a_refetch_updates_the_free_sources_rows_and_leaves_the_brokers(
    prices: Make, store: DisclosureStore
) -> None:
    broker = DailyBar(
        instrument=KESTREL,
        session=date(2024, 6, 7),
        raw_open=None, raw_high=None, raw_low=None, raw_close=None,
        split_open=119.77, split_high=121.69, split_low=118.02, split_close=120.888,
        adj_open=119.4, adj_close=120.5,
        source="BROKER",
        fetched_at=datetime(2026, 10, 12, 8, 56, tzinfo=timezone.utc),
    )
    store.store_bars([broker])
    free, _ = prices({url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)})
    assert free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12)).new == 6
    assert free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12)).new == 0
    on_the_day = [r for r in bars_in(store, KESTREL) if r[0] == "2024-06-07"]
    assert [(r[1], r[5], r[6]) for r in on_the_day] == [
        ("BROKER", None, 120.888),
        ("TIINGO", 1208.88, None),
    ]
    assert store.price_symbols_in("2026-10") == 1


def test_a_bankrupt_company_is_asked_for_and_counted_by_its_q_ticker(
    prices: Make, store: DisclosureStore
) -> None:
    # O18: the purchase was filed under BBBY; the request, the symbol of the month and the log all
    # name BBBYQ, and the log keeps the filed ticker beside it.
    free, replay = prices({url("BBBYQ", "2022-08-15", "2022-08-22"): Recorded(body=BBBYQ_2022)})
    with capture_logs() as logs:
        priced = free.price(BED_BATH, "BBBY", date(2022, 8, 15), date(2022, 8, 22))
    assert sent(replay) == [url("BBBYQ", "2022-08-15", "2022-08-22")]
    assert (priced.ticker, priced.filed_ticker) == ("BBBYQ", "BBBY")
    assert store.price_symbols_in("2026-10") == 1
    assert [r[0] for r in store.conn.execute("SELECT symbol FROM price_symbol_months")] == ["BBBYQ"]
    read = [e for e in logs if e["event"] == "free_prices_read"]
    assert (read[0]["ticker"], read[0]["filed_ticker"]) == ("BBBYQ", "BBBY")


def test_a_refusal_after_the_q_ticker_names_both(prices: Make, store: DisclosureStore) -> None:
    # The source is asked by BBBYQ and answers 404: the caller knows the company as BBBY, the log
    # says which ticker was asked, and the symbol was spent.
    not_found = Recorded(status=404, body=b'{"detail": "Not found."}')
    free, _ = prices({url("BBBYQ", "2022-08-15", "2022-08-22"): not_found})
    with capture_logs() as logs, pytest.raises(NotPriced) as refused:
        free.price(BED_BATH, "BBBY", date(2022, 8, 15), date(2022, 8, 22))
    assert (refused.value.ticker, refused.value.symbol_spent) == ("BBBY", True)
    warning = next(e for e in logs if e["event"] == "free_prices_refused")
    assert (warning["ticker"], warning["filed_ticker"]) == ("BBBYQ", "BBBY")
    assert store.price_symbols_in("2026-10") == 1


def test_a_company_no_listing_covers_costs_no_request_and_no_symbol(
    prices: Make, store: DisclosureStore
) -> None:
    free, replay = prices({})
    with capture_logs() as logs, pytest.raises(NotPriced) as refused:
        free.price("0001609258", "AAC", date(2015, 1, 5), date(2015, 2, 4))
    assert refused.value.symbol_spent is False
    assert "reused" in refused.value.reason
    assert sent(replay) == []
    assert store.price_symbols_in("2026-10") == 0
    assert [e["event"] for e in logs if e["log_level"] == "warning"] == ["free_prices_refused"]


@pytest.mark.parametrize("ticker", ["N/A", "BBBY?X=1", "", "A" * 17])
def test_what_is_not_a_ticker_is_never_put_in_a_url(
    prices: Make, store: DisclosureStore, ticker: str
) -> None:
    free, replay = prices({})
    with pytest.raises(NotPriced, match="not a ticker"):
        free.price(BED_BATH, ticker, date(2022, 8, 15), date(2022, 8, 22))
    assert replay.seen == []
    assert store.price_symbols_in("2026-10") == 0


def test_a_window_that_ends_before_it_starts_is_a_mistake(prices: Make) -> None:
    free, _ = prices({})
    with pytest.raises(ValueError, match="ends on or after it starts"):
        free.price(BED_BATH, "BBBYQ", date(2022, 8, 22), date(2022, 8, 15))


def test_an_empty_answer_spends_the_symbol_and_prices_nothing(
    prices: Make, store: DisclosureStore
) -> None:
    # The recorded empty answer, routed to a date inside AAC's latest listing: an answer that
    # brings no bars refuses the company, never stores an empty fetch.
    free, _ = prices({url("AAC", "2026-09-01", "2026-09-30"): Recorded(body=AAC_2015)})
    with pytest.raises(NotPriced, match="no bars between 2026-09-01 and 2026-09-30") as refused:
        free.price("0002000001", "AAC", date(2026, 9, 1), date(2026, 9, 30))
    assert refused.value.symbol_spent is True
    assert store.price_symbols_in("2026-10") == 1
    assert bars_in(store, "0002000001") == []


def test_a_ticker_the_source_does_not_know_is_refused_for_that_company(prices: Make) -> None:
    # Hand-built: the source's 404 for a ticker it lists but cannot serve.
    free, _ = prices({url("TWTR", "2022-01-03", "2022-02-02"): Recorded(status=404)})
    with pytest.raises(NotPriced, match="does not know it") as refused:
        free.price("0001418091", "TWTR", date(2022, 1, 3), date(2022, 2, 2))
    assert refused.value.symbol_spent is True


def test_an_answer_that_is_not_bars_refuses_that_company(prices: Make) -> None:
    free, _ = prices({url("TWTR", "2022-01-03", "2022-02-02"): Recorded(body=b"<html></html>")})
    with pytest.raises(NotPriced, match="not JSON"):
        free.price("0001418091", "TWTR", date(2022, 1, 3), date(2022, 2, 2))


@pytest.mark.parametrize(
    "answer, raised",
    [
        (Recorded(status=429), RateRefused),
        (Recorded(status=403), Refused),
        (Recorded(status=503), Unreachable),
    ],
)
def test_a_failure_that_says_nothing_about_the_company_fails_the_check(
    prices: Make, answer: Recorded, raised: type[Exception]
) -> None:
    free, _ = prices({url("TWTR", "2022-01-03", "2022-02-02"): answer})
    with pytest.raises(raised):
        free.price("0001418091", "TWTR", date(2022, 1, 3), date(2022, 2, 2))


# --- the month's symbols ----------------------------------------------------------------------


def fill_month(store: DisclosureStore, month: str, count: int) -> None:
    for i in range(count):
        assert store.count_price_symbol(month, f"S{i:03d}")


def test_the_501st_symbol_of_a_month_is_refused_before_any_request(
    prices: Make, store: DisclosureStore
) -> None:
    fill_month(store, "2026-10", 500)
    free, replay = prices({url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)})
    with capture_logs() as logs, pytest.raises(PricingPaused, match="500 symbols of 2026-10"):
        free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert sent(replay) == []
    assert store.price_symbols_in("2026-10") == 500
    assert {"event": "free_prices_paused", "log_level": "warning",
            "reason": "the 500 symbols of 2026-10 are spent"} in logs


def test_a_symbol_already_counted_is_asked_for_again_in_a_full_month(
    prices: Make, store: DisclosureStore
) -> None:
    fill_month(store, "2026-10", 499)
    assert store.count_price_symbol("2026-10", "NUKO")
    free, replay = prices({url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)})
    free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert sent(replay) == [url("NUKO", "2024-06-05", "2024-06-12")]
    assert store.price_symbols_in("2026-10") == 500


def test_near_a_months_turn_a_symbol_counts_in_both_months(
    prices: Make, store: DisclosureStore
) -> None:
    # 02:00 UTC on 1 November is 22:00 on 31 October in New York: which month the source counts it
    # in is not published, so it is counted in both.
    turn = datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc)
    free, _ = prices({url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)}, at=turn)
    free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert (store.price_symbols_in("2026-10"), store.price_symbols_in("2026-11")) == (1, 1)


def test_near_a_months_turn_either_month_being_full_pauses_pricing(
    prices: Make, store: DisclosureStore
) -> None:
    fill_month(store, "2026-10", 500)
    turn = datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc)
    free, replay = prices({}, at=turn)
    with pytest.raises(PricingPaused, match="500 symbols of 2026-10 and 2026-11"):
        free.price(BED_BATH, "BBBYQ", date(2022, 8, 15), date(2022, 8, 22))
    assert sent(replay) == []
    assert store.price_symbols_in("2026-11") == 0


def test_a_new_month_starts_a_new_count(prices: Make, store: DisclosureStore) -> None:
    fill_month(store, "2026-09", 500)
    free, _ = prices({url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)})
    free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert store.price_symbols_in("2026-10") == 1


def test_the_paid_plan_admits_more_than_the_free_plans_500(
    prices: Make, settings: Settings, store: DisclosureStore
) -> None:
    fill_month(store, "2026-10", 500)
    power = settings.model_copy(update={"prices": PricesConfig(plan="power")})
    free, _ = prices(
        {url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)}, use=power
    )
    free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert store.price_symbols_in("2026-10") == 501


def test_a_lower_allowance_in_the_settings_is_kept(
    prices: Make, settings: Settings, store: DisclosureStore
) -> None:
    lower = settings.model_copy(update={"prices": PricesConfig(max_symbols_per_month=1)})
    free, replay = prices(
        {
            url("BBBYQ", "2022-08-15", "2022-08-22"): Recorded(body=BBBYQ_2022),
            url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY),
        },
        use=lower,
    )
    free.price(BED_BATH, "BBBYQ", date(2022, 8, 15), date(2022, 8, 22))
    with pytest.raises(PricingPaused, match="the 1 symbols of 2026-10"):
        free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert sent(replay) == [url("BBBYQ", "2022-08-15", "2022-08-22")]


def test_the_hourly_limit_pauses_pricing_instead_of_waiting(
    prices: Make, settings: Settings, store: DisclosureStore
) -> None:
    # One request an hour: the list takes it, so the next would wait an hour.
    hourly = settings.model_copy(update={"prices": PricesConfig(max_requests_per_hour=1)})
    free, replay = prices(
        {url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=NUKO_BODY)}, use=hourly
    )
    with pytest.raises(PricingPaused, match="limit allows the next request"):
        free.price(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert sent(replay) == []
    # Counted before the request: the pace held it back, so the place went unused — the safe side.
    assert store.price_symbols_in("2026-10") == 1


def test_a_list_the_hourly_limit_holds_back_pauses_pricing(
    settings: Settings, store: DisclosureStore
) -> None:
    # Two readers on one fetcher that allows one request an hour: the second's list waits.
    hourly = settings.model_copy(update={"prices": PricesConfig(max_requests_per_hour=1)})
    clock = FakeClock()
    fetcher = Fetcher(
        hourly, replay=Replay({LIST_URL: Recorded(body=LIST)}), clock=clock, sleep=clock.sleep
    )
    FreePrices(hourly, fetcher, store, now=lambda: NOW).listings()
    with pytest.raises(PricingPaused, match="limit allows the next request"):
        FreePrices(hourly, fetcher, store, now=lambda: NOW).listings()


# --- the key ------------------------------------------------------------------------------


def test_the_key_goes_in_a_header_and_never_in_a_url_a_log_line_or_an_error(
    prices: Make,
) -> None:
    free, replay = prices(
        {
            url("BBBYQ", "2022-08-15", "2022-08-22"): Recorded(body=BBBYQ_2022),
            url("TWTR", "2022-01-03", "2022-02-02"): Recorded(status=429),
        }
    )
    errors: list[str] = []
    with capture_logs() as logs:
        free.price(BED_BATH, "BBBYQ", date(2022, 8, 15), date(2022, 8, 22))
        for ticker, first in [("AAC", date(2015, 1, 5)), ("TWTR", date(2022, 1, 3))]:
            try:
                free.price("0001418091", ticker, first, first.replace(month=2, day=2))
            except (NotPriced, RateRefused) as exc:
                errors.append(repr(exc))
                errors.append(str(exc))
    assert len(errors) == 4
    assert all(KEY not in r.url for r in replay.seen)
    assert {r.headers["authorization"] for r in replay.seen} == {f"Token {KEY}"}
    assert not any(KEY in json.dumps(e, default=str) for e in logs)
    assert not any(KEY in e for e in errors)


# --- the store's allowance --------------------------------------------------------------------


def test_admitting_a_symbol_counts_it_once(store: DisclosureStore) -> None:
    october = ["2026-10"]
    assert store.admit_price_symbol(october, "BBBYQ", 2) is True
    assert store.admit_price_symbol(october, "BBBYQ", 2) is True
    assert store.price_symbols_in("2026-10") == 1
    assert store.admit_price_symbol(october, "NUKO", 2) is True
    assert store.admit_price_symbol(october, "TWTR", 2) is False
    assert store.admit_price_symbol(october, "NUKO", 2) is True
    assert store.price_symbols_in("2026-10") == 2


def test_a_symbol_counted_in_one_of_two_months_takes_a_place_only_in_the_other(
    store: DisclosureStore,
) -> None:
    assert store.count_price_symbol("2026-10", "NUKO")
    fill_month(store, "2026-11", 1)
    assert store.admit_price_symbol(["2026-10", "2026-11"], "NUKO", 2) is True
    assert (store.price_symbols_in("2026-10"), store.price_symbols_in("2026-11")) == (1, 2)
    # November is full now; October is not, but a new symbol needs a place in both.
    assert store.admit_price_symbol(["2026-10", "2026-11"], "BBBYQ", 2) is False
    assert store.price_symbols_in("2026-10") == 1


@pytest.mark.parametrize(
    "months, allowance",
    [(["2026-13"], 500), (["Oct 2026"], 500), (["2026-10"], 0), ([], 500)],
)
def test_a_malformed_month_or_allowance_is_refused(
    store: DisclosureStore, months: list[str], allowance: int
) -> None:
    with pytest.raises(ValueError):
        store.admit_price_symbol(months, "NUKO", allowance)
    assert store.price_symbols_in("2026-10") == 0


def test_one_months_string_is_not_taken_for_a_list_of_months(store: DisclosureStore) -> None:
    with pytest.raises(TypeError, match="not one month's string"):
        store.admit_price_symbol("2026-10", "NUKO", 500)


# --- sessions as traded, for the selection's stage 2 (candidates t10) -------------------------


def test_a_recorded_answer_gives_each_sessions_close_and_volume_as_traded() -> None:
    bars, skipped = read_traded(NUKO_BODY)
    assert skipped == 0
    by_day = {b.session: (b.close, b.volume) for b in bars}
    # Before the 10-for-1 split, the close and the volume in the shares of the day; after it, in
    # the new shares. Close × volume is what traded either way: $49.9 billion on 7 June.
    assert by_day[date(2024, 6, 7)] == (1208.88, 41_238_580)
    assert by_day[date(2024, 6, 10)] == (121.79, 308_134_791)
    assert len(bars) == 6


@pytest.mark.parametrize(
    "change",
    [
        {"close": 0},
        {"close": None},
        {"volume": -1},
        {"volume": None},
        {"volume": "100"},
        {"volume": True},
        {"volume": float("inf")},
        {"date": "not a date"},
    ],
)
def test_a_session_without_a_usable_close_or_volume_is_left_out(change: dict[str, object]) -> None:
    # Hand-built from the first recorded bar: the recording has no such session.
    rows = json.loads(NUKO_BODY)
    rows[0].update(change)
    bars, skipped = read_traded(json.dumps(rows).encode())
    assert (len(bars), skipped) == (5, 1)


def test_a_session_in_which_nothing_traded_is_kept() -> None:
    rows = json.loads(NUKO_BODY)
    rows[0]["volume"] = 0
    bars, _ = read_traded(json.dumps(rows).encode())
    assert bars[0].volume == 0


def test_sessions_as_traded_repeat_and_refuse_as_bars_do() -> None:
    rows = json.loads(NUKO_BODY)
    bars, skipped = read_traded(json.dumps([*rows, rows[0], "not a bar"]).encode())
    assert (len(bars), skipped) == (6, 2)
    changed = {**rows[0], "volume": rows[0]["volume"] + 1}
    with pytest.raises(ValueError, match="two different bars for 2024-06-05"):
        read_traded(json.dumps([*rows, changed]).encode())
    with pytest.raises(ValueError, match="not a list of bars"):
        read_traded(b'{"detail": "Not found."}')


def test_sessions_as_traded_are_counted_against_the_month_and_never_stored(
    prices: Make, store: DisclosureStore
) -> None:
    free, replay = prices({url("NUKO", "2024-06-06", "2024-06-11"): Recorded(body=NUKO_BODY)})
    with capture_logs() as logs:
        traded = free.traded(KESTREL, "nuko", date(2024, 6, 6), date(2024, 6, 11))
    assert sent(replay) == [url("NUKO", "2024-06-06", "2024-06-11")]
    # The answer's first and last sessions lie outside the window asked for.
    assert [b.session for b in traded.bars] == [
        date(2024, 6, 6), date(2024, 6, 7), date(2024, 6, 10), date(2024, 6, 11)
    ]
    assert (traded.ticker, traded.filed_ticker, traded.skipped) == ("NUKO", "NUKO", 2)
    assert store.price_symbols_in("2026-10") == 1
    assert bars_in(store, KESTREL) == []
    assert [e for e in logs if e["event"] == "free_sessions_read"] == [
        {
            "event": "free_sessions_read",
            "log_level": "info",
            "instrument": KESTREL,
            "ticker": "NUKO",
            "filed_ticker": "NUKO",
            "sessions": 4,
            "first": "2024-06-06",
            "last": "2024-06-11",
            "skipped": 2,
        }
    ]


def test_sessions_as_traded_are_refused_and_paused_as_bars_are(
    prices: Make, store: DisclosureStore
) -> None:
    free, replay = prices({url("NUKO", "2026-09-15", "2026-10-12"): Recorded(body=NUKO_BODY)})
    with pytest.raises(NotPriced, match="no bars between 2026-09-15 and 2026-10-12"):
        free.traded(KESTREL, "NUKO", date(2026, 9, 15), date(2026, 10, 12))
    with pytest.raises(NotPriced, match="does not list it"):
        free.traded(KESTREL, "ZZZZ", date(2026, 9, 15), date(2026, 10, 12))
    fill_month(store, "2026-10", 499)
    with pytest.raises(PricingPaused, match="500 symbols of 2026-10"):
        free.traded(BED_BATH, "BBBYQ", date(2022, 8, 15), date(2022, 8, 22))
    assert sent(replay) == [url("NUKO", "2026-09-15", "2026-10-12")]


def test_sessions_as_traded_that_are_not_bars_refuse_that_company(prices: Make) -> None:
    free, _ = prices({url("NUKO", "2024-06-05", "2024-06-12"): Recorded(body=b"<html>")})
    with pytest.raises(NotPriced, match="not JSON") as refused:
        free.traded(KESTREL, "NUKO", date(2024, 6, 5), date(2024, 6, 12))
    assert refused.value.symbol_spent is True
