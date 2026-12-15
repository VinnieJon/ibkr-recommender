"""Insider history from the SEC's quarterly data sets, and acceptance times per filing (Iter 4 t08;
research.md §3, §4; CONTEXT.md: insider purchase).

Runs on recorded SEC responses (tests/fixtures/sec/README.md): the real data sets page, one quarter
cut down to nine filings chosen for their cases, and three filing headers. No network; the store
is a fresh ``disclosures.db`` per test.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from trading_agent.config import Settings, build_settings
from trading_agent.fetch import Fetcher, RateRefused, Recorded, Refused, Replay, Unreachable
from trading_agent.scoring.exclusions import describes_offering
from trading_agent.sec import acceptance, bulk, filing
from trading_agent.sec.edgar import HeaderUnreadable, accepted_at, header_url
from trading_agent.sec.filing import Facts, Stored, save
from trading_agent.state.disclosure_store import DisclosureStore, Filing, Insider, Issuer
from trading_agent.state.migrations import apply_disclosures_migrations

from .conftest import TEST_CONTACT

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
PAGE = (FIXTURES / "data-sets-page.html").read_bytes()
Q3 = (FIXTURES / "2026q3_form345-cut.zip").read_bytes()
HEADERS = {path.name.split(".")[0]: path.read_bytes() for path in FIXTURES.glob("*.hdr.sgml")}

Q3_URL = (
    "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/"
    "2026q3_form345.zip"
)
Q2_URL = Q3_URL.replace("2026q3", "2026q2")

# The cut quarter's filings, by what each one shows.
JOINT = "0001193125-26-409127"  # six owners, every one a director by deputization; 22 purchases
MIXED = "0000947871-26-000910"  # purchases among conversions; five owners; bought in the IPO
PLAIN = "0001193125-26-407271"  # one director; footnotes on the price and on the ownership
BOTH = "0001193125-26-396890"  # a director and officer: one purchase, three sales
AMENDED = "0001493152-26-043251"  # a 4/A by an officer; an RSU note on the holding after it
TEN_PERCENT = "0001045463-26-000018"  # a purchase by an owner of more than 10% and nothing else
SALES = "0002092936-26-000006"  # an officer's sale
FORM_5 = "0001493152-26-035578"  # a Form 5 with a purchase
DISPOSED = "0001193125-26-408652"  # coded P, but disposed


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


@pytest.fixture(scope="module")
def q3() -> Facts:
    return bulk.read_quarter(Q3)


def ciks(people: Sequence[Insider]) -> set[str]:
    return {p.cik for p in people}


def all_but_last_two(store: DisclosureStore) -> None:
    """Every listed quarter marked loaded except 2026Q2 and 2026Q3, so a load asks only for them."""
    for quarter in bulk.quarters(PAGE)[:-2]:
        store.record_bulk_quarter(quarter.name, 0)


def rows(store: DisclosureStore, sql: str) -> list[tuple[object, ...]]:
    return [tuple(r) for r in store.conn.execute(sql).fetchall()]


def rezipped(body: bytes, replace: dict[str, Callable[[str], str]]) -> bytes:
    """The quarter's zip with some members' text rewritten."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(body)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            text = source.read(info).decode("utf-8")
            target.writestr(info.filename, replace.get(info.filename, lambda t: t)(text))
    return out.getvalue()


# --- the data sets page -------------------------------------------------------------------------


def test_the_page_lists_every_quarter_from_2013_in_order() -> None:
    listed = bulk.quarters(PAGE)
    assert listed[0].name == "2013Q1"  # labels for 2016 need 2013-2015 (PRD N2, CONTEXT.md)
    assert listed[-1].name == "2026Q3"
    assert len(listed) == 4 * 13 + 3
    assert [q.name for q in listed] == sorted(q.name for q in listed)
    # The two newest live in another folder: read from the page, never built from a pattern.
    assert listed[-1].url == Q3_URL
    assert listed[0].url == (
        "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/"
        "2013q1_form345.zip"
    )


def test_a_quarter_knows_where_the_daily_index_takes_over() -> None:
    ends = {q.name: q.end for q in bulk.quarters(PAGE) if q.name.startswith("2024")}
    assert ends == {
        "2024Q1": date(2024, 3, 31),
        "2024Q2": date(2024, 6, 30),
        "2024Q3": date(2024, 9, 30),
        "2024Q4": date(2024, 12, 31),
    }


def test_a_page_without_a_quarter_fails_the_step() -> None:
    with pytest.raises(bulk.DataSetUnreadable, match="links no quarter"):
        bulk.quarters(b"<html>maintenance</html>")


# --- reading a quarter: what is kept --------------------------------------------------------------


def test_only_filings_with_a_purchase_by_a_director_or_officer_are_stored(q3: Facts) -> None:
    assert sorted(f.accession for f in q3.filings) == sorted([JOINT, MIXED, PLAIN, BOTH, AMENDED])
    assert sorted(i.cik for i in q3.issuers) == sorted(f.issuer_cik for f in q3.filings)
    # The owner of more than 10% is neither director nor officer: nothing of theirs is stored.
    assert "0001045463" not in ciks(q3.insiders)
    assert q3.no_insider == 1
    assert all(p.accession != TEN_PERCENT for p in q3.purchases)


def test_an_amended_filing_is_stored_as_4a(q3: Facts) -> None:
    by_accession = {f.accession: f for f in q3.filings}
    assert by_accession[AMENDED].form_type == "4/A"
    assert by_accession[PLAIN].form_type == "4"
    assert by_accession[AMENDED].filed_date == date(2026, 9, 18)
    # History has no acceptance time until it is fetched per filing.
    assert all(f.accepted_at is None for f in q3.filings)


def test_a_new_company_is_stored_unjudged_until_a_ticker_map_reads_it(q3: Facts) -> None:
    assert {i.cik: i for i in q3.issuers}["0000849145"] == Issuer(
        cik="0000849145",
        name="Heritage Global Inc.",
        ticker=None,
        exchange=None,
        map_date=date.min,  # judged by no map yet: the first map of any date replaces it
    )


def test_a_plain_purchase_carries_its_own_footnotes_but_not_the_holdings(q3: Facts) -> None:
    (purchase,) = [p for p in q3.purchases if p.accession == PLAIN]
    assert (purchase.line_no, purchase.owner_cik, purchase.role) == (1, "0001248150", "DIRECTOR")
    assert (purchase.transaction_date, purchase.shares, purchase.price) == (
        date(2026, 9, 25),
        300000.0,
        1.33,
    )
    assert purchase.ticker_as_filed == "HGBL"
    assert purchase.held_in_paper is None  # history says nothing about holdings at the time
    assert purchase.footnotes is not None
    # The coding's note and the price's, in that order; the ownership's note is not the purchase's.
    assert purchase.footnotes.startswith("The reported shares were purchased by Inductive Capital")
    assert "Nasdaq closing price on 9/24/2026" in purchase.footnotes
    assert "held directly by Inductive Capital LP" not in purchase.footnotes


def test_a_note_on_the_holding_after_the_purchase_never_reads_as_an_offering(q3: Facts) -> None:
    # The 4/A's second footnote, on the shares owned after it, says "restricted stock units ...
    # consisting of", which the offering words match. It describes the holding, not the purchase.
    (purchase,) = [p for p in q3.purchases if p.accession == AMENDED]
    assert purchase.role == "OFFICER"
    assert purchase.footnotes is not None
    assert purchase.footnotes.startswith("This amended Form 4 amends the original filing")
    assert "restricted stock units" not in purchase.footnotes
    assert not describes_offering(purchase.footnotes)


def test_a_joint_filing_gives_each_line_to_the_lowest_cik_director(q3: Facts) -> None:
    lines = sorted((p for p in q3.purchases if p.accession == JOINT), key=lambda p: p.line_no)
    assert [p.line_no for p in lines] == list(range(1, 23))
    assert {p.owner_cik for p in lines} == {"0001087939"}  # of six, every one a director
    # Numbered as the Form 4 lists them: the first line is 186 shares on the 28th, the last 1,416
    # on the 29th — not the order of the data set's rows.
    assert (lines[0].shares, lines[0].transaction_date) == (186.0, date(2026, 9, 28))
    assert (lines[-1].shares, lines[-1].transaction_date) == (1416.0, date(2026, 9, 29))
    # Every owner reported the trade, so every one traded that month.
    owners = {"0001551139", "0001263508", "0001087939", "0001087940", "0001363364", "0001580575"}
    assert owners <= ciks(q3.insiders)
    assert {(m.owner_cik, m.year, m.month) for m in q3.trade_months} >= {
        (cik, 2026, 9) for cik in owners
    }


def test_lines_are_numbered_among_every_code_of_the_filing(q3: Facts) -> None:
    # Eleven non-derivative lines, eight of them conversions: the purchases are the 5th, 10th, 11th.
    lines = sorted(p.line_no for p in q3.purchases if p.accession == MIXED)
    assert lines == [5, 10, 11]
    assert {p.owner_cik for p in q3.purchases if p.accession == MIXED} == {"0001055951"}


def test_a_director_and_officer_is_both_and_every_open_market_month_counts(q3: Facts) -> None:
    (purchase,) = [p for p in q3.purchases if p.accession == BOTH]
    assert purchase.role == "BOTH"
    months = {(m.year, m.month) for m in q3.trade_months if m.owner_cik == "0001724190"}
    assert months == {(2026, 6), (2026, 9)}  # the purchase in June, the sales in September


def test_a_sale_or_a_form_5_marks_the_month_and_stores_no_purchase(q3: Facts) -> None:
    assert all(p.accession not in {SALES, FORM_5, DISPOSED} for p in q3.purchases)
    months = {(m.owner_cik, m.year, m.month) for m in q3.trade_months}
    assert ("0002092936", 2026, 9) in months  # the officer's sale
    assert ("0001959579", 2025, 3) in months  # the Form 5's purchase, made in March 2025
    assert "0001960460" not in ciks(q3.insiders)  # the Form 5's other owner, 10% only
    # Coded P but disposed: a trade that month, never a purchase.
    assert ("0001183870", 2026, 9) in months
    assert q3.malformed == 1


def test_the_quarter_counts_its_open_market_lines(q3: Facts) -> None:
    # 22 + 3 + 1 + 4 + 1 + 1 + 1 + 1: every P and S line with a director or officer behind it.
    assert q3.trade_lines == 34


def test_a_malformed_submission_costs_only_itself() -> None:
    broken = rezipped(
        Q3, {"SUBMISSION.tsv": lambda t: t.replace("29-SEP-2026\t25-SEP-2026", "29-XXX-2026\t25")}
    )
    with capture_logs() as logs:
        got = bulk.read_quarter(broken)
    assert PLAIN not in {f.accession for f in got.filings}
    assert len(got.filings) == 4
    (event,) = [e for e in logs if e["event"] == "insider_filing_unreadable"]
    assert event["accession"] == PLAIN
    assert "FILING_DATE" in event["why"]


def test_a_year_no_month_can_name_costs_its_line_not_the_quarter(q3: Facts) -> None:
    # 2013Q2 holds a sale on '08-MAY-0013'; it stopped the first collection on the host (t23).
    def typo(text: str) -> str:
        return "\n".join(
            row.replace("25-SEP-2026", "25-SEP-0013") if row.startswith(f"{PLAIN}\t9076541") else row
            for row in text.split("\n")
        )

    with capture_logs() as logs:
        got = bulk.read_quarter(rezipped(Q3, {"NONDERIV_TRANS.tsv": typo}))
    assert PLAIN not in {p.accession for p in got.purchases}
    assert got.malformed == q3.malformed + 1 and len(got.filings) == 4
    (event,) = [e for e in logs if e["event"] == "insider_line_misdated"]
    assert (event["accession"], event["transaction_date"]) == (PLAIN, "0013-09-25")


def _filing_dates_rewritten(text: str) -> str:
    # Every filing's date in another format, as a change of the data set's would give.
    return re.sub(r"\t(\d{2})-([A-Z]{3})-(\d{4})\t", r"\t\3/\2/\1\t", text)


def test_a_quarter_most_of_whose_filings_cannot_be_read_fails_rather_than_loads_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Loaded, a quarter is never asked again: loaded empty, it would be lost for good.
    # The cut quarter holds nine filings with an open-market line.
    monkeypatch.setattr(filing, "UNREAD_MIN", 9)
    with pytest.raises(bulk.DataSetUnreadable, match="9 of the 9 filings"):
        bulk.read_quarter(rezipped(Q3, {"SUBMISSION.tsv": _filing_dates_rewritten}))


def test_a_quarter_with_too_few_filings_to_judge_loads_what_it_can() -> None:
    with capture_logs() as logs:
        got = bulk.read_quarter(rezipped(Q3, {"SUBMISSION.tsv": _filing_dates_rewritten}))
    assert got.filings == ()
    assert len([e for e in logs if e["event"] == "insider_filing_unreadable"]) == 9


@pytest.mark.parametrize(
    ("table", "old", "new", "why"),
    [
        ("NONDERIV_TRANS.tsv", f"{PLAIN}\t9076541", f"{PLAIN}\tX9076541", "NONDERIV_TRANS_SK"),
        ("REPORTINGOWNER.tsv", f"{PLAIN}\t0001248150", f"{PLAIN}\t12345678901", "an owner"),
    ],
)
def test_a_row_that_cannot_belong_to_its_filing_costs_only_that_filing(
    table: str, old: str, new: str, why: str
) -> None:
    with capture_logs() as logs:
        got = bulk.read_quarter(rezipped(Q3, {table: lambda t: t.replace(old, new)}))
    assert sorted(f.accession for f in got.filings) == sorted([JOINT, MIXED, BOTH, AMENDED])
    (event,) = [e for e in logs if e["event"] == "insider_filing_unreadable"]
    assert event["accession"] == PLAIN
    assert why in event["why"]


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (b"<html>not a zip</html>", "BadZipFile"),
        (rezipped(Q3, {}).replace(b"NONDERIV_TRANS.tsv", b"NONDERIV_TRANX.tsv"), "KeyError"),
    ],
)
def test_a_quarter_that_is_not_one_fails_the_step(body: bytes, why: str) -> None:
    with pytest.raises(bulk.DataSetUnreadable, match=why):
        bulk.read_quarter(body)


def test_a_member_far_larger_than_any_quarter_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bulk, "_MAX_MEMBER_BYTES", 1000)
    with pytest.raises(bulk.DataSetUnreadable, match="unpacks to"):
        bulk.read_quarter(Q3)


# --- loading: idempotent and resumable ------------------------------------------------------------


def test_a_recorded_quarter_loads_into_the_expected_rows(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    all_but_last_two(store)
    fetcher, replay = fetcher_for(
        {
            bulk.DATA_SETS_PAGE: Recorded(body=PAGE),
            Q2_URL: Recorded(body=Q3),
            Q3_URL: Recorded(body=Q3),
        }
    )
    with capture_logs() as logs:
        got = bulk.load(fetcher, store)
    # The same filings served for both quarters: the second stores nothing new.
    assert got == bulk.Loaded(
        quarters=("2026Q2", "2026Q3"),
        new_filings=5,
        new_purchases=22 + 3 + 1 + 1 + 1,
        new_trade_months=18,
        latest="2026Q3",
    )
    assert [e["new_purchases"] for e in logs if e["event"] == "insider_quarter_loaded"] == [28, 0]
    assert rows(store, "SELECT quarter, trade_rows FROM bulk_quarters WHERE trade_rows > 0") == [
        ("2026Q2", 34),
        ("2026Q3", 34),
    ]
    assert rows(
        store, f"SELECT form_type, accepted_at FROM filings WHERE accession = '{AMENDED}'"
    ) == [("4/A", None)]
    assert rows(store, "SELECT COUNT(*) FROM insiders") == [(17,)]
    assert rows(store, "SELECT COUNT(*) FROM issuers") == [(5,)]
    # Every request named the contact, as the SEC asks (sad.md §8).
    assert all(TEST_CONTACT in seen.headers["user-agent"] for seen in replay.seen)


def test_a_loaded_quarter_is_not_asked_again(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    for quarter in bulk.quarters(PAGE):
        store.record_bulk_quarter(quarter.name, 0)
    fetcher, replay = fetcher_for({bulk.DATA_SETS_PAGE: Recorded(body=PAGE)})
    got = bulk.load(fetcher, store)
    assert got == bulk.Loaded(
        quarters=(), new_filings=0, new_purchases=0, new_trade_months=0, latest="2026Q3"
    )
    assert [seen.url for seen in replay.seen] == [bulk.DATA_SETS_PAGE]


def test_a_load_stopped_halfway_resumes_at_the_next_quarter(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    all_but_last_two(store)
    fetcher, _ = fetcher_for(
        {
            bulk.DATA_SETS_PAGE: Recorded(body=PAGE),
            Q2_URL: Recorded(body=Q3),
            Q3_URL: Recorded(fails="network"),
        }
    )
    with capture_logs() as logs, pytest.raises(Unreachable):
        bulk.load(fetcher, store)
    assert "2026Q2" in store.loaded_quarters()
    assert "2026Q3" not in store.loaded_quarters()
    (summary,) = [e for e in logs if e["event"] == "insider_history_loaded"]
    assert (summary["finished"], summary["quarters"], summary["new_purchases"]) == (
        False,
        ["2026Q2"],
        28,
    )

    fetcher, replay = fetcher_for(
        {bulk.DATA_SETS_PAGE: Recorded(body=PAGE), Q3_URL: Recorded(body=Q3)}
    )
    got = bulk.load(fetcher, store)
    assert got.quarters == ("2026Q3",)
    assert [seen.url for seen in replay.seen] == [bulk.DATA_SETS_PAGE, Q3_URL]


def test_a_quarter_that_fails_to_read_stores_nothing_of_itself(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    all_but_last_two(store)
    fetcher, _ = fetcher_for(
        {
            bulk.DATA_SETS_PAGE: Recorded(body=PAGE),
            Q2_URL: Recorded(body=b"<html>an error page served with 200</html>"),
        }
    )
    with pytest.raises(bulk.DataSetUnreadable):
        bulk.load(fetcher, store)
    assert rows(store, "SELECT COUNT(*) FROM filings") == [(0,)]
    assert "2026Q2" not in store.loaded_quarters()


def test_reloading_a_quarter_changes_nothing(store: DisclosureStore, q3: Facts) -> None:
    first = save(store, q3)
    before = {t: rows(store, f"SELECT * FROM {t} ORDER BY 1, 2") for t in TABLES}
    again = save(store, q3)
    assert first.new_purchases == 28
    assert again == Stored(new_filings=0, new_purchases=0, new_trade_months=0)
    assert {t: rows(store, f"SELECT * FROM {t} ORDER BY 1, 2") for t in TABLES} == before


TABLES = ("issuers", "insiders", "filings", "purchases", "trade_months")


def test_a_filing_never_undoes_a_ticker_maps_judgement(store: DisclosureStore, q3: Facts) -> None:
    judged = Issuer(
        cik="0000849145",
        name="Heritage Global Inc.",
        ticker="HGBL",
        exchange="Nasdaq",
        map_date=date(2026, 10, 1),
    )
    store.store_issuers([judged])
    save(store, q3)
    assert rows(store, "SELECT ticker, map_date FROM issuers WHERE cik = '0000849145'") == [
        ("HGBL", "2026-10-01")
    ]


# --- acceptance times -----------------------------------------------------------------------------


def loaded(store: DisclosureStore, q3: Facts) -> None:
    with store.transaction():
        save(store, q3)


def header_routes(**overrides: Recorded | Sequence[Recorded]) -> Routes:
    issuers = {JOINT: "0001468748", PLAIN: "0000849145", AMENDED: "0001560258"}
    routes: Routes = {
        header_url(issuers[accession], accession): Recorded(body=HEADERS[accession])
        for accession in issuers
    }
    routes[header_url("0001802369", MIXED)] = Recorded(status=404)
    routes[header_url("0001641281", BOTH)] = Recorded(status=404)
    routes.update(overrides)
    return routes


def accepted(store: DisclosureStore) -> dict[str, str | None]:
    return {
        str(a): None if t is None else str(t)
        for a, t in rows(store, "SELECT accession, accepted_at FROM filings")
    }


def test_acceptance_times_are_fetched_per_filing_and_stored_in_utc(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts
) -> None:
    loaded(store, q3)
    fetcher, replay = fetcher_for(header_routes())
    with capture_logs() as logs:
        got = acceptance.fill(fetcher, store, limit=100)
    assert got == acceptance.Filled(filled=3, missing=2)
    times = accepted(store)
    # The header writes Eastern time: 16:31:11 EDT is 20:31:11 UTC. The 4/A became public before the
    # open, the plain purchase three seconds after the close (PRD AC-03).
    assert times[JOINT] == "2026-09-30T20:31:11.000000+00:00"
    assert times[PLAIN] == "2026-09-29T20:00:03.000000+00:00"
    assert times[AMENDED] == "2026-09-18T12:43:04.000000+00:00"
    assert times[MIXED] is None and times[BOTH] is None
    assert [e["accession"] for e in logs if e["event"] == "insider_acceptance_missing"] == [
        BOTH,
        MIXED,
    ]
    # Oldest first: 18, 21, 29, 30, 30 September.
    assert [seen.url.split("/")[-1] for seen in replay.seen] == [
        f"{AMENDED}.hdr.sgml",
        f"{BOTH}.hdr.sgml",
        f"{PLAIN}.hdr.sgml",
        f"{MIXED}.hdr.sgml",
        f"{JOINT}.hdr.sgml",
    ]


def test_the_next_step_asks_only_for_what_is_still_missing(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts
) -> None:
    loaded(store, q3)
    fetcher, _ = fetcher_for(header_routes())
    acceptance.fill(fetcher, store, limit=100)
    fetcher, replay = fetcher_for(header_routes())
    assert acceptance.fill(fetcher, store, limit=100) == acceptance.Filled(filled=0, missing=2)
    assert len(replay.seen) == 2


def test_a_step_is_bounded_and_skips_filings_before_the_scored_years(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts
) -> None:
    loaded(store, q3)
    fetcher, replay = fetcher_for(header_routes())
    assert acceptance.fill(fetcher, store, limit=2, filed_from=date(2026, 9, 29)) == (
        acceptance.Filled(filled=1, missing=1)
    )
    assert [seen.url.split("/")[-1] for seen in replay.seen] == [
        f"{PLAIN}.hdr.sgml",
        f"{MIXED}.hdr.sgml",
    ]


def test_a_run_of_refusals_fails_the_step(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(store, q3)
    monkeypatch.setattr(acceptance, "_REFUSALS_IN_A_ROW", 2)
    refused = {
        header_url("0000849145", PLAIN): Recorded(status=403),
        header_url("0001802369", MIXED): Recorded(status=403),
    }
    fetcher, _ = fetcher_for(header_routes(**refused))
    with capture_logs() as logs, pytest.raises(Refused):
        acceptance.fill(fetcher, store, limit=100)
    (summary,) = [e for e in logs if e["event"] == "insider_acceptance_filled"]
    # The 4/A filled; then a 404, which is skipped, and two refusals in a row.
    assert (summary["finished"], summary["filled"], summary["missing"]) == (False, 1, 3)


def test_headers_that_are_not_there_never_stop_the_step(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing headers come first in every step, oldest first: they must not hold up the rest.
    loaded(store, q3)
    monkeypatch.setattr(acceptance, "_REFUSALS_IN_A_ROW", 2)
    fetcher, _ = fetcher_for(
        header_routes(**{header_url("0000849145", PLAIN): Recorded(status=404)})
    )
    assert acceptance.fill(fetcher, store, limit=100) == acceptance.Filled(filled=2, missing=3)
    assert accepted(store)[JOINT] is not None


def test_a_refusal_for_rate_stops_the_step_at_once(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts
) -> None:
    loaded(store, q3)
    page = b"<html>Your Request Originates from an Undeclared Automated Tool. Request Rate Threshold Exceeded</html>"
    fetcher, replay = fetcher_for(
        header_routes(**{header_url("0001560258", AMENDED): Recorded(status=403, body=page)})
    )
    with pytest.raises(RateRefused):
        acceptance.fill(fetcher, store, limit=100)
    assert len(replay.seen) == 1


def test_an_unreadable_header_is_counted_and_asked_again(
    fetcher_for: FetcherFor, store: DisclosureStore, q3: Facts
) -> None:
    loaded(store, q3)
    fetcher, _ = fetcher_for(
        header_routes(**{header_url("0000849145", PLAIN): Recorded(body=b"<SEC-HEADER>\n")})
    )
    assert acceptance.fill(fetcher, store, limit=100) == acceptance.Filled(filled=2, missing=3)
    assert accepted(store)[PLAIN] is None


# --- the header's clock ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stamp", "utc"),
    [
        (b"20260930163111", datetime(2026, 9, 30, 20, 31, 11, tzinfo=timezone.utc)),  # EDT
        (b"20260115163012", datetime(2026, 1, 15, 21, 30, 12, tzinfo=timezone.utc)),  # EST
    ],
)
def test_the_header_is_read_in_new_york_time(stamp: bytes, utc: datetime) -> None:
    assert accepted_at(b"<SEC-HEADER>\n<ACCEPTANCE-DATETIME>" + stamp + b"\n") == utc


@pytest.mark.parametrize(
    "header", [b"<SEC-HEADER>\n<TYPE>4\n", b"<ACCEPTANCE-DATETIME>20261399250000\n"]
)
def test_a_header_without_a_readable_time_is_refused(header: bytes) -> None:
    with pytest.raises(HeaderUnreadable):
        accepted_at(header)


# --- the store's part -----------------------------------------------------------------------------


def test_a_stored_acceptance_time_is_never_replaced(store: DisclosureStore, q3: Facts) -> None:
    loaded(store, q3)
    first = datetime(2026, 9, 29, 20, 0, 3, tzinfo=timezone.utc)
    assert store.fill_acceptance_time(PLAIN, first)
    assert not store.fill_acceptance_time(PLAIN, datetime(2026, 9, 30, tzinfo=timezone.utc))
    assert accepted(store)[PLAIN] == "2026-09-29T20:00:03.000000+00:00"
    assert PLAIN not in {f.accession for f in store.unaccepted_filings(date(2026, 1, 1), 10)}


def test_an_acceptance_time_without_its_zone_is_refused(store: DisclosureStore) -> None:
    with pytest.raises(ValueError, match="zone"):
        store.fill_acceptance_time(PLAIN, datetime(2026, 9, 29, 16, 0, 3))


def test_a_filing_stored_with_its_time_is_never_asked(store: DisclosureStore, q3: Facts) -> None:
    store.add_issuers([i for i in q3.issuers if i.cik == "0000849145"])
    store.store_filings(
        [
            Filing(
                accession=PLAIN,
                issuer_cik="0000849145",
                form_type="4",
                filed_date=date(2026, 9, 29),
                accepted_at=datetime(2026, 9, 29, 20, 0, 3, tzinfo=timezone.utc),
            )
        ]
    )
    assert store.unaccepted_filings(date(2016, 1, 1), 10) == []
