"""New Form 4s from the SEC's daily index (Iter 4 t09; sad.md §6 *A daily collection*; PRD N1,
AC-03, AC-08).

Runs on recorded SEC responses (tests/fixtures/sec/README.md): two quarters' folder listings, the
master indexes of 18 and 30 September cut down to the filings recorded beside them, and those
filings' submissions as the SEC serves them. No network; the store is a fresh ``disclosures.db``
per test.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from trading_agent.config import Settings, build_settings
from trading_agent.fetch import Fetcher, RateRefused, Recorded, Refused, Replay, Unreachable
from trading_agent.sec import bulk, daily, filing, form4
from trading_agent.sec.filing import Reported, facts
from trading_agent.state.disclosure_store import DisclosureStore
from trading_agent.state.migrations import apply_disclosures_migrations

from .conftest import TEST_CONTACT

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
DAILY = FIXTURES / "daily"
SUBMISSIONS = {path.stem: path.read_bytes() for path in DAILY.glob("*.txt")}
QTR3 = (DAILY / "QTR3-index.json").read_bytes()
QTR4 = (DAILY / "QTR4-index.json").read_bytes()
MASTERS = {
    date(2026, 9, 18): (DAILY / "master.20260918-cut.idx").read_bytes(),
    date(2026, 9, 30): (DAILY / "master.20260930-cut.idx").read_bytes(),
}
# Any other day in a listing: an index with its header and no Form 4.
EMPTY_DAY = (
    b"Description:           Daily Index of EDGAR Dissemination Feed\n"
    b"CIK|Company Name|Form Type|Date Filed|File Name\n"
    b"--------------------------------------------------------------------------------\n"
    b"1000275|ROYAL BANK OF CANADA|424B2|20261001|edgar/data/1000275/0000950103-26-015425.txt\n"
)

JOINT = "0001193125-26-409127"  # six owners; 22 purchases; accepted 16:31:11 New York time
MIXED = "0000947871-26-000910"  # three purchases among conversions
REORDERED = "0001976408-26-000874"  # a price with two footnotes, 'F4, F3' in the data set
PLAIN = "0000906304-26-000162"  # a fund's director, one purchase
DISPOSED = "0001193125-26-408652"
SALES = "0002092936-26-000006"
TEN_PERCENT = "0001045463-26-000018"
AMENDED = "0001493152-26-043251"  # 18 September

SEPTEMBER = [date(2026, 9, d) for d in (18, 21, 22, 23, 24, 25, 28, 29, 30)]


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


def routes(**overrides: Recorded | Sequence[Recorded]) -> Routes:
    """Every listed day of both quarters; the two recorded ones with their filings."""
    found: Routes = {
        daily.listing_url(2026, 3): Recorded(body=QTR3),
        daily.listing_url(2026, 4): Recorded(body=QTR4),
    }
    for day in daily.days_listed(QTR3) + daily.days_listed(QTR4):
        found[daily.master_url(day)] = Recorded(body=MASTERS.get(day, EMPTY_DAY))
    for body in MASTERS.values():
        for listed in daily.read_master(body).listed:
            found[listed.url] = Recorded(body=SUBMISSIONS[listed.accession])
    found.update(overrides)
    return found


def url_of(accession: str) -> str:
    for body in MASTERS.values():
        for listed in daily.read_master(body).listed:
            if listed.accession == accession:
                return listed.url
    raise KeyError(accession)


def rows(store: DisclosureStore, sql: str) -> list[tuple[object, ...]]:
    return [tuple(r) for r in store.conn.execute(sql).fetchall()]


def read(accession: str) -> Reported:
    return form4.read(SUBMISSIONS[accession])


# --- the listings ---------------------------------------------------------------------------------


def test_a_quarter_lists_the_days_that_have_an_index() -> None:
    september = [d for d in daily.days_listed(QTR3) if d >= date(2026, 9, 18)]
    assert september == SEPTEMBER  # no weekend; the folder also holds other kinds of index
    assert daily.days_listed(QTR4) == [date(2026, 10, d) for d in (1, 2, 5, 6, 7, 8, 9)]


@pytest.mark.parametrize("body", [b"<html>", b'{"directory": {}}', b'{"directory": {"item": 3}}'])
def test_a_listing_that_is_not_one_fails_the_step(body: bytes) -> None:
    with pytest.raises(daily.ListingUnreadable):
        daily.days_listed(body)


def test_the_days_index_lists_each_form_4_once() -> None:
    # The index lists a filing under every party's CIK: the joint filing six times.
    index = daily.read_master(MASTERS[date(2026, 9, 30)])
    listed = index.listed
    assert [entry.accession for entry in listed] == sorted(
        [JOINT, MIXED, REORDERED, PLAIN, DISPOSED, SALES, TEN_PERCENT]
    )
    assert index.unusable == ()
    (amended,) = daily.read_master(MASTERS[date(2026, 9, 18)]).listed  # a 4/A
    assert amended.accession == AMENDED
    assert amended.url == (
        "https://www.sec.gov/Archives/edgar/data/1560258/0001493152-26-043251.txt"
    )


def test_an_index_without_a_table_fails_the_step() -> None:
    with pytest.raises(daily.ListingUnreadable, match="no table"):
        daily.read_master(b"Description: no table\n")


def test_a_row_is_read_from_both_ends_and_a_row_naming_no_submission_is_set_aside() -> None:
    index = daily.read_master(
        b"-----\n"
        b"1|A|B Holdings|4|20260930|edgar/data/1/0000000001-26-000001.txt\n"
        b"2|Test Company|4|20260930|edgar/data/2/not-an-accession.txt\n"
        b"3|Test Company|8-K|20260930|edgar/data/3/0000000003-26-000003.txt\n"
        b"a line that is not a row\n"
    )
    assert [entry.accession for entry in index.listed] == ["0000000001-26-000001"]
    assert index.unusable == ("edgar/data/2/not-an-accession.txt",)


def test_a_listing_naming_a_day_that_is_not_one_fails_the_step() -> None:
    body = b'{"directory": {"item": [{"name": "master.20261399.idx"}]}}'
    with pytest.raises(daily.ListingUnreadable):
        daily.days_listed(body)


def test_a_days_index_is_found_in_its_quarters_folder() -> None:
    assert daily.master_url(date(2026, 9, 30)) == (
        "https://www.sec.gov/Archives/edgar/daily-index/2026/QTR3/master.20260930.idx"
    )
    assert daily.master_url(date(2026, 10, 1)).endswith("/2026/QTR4/master.20261001.idx")
    assert daily.listing_url(2026, 4).endswith("/daily-index/2026/QTR4/index.json")


# --- one Form 4 -----------------------------------------------------------------------------------


def test_a_form_4_carries_the_moment_it_became_public() -> None:
    joint = read(JOINT)
    # 16:31:11 New York time, after the close: its purchases enter at the next open (PRD AC-03).
    assert joint.accepted_at == datetime(2026, 9, 30, 20, 31, 11, tzinfo=timezone.utc)
    assert (joint.document_type, joint.filed_date) == ("4", date(2026, 9, 30))
    assert (joint.issuer_cik, joint.ticker) == ("0001468748", "KOD")
    assert len(joint.owners) == 6 and all(o.director for o in joint.owners)
    assert [line.line_no for line in joint.lines] == list(range(1, 23))
    # As the Form 4 gives them, unrounded.
    assert (joint.lines[0].shares, joint.lines[0].price) == (186.0, 86.7217)


def test_a_4a_and_its_footnotes_read_as_in_the_quarter() -> None:
    amended = read(AMENDED)
    assert amended.document_type == "4/A"
    (line,) = amended.lines
    (text,) = line.footnotes
    assert text.startswith("This amended Form 4 amends the original filing")
    # The note on the holding after it ("restricted stock units ... consisting of") is not its own.
    assert all("restricted stock units" not in note for note in line.footnotes)


def test_footnotes_come_in_number_order_as_the_quarter_gives_them() -> None:
    # The price carries F3 and F4; the quarterly set lists them 'F4, F3'. Both sources give F1 (the
    # coding's), F3, F4, so a line's text is the same whichever stored it first.
    line = read(REORDERED).lines[2]
    assert len(line.footnotes) == 3
    assert line.footnotes[0].startswith("Represents shares purchased in the open market")
    assert line.footnotes[1].startswith("The shares were purchased in multiple transactions")
    assert line.footnotes[2].startswith("The purchase price was paid in New Israeli")


def test_the_two_sources_give_one_filing_the_same_purchases() -> None:
    # Five filings of 30 September and the 4/A, read from their Form 4s and from the quarter.
    shared = [JOINT, MIXED, DISPOSED, SALES, TEN_PERCENT, AMENDED]
    from_form4 = facts([read(a) for a in shared])
    from_quarter = bulk.read_quarter((FIXTURES / "2026q3_form345-cut.zip").read_bytes())
    mine = {(p.accession, p.line_no): p for p in from_form4.purchases}
    theirs = {(p.accession, p.line_no): p for p in from_quarter.purchases if p.accession in shared}
    assert mine.keys() == theirs.keys()
    assert len(mine) == 22 + 3 + 1
    for key, purchase in mine.items():
        other = theirs[key]
        for field in ("owner_cik", "role", "transaction_date", "ticker_as_filed", "footnotes"):
            assert getattr(purchase, field) == getattr(other, field), (key, field)
        # The quarterly sets round to two decimals; the Form 4 does not.
        assert purchase.price == pytest.approx(other.price, abs=0.005)
        assert purchase.shares == pytest.approx(other.shares, abs=0.005)
    assert {m for m in from_form4.trade_months} <= set(from_quarter.trade_months)


def submission(xml: bytes, header: bytes | None = None) -> bytes:
    head = (
        header
        if header is not None
        else (
            b"<SEC-DOCUMENT>0000000001-26-000001.txt : 20261001\n"
            b"<ACCEPTANCE-DATETIME>20261001101500\n"
            b"ACCESSION NUMBER:\t\t0000000001-26-000001\n"
            b"FILED AS OF DATE:\t\t20261001\n"
        )
    )
    return (
        head + b"<DOCUMENT>\n<TYPE>4\n<TEXT>\n<XML>\n" + xml + b"\n</XML>\n</TEXT>\n</DOCUMENT>\n"
    )


OWNERSHIP = (
    b'<?xml version="1.0"?>\n<ownershipDocument><documentType>4</documentType>'
    b"<issuer><issuerCik>0000000001</issuerCik><issuerName>Test Company</issuerName>"
    b"<issuerTradingSymbol>TEST</issuerTradingSymbol></issuer>"
    b"<reportingOwner><reportingOwnerId><rptOwnerCik>2</rptOwnerCik>"
    b"<rptOwnerName>Test Director</rptOwnerName></reportingOwnerId>"
    b"<reportingOwnerRelationship><isDirector>true</isDirector></reportingOwnerRelationship>"
    b"</reportingOwner>"
    b"<nonDerivativeTable><nonDerivativeTransaction>"
    b"<transactionDate><value>2026-09-30-05:00</value></transactionDate>"
    b"<transactionCoding><transactionCode>P</transactionCode></transactionCoding>"
    b"<transactionAmounts><transactionShares><value>100</value></transactionShares>"
    b'<transactionPricePerShare><footnoteId id="F1"/></transactionPricePerShare>'
    b"<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>"
    b"</transactionAmounts></nonDerivativeTransaction></nonDerivativeTable>"
    b'<footnotes><footnote id="F1">Price\n  not reported.</footnote></footnotes>'
    b"</ownershipDocument>"
)


def test_a_synthetic_form_4_reads_its_blanks_as_blanks() -> None:
    got = form4.read(submission(OWNERSHIP))
    assert got.accepted_at == datetime(2026, 10, 1, 14, 15, tzinfo=timezone.utc)
    assert got.owners[0].cik == "0000000002"  # zero-padded, as the store keys it
    (line,) = got.lines
    assert (line.transaction_date, line.shares, line.price) == (date(2026, 9, 30), 100.0, None)
    assert line.footnotes == ("Price not reported.",)
    undated = form4.read(submission(OWNERSHIP.replace(b"2026-09-30-05:00", b"sometime")))
    assert undated.lines[0].transaction_date is None  # not a purchase, counted as malformed


def test_a_form_4_dated_in_a_year_no_month_can_name_counts_as_malformed() -> None:
    # The Form 4 side of 2013Q2's '08-MAY-0013' (t23): read as written, then no date to the facts.
    typo = form4.read(submission(OWNERSHIP.replace(b"2026-09-30-05:00", b"0013-09-30-05:00")))
    assert typo.lines[0].transaction_date == date(13, 9, 30)
    with capture_logs() as logs:
        got = facts([typo])
    assert (got.purchases, got.trade_months, got.malformed) == ((), (), 1)
    assert [e["event"] for e in logs] == ["insider_line_misdated"]


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (b"<SEC-DOCUMENT>\nno header\n", "ACCEPTANCE-DATETIME"),
        (submission(OWNERSHIP, header=b"<ACCEPTANCE-DATETIME>20261001101500\n"), "accession"),
        (submission(b"<?xml version='1.0'?><other/>"), "no ownership document"),
        (submission(b"<ownershipDocument><unclosed></ownershipDocument>"), "not XML"),
        (
            submission(b'<!DOCTYPE x [<!ENTITY a "b">]><ownershipDocument/>'),
            "DOCTYPE",
        ),
        (submission(b"<wrapper><ownershipDocument/></wrapper>"), "not an ownership document"),
        (
            submission(b'<?xml version="1.0" encoding="x-unknown"?><ownershipDocument/>'),
            "not XML",
        ),
        (
            submission(b"<ownershipDocument><documentType>4</documentType></ownershipDocument>"),
            "no issuer",
        ),
        (submission(OWNERSHIP.replace(b"<rptOwnerCik>2<", b"<rptOwnerCik>X<")), "not a CIK"),
    ],
)
def test_a_submission_that_is_not_a_readable_form_4_is_refused(body: bytes, why: str) -> None:
    with pytest.raises(form4.Form4Unreadable, match=why):
        form4.read(body)


# --- the daily step -------------------------------------------------------------------------------


def test_new_filings_are_stored_day_by_day_with_their_first_sighting(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, replay = fetcher_for(routes())
    before = datetime.now(timezone.utc)
    with capture_logs() as logs:
        got = daily.collect(
            fetcher,
            store,
            after=date(2026, 9, 17),
            today=date(2026, 9, 30),
            held=frozenset({"KOD"}),
        )
    after = datetime.now(timezone.utc)
    assert got == daily.Collected(
        days=tuple(SEPTEMBER),
        filings_read=8,
        new_filings=5,
        new_purchases=1 + 22 + 3 + 7 + 1,
        new_trade_months=got.new_trade_months,
        unreadable=0,
        malformed=1,
        missing=0,
        covered_through=date(2026, 9, 30),
    )
    assert got.new_trade_months > 0
    stored = rows(
        store,
        "SELECT accession, form_type, accepted_at, first_seen_at FROM filings ORDER BY accession",
    )
    assert [r[0] for r in stored] == sorted([PLAIN, MIXED, JOINT, AMENDED, REORDERED])
    for accession, form_type, accepted, first_seen in stored:
        assert accepted is not None  # from the filing itself, never fetched later
        assert before <= datetime.fromisoformat(str(first_seen)) <= after  # PRD N1
        assert form_type == ("4/A" if accession == AMENDED else "4")
    # Held in the account, as the broker reported it (PRD AC-08).
    held = rows(store, "SELECT DISTINCT ticker_as_filed, held_in_paper FROM purchases")
    assert ("KOD", 1) in held and all(mark == 0 for ticker, mark in held if ticker != "KOD")
    (summary,) = [e for e in logs if e["event"] == "insider_filings_collected"]
    assert summary["finished"] is True and summary["covered_through"] == "2026-09-30"
    # One line a day, in order, whose counts add up to the step's.
    each_day = [e for e in logs if e["event"] == "insider_day_collected"]
    assert [e["day"] for e in each_day] == [d.isoformat() for d in SEPTEMBER]
    for count in daily.Collected.model_fields.keys() - {"days", "covered_through"}:
        assert sum(e[count] for e in each_day) == summary[count]
    assert all(TEST_CONTACT in seen.headers["user-agent"] for seen in replay.seen)


def test_without_the_broker_no_purchase_claims_to_be_held(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for(routes())
    daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    assert rows(store, "SELECT DISTINCT held_in_paper FROM purchases") == [(None,)]


def test_a_failure_leaves_the_cursor_where_it_was(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for(routes(**{url_of(JOINT): Recorded(fails="network")}))
    with capture_logs() as logs, pytest.raises(Unreachable):
        daily.collect(fetcher, store, after=date(2026, 9, 17), today=date(2026, 9, 30))
    # The days before the failure are stored whole; 30 September is not stored at all.
    assert rows(store, "SELECT accession FROM filings") == [(AMENDED,)]
    (summary,) = [e for e in logs if e["event"] == "insider_filings_collected"]
    assert (summary["finished"], summary["covered_through"]) == (False, "2026-09-29")
    # Every day up to the one that failed, empty ones too; that one was stored not at all.
    logged = [e["day"] for e in logs if e["event"] == "insider_day_collected"]
    assert logged == [d.isoformat() for d in SEPTEMBER[:-1]]

    # The caller recorded no new cursor, so the next step asks from the same day again.
    fetcher, _ = fetcher_for(routes())
    got = daily.collect(fetcher, store, after=date(2026, 9, 17), today=date(2026, 9, 30))
    assert got.covered_through == date(2026, 9, 30)
    assert got.new_filings == 4  # the 4/A again, but not new


def test_reading_a_day_twice_stores_nothing_twice(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for(routes())
    first = daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    fetcher, _ = fetcher_for(routes())
    again = daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    assert first.new_purchases == 33
    assert (again.new_filings, again.new_purchases, again.new_trade_months) == (0, 0, 0)


def test_a_step_reads_across_the_quarters_end(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, replay = fetcher_for(routes())
    got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 10, 12))
    assert got.days == (date(2026, 9, 30), *[date(2026, 10, d) for d in (1, 2, 5, 6, 7, 8, 9)])
    assert got.covered_through == date(2026, 10, 9)  # the last day the SEC has published
    asked = [seen.url for seen in replay.seen]
    assert asked[0] == daily.listing_url(2026, 3)
    assert daily.listing_url(2026, 4) in asked


def test_no_new_day_leaves_the_cursor_unchanged(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, replay = fetcher_for(routes())
    got = daily.collect(fetcher, store, after=date(2026, 10, 9), today=date(2026, 10, 11))
    assert (got.days, got.covered_through) == ((), date(2026, 10, 9))
    assert [seen.url for seen in replay.seen] == [daily.listing_url(2026, 4)]


def test_a_new_quarter_without_a_folder_yet_has_no_days(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for(
        {
            daily.listing_url(2026, 4): Recorded(body=QTR4),
            daily.listing_url(2027, 1): Recorded(status=403),
        }
    )
    got = daily.collect(fetcher, store, after=date(2026, 12, 31), today=date(2027, 1, 1))
    assert (got.days, got.covered_through) == ((), date(2026, 12, 31))


def test_an_earlier_quarter_without_a_folder_fails_the_step(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for({daily.listing_url(2026, 3): Recorded(status=403)})
    with pytest.raises(Refused):
        daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 10, 12))


@pytest.mark.parametrize(
    "body", [b"<html>an error page served with 200</html>", SUBMISSIONS[PLAIN]]
)
def test_an_unreadable_filing_is_counted_and_the_day_still_stored(
    fetcher_for: FetcherFor, store: DisclosureStore, body: bytes
) -> None:
    # The second case: another filing's submission served under this one's address.
    fetcher, _ = fetcher_for(routes(**{url_of(JOINT): Recorded(body=body)}))
    with capture_logs() as logs:
        got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    assert (got.unreadable, got.covered_through) == (1, date(2026, 9, 30))
    assert JOINT not in {r[0] for r in rows(store, "SELECT accession FROM filings")}
    (event,) = [e for e in logs if e["event"] == "insider_filing_unreadable"]
    assert event["accession"] == JOINT
    # The day's own line counts it, not a running total.
    (day,) = [e for e in logs if e["event"] == "insider_day_collected"]
    assert (day["day"], day["unreadable"], day["missing"]) == ("2026-09-30", 1, 0)


def _served_unreadable(day: date, count: int) -> dict[str, Recorded]:
    """The first ``count`` of the day's Form 4s served as a page that is no submission."""
    listed = daily.read_master(MASTERS[day]).listed
    assert len(listed) >= count
    return {f.url: Recorded(body=b"<html>not a submission</html>") for f in listed[:count]}


def _with_rows_naming_no_submission(day: date, rows_added: int) -> dict[str, Recorded]:
    extra = b"".join(
        b"2|Test Company|4|20260930|edgar/data/2/x%d.txt\n" % n for n in range(rows_added)
    )
    return {daily.master_url(day): Recorded(body=MASTERS[day].rstrip(b"\n") + b"\n" + extra)}


def test_a_day_most_of_whose_form4s_cannot_be_read_fails_and_is_read_again(
    fetcher_for: FetcherFor, store: DisclosureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A change of format would read as a quiet day: it fails instead, and nothing of it is stored.
    day = date(2026, 9, 30)
    listed = daily.read_master(MASTERS[day]).listed
    monkeypatch.setattr(filing, "UNREAD_MIN", len(listed))
    fetcher, replay = fetcher_for(routes(**_served_unreadable(day, len(listed))))
    with capture_logs() as logs, pytest.raises(daily.DayUnreadable, match="changed its format"):
        daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
    assert rows(store, "SELECT COUNT(*) FROM filings") == [(0,)]
    (summary,) = [e for e in logs if e["event"] == "insider_filings_collected"]
    assert (summary["finished"], summary["covered_through"]) == (False, "2026-09-29")
    # It stops asking once most of the day is lost: 4 of 7 decide it.
    asked = {seen.url for seen in replay.seen} & {f.url for f in listed}
    assert len(asked) == len(listed) // 2 + 1
    # Read again next time, and stored once the filings read.
    fetcher, _ = fetcher_for(routes())
    got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
    assert (got.unreadable, got.covered_through) == (0, day)


@pytest.mark.parametrize(("unreadable", "stored"), [(3, True), (4, False)])
def test_half_of_a_day_lost_is_stored_and_more_is_not(
    fetcher_for: FetcherFor,
    store: DisclosureStore,
    monkeypatch: pytest.MonkeyPatch,
    unreadable: int,
    stored: bool,
) -> None:
    # Seven Form 4s and a row naming no submission: eight listed, so four lost is exactly half.
    day = date(2026, 9, 30)
    monkeypatch.setattr(filing, "UNREAD_MIN", 8)
    served = {**_served_unreadable(day, unreadable), **_with_rows_naming_no_submission(day, 1)}
    fetcher, _ = fetcher_for(routes(**served))
    if stored:
        got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
        assert (got.unreadable, got.missing, got.covered_through) == (3, 1, day)
    else:
        with pytest.raises(daily.DayUnreadable, match="5 of the 8"):
            daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)


def test_a_day_with_too_few_form4s_to_judge_is_stored_unreadable_or_not(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    # Fewer than 20 listed: every one of them unreadable is still no pattern.
    day = date(2026, 9, 30)
    listed = len(daily.read_master(MASTERS[day]).listed)
    assert listed < filing.UNREAD_MIN
    fetcher, _ = fetcher_for(routes(**_served_unreadable(day, listed)))
    got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
    assert (got.unreadable, got.covered_through) == (listed, day)


@pytest.mark.parametrize("judged", [False, True])
def test_filings_a_fact_model_refuses_count_as_unreadable(
    fetcher_for: FetcherFor,
    store: DisclosureStore,
    monkeypatch: pytest.MonkeyPatch,
    judged: bool,
) -> None:
    # Read, but every one refused when its facts are built: the day is just as lost.
    day = date(2026, 9, 30)
    listed = len(daily.read_master(MASTERS[day]).listed)
    if judged:
        monkeypatch.setattr(filing, "UNREAD_MIN", listed)

    def all_refused(reported: Sequence[Reported], *, held: frozenset[str] | None) -> filing.Facts:
        return facts([], held=held).model_copy(update={"refused": len(reported)})

    monkeypatch.setattr(daily, "facts", all_refused)
    fetcher, _ = fetcher_for(routes())
    if judged:
        with pytest.raises(daily.DayUnreadable):
            daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
    else:
        got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
        assert got.unreadable == listed


def test_a_new_quarter_refused_well_after_its_start_fails_the_step(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    # Ten days into the quarter its folder exists; a refusal is the SEC refusing, not "no days".
    fetcher, _ = fetcher_for({daily.listing_url(2027, 1): Recorded(status=403)})
    with pytest.raises(Refused):
        daily.collect(fetcher, store, after=date(2026, 12, 31), today=date(2027, 1, 10))


def test_a_refusal_for_rate_is_never_read_as_no_days(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for({daily.listing_url(2027, 1): Recorded(status=429)})
    with pytest.raises(RateRefused):
        daily.collect(fetcher, store, after=date(2026, 12, 31), today=date(2027, 1, 1))


def test_a_step_starting_at_a_quarters_end_asks_only_the_next_quarter(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, replay = fetcher_for(routes())
    got = daily.collect(fetcher, store, after=date(2026, 9, 30), today=date(2026, 10, 2))
    assert got.days == (date(2026, 10, 1), date(2026, 10, 2))
    assert replay.seen[0].url == daily.listing_url(2026, 4)
    assert daily.listing_url(2026, 3) not in [seen.url for seen in replay.seen]


def test_a_filing_the_sec_will_not_serve_is_left_out_and_the_day_stored(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    fetcher, _ = fetcher_for(routes(**{url_of(JOINT): Recorded(status=403)}))
    with capture_logs() as logs:
        got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    assert (got.missing, got.covered_through) == (1, date(2026, 9, 30))
    assert JOINT not in {r[0] for r in rows(store, "SELECT accession FROM filings")}
    (event,) = [e for e in logs if e["event"] == "insider_filing_unreadable"]
    assert (event["accession"], event["why"]) == (JOINT, "refused with HTTP 403")
    (day,) = [e for e in logs if e["event"] == "insider_day_collected"]
    assert (day["day"], day["unreadable"], day["missing"]) == ("2026-09-30", 0, 1)


def test_a_row_naming_no_submission_is_missing_on_its_days_line(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    # Never fetched at all — there is nothing to fetch — and still counted as missing.
    day = date(2026, 9, 30)
    master = MASTERS[day].rstrip(b"\n") + b"\n2|Test Company|4|20260930|edgar/data/2/x.txt\n"
    fetcher, _ = fetcher_for(routes(**{daily.master_url(day): Recorded(body=master)}))
    with capture_logs() as logs:
        got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=day)
    assert got.missing == 1
    (line,) = [e for e in logs if e["event"] == "insider_day_collected"]
    assert (line["day"], line["missing"], line["unreadable"]) == ("2026-09-30", 1, 0)


def test_a_run_of_refused_filings_fails_the_day_whole(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    first_five = [PLAIN, MIXED, TEN_PERCENT, DISPOSED, JOINT]  # in accession order
    refused = {url_of(a): Recorded(status=403) for a in first_five}
    fetcher, _ = fetcher_for(routes(**refused))
    with capture_logs() as logs, pytest.raises(Refused):
        daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    assert rows(store, "SELECT COUNT(*) FROM filings") == [(0,)]
    (summary,) = [e for e in logs if e["event"] == "insider_filings_collected"]
    # The failed day counts for nothing: its four refusals are not in the step's tallies.
    assert (summary["days"], summary["missing"], summary["covered_through"]) == (
        [],
        0,
        "2026-09-29",
    )


def test_a_row_naming_no_submission_is_counted_and_the_day_stored(
    fetcher_for: FetcherFor, store: DisclosureStore
) -> None:
    odd = MASTERS[date(2026, 9, 30)] + b"9|Test Company|4|20260930|edgar/data/9/odd.txt\n"
    fetcher, _ = fetcher_for(routes(**{daily.master_url(date(2026, 9, 30)): Recorded(body=odd)}))
    with capture_logs() as logs:
        got = daily.collect(fetcher, store, after=date(2026, 9, 29), today=date(2026, 9, 30))
    assert (got.missing, got.new_filings) == (1, 4)
    assert any(e["event"] == "insider_filing_unreadable" and "odd.txt" in e["why"] for e in logs)
