"""Living or vanished, and shares outstanding (Iter 4 t10; CONTEXT.md: living / vanished company;
sad.md §4, §8 *Size class*; the owner's decision O9).

Runs on recorded SEC responses (tests/fixtures/sec/README.md): the current ticker map cut down to a
dozen companies, and two companies' cover-page share counts. No network; the store is a fresh
``disclosures.db`` per test.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from datetime import date
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from trading_agent.config import Settings, build_settings
from trading_agent.fetch import Fetcher, RateRefused, Recorded, Refused, Replay
from trading_agent.sec import shares, tickers
from trading_agent.sec.filing import UNJUDGED, why
from trading_agent.state.disclosure_store import DisclosureStore, Issuer
from trading_agent.state.migrations import apply_disclosures_migrations

from .conftest import TEST_CONTACT

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec" / "tickers"
MAP = (FIXTURES / "company_tickers_exchange-cut.json").read_bytes()
KODIAK, HERITAGE, ALPHABET = "0001468748", "0000849145", "0001652044"
# Boston Private Financial Holdings: insiders bought in 2013, the company was acquired in 2021,
# and today's map no longer lists it.
BOSTON_PRIVATE = "0000821127"
COUNTS = {
    KODIAK: (FIXTURES / "CIK0001468748-dei-shares.json").read_bytes(),
    HERITAGE: (FIXTURES / "CIK0000849145-dei-shares.json").read_bytes(),
}
# Alphabet reports its cover-page count per share class only; its balance sheet gives one total.
ALPHABET_BALANCE_SHEET = (FIXTURES / "CIK0001652044-us-gaap-shares.json").read_bytes()
TODAY = date(2026, 10, 12)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


Routes = dict[str, Recorded | Sequence[Recorded]]
FetcherFor = Callable[[Routes], tuple[Fetcher, Replay]]


@pytest.fixture
def settings(valid_yaml: Path, env_file: Path) -> Settings:
    return build_settings(valid_yaml, env_file)


@pytest.fixture
def fetcher_for(settings: Settings) -> FetcherFor:
    def _make(routes: Routes) -> tuple[Fetcher, Replay]:
        clock = FakeClock()
        replay = Replay(routes)
        return Fetcher(settings, replay=replay, clock=clock, sleep=clock.sleep), replay

    return _make


@pytest.fixture
def store(tmp_path: Path) -> Iterator[DisclosureStore]:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as s:
        yield s


@pytest.fixture
def short_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorded map is cut to a dozen companies; the real one lists about 10,000."""
    monkeypatch.setattr(tickers, "_MIN_COMPANIES", 1)


def issuer(cik: str, name: str, ticker: str | None, map_date: date) -> Issuer:
    return Issuer(cik=cik, name=name, ticker=ticker, exchange=None, map_date=map_date)


def rows(store: DisclosureStore, sql: str) -> list[tuple[object, ...]]:
    return [tuple(r) for r in store.conn.execute(sql).fetchall()]


# --- the ticker map -------------------------------------------------------------------------------


@pytest.mark.usefixtures("short_map")
def test_the_map_keeps_a_companys_first_ticker() -> None:
    listed = tickers.read_map(MAP).listed
    # Alphabet is listed four times — GOOGL, GOOG, and two more; the first is kept.
    assert listed[ALPHABET].ticker == "GOOGL"
    assert listed[KODIAK] == tickers.Listing(
        cik=KODIAK, name="Kodiak Sciences Inc.", ticker="KOD", exchange="Nasdaq"
    )
    # A company with no exchange in the map keeps None.
    assert listed["0001362988"].exchange is None
    assert BOSTON_PRIVATE not in listed


def test_a_map_far_shorter_than_the_real_one_is_refused() -> None:
    # Applied, a truncated or emptied answer would mark every stored company vanished at once.
    with pytest.raises(tickers.MapUnreadable, match="lists 10 companies"):
        tickers.read_map(MAP)
    with pytest.raises(tickers.MapUnreadable, match="lists 10 companies"):
        tickers.read_listings(MAP)


@pytest.mark.usefixtures("short_map")
def test_every_row_of_the_map_is_kept_in_its_order_for_the_universe() -> None:
    # The candidates' universe chooses a company's common stock among all its tickers.
    every = tickers.read_listings(MAP)
    alphabet = [r.ticker for r in every.rows if r.cik == ALPHABET]
    assert len(alphabet) == 4 and alphabet[:2] == ["GOOGL", "GOOG"]
    assert len(every.rows) > len(tickers.read_map(MAP).listed)
    assert every.skipped == 0


@pytest.mark.parametrize(
    "body",
    [b"<html>maintenance</html>", b'{"fields": ["cik"], "data": []}', b'{"data": [[1, "x"]]}'],
)
@pytest.mark.usefixtures("short_map")
def test_a_map_that_is_not_one_is_refused(body: bytes) -> None:
    with pytest.raises(tickers.MapUnreadable):
        tickers.read_map(body)


@pytest.mark.usefixtures("short_map")
def test_a_company_dropped_from_the_map_becomes_vanished_with_the_maps_date(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers(
        [
            issuer(KODIAK, "Kodiak Sciences Inc.", None, UNJUDGED),  # first met in a filing
            issuer(HERITAGE, "Heritage Global Inc.", "HGBL", date(2026, 10, 1)),
            issuer(
                BOSTON_PRIVATE, "BOSTON PRIVATE FINANCIAL HOLDINGS INC", "BPFH", date(2020, 6, 1)
            ),
        ]
    )
    fetcher, replay = fetcher_for({tickers.MAP_URL: Recorded(body=MAP)})
    with capture_logs() as logs:
        got = tickers.refresh(fetcher, store, TODAY)
    assert got == tickers.Applied(
        living=2, vanished=1, newly_vanished=1, newly_living=1, newer=0, skipped_rows=0
    )
    assert rows(
        store, "SELECT cik, name, ticker, exchange, map_date FROM issuers ORDER BY cik"
    ) == [
        (BOSTON_PRIVATE, "BOSTON PRIVATE FINANCIAL HOLDINGS INC", None, None, "2026-10-12"),
        (HERITAGE, "Heritage Global Inc.", "HGBL", "Nasdaq", "2026-10-12"),
        (KODIAK, "Kodiak Sciences Inc.", "KOD", "Nasdaq", "2026-10-12"),
    ]
    (event,) = [e for e in logs if e["event"] == "ticker_map_applied"]
    assert (event["map_date"], event["newly_vanished"]) == ("2026-10-12", 1)
    # Only the companies already stored: the map's others are not stored.
    assert rows(store, "SELECT COUNT(*) FROM issuers") == [(3,)]
    assert TEST_CONTACT in replay.seen[0].headers["user-agent"]


@pytest.mark.usefixtures("short_map")
def test_applying_the_same_map_again_changes_nothing(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers([issuer(KODIAK, "Kodiak Sciences Inc.", None, UNJUDGED)])
    for _ in range(2):
        fetcher, _ = fetcher_for({tickers.MAP_URL: Recorded(body=MAP)})
        got = tickers.refresh(fetcher, store, TODAY)
    assert got == tickers.Applied(
        living=1, vanished=0, newly_vanished=0, newly_living=0, newer=0, skipped_rows=0
    )


# --- shares outstanding ---------------------------------------------------------------------------


def test_cover_page_counts_are_read_with_their_cover_and_filing_dates() -> None:
    got = shares.read_shares(COUNTS[KODIAK], KODIAK, "COVER")
    assert len(got.rows) == 32
    latest = got.rows[-1]
    assert (latest.as_of, latest.filed_date, latest.shares, latest.accession) == (
        date(2026, 8, 6),
        date(2026, 8, 13),
        62849457.0,
        "0001193125-26-349251",
    )
    assert (got.conflicting, got.unusable) == ((), 0)


def test_a_count_filed_before_its_own_cover_date_is_left_out() -> None:
    # Heritage's 10-K of 8 March 2021 gives 31 March as the count's date: swapped, or mistyped.
    # Kept, it would let a purchase in between use a count that was not public yet (O9).
    got = shares.read_shares(COUNTS[HERITAGE], HERITAGE, "COVER")
    assert got.unusable == 1
    assert all(r.filed_date >= r.as_of for r in got.rows)
    assert date(2021, 3, 31) not in {r.as_of for r in got.rows}
    # A correction is a row of its own, from its own filing date.
    assert (date(2012, 8, 7), date(2012, 8, 30)) in {(r.as_of, r.filed_date) for r in got.rows}


def answer(cik: int, *facts: dict[str, object]) -> bytes:
    return json.dumps({"cik": cik, "units": {"shares": list(facts)}}).encode()


def fact(
    end: str, filed: str, val: object, accn: str = "0000000001-26-000001"
) -> dict[str, object]:
    return {"end": end, "filed": filed, "val": val, "accn": accn, "form": "10-Q"}


def test_two_counts_for_one_cover_and_filing_date_are_both_left_out() -> None:
    got = shares.read_shares(
        answer(
            1,
            fact("2026-06-30", "2026-08-01", 100),
            fact("2026-06-30", "2026-08-01", 200, "0000000001-26-000002"),
            fact("2026-06-30", "2026-08-01", 100, "0000000001-26-000003"),
            fact("2026-03-31", "2026-05-01", 90),
            fact("2026-03-31", "2026-05-01", 0),
            fact("bad", "2026-05-01", 90),
        ),
        "0000000001",
        "COVER",
    )
    assert [(r.as_of, r.shares, r.accession) for r in got.rows] == [
        (date(2026, 3, 31), 90.0, "0000000001-26-000001")
    ]
    assert got.conflicting == ((date(2026, 6, 30), date(2026, 8, 1)),)
    assert got.unusable == 2


@pytest.mark.parametrize(
    "body", [b"<html>", b'{"cik": 2, "units": {}}', b'{"units": {}}', b'{"cik": 1, "units": 3}']
)
def test_an_answer_that_is_not_the_companys_is_refused(body: bytes) -> None:
    with pytest.raises(shares.SharesUnreadable):
        shares.read_shares(body, "0000000001", "COVER")


def test_shares_are_stored_per_date_and_the_balance_sheet_stands_in_for_a_missing_cover(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers(
        [
            issuer(KODIAK, "Kodiak Sciences Inc.", "KOD", TODAY),
            issuer(HERITAGE, "Heritage Global Inc.", "HGBL", TODAY),
            issuer(ALPHABET, "Alphabet Inc.", "GOOGL", TODAY),
        ]
    )
    routes: Routes = {
        shares.concept_url(KODIAK): Recorded(body=COUNTS[KODIAK]),
        shares.concept_url(HERITAGE): Recorded(body=COUNTS[HERITAGE]),
        # Synthetic: their balance sheets would only stand in for reports with no cover count.
        shares.balance_sheet_url(KODIAK): Recorded(status=404),
        shares.balance_sheet_url(HERITAGE): Recorded(status=404),
        # A company reporting its count per share class has no single cover-page count, so its
        # balance sheet's stands in (tracker O16).
        shares.concept_url(ALPHABET): Recorded(status=404),
        shares.balance_sheet_url(ALPHABET): Recorded(body=ALPHABET_BALANCE_SHEET),
    }
    fetcher, replay = fetcher_for(routes)
    with capture_logs() as logs:
        got = shares.collect(fetcher, store, [KODIAK, HERITAGE, ALPHABET])
    # Heritage's 62 counts less the one filed before its own cover date; Alphabet's 88 balance-sheet
    # facts less one repeated for the same dates.
    assert got == shares.Collected(
        companies=3,
        new_counts=32 + 61 + 87,
        balance_sheet=1,
        not_reported=0,
        conflicting=0,
        unusable=1,
    )
    # t10's example: 12.23 billion at 30 June 2026, filed 23 July.
    assert rows(
        store,
        "SELECT as_of, filed_date, shares, basis FROM shares_outstanding "
        f"WHERE issuer_cik = '{ALPHABET}' ORDER BY as_of DESC, filed_date DESC LIMIT 1",
    ) == [("2026-06-30", "2026-07-23", 12_230_000_000.0, "BALANCE_SHEET")]
    assert rows(
        store,
        f"SELECT DISTINCT basis FROM shares_outstanding WHERE issuer_cik != '{ALPHABET}'",
    ) == [("COVER",)]
    # Two requests a company: the cover page, and the balance sheet.
    assert len(replay.seen) == 6
    assert rows(
        store,
        f"SELECT as_of, filed_date, shares FROM shares_outstanding WHERE issuer_cik = '{KODIAK}' "
        "ORDER BY as_of DESC LIMIT 1",
    ) == [("2026-08-06", "2026-08-13", 62849457.0)]
    (summary,) = [e for e in logs if e["event"] == "shares_outstanding_collected"]
    assert summary["finished"] is True
    assert all(TEST_CONTACT in seen.headers["user-agent"] for seen in replay.seen)

    fetcher, _ = fetcher_for(routes)
    again = shares.collect(fetcher, store, [KODIAK, HERITAGE, ALPHABET])
    assert (again.new_counts, again.balance_sheet, again.not_reported) == (0, 1, 0)


def test_the_balance_sheet_stands_in_report_by_report(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    # A company that gave a cover-page count until 2021, and per class only since: a 2026 purchase
    # must not be sized from the stale 2021 count (review of PR #60).
    store.add_issuers([issuer("0000000001", "Test Company", "TEST", TODAY)])
    old, new = "0000000001-21-000001", "0000000001-26-000001"
    cover = answer(1, fact("2021-07-20", "2021-08-01", 100, old))
    balance = answer(
        1,
        fact("2021-06-30", "2021-08-01", 99, old),  # the same report as the cover count: not used
        fact("2026-06-30", "2026-08-01", 150, new),  # a report with no cover count: used
    )
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): Recorded(body=cover),
            shares.balance_sheet_url("0000000001"): Recorded(body=balance),
        }
    )
    got = shares.collect(fetcher, store, ["0000000001"])
    assert (got.new_counts, got.balance_sheet, got.not_reported) == (2, 1, 0)
    assert rows(store, "SELECT as_of, shares, basis FROM shares_outstanding ORDER BY as_of") == [
        ("2021-07-20", 100.0, "COVER"),
        ("2026-06-30", 150.0, "BALANCE_SHEET"),
    ]


def test_a_cover_count_wins_over_a_balance_sheet_count_on_the_same_dates(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    # Two reports filed the same day, one with a cover count, one without, whose balance sheet is
    # dated the same day as the cover: one count per dates, and the cover's is kept.
    store.add_issuers([issuer("0000000001", "Test Company", "TEST", TODAY)])
    cover = answer(1, fact("2026-06-30", "2026-08-01", 100, "0000000001-26-000001"))
    balance = answer(1, fact("2026-06-30", "2026-08-01", 120, "0000000001-26-000002"))
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): Recorded(body=cover),
            shares.balance_sheet_url("0000000001"): Recorded(body=balance),
        }
    )
    got = shares.collect(fetcher, store, ["0000000001"])
    assert (got.new_counts, got.balance_sheet) == (1, 0)
    assert rows(store, "SELECT shares, basis FROM shares_outstanding") == [(100.0, "COVER")]


def test_a_cover_conflict_leaves_the_company_unsized_and_counted(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    # Two cover counts for one report and nothing else: neither is kept, the balance sheet has none,
    # and the company is counted as reporting no usable count.
    store.add_issuers([issuer("0000000001", "Test Company", "TEST", TODAY)])
    cover = answer(
        1,
        fact("2026-06-30", "2026-08-01", 100),
        fact("2026-06-30", "2026-08-01", 200, "0000000001-26-000002"),
    )
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): Recorded(body=cover),
            shares.balance_sheet_url("0000000001"): Recorded(status=404),
        }
    )
    got = shares.collect(fetcher, store, ["0000000001"])
    assert (got.new_counts, got.conflicting, got.not_reported) == (0, 1, 1)


@pytest.mark.parametrize(
    "balance_sheet",
    [Recorded(status=404), Recorded(body=answer(1))],
    ids=["not reported", "no counts"],
)
def test_a_company_with_neither_count_stores_nothing(
    fetcher_for: FetcherFor, store: DisclosureStore, balance_sheet: Recorded
) -> None:
    # A fund, say: no cover-page count, and no balance-sheet count either, or none at all in it.
    store.add_issuers([issuer("0000000001", "Test Fund", "TSTF", TODAY)])
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): Recorded(status=404),
            shares.balance_sheet_url("0000000001"): balance_sheet,
        }
    )
    got = shares.collect(fetcher, store, ["0000000001"])
    assert (got.new_counts, got.balance_sheet, got.not_reported) == (0, 0, 1)
    assert rows(store, "SELECT COUNT(*) FROM shares_outstanding") == [(0,)]


def test_a_cover_answer_with_no_usable_count_falls_back_to_the_balance_sheet(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers([issuer("0000000001", "Test Company", "TEST", TODAY)])
    cover = answer(1, fact("2026-06-30", "2026-08-01", 0))  # no positive count: unusable
    balance = answer(1, fact("2026-06-30", "2026-08-01", 100))
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): Recorded(body=cover),
            shares.balance_sheet_url("0000000001"): Recorded(body=balance),
        }
    )
    got = shares.collect(fetcher, store, ["0000000001"])
    assert (got.new_counts, got.balance_sheet, got.unusable) == (1, 1, 1)
    assert rows(store, "SELECT shares, basis FROM shares_outstanding") == [
        (100.0, "BALANCE_SHEET")
    ]


def test_a_count_that_disagrees_with_the_stored_one_is_kept_as_it_was(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers([issuer("0000000001", "Test Company", "TEST", TODAY)])
    first = answer(1, fact("2026-06-30", "2026-08-01", 100))
    later = answer(1, fact("2026-06-30", "2026-08-01", 101), fact("2026-09-30", "2026-11-01", 110))
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): [Recorded(body=first), Recorded(body=later)],
            shares.balance_sheet_url("0000000001"): Recorded(status=404),
        }
    )
    shares.collect(fetcher, store, ["0000000001"])
    with capture_logs() as logs:
        got = shares.collect(fetcher, store, ["0000000001"])
    # The stored count stays; the company's other, unrelated count is still stored.
    assert (got.new_counts, got.conflicting) == (1, 1)
    assert rows(store, "SELECT as_of, shares FROM shares_outstanding ORDER BY as_of") == [
        ("2026-06-30", 100.0),
        ("2026-09-30", 110.0),
    ]
    (event,) = [e for e in logs if e["log_level"] == "warning"]
    assert (event["event"], event["as_of"]) == ("shares_outstanding_conflict", "2026-06-30")


def test_conflicting_counts_in_one_answer_are_logged(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers([issuer("0000000001", "Test Company", "TEST", TODAY)])
    body = answer(1, fact("2026-06-30", "2026-08-01", 100), fact("2026-06-30", "2026-08-01", 200))
    fetcher, _ = fetcher_for(
        {
            shares.concept_url("0000000001"): Recorded(body=body),
            shares.balance_sheet_url("0000000001"): Recorded(status=404),
        }
    )
    with capture_logs() as logs:
        got = shares.collect(fetcher, store, ["0000000001"])
    assert (got.new_counts, got.conflicting) == (0, 1)
    (event,) = [e for e in logs if e["event"] == "shares_outstanding_conflict"]
    assert (event["as_of"], event["filed_date"]) == ("2026-06-30", "2026-08-01")


@pytest.mark.parametrize(
    ("answer_", "error"),
    [(Recorded(status=403), Refused), (Recorded(status=429), RateRefused)],
)
def test_a_refusal_other_than_not_reported_fails_the_step(
    fetcher_for: FetcherFor, store: DisclosureStore, answer_: Recorded, error: type[Exception]
) -> None:
    fetcher, _ = fetcher_for({shares.concept_url(KODIAK): answer_})
    with capture_logs() as logs, pytest.raises(error):
        shares.collect(fetcher, store, [KODIAK])
    (summary,) = [e for e in logs if e["event"] == "shares_outstanding_collected"]
    assert summary["finished"] is False


@pytest.mark.usefixtures("short_map")
def test_a_row_that_is_not_a_company_costs_only_itself() -> None:
    document = json.loads(MAP)
    document["data"].append([1, None, None, "Nasdaq"])
    document["data"].append(["not a CIK", "Test Company", "TEST", "NYSE"])
    got = tickers.read_map(json.dumps(document).encode())
    assert (len(got.listed), got.skipped) == (10, 2)


@pytest.mark.usefixtures("short_map")
def test_a_map_older_than_the_stored_judgement_changes_nothing(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    store.add_issuers([issuer(BOSTON_PRIVATE, "BOSTON PRIVATE", "BPFH", date(2026, 10, 13))])
    fetcher, _ = fetcher_for({tickers.MAP_URL: Recorded(body=MAP)})
    got = tickers.refresh(fetcher, store, TODAY)
    assert (got.newer, got.vanished, got.newly_vanished) == (1, 0, 0)
    assert rows(store, "SELECT ticker, map_date FROM issuers") == [("BPFH", "2026-10-13")]


@pytest.mark.parametrize("value", [True, "100", None])
def test_a_count_that_is_not_a_number_is_left_out(value: object) -> None:
    body = answer(1, fact("2026-06-30", "2026-08-01", value))
    got = shares.read_shares(body, "0000000001", "COVER")
    assert (got.rows, got.unusable) == ((), 1)


def test_an_exception_without_a_message_is_still_described() -> None:
    assert why(ValueError()) == "ValueError"
    assert why(ValueError("first\nsecond")) == "ValueError: first"
