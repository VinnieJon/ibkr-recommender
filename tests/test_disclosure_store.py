"""The facts layer of disclosures.db (Iter 4 t07): source rows by their own keys, and the checks.

Rows are built by the typed factories below, with synthetic identifiers only (data-model.md § Test
fixtures): a CIK of 0000000001, an accession of 0000000001-26-000001, "Test Director".
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError

from trading_agent.config import SourcesConfig
from trading_agent.state import disclosure_store as store_module
from trading_agent.state import handle as handle_module
from trading_agent.state.migrations import apply_disclosures_migrations
from trading_agent.state.disclosure_store import (
    Check,
    DailyBar,
    DisclosureStore,
    Filing,
    Insider,
    Issuer,
    Purchase,
    SharesOutstanding,
    Source,
    TradeMonth,
)

ISSUER = "0000000001"
INSIDER = "0000000002"
FILING = "0000000001-26-000001"
FETCHED = datetime(2026, 10, 12, 6, 0, tzinfo=timezone.utc)
ET = timezone(timedelta(hours=-4))


# ------------------------------------------------------------------------ typed factories
def issuer(**overrides: Any) -> Issuer:
    row: dict[str, Any] = {
        "cik": ISSUER,
        "name": "Test Co",
        "ticker": "TSTC",
        "exchange": "Nasdaq",
        "map_date": date(2026, 10, 1),
    }
    return Issuer(**(row | overrides))


def insider(**overrides: Any) -> Insider:
    return Insider(**({"cik": INSIDER, "name": "Test Director"} | overrides))


def filing(**overrides: Any) -> Filing:
    row: dict[str, Any] = {
        "accession": FILING,
        "issuer_cik": ISSUER,
        "form_type": "4",
        "filed_date": date(2026, 10, 9),
        "accepted_at": datetime(2026, 10, 9, 16, 5, tzinfo=ET),
    }
    return Filing(**(row | overrides))


def purchase(**overrides: Any) -> Purchase:
    row: dict[str, Any] = {
        "accession": FILING,
        "line_no": 1,
        "owner_cik": INSIDER,
        "role": "DIRECTOR",
        "transaction_date": date(2026, 10, 8),
        "shares": 1000.0,
        "price": 12.5,
        "ticker_as_filed": "TSTC",
        "footnotes": None,
        "held_in_paper": False,
    }
    return Purchase(**(row | overrides))


def trade_month(**overrides: Any) -> TradeMonth:
    return TradeMonth(**({"owner_cik": INSIDER, "year": 2026, "month": 10} | overrides))


def bar(**overrides: Any) -> DailyBar:
    row: dict[str, Any] = {
        "instrument": ISSUER,
        "session": date(2026, 10, 9),
        "raw_open": 12.0,
        "raw_high": 13.0,
        "raw_low": 11.5,
        "raw_close": 12.75,
        "adj_open": 12.0,
        "adj_close": 12.75,
        "source": "TIINGO",
        "fetched_at": FETCHED,
    }
    return DailyBar(**(row | overrides))


def shares(**overrides: Any) -> SharesOutstanding:
    row: dict[str, Any] = {
        "issuer_cik": ISSUER,
        "as_of": date(2026, 6, 30),
        "shares": 50_000_000.0,
        "accession": "0000000001-26-000099",
        "filed_date": date(2026, 7, 7),
        "basis": "COVER",
    }
    return SharesOutstanding(**(row | overrides))


# ------------------------------------------------------------------------------- fixtures
@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[datetime]]:
    """The store's clock, one second further at every reading; the list holds what it gave."""
    given: list[datetime] = []
    start = datetime(2026, 10, 12, 3, 30, tzinfo=timezone.utc)

    def tick() -> str:
        given.append(start + timedelta(seconds=len(given)))
        return given[-1].isoformat()

    monkeypatch.setattr(store_module, "utcnow", tick)
    yield given


@pytest.fixture
def ds(tmp_path: Path, clock: list[datetime]) -> Iterator[DisclosureStore]:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as s:
        yield s


def _rows(ds: DisclosureStore, table: str) -> list[tuple[Any, ...]]:
    return ds.conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()


def _parents(ds: DisclosureStore) -> None:
    ds.store_issuers([issuer()])
    ds.store_insiders([insider()])
    ds.store_filings([filing()])


# --------------------------------------------------------- the same rows twice change nothing
StoreCall = Callable[[DisclosureStore], int]

REPEATS: list[tuple[str, str, StoreCall]] = [
    ("issuers", "issuers", lambda s: s.store_issuers([issuer(), issuer(cik="0000000003")])),
    ("insiders", "insiders", lambda s: s.store_insiders([insider(cik="0000000005")])),
    (
        "filings",
        "filings",
        lambda s: s.store_filings([filing(accession="0000000001-26-000002", accepted_at=None)]),
    ),
    (
        "purchases",
        "purchases",
        lambda s: s.store_purchases([purchase(), purchase(line_no=2, price=None)]),
    ),
    ("trade months", "trade_months", lambda s: s.store_trade_months([trade_month()])),
    (
        "bars",
        "daily_bars",
        lambda s: s.store_bars([bar(), bar(instrument="SPY", raw_open=None, raw_high=None)]),
    ),
    ("shares", "shares_outstanding", lambda s: s.store_shares([shares()])),
    ("bulk quarters", "bulk_quarters", lambda s: s.record_bulk_quarter("2013Q1", 41_000)),
    (
        "symbol months",
        "price_symbol_months",
        lambda s: int(s.count_price_symbol("2026-10", "OLDCO")),
    ),
]


@pytest.mark.parametrize(
    ("table", "call"), [(t, c) for _, t, c in REPEATS], ids=[n for n, _, _ in REPEATS]
)
def test_storing_the_same_source_rows_twice_changes_nothing(
    ds: DisclosureStore, table: str, call: StoreCall
) -> None:
    _parents(ds)
    before = _rows(ds, table)
    assert call(ds) >= 1
    stored = _rows(ds, table)
    assert stored != before
    # A later step, a moment later: nothing new, nothing moved — not even a first-seen time.
    assert call(ds) == 0
    assert _rows(ds, table) == stored


def test_a_write_counts_the_new_rows_it_stored(ds: DisclosureStore) -> None:
    _parents(ds)
    assert ds.store_purchases([purchase(), purchase(line_no=2)]) == 2
    assert ds.store_purchases([purchase(), purchase(line_no=3)]) == 1
    assert ds.store_purchases([]) == 0
    assert ds.store_filings([]) == ds.store_issuers([]) == ds.store_bars([]) == 0


# ------------------------------------------------------------- what may change, and how
def test_a_filings_acceptance_is_filled_in_once_and_its_first_sighting_never_moves(
    ds: DisclosureStore,
) -> None:
    ds.store_issuers([issuer()])
    ds.store_filings([filing(accepted_at=None)])
    (first_seen,) = ds.conn.execute("SELECT first_seen_at FROM filings").fetchone()

    # Filled in, but not new: a day that only completes history reports 0 new items (AC-13).
    assert ds.store_filings([filing()]) == 0
    # Kept as UTC: 16:05 in New York is 20:05 UTC.
    assert ds.conn.execute("SELECT accepted_at, first_seen_at FROM filings").fetchone() == (
        "2026-10-09T20:05:00.000000+00:00",
        first_seen,
    )
    later = datetime(2026, 10, 10, 9, 0, tzinfo=timezone.utc)
    assert ds.store_filings([filing(accepted_at=later), filing(accepted_at=None)]) == 0
    assert ds.conn.execute("SELECT accepted_at FROM filings").fetchone() == (
        "2026-10-09T20:05:00.000000+00:00",
    )


def test_a_later_ticker_map_updates_a_company_and_an_older_one_never_does(
    ds: DisclosureStore,
) -> None:
    ds.store_issuers([issuer()])
    # The company left the map: vanished (CONTEXT.md).
    # An update, not a new company.
    assert ds.store_issuers([issuer(ticker=None, exchange=None, map_date=date(2026, 11, 1))]) == 0
    assert ds.store_issuers([issuer(map_date=date(2026, 10, 15))]) == 0
    assert ds.conn.execute("SELECT ticker, exchange, map_date FROM issuers").fetchone() == (
        None,
        None,
        "2026-11-01",
    )


def _shares_rows(ds: DisclosureStore) -> list[tuple[Any, ...]]:
    return ds.conn.execute(
        "SELECT as_of, filed_date, shares, accession FROM shares_outstanding ORDER BY filed_date"
    ).fetchall()


ORIGINAL = ("2026-06-30", "2026-07-07", 50_000_000.0, "0000000001-26-000099")
CORRECTION = ("2026-06-30", "2026-09-01", 51_000_000.0, "0000000001-26-000120")


def _correction() -> SharesOutstanding:
    return shares(
        shares=51_000_000.0, accession="0000000001-26-000120", filed_date=date(2026, 9, 1)
    )


def test_a_correction_for_one_cover_date_is_a_row_of_its_own(ds: DisclosureStore) -> None:
    ds.store_issuers([issuer()])
    # In one batch, the correction first, as a backfill may bring them: both kept, both new.
    assert ds.store_shares([_correction(), shares()]) == 2
    assert _shares_rows(ds) == [ORIGINAL, CORRECTION]
    assert ds.store_shares([shares(), _correction()]) == 0
    assert _shares_rows(ds) == [ORIGINAL, CORRECTION]


def test_two_counts_for_one_cover_and_filing_date_are_refused(ds: DisclosureStore) -> None:
    ds.store_issuers([issuer()])
    other = shares(shares=49_000_000.0)
    with pytest.raises(ValueError, match="two share counts"):
        ds.store_shares([shares(), other])
    assert _shares_rows(ds) == []
    ds.store_shares([shares()])
    # Against the stored count too: which to keep would depend on the order of arrival.
    with pytest.raises(ValueError, match="are stored"):
        ds.store_shares([_correction(), other])
    assert _shares_rows(ds) == [ORIGINAL]


def _bar_row(ds: DisclosureStore) -> tuple[Any, ...]:
    return ds.conn.execute(
        "SELECT raw_open, adj_open, adj_close, fetched_at FROM daily_bars"
    ).fetchone()


def test_a_later_fetch_replaces_bars_whole_and_an_earlier_one_never_does(
    ds: DisclosureStore,
) -> None:
    ds.store_bars([bar()])
    # A split since the first fetch: the source restates its adjusted prices. An update, not new.
    refetched = FETCHED + timedelta(days=30)
    assert ds.store_bars([bar(adj_open=6.0, adj_close=6.375, fetched_at=refetched)]) == 0
    restated = (12.0, 6.0, 6.375, refetched.isoformat(timespec="microseconds"))
    assert _bar_row(ds) == restated
    # The first fetch, stored again late — a retry: the newer basis stays.
    ds.store_bars([bar()])
    assert _bar_row(ds) == restated


def _broker_bar(**overrides: Any) -> DailyBar:
    # As the broker gives it (t01): adjusted and split-restated prices, nothing as traded.
    row: dict[str, Any] = {
        "raw_open": None,
        "raw_high": None,
        "raw_low": None,
        "raw_close": None,
        "split_open": 1.2,
        "split_high": 1.3,
        "split_low": 1.15,
        "split_close": 1.275,
        "adj_open": 1.19,
        "adj_close": 1.265,
        "source": "BROKER",
    }
    return bar(**(row | overrides))


def test_one_session_keeps_a_row_per_source(ds: DisclosureStore) -> None:
    # data-model.md R-2: the broker prices the company; for one purchase outside its range the
    # free source prices it as traded too. Neither row replaces the other, in either order.
    assert ds.store_bars([_broker_bar()]) == 1
    assert ds.store_bars([bar()]) == 1
    later = FETCHED + timedelta(days=1)
    assert ds.store_bars([_broker_bar(adj_open=1.18, fetched_at=later)]) == 0
    rows = ds.conn.execute(
        "SELECT source, raw_low, split_low, adj_open FROM daily_bars ORDER BY source"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("BROKER", None, 1.15, 1.18), ("TIINGO", 11.5, None, 12.0)]


def test_whether_bars_are_stored_is_known_by_source_without_reading_them(
    ds: DisclosureStore,
) -> None:
    assert not ds.has_bars(ISSUER, "TIINGO")
    ds.store_bars([bar()])
    assert ds.has_bars(ISSUER, "TIINGO") and not ds.has_bars(ISSUER, "BROKER")


def test_a_broker_bar_with_prices_as_traded_is_refused(ds: DisclosureStore) -> None:
    # Split-restated prices stored as raw would pass a later split for no split (R-2).
    with pytest.raises(ValueError, match="split_"):
        ds.store_bars([_broker_bar(raw_low=1.15)])
    assert _rows(ds, "daily_bars") == []


def test_a_free_source_bar_with_split_restated_prices_is_refused(ds: DisclosureStore) -> None:
    # Only the broker gives them; on a free-source row they would be mistaken for its series.
    with pytest.raises(ValueError, match="only the broker"):
        ds.store_bars([bar(split_close=12.75)])
    assert _rows(ds, "daily_bars") == []


def test_a_moment_sorts_as_text_in_time_order(ds: DisclosureStore) -> None:
    # The bars' "is this fetch later" is a comparison of text, so every moment carries the same
    # digits: 06:00:00 must sort before 06:00:00.5.
    ds.store_bars([bar(fetched_at=FETCHED)])
    ds.store_bars([bar(adj_open=11.0, fetched_at=FETCHED + timedelta(microseconds=500_000))])
    assert _bar_row(ds)[1] == 11.0


def test_the_held_mark_is_the_one_at_first_record(ds: DisclosureStore) -> None:
    _parents(ds)
    ds.store_purchases([purchase(held_in_paper=True), purchase(line_no=2, held_in_paper=None)])
    ds.store_purchases([purchase(held_in_paper=False)])
    assert _rows(ds, "purchases")[0][-1] == 1
    assert _rows(ds, "purchases")[1][-1] is None


def test_a_batch_is_stored_whole_or_not_at_all(ds: DisclosureStore) -> None:
    _parents(ds)
    unknown_filing = purchase(line_no=2, accession="0000000009-26-000001")
    with pytest.raises(sqlite3.IntegrityError):
        ds.store_purchases([purchase(), unknown_filing])
    assert _rows(ds, "purchases") == []


def test_a_step_and_its_check_are_kept_together_or_not_at_all(ds: DisclosureStore) -> None:
    collection = ds.start_collection()
    with pytest.raises(RuntimeError, match="parser"):
        with ds.transaction():
            ds.store_issuers([issuer()])
            with ds.transaction():  # joins the outer one
                ds.store_insiders([insider()])
            ds.record_check(collection, Check(source="sec", outcome="OK", new_items=1))
            raise RuntimeError("the parser failed after the writes")
    assert _rows(ds, "issuers") == []
    assert _rows(ds, "insiders") == []
    assert ds.last_success("sec") is None

    with ds.transaction():
        ds.store_issuers([issuer()])
        ds.record_check(collection, Check(source="sec", outcome="OK", new_items=1))
    assert len(_rows(ds, "issuers")) == 1
    assert ds.last_success("sec") is not None


def test_a_collection_is_started_and_finished(ds: DisclosureStore, clock: list[datetime]) -> None:
    collection = ds.start_collection()
    # alive_at (version 2): alive from its first moment (Iter 6 t13).
    started = _rows(ds, "collections")[0][1]
    assert _rows(ds, "collections") == [(collection, clock[0].isoformat(), None, "RUNNING", started)]
    ds.finish_collection(collection, "FAILED")
    assert _rows(ds, "collections") == [
        (collection, clock[0].isoformat(), clock[1].isoformat(), "FAILED", started)
    ]
    # Finished once: a second finish must not turn a failed day into a good one.
    with pytest.raises(ValueError, match="not running"):
        ds.finish_collection(collection, "OK")
    with pytest.raises(ValueError, match="not running"):
        ds.finish_collection(999, "OK")
    assert _rows(ds, "collections")[0][3] == "FAILED"


class _CommitFails(sqlite3.Connection):
    """A connection whose next COMMIT fails, as one does with the file locked by a reader."""

    fail_next_commit = False

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql == "COMMIT" and _CommitFails.fail_next_commit:
            _CommitFails.fail_next_commit = False
            raise sqlite3.OperationalError("database is locked")
        return super().execute(sql, *args)


def test_a_failed_commit_is_rolled_back_and_the_next_write_starts_afresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[datetime]
) -> None:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    monkeypatch.setattr(
        handle_module, "connect", lambda path, **_: sqlite3.connect(path, factory=_CommitFails)
    )
    with DisclosureStore(db) as s:
        _CommitFails.fail_next_commit = True
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            s.store_insiders([insider()])
        assert not s.conn.in_transaction
        # Not joined to an orphaned transaction: this one commits on its own.
        assert s.store_insiders([insider(cik="0000000005")]) == 1
    with DisclosureStore(db) as s:
        assert _rows(s, "insiders") == [("0000000005", "Test Director")]


def test_a_stray_open_transaction_is_never_joined(ds: DisclosureStore) -> None:
    # A statement on conn outside transaction() opens one implicitly; writes must not quietly join
    # it, or nothing would ever commit them.
    ds.conn.execute("INSERT INTO insiders (cik, name) VALUES ('0000000006', 'Test Officer')")
    with pytest.raises(sqlite3.OperationalError, match="within a transaction"):
        ds.store_insiders([insider()])


def test_quarters_loaded_and_symbols_counted(ds: DisclosureStore) -> None:
    ds.record_bulk_quarter("2013Q1", 41_000)
    ds.record_bulk_quarter("2013Q2", 39_500)
    assert ds.loaded_quarters() == {"2013Q1", "2013Q2"}

    assert ds.count_price_symbol("2026-10", "OLDCO") is True
    assert ds.count_price_symbol("2026-10", "OLDCO") is False
    assert ds.count_price_symbol("2026-10", "GONE") is True
    assert ds.count_price_symbol("2026-11", "OLDCO") is True
    assert ds.price_symbols_in("2026-10") == 2
    assert ds.price_symbols_in("2026-12") == 0


@pytest.mark.parametrize("quarter", ["2013", "2013Q5", "13Q1", "2013q1"])
def test_a_malformed_quarter_is_refused(ds: DisclosureStore, quarter: str) -> None:
    with pytest.raises(ValueError, match="2013Q1"):
        ds.record_bulk_quarter(quarter, 1)


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "202610", "2026-00"])
def test_a_malformed_month_is_refused(ds: DisclosureStore, month: str) -> None:
    with pytest.raises(ValueError, match="2026-10"):
        ds.count_price_symbol(month, "OLDCO")


# -------------------------------------------------------------------- the models refuse
REFUSED_MODELS: list[tuple[str, Callable[[], BaseModel]]] = [
    ("a CIK that is not ten digits", lambda: issuer(cik="1234")),
    ("a malformed accession", lambda: filing(accession="0000000001-26-1")),
    ("an acceptance time without a zone", lambda: filing(accepted_at=datetime(2026, 10, 9, 16))),
    ("a role the store never keeps", lambda: purchase(role="TEN_PERCENT_OWNER")),
    ("a price that is not a number", lambda: purchase(price=float("nan"))),
    ("a purchase of no shares", lambda: purchase(shares=0.0)),
    ("a purchase of negative shares", lambda: purchase(shares=-1000.0)),
    ("an unpadded CIK as an instrument", lambda: bar(instrument="320193")),
    ("a lower-case ticker as an instrument", lambda: bar(instrument="spy")),
    ("shares that are text", lambda: shares(shares="N/A")),
    ("no shares", lambda: shares(shares=0.0)),
    ("shares filed before their cover date", lambda: shares(filed_date=date(2026, 6, 29))),
    ("month 13", lambda: trade_month(month=13)),
    ("a zero adjusted price", lambda: bar(adj_open=0.0)),
    ("a negative raw price", lambda: bar(raw_low=-1.0)),
    ("a zero split-restated price", lambda: bar(split_close=0.0)),
    ("an unknown price source", lambda: bar(source="YAHOO")),
    ("a session given as text", lambda: bar(session="2026-10-09")),
    ("an unknown field", lambda: insider(nickname="TD")),
]


@pytest.mark.parametrize(
    "build", [b for _, b in REFUSED_MODELS], ids=[why for why, _ in REFUSED_MODELS]
)
def test_a_malformed_fact_is_refused_before_it_is_stored(build: Callable[[], BaseModel]) -> None:
    with pytest.raises(ValidationError):
        build()


# ----------------------------------------------------------------------------------- checks
@pytest.mark.parametrize(
    "fields",
    [
        {"outcome": "OK"},
        {"outcome": "OK", "new_items": 0, "reason": "x"},
        {"outcome": "FAILED"},
        {"outcome": "FAILED", "reason": ""},
        {"outcome": "FAILED", "reason": "HTTP 403", "new_items": 0},
        {"outcome": "OFF", "reason": "refuses automated access", "new_items": 0},
        {"outcome": "OK", "new_items": -1},
        {"outcome": "MAYBE", "new_items": 0},
    ],
    ids=[
        "a success without a count",
        "a success with a reason",
        "a failure without a reason",
        "a failure with an empty reason",
        "a failure with a count",
        "a switched-off source with a count",
        "a negative count",
        "an unknown outcome",
    ],
)
def test_a_malformed_check_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Check(source="sec", **fields)


def test_an_unknown_source_is_refused() -> None:
    with pytest.raises(ValidationError):
        Check(source="capitol_trades", outcome="OK", new_items=0)


def test_the_sources_are_the_settings_switches() -> None:
    # One check per switch: a source added to one and not the other would never be checked, or
    # never be switchable.
    assert set(get_args(Source)) == set(SourcesConfig.model_fields)


def _checks(ds: DisclosureStore, source: Source, *checks: Check) -> list[int]:
    collection = ds.start_collection()
    return [ds.record_check(collection, c).id for c in checks]


def ok(new: int, cursor: str | None = None) -> Check:
    return Check(source="sec", outcome="OK", new_items=new, covered_through=cursor)


def failed(reason: str = "HTTP 503") -> Check:
    return Check(source="sec", outcome="FAILED", reason=reason)


def off(reason: str = "switched off") -> Check:
    return Check(source="sec", outcome="OFF", reason=reason)


def test_a_source_never_checked_has_no_answers(ds: DisclosureStore) -> None:
    assert ds.latest_check("sec") is None
    assert ds.last_success("sec") is None
    assert ds.previous_success("sec") is None
    assert ds.off_since("sec") is None


def test_a_check_is_recorded_with_its_time(ds: DisclosureStore, clock: list[datetime]) -> None:
    collection = ds.start_collection()
    record = ds.record_check(collection, ok(3, "2026-10-09"))
    assert record.collection_id == collection
    assert record.checked_at == clock[-1]
    assert (record.source, record.outcome, record.new_items, record.covered_through) == (
        "sec",
        "OK",
        3,
        "2026-10-09",
    )
    assert ds.latest_check("sec") == record


def test_last_success_survives_a_failure_and_the_failure_is_the_latest(
    ds: DisclosureStore,
) -> None:
    # PRD AC-06: when the source was last checked successfully, and that the latest check failed —
    # never "nothing new".
    first, latest_failure = _checks(ds, "sec", ok(4, "2026-10-08"), failed())
    success = ds.last_success("sec")
    latest = ds.latest_check("sec")
    assert success is not None and success.id == first and success.covered_through == "2026-10-08"
    assert latest is not None and latest.id == latest_failure and latest.outcome == "FAILED"
    assert latest.new_items is None


def test_the_previous_success_is_where_n_new_counts_from(ds: DisclosureStore) -> None:
    # PRD AC-13, "N new since [previous check]": Wednesday's 5 were asked for from Monday's cursor;
    # Tuesday's failure and Thursday's switch-off brought nothing, so the count starts at Monday.
    monday, _, wednesday, _ = _checks(ds, "sec", ok(3), failed(), ok(5), off())
    last, previous = ds.last_success("sec"), ds.previous_success("sec")
    assert last is not None and last.id == wednesday and last.new_items == 5
    assert previous is not None and previous.id == monday


def test_a_sources_state_is_its_four_answers_read_together(ds: DisclosureStore) -> None:
    # Iter 6: the scorecard and the tabs read a source in one go, from one state of the file.
    monday, _, wednesday, friday = _checks(ds, "sec", ok(3), failed(), ok(5), failed("timeout"))
    state = ds.source_state("sec")
    assert state.source == "sec"
    assert state.latest is not None and state.latest.id == friday
    assert state.last_success is not None and state.last_success.id == wednesday
    assert state.previous_success is not None and state.previous_success.id == monday
    assert state.off is None
    _checks(ds, "sec", off("refuses"))
    assert ds.source_state("sec").off == ds.off_since("sec")
    assert ds.source_state("prices").latest is None


def test_a_single_success_has_no_previous_one(ds: DisclosureStore) -> None:
    _checks(ds, "sec", failed(), ok(0))
    assert ds.previous_success("sec") is None


def test_off_since_the_first_collection_that_found_it_off(ds: DisclosureStore) -> None:
    ids = _checks(ds, "sec", ok(1), off("Senate refuses"), off("refuses automated access"))
    since = ds.off_since("sec")
    first_off = ds.conn.execute("SELECT checked_at FROM checks WHERE id = ?", (ids[1],)).fetchone()
    assert since is not None
    assert since.since == datetime.fromisoformat(first_off[0])
    # The reason as the latest check gave it: the owner may have reworded it.
    assert since.reason == "refuses automated access"


def test_off_since_restarts_after_the_source_was_on_again(ds: DisclosureStore) -> None:
    _checks(ds, "sec", off(), off())
    assert ds.off_since("sec") is not None
    _checks(ds, "sec", failed())
    assert ds.off_since("sec") is None
    (again,) = _checks(ds, "sec", off("again"))
    since = ds.off_since("sec")
    record = ds.latest_check("sec")
    assert since is not None and record is not None and record.id == again
    assert since.since == record.checked_at


def test_an_off_source_that_was_never_on(ds: DisclosureStore) -> None:
    first, _ = _checks(ds, "sec", off(), off())
    since = ds.off_since("sec")
    row = ds.conn.execute("SELECT checked_at FROM checks WHERE id = ?", (first,)).fetchone()
    assert since is not None and since.since == datetime.fromisoformat(row[0])


def test_each_source_keeps_its_own_checks(ds: DisclosureStore) -> None:
    collection = ds.start_collection()
    ds.record_check(collection, ok(2))
    ds.record_check(collection, Check(source="prices", outcome="OFF", reason="no key yet"))
    prices = ds.latest_check("prices")
    assert prices is not None and prices.outcome == "OFF"
    assert ds.off_since("sec") is None
    assert ds.last_success("prices") is None
    assert ds.off_since("broker") is None


@pytest.mark.parametrize("source", ["house", "senate"])
def test_a_retired_chamber_is_no_source_to_record_a_check_for(source: str) -> None:
    # Retired with congressional trades (ADR 0019): their old checks stay in the file, unread by name.
    with pytest.raises(ValidationError):
        Check.model_validate({"source": source, "outcome": "OK", "new_items": 0})


def test_the_store_is_used_inside_its_context(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="DisclosureStore used outside"):
        _ = DisclosureStore(tmp_path / "disclosures.db").conn


def test_where_a_share_count_came_from_is_kept(ds: DisclosureStore) -> None:
    _parents(ds)
    cover = shares()
    balance = shares(as_of=date(2026, 3, 31), filed_date=date(2026, 5, 1), basis="BALANCE_SHEET")
    assert ds.store_shares([cover, balance]) == 2
    assert ds.shares_of(ISSUER) == [balance, cover]


# ------------------------------------------------------------------------ candidates t13: context
def test_insider_buying_counts_purchases_and_insiders_within_the_two_dates(
    ds: DisclosureStore,
) -> None:
    from trading_agent.state.disclosure_store import InsiderBuying

    other = "0000000003"
    ds.store_issuers([issuer(), issuer(cik=other, ticker="OTHR")])
    ds.store_insiders([insider(), insider(cik="0000000004", name="Test Officer")])
    ds.store_filings(
        [filing(), filing(accession="0000000003-26-000002", issuer_cik=other)]
    )
    ds.store_purchases(
        [
            purchase(line_no=1, transaction_date=date(2026, 10, 8)),
            purchase(line_no=2, transaction_date=date(2026, 7, 10)),  # the first day: counted
            purchase(line_no=3, owner_cik="0000000004", transaction_date=date(2026, 10, 9)),
            purchase(line_no=4, transaction_date=date(2026, 7, 9)),  # a day before: not
            purchase(line_no=5, transaction_date=date(2033, 10, 8)),  # a typo's year to come
            purchase(accession="0000000003-26-000002", line_no=1, transaction_date=date(2026, 1, 2)),
        ]
    )

    assert ds.insider_buying(date(2026, 7, 10), date(2026, 10, 10)) == {
        ISSUER: InsiderBuying(purchases=3, insiders=2)
    }
    assert ds.insider_buying(date(2027, 1, 1), date(2027, 3, 31)) == {}
