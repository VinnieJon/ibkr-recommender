"""The store for candidates.db (candidates t02): a selection started, then finished whole or failed
with its funnel; findings once each; the cycle's read-only view. Synthetic identifiers only."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trading_agent.config import CandidatesConfig
from trading_agent.state import migrations
from trading_agent.state.candidate_store import (
    Candidate,
    CandidateStore,
    CheckFailures,
    Company,
    CompanyIndustry,
    Figure,
    Finding,
    Funnel,
    unreadable_reason,
)
from trading_agent.state.migrations import apply_candidates_migrations, apply_migrations, connect

NOVEMBER = "2026-11"
THRESHOLDS = CandidatesConfig()
SEC = "https://www.sec.gov/Archives/edgar/data"


def _cik(n: int) -> str:
    return f"{n:010d}"


def _company(n: int, sic: int | None = 3571) -> Company:
    return Company(cik=_cik(n), ticker=f"T{n}", name=f"Test Co {n}", exchange="NYSE", sic=sic)


def _figure(name: str, filed: date) -> Figure:
    return Figure(
        name=name,
        value=1.0e9,
        period_end=date(2026, 6, 30),
        accession="0000000001-26-000001",
        form="10-Q",
        filed=filed,
    )


def _candidate(rank: int, n: int, **change: Any) -> Candidate:
    row: dict[str, Any] = {
        "rank": rank,
        "cik": _cik(n),
        "ticker": f"T{n}",
        "price": 50.0,
        "price_session": date(2026, 10, 30),
        "price_source": "BROKER",
        "market_value": 5.0e9,
        "pe": 10.0 + rank,
        "pfcf": 12.0,
        "roc": 0.15,
        "margin": 0.21,
        "margin_avg5": 0.20,
        "net_debt_to_ebitda": -0.4,
        "fcf_years": 5,
        "revenue_growth5": 0.35,
        "tenk_url": f"{SEC}/{n}/10k.htm",
        "newest_filed": date(2026, 8, 1),
        "figures": (
            _figure("revenue", date(2026, 2, 20)),
            _figure("operating_income", date(2026, 8, 1)),
        ),
    }
    return Candidate(**{**row, **change})


def _funnel(universe: int, shown: int, **change: Any) -> Funnel:
    counts: dict[str, Any] = {
        "universe": universe,
        "healthy": shown + 1,
        "priced": shown + 1,
        "reasonable": shown,
        "shown": shown,
        "median_pe": 18.5,
        "median_pfcf": 21.0,
    }
    return Funnel(**{**counts, **change})


FAILURES = (
    CheckFailures(check_name="debt", failed=40, unknown=95),
    CheckFailures(check_name="warning:going_concern", failed=3, unknown=0),
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "candidates.db"
    apply_candidates_migrations(path)
    return path


@pytest.fixture
def store(db: Path) -> Iterator[CandidateStore]:
    with CandidateStore(db) as s:
        yield s


def _select(store: CandidateStore, ciks: tuple[int, ...], month: str = NOVEMBER) -> int:
    """One successful selection whose universe is ciks and 1 to 9, the candidates ciks in order."""
    selection = store.start_selection(month, THRESHOLDS)
    universe = sorted(set(ciks) | set(range(1, 10)))
    store.finish_selection(
        selection,
        _funnel(len(universe), len(ciks)),
        FAILURES,
        [_company(n) for n in universe],
        [_candidate(rank, n) for rank, n in enumerate(ciks, start=1)],
    )
    return selection


def _count(store: CandidateStore, table: str) -> int:
    return int(store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# ----------------------------------------------------------------------- a selection, whole
def test_a_finished_selection_is_read_back_whole(store: CandidateStore) -> None:
    candidates = [_candidate(1, 3), _candidate(2, 1, pe=None)]  # kept on P/FCF alone
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    store.finish_selection(
        selection,
        _funnel(4, 2),
        FAILURES,
        [_company(1), _company(2, sic=None), _company(3), _company(4)],
        list(reversed(candidates)),  # ranks, not the order given, set the order
    )
    latest = store.latest_selection()
    assert latest is not None
    assert (latest.id, latest.month, latest.funnel) == (selection, NOVEMBER, _funnel(4, 2))
    assert latest.candidates == tuple(candidates)  # figures and dates round-trip
    assert latest.failures == tuple(sorted(FAILURES, key=lambda f: f.check_name))
    assert latest.findings == ()
    assert latest.finished_at >= latest.started_at
    # The thresholds it ran by, T1–T8, without the schedule.
    assert latest.method == THRESHOLDS.method()
    assert "selection_weekday" not in latest.method
    assert store.latest_companies()[1] == CompanyIndustry(
        cik=_cik(2), ticker="T2", name="Test Co 2", sic=None
    )


def test_drop_1s_dividend_and_growth_round_trip(store: CandidateStore) -> None:
    # candidates-additions drop 1 (candidates.db version 2): stored with the row, read back whole.
    paying = _candidate(
        1,
        1,
        dividend="YES",
        dividend_yield=0.027,
        dividend_mark="ONE_OFF",
        revenue_growth1=0.124,
        revenue_cagr3=0.131,
        growth_label="GROWING",
    )
    unknown = _candidate(
        2, 2, dividend="UNKNOWN", revenue_growth1=-0.02, revenue_cagr3_why="TOO_FEW_YEARS"
    )
    unread = _candidate(
        3, 3, dividend="NO", revenue_growth1_why="UNKNOWN", revenue_cagr3_why="UNKNOWN"
    )
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    store.finish_selection(selection, _funnel(4, 3), FAILURES, [_company(n) for n in range(1, 5)],
                           [paying, unknown, unread])  # fmt: skip
    latest = store.latest_selection()
    assert latest is not None and latest.candidates == (paying, unknown, unread)


BOTH = "a growth figure or why it is not, never both"
TOGETHER = "worked out together, or none of them"


@pytest.mark.parametrize(
    ("row", "message"),
    [
        # AC-05: a figure, or why it is not — never both.
        ({"dividend": "NO", "revenue_growth1": 0.1, "revenue_growth1_why": "UNKNOWN",
          "revenue_cagr3": 0.1}, BOTH),
        ({"dividend": "NO", "revenue_growth1": 0.1, "revenue_cagr3": 0.1,
          "revenue_cagr3_why": "TOO_FEW_YEARS"}, BOTH),
        # Worked out with the dividend, so a row never shows a growth cell empty with no reason;
        # and none of it on a row of a selection made before drop 1.
        ({"dividend": "NO", "revenue_growth1": 0.1}, TOGETHER),
        ({"revenue_growth1_why": "UNKNOWN", "revenue_cagr3_why": "UNKNOWN"}, TOGETHER),
    ],
)  # fmt: skip
def test_growth_is_a_figure_or_why_and_comes_with_the_dividend(
    row: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _candidate(1, 1, **row)


@pytest.mark.parametrize(
    "change",
    [
        {"dividend": "NO", "dividend_yield": 0.01},
        {"dividend": "UNKNOWN", "dividend_mark": "CUT"},
        {"dividend_yield": 0.02},  # a yield with no dividend worked out at all
    ],
)
def test_a_yield_or_a_mark_comes_only_with_a_dividend_paid(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="a yield or a mark comes with a dividend paid only"):
        _candidate(1, 1, **change)


@pytest.mark.parametrize("dividend_yield", [None, 0.0, -0.01, 1.2])
def test_a_dividend_paid_has_a_yield_that_can_be(dividend_yield: float | None) -> None:
    with pytest.raises(ValidationError, match="a dividend paid has a yield above 0 and at most 1"):
        _candidate(1, 1, dividend="YES", dividend_yield=dividend_yield)


@pytest.mark.parametrize(
    "change",
    [{"revenue_growth1": 0.1}, {"revenue_cagr3": 0.1}, {}],
)
def test_a_growth_label_stands_on_both_its_figures(change: dict[str, Any]) -> None:
    # AC-05: with a figure missing, no label is given.
    with pytest.raises(ValidationError, match="a growth label stands on both of its figures"):
        _candidate(1, 1, growth_label="STEADY", **change)


def test_a_selection_in_which_nothing_passed_is_still_a_selection(store: CandidateStore) -> None:
    # AC-09: the tab says "No company passed this month's checks", with the funnel — never blank.
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    funnel = Funnel(universe=2, healthy=0, priced=0, reasonable=0, shown=0)
    store.finish_selection(selection, funnel, FAILURES, [_company(1), _company(2)], [])
    latest = store.latest_selection()
    assert latest is not None and latest.candidates == () and latest.funnel == funnel


def test_the_latest_successful_selection_is_shown_and_the_one_before_is_last_months(
    store: CandidateStore,
) -> None:
    assert store.latest_selection() is None
    assert store.previous_candidate_ciks() is None
    assert store.latest_companies() == []
    assert store.latest_attempt() is None
    _select(store, (1, 2), month="2026-10")
    assert store.previous_candidate_ciks() is None  # the first list: nothing to be new against
    november = _select(store, (2, 3))
    attempt = store.latest_attempt()
    assert attempt is not None and (attempt.id, attempt.month, attempt.status) == (
        november,
        NOVEMBER,
        "OK",
    )
    failed = store.start_selection("2026-12", THRESHOLDS)
    store.fail_selection(failed, "SEC: HTTP 503")
    # The failed attempt is the latest, newer than the selection the tab still shows (AC-10).
    attempt = store.latest_attempt()
    assert attempt is not None
    assert (attempt.id, attempt.month, attempt.status, attempt.reason) == (
        failed,
        "2026-12",
        "FAILED",
        "SEC: HTTP 503",
    )
    latest = store.latest_selection()
    assert latest is not None and latest.id == november
    assert [c.cik for c in latest.candidates] == [_cik(2), _cik(3)]
    assert store.previous_candidate_ciks() == {_cik(1), _cik(2)}
    assert [c.cik for c in store.latest_companies()] == [_cik(n) for n in range(1, 10)]


# ------------------------------------------------------------------- a failed selection
def test_a_failed_selection_keeps_its_funnel_and_has_no_candidates(store: CandidateStore) -> None:
    before = _select(store, (1,), month="2026-10")
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    funnel = Funnel(universe=3012, healthy=210)  # failed at pricing: fewer than half priced
    store.fail_selection(selection, "the broker priced 80 of 210", funnel, FAILURES)
    row = store.conn.execute(
        "SELECT status, reason, universe, healthy, priced, finished_at IS NOT NULL "
        "FROM selections WHERE id = ?",
        (selection,),
    ).fetchone()
    assert row == ("FAILED", "the broker priced 80 of 210", 3012, 210, None, 1)
    failures = store.conn.execute(
        "SELECT check_name, failed, unknown FROM selection_failures WHERE selection_id = ? "
        "ORDER BY check_name",
        (selection,),
    ).fetchall()
    assert failures == [("debt", 40, 95), ("warning:going_concern", 3, 0)]
    for table in ("candidates", "companies"):
        assert store.conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE selection_id = ?", (selection,)
        ).fetchone() == (0,)
    # The tab goes on showing the previous month's, with its date (AC-10).
    latest = store.latest_selection()
    assert latest is not None and latest.id == before


def test_a_selection_that_failed_before_any_count_keeps_its_reason(store: CandidateStore) -> None:
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    store.fail_selection(selection, "companyfacts.zip: connection reset")
    month = store.month_selections(NOVEMBER)
    assert month.last is not None and month.last.reason == "companyfacts.zip: connection reset"
    assert store.conn.execute(
        "SELECT universe, shown, median_pe FROM selections WHERE id = ?", (selection,)
    ).fetchone() == (None, None, None)


def test_a_month_says_whether_it_succeeded_and_how_its_last_attempt_ended(
    store: CandidateStore,
) -> None:
    empty = store.month_selections(NOVEMBER)
    assert (empty.succeeded, empty.attempts, empty.last) == (False, 0, None)
    first = store.start_selection(NOVEMBER, THRESHOLDS)
    running = store.month_selections(NOVEMBER)
    assert running.last is not None and (running.last.status, running.last.finished_at) == (
        "RUNNING",
        None,
    )
    store.fail_selection(first, "SEC: timeout")
    failed = store.month_selections(NOVEMBER)
    assert (failed.succeeded, failed.attempts) == (False, 1)
    assert failed.last is not None and (failed.last.status, failed.last.reason) == (
        "FAILED",
        "SEC: timeout",
    )
    _select(store, (1,))  # the retry next day
    done = store.month_selections(NOVEMBER)
    assert (done.succeeded, done.attempts) == (True, 2)
    assert done.last is not None and (done.last.status, done.last.reason) == ("OK", None)
    assert store.month_selections("2026-12").attempts == 0


def test_the_latest_attempts_are_read_newest_first_for_the_log(store: CandidateStore) -> None:
    # Candidates t11: the Log tab words each selection, as it does each collection (AC-10).
    first = store.start_selection(NOVEMBER, THRESHOLDS)
    store.fail_selection(first, "the SEC: refused with HTTP 503")
    second = _select(store, (1,))
    third = store.start_selection("2026-12", THRESHOLDS)
    got = store.recent_attempts(2)
    assert [(a.id, a.status) for a in got] == [(third, "RUNNING"), (second, "OK")]
    assert [a.reason for a in store.recent_attempts(5)] == [
        None,
        None,
        "the SEC: refused with HTTP 503",
    ]


def test_a_candidate_with_no_ratio_to_store_keeps_none(store: CandidateStore) -> None:
    # Net cash passes T4 whatever the earnings, and growth from no revenue passes T6 (t07): neither
    # has a number, and the store keeps none rather than one no filing gives (t11).
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    bare = _candidate(1, 1, net_debt_to_ebitda=None, revenue_growth5=None)
    store.finish_selection(
        selection, _funnel(9, 1), FAILURES, [_company(n) for n in range(1, 10)], [bare]
    )
    latest = store.latest_selection()
    assert latest is not None and latest.candidates == (bare,)


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "November", "2026-11-07"])
def test_a_month_is_written_as_the_tab_reads_it(store: CandidateStore, month: str) -> None:
    with pytest.raises(ValueError, match="2026-11"):
        store.start_selection(month, THRESHOLDS)
    with pytest.raises(ValueError, match="2026-11"):
        store.month_selections(month)


def test_a_selection_is_finished_once(store: CandidateStore) -> None:
    selection = _select(store, (1,))
    with pytest.raises(ValueError, match="not running"):
        store.fail_selection(selection, "a second finish")
    failed = store.start_selection("2026-12", THRESHOLDS)
    store.fail_selection(failed, "SEC: timeout")
    universe = [_company(n) for n in range(1, 10)]
    with pytest.raises(ValueError, match="not running"):
        store.finish_selection(failed, _funnel(9, 0), (), universe, [])
    with pytest.raises(ValueError, match="not running"):
        store.fail_selection(999, "an unknown selection")
    month = store.month_selections("2026-12")
    assert month.last is not None and month.last.status == "FAILED"
    assert _count(store, "companies") == 9  # only the first selection's


def test_a_failed_selection_says_why(store: CandidateStore) -> None:
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    with pytest.raises(ValueError, match="says why"):
        store.fail_selection(selection, "  ")


# (the change to an otherwise good finish, what the refusal says). Nothing is written by any.
BAD_FINISHES: list[tuple[dict[str, Any], str]] = [
    ({"funnel": Funnel(universe=3, healthy=2, priced=2, reasonable=2)}, "every count"),
    ({"companies": [_company(1), _company(2)]}, "the universe is its companies"),
    ({"companies": [_company(1), _company(2), _company(2)]}, "in a universe once"),
    ({"candidates": [_candidate(1, 1)]}, "shown is its candidates"),
    ({"candidates": [_candidate(1, 1), _candidate(3, 2)]}, "ranked 1 to N"),
    ({"candidates": [_candidate(1, 1), _candidate(1, 2)]}, "ranked 1 to N"),
    ({"candidates": [_candidate(1, 1), _candidate(2, 7)]}, "one of the universe's companies"),
    ({"failures": [FAILURES[0], FAILURES[0]]}, "counted once"),
]


@pytest.mark.parametrize(("change", "says"), BAD_FINISHES)
def test_a_finish_whose_parts_disagree_is_refused_and_writes_nothing(
    store: CandidateStore, change: dict[str, Any], says: str
) -> None:
    selection = store.start_selection(NOVEMBER, THRESHOLDS)
    good: dict[str, Any] = {
        "funnel": _funnel(3, 2),
        "failures": FAILURES,
        "companies": [_company(1), _company(2), _company(3)],
        "candidates": [_candidate(1, 1), _candidate(2, 2)],
    }
    with pytest.raises(ValueError, match=says):
        store.finish_selection(selection, **{**good, **change})
    for table in ("companies", "candidates", "selection_failures"):
        assert _count(store, table) == 0
    month = store.month_selections(NOVEMBER)
    assert month.last is not None and month.last.status == "RUNNING"
    store.finish_selection(selection, **good)  # still running, so it can finish after all
    assert store.month_selections(NOVEMBER).succeeded


# ------------------------------------------------------------------ the models refuse
@pytest.mark.parametrize(
    ("make", "says"),
    [
        (lambda: Funnel(universe=10, healthy=11), "never widens"),
        (lambda: Funnel(universe=10, priced=3), "never widens"),
        (lambda: Funnel(universe=10, healthy=4, median_pe=15.0), "no median before"),
        (lambda: _candidate(1, 1, pe=None, pfcf=None), "P/E or a P/FCF"),
        (lambda: _candidate(1, 1, newest_filed=date(2026, 9, 1)), "newest of its figures"),
        (lambda: _candidate(1, 1, figures=()), "at least 1"),
        (lambda: _candidate(1, 1, pe="N/A"), "valid number"),
        (lambda: _candidate(1, 1, roc=float("nan")), "finite"),
        (lambda: _candidate(1, 1, price=0.0), "greater than 0"),
        (lambda: _candidate(1, 1, price_source="YAHOO"), "BROKER"),
        (lambda: _candidate(1, 1, tenk_url="http://www.sec.gov/x.htm"), "pattern"),
        (lambda: _candidate(1, 1, tenk_url="javascript:alert(1)"), "pattern"),
        (lambda: _candidate(1, 1, cik="1"), "pattern"),
        (lambda: _candidate(0, 1), "greater than or equal to 1"),
        (lambda: _company(1, sic=0), "greater than or equal to 1"),
        (lambda: CheckFailures(check_name="Return on capital", failed=1, unknown=0), "pattern"),
        (lambda: CheckFailures(check_name="roc", failed=-1, unknown=0), "greater than or equal"),
        (
            lambda: Finding(
                cik=_cik(1),
                kind="NOTE",
                what="customer concentration",
                filing_url=f"{SEC}/1/10k.htm",
                filed=date(2026, 2, 20),
            ),
            "quote",
        ),
    ],
)
def test_the_models_refuse_what_the_tables_would_take(make: Any, says: str) -> None:
    with pytest.raises(ValidationError, match=says):
        make()


# --------------------------------------------------------------------------- findings
def _finding(n: int = 1, what: str = "restatement (8-K item 4.02)") -> Finding:
    return Finding(
        cik=_cik(n),
        kind="WARNING",
        what=what,
        filing_url=f"{SEC}/{n}/8k.htm",
        filed=date(2026, 11, 12),
    )


def test_a_finding_is_stored_once_however_often_it_is_found(store: CandidateStore) -> None:
    selection = _select(store, (1, 2))
    assert store.add_finding(selection, _finding()) is True
    assert store.add_finding(selection, _finding()) is False  # the next day's watch
    assert store.add_finding(selection, _finding(what="auditor change (8-K item 4.01)")) is True
    note = Finding(
        cik=_cik(2),
        kind="NOTE",
        what="two customers are 40% of revenue",
        filing_url=f"{SEC}/2/10k.htm",
        filed=date(2026, 2, 20),
        quote="our two largest customers accounted for 40% of net sales",
    )
    assert store.add_finding(selection, note) is True
    latest = store.latest_selection()
    assert latest is not None
    assert [(f.cik, f.kind, f.what) for f in latest.findings] == [
        (_cik(1), "WARNING", "restatement (8-K item 4.02)"),
        (_cik(1), "WARNING", "auditor change (8-K item 4.01)"),
        (_cik(2), "NOTE", "two customers are 40% of revenue"),
    ]
    assert latest.findings[2].quote == note.quote
    assert latest.findings[0].filed == date(2026, 11, 12)


def test_a_finding_is_about_a_candidate_of_a_successful_selection(store: CandidateStore) -> None:
    selection = _select(store, (1,))
    with pytest.raises(ValueError, match="not one of selection"):
        store.add_finding(selection, _finding(n=5))  # in the universe, not shown
    failed = store.start_selection("2026-12", THRESHOLDS)
    store.fail_selection(failed, "SEC: timeout")
    with pytest.raises(ValueError, match="not one of selection"):
        store.add_finding(failed, _finding())
    assert _count(store, "findings") == 0


# ----------------------------------------------------------------- the cycle's view, read-only
def test_the_cycles_view_reads_the_selection_and_refuses_every_write(db: Path) -> None:
    with CandidateStore(db) as writer:
        selection = _select(writer, (1,))
    with CandidateStore(db, read_only=True) as reader:
        latest = reader.latest_selection()
        assert latest is not None and latest.id == selection
        assert len(reader.latest_companies()) == 9
        with reader.reading():  # one state of the file for several reads
            assert reader.previous_candidate_ciks() is None
            assert reader.latest_selection() == latest
        writes = (
            lambda: reader.start_selection("2026-12", THRESHOLDS),
            lambda: reader.add_finding(selection, _finding()),
            lambda: reader.fail_selection(selection, "x"),
            lambda: reader.conn.execute("DELETE FROM candidates"),
        )
        for write in writes:
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                write()
    with CandidateStore(db) as writer:
        assert writer.month_selections("2026-12").attempts == 0
        assert _count(writer, "findings") == 0
        assert _count(writer, "candidates") == 1


def test_the_cycles_view_never_creates_the_file(tmp_path: Path) -> None:
    missing = tmp_path / "candidates.db"
    with pytest.raises(sqlite3.OperationalError):
        with CandidateStore(missing, read_only=True):
            pass
    assert not missing.exists()


def test_why_the_cycle_cannot_read_the_file_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "candidates.db"
    assert "no selection has run" in (unreadable_reason(path) or "")
    assert not path.exists()
    connect(path).close()  # an empty database: created, never migrated
    assert "not migrated yet" in (unreadable_reason(path) or "")
    apply_candidates_migrations(path)
    assert unreadable_reason(path) is None
    state = tmp_path / "state.db"
    apply_migrations(state)
    assert "is not a candidates file" in (unreadable_reason(state) or "")
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database at all" * 100)
    assert "could not be read" in (unreadable_reason(garbage) or "")
    # Held by the selection past the wait: not a reason to show, but for the caller to leave the
    # tabs as they were.
    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.05)
    holder = connect(path)
    try:
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            unreadable_reason(path)
    finally:
        holder.close()
