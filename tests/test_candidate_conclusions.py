"""candidates.db version 4 in the store (candidates-additions t06): report conclusions kept by
company and quarter, shown again only when a fact changes state, the store naming why; what the
estimate's source answered, and the count of requests made to it. Synthetic identifiers only.

The PRD's worked example (AC-06) is the conclusion used throughout: EPS 1.12 against an estimate of
1.05, revenue +6.1% on the same quarter a year before, margin 18.1% against 18.3% — "2 of 3 improved".
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from trading_agent.config import CandidatesConfig
from trading_agent.dashboard.findings import KIND_WORDS
from trading_agent.earnings.history import Outcome
from trading_agent.earnings.history import QuarterEps
from trading_agent.state.candidate_store import (
    CONCLUSIONS_VERSION,
    CYCLE_READS_VERSION,
    CandidateStore,
    Company,
    Conclusion,
    Estimate,
    EstimateOutcome,
    Figure,
    Finding,
    FindingKind,
    Funnel,
    OutsideFigure,
    unreadable_reason,
)
from trading_agent.state import migrations
from trading_agent.state.migrations import apply_candidates_migrations
from trading_agent.state.schema import CANDIDATES_SCHEMA_VERSION

from tests.test_candidate_store import _candidate

CIK = "0000000001"
OTHER = "0000000002"
SEC = "https://www.sec.gov/Archives/edgar/data/1"
ACCESSION = "0000000001-26-000042"
AMENDMENT = "0000000001-26-000057"
READ = datetime(2026, 11, 5, 14, 0, tzinfo=timezone.utc)
FIRST = datetime(2026, 11, 5, 15, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc)


def _filed(name: str, value: float, period_end: date = date(2026, 9, 30)) -> Figure:
    return Figure(
        name=name,
        value=value,
        period_end=period_end,
        accession=ACCESSION,
        form="10-Q",
        filed=date(2026, 11, 4),
    )


def _outside(name: str, value: float) -> OutsideFigure:
    return OutsideFigure(
        name=name,
        value=value,
        period_end=date(2026, 9, 30),
        source="ALPHA_VANTAGE",
        read_at=READ,
    )


def _conclusion(**change: Any) -> Conclusion:
    """The PRD's example: 2 of 3 improved, announced by an 8-K the day before the 10-Q."""
    row: dict[str, Any] = {
        "cik": CIK,
        "period_end": date(2026, 9, 30),
        "ticker": "ONE",
        "quarter": "Q3 FY2026",
        "form": "10-Q",
        "accession": ACCESSION,
        "report_url": f"{SEC}/q3.htm",
        "filed": date(2026, 11, 4),
        "announced": date(2026, 11, 3),
        "announced_from": "8-K",
        "days": 91,
        "days_before": 91,
        "revenue": 1061.0,
        "revenue_before": 1000.0,
        "operating_income": 192.0,
        "operating_income_before": 183.0,
        "revenue_state": "IMPROVED",
        "margin_state": "UNCHANGED",
        "facts_pending_since": None,
        "facts_misses": 0,
        "eps_reported": 1.12,
        "eps_estimate": 1.05,
        "eps_state": "IMPROVED",
        "eps_read_at": READ,
        "eps_pending_since": None,
        "eps_misses": 0,
        "improved": 2,
        "figures": (
            _filed("revenue", 1061.0),
            _filed("revenue", 1000.0, date(2025, 9, 30)),
            _outside("eps_reported", 1.12),
            _outside("eps_estimate", 1.05),
        ),
        "news": True,
    }
    return Conclusion(**{**row, **change})


FILED_FIGURES = (_filed("revenue", 1061.0), _filed("revenue", 1000.0, date(2025, 9, 30)))
# The same report while its estimate has not come: 1 of 3 so far.
PENDING: dict[str, Any] = {
    "eps_reported": None,
    "eps_estimate": None,
    "eps_state": "PENDING",
    "eps_read_at": None,
    "eps_pending_since": READ,
    "improved": 1,
    "figures": FILED_FIGURES,
}
# ... and while its figures are not readable yet (AC-12).
FIGURES_PENDING: dict[str, Any] = {
    "revenue": None,
    "revenue_before": None,
    "operating_income": None,
    "operating_income_before": None,
    "revenue_state": "PENDING",
    "margin_state": "PENDING",
    "facts_pending_since": READ,
    "improved": 1,
    "figures": (_outside("eps_reported", 1.12), _outside("eps_estimate", 1.05)),
}
# Nothing yet but the report itself: 0 of 3.
BOTH_PENDING: dict[str, Any] = {**FIGURES_PENDING, **PENDING, "improved": 0, "figures": ()}


@pytest.fixture
def store(tmp_path: Path) -> Iterator[CandidateStore]:
    db = tmp_path / "candidates.db"
    apply_candidates_migrations(db)
    with CandidateStore(db) as s:
        yield s


# ------------------------------------------------------------------------------ conclusions
def _stored(store: CandidateStore, cik: str = CIK) -> Any:
    stored = store.conclusion(cik, date(2026, 9, 30))
    assert stored is not None
    return stored


def test_a_conclusion_is_stored_new_and_read_back_whole(store: CandidateStore) -> None:
    conclusion = _conclusion()
    assert store.save_conclusion(conclusion, FIRST) == "NEW"
    stored = _stored(store)
    assert (stored.change, stored.shown_at) == ("NEW", FIRST)
    # Every field as worked out — the two figures from the source with its name and the time read,
    # in place of a filing (AC-14).
    assert stored.model_dump(exclude={"change", "shown_at"}) == conclusion.model_dump()
    assert isinstance(stored.figures[2], OutsideFigure)
    assert isinstance(stored.figures[0], Figure)
    assert store.latest_conclusions([CIK]) == {CIK: stored}
    assert store.conclusion(OTHER, date(2026, 9, 30)) is None


def test_a_conclusion_with_nothing_changed_in_state_keeps_its_change_and_when_it_was_shown(
    store: CandidateStore,
) -> None:
    store.save_conclusion(_conclusion(**PENDING), FIRST)
    # The next day the source answered without the quarter's estimate: one miss counted, no fact
    # moved, so the row is not shown again (AC-11).
    assert store.save_conclusion(_conclusion(**PENDING, eps_misses=1), LATER) is None
    stored = _stored(store)
    assert (stored.eps_misses, stored.change, stored.shown_at) == (1, "NEW", FIRST)


@pytest.mark.parametrize(
    ("before", "after", "change"),
    [
        (PENDING, {}, "ESTIMATE_CAME"),
        (FIGURES_PENDING, {}, "FIGURES_CAME"),
        # Both at once: the figures are named, the estimate with them.
        (BOTH_PENDING, {}, "FIGURES_CAME"),
        # Five days without: the pending fact settles (AC-11, AC-12).
        (PENDING, {**PENDING, "eps_state": "NO_ESTIMATE", "eps_pending_since": None}, "SETTLED"),
        (
            FIGURES_PENDING,
            {
                **FIGURES_PENDING,
                "revenue_state": "UNKNOWN",
                "margin_state": "UNKNOWN",
                "facts_pending_since": None,
            },
            "SETTLED",
        ),
        # A fact settling while another's estimate came: the estimate is what is named.
        (
            BOTH_PENDING,
            {
                **FIGURES_PENDING,
                "revenue_state": "UNKNOWN",
                "margin_state": "UNKNOWN",
                "facts_pending_since": None,
            },
            "ESTIMATE_CAME",
        ),
    ],
)
def test_a_pending_fact_moving_shows_the_conclusion_again_with_why(
    store: CandidateStore, before: dict[str, Any], after: dict[str, Any], change: str
) -> None:
    store.save_conclusion(_conclusion(**before), FIRST)
    assert store.save_conclusion(_conclusion(**after), LATER) == change
    stored = _stored(store)
    assert (stored.change, stored.shown_at) == (change, LATER)


def test_a_fact_moving_with_no_new_report_and_nothing_pending_is_refused(
    store: CandidateStore,
) -> None:
    store.save_conclusion(_conclusion(), FIRST)
    worse = _conclusion(revenue=990.0, revenue_state="WORSE", improved=1)
    with pytest.raises(ValueError, match="no new report and nothing pending"):
        store.save_conclusion(worse, LATER)
    assert _stored(store).revenue_state == "IMPROVED"


def test_an_amendment_changing_no_fact_is_kept_and_tells_nothing(store: CandidateStore) -> None:
    store.save_conclusion(_conclusion(), FIRST)
    amended = _conclusion(
        form="10-Q/A",
        accession=AMENDMENT,
        report_url=f"{SEC}/q3a.htm",
        filed=date(2026, 11, 6),
        revenue=1062.0,
        news=False,
    )
    # AC-13: nothing told — but the amendment is the quarter's report now, so the watch does not
    # take it for one still to read; the original's news stands.
    assert store.save_conclusion(amended, LATER) is None
    stored = _stored(store)
    assert (stored.accession, stored.form, stored.revenue) == (AMENDMENT, "10-Q/A", 1062.0)
    assert (stored.change, stored.shown_at, stored.news) == ("NEW", FIRST, True)


def test_an_amendment_changing_a_fact_replaces_the_conclusion_once(store: CandidateStore) -> None:
    store.save_conclusion(_conclusion(news=False), FIRST)
    amended = _conclusion(
        form="10-Q/A",
        accession=AMENDMENT,
        filed=date(2026, 11, 6),
        revenue=1005.0,
        revenue_state="UNCHANGED",
        improved=1,
    )
    assert store.save_conclusion(amended, LATER) == "AMENDED"
    assert store.save_conclusion(amended, LATER + timedelta(days=1)) is None
    stored = _stored(store)
    # An amendment is a report of its own: its news is decided again.
    assert (stored.improved, stored.change, stored.shown_at, stored.news) == (
        1,
        "AMENDED",
        LATER,
        True,
    )


def test_news_is_kept_as_first_decided_when_a_pending_fact_moves(store: CandidateStore) -> None:
    # Filed and first shown within the week; its estimate came only after refusals and limit notes
    # ran past it. Worked out again then, "news" would read no — but the report was news when first
    # shown, so its estimate coming is named in the day summary (AC-10, AC-11).
    store.save_conclusion(_conclusion(**PENDING), FIRST)
    assert store.save_conclusion(_conclusion(news=False), LATER) == "ESTIMATE_CAME"
    assert _stored(store).news is True
    # And a catch-up stays one.
    store.save_conclusion(_conclusion(cik=OTHER, ticker="TWO", news=False, **PENDING), FIRST)
    store.save_conclusion(_conclusion(cik=OTHER, ticker="TWO", news=True), LATER)
    assert _stored(store, OTHER).news is False


def test_a_naive_moment_is_refused_whether_or_not_anything_moves(store: CandidateStore) -> None:
    store.save_conclusion(_conclusion(), FIRST)
    with pytest.raises(ValueError, match="carries its time zone"):
        store.save_conclusion(_conclusion(), datetime(2026, 11, 6, 15, 0))


def test_each_companys_latest_quarter_is_the_one_its_row_shows(store: CandidateStore) -> None:
    store.save_conclusion(_conclusion(), FIRST)
    june = _conclusion(
        period_end=date(2026, 6, 27),
        quarter="Q2 FY2026",
        filed=date(2026, 8, 5),
        announced=date(2026, 8, 4),
        news=False,
    )
    store.save_conclusion(june, LATER)  # a catch-up stored after the newer quarter
    store.save_conclusion(_conclusion(cik=OTHER, ticker="TWO"), FIRST)
    latest = store.latest_conclusions([CIK, OTHER, "0000000003"])
    assert {cik: c.quarter for cik, c in latest.items()} == {CIK: "Q3 FY2026", OTHER: "Q3 FY2026"}
    assert store.latest_conclusions([]) == {}


def test_the_cycles_view_reads_conclusions_and_refuses_to_store_one(tmp_path: Path) -> None:
    db = tmp_path / "candidates.db"
    apply_candidates_migrations(db)
    with CandidateStore(db) as writer:
        writer.save_conclusion(_conclusion(), FIRST)
    with CandidateStore(db, read_only=True) as reader:
        assert set(reader.latest_conclusions([CIK])) == {CIK}
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.save_conclusion(_conclusion(cik=OTHER), LATER)


# (a change to the PRD's example, what the refusal says)
REFUSED: list[tuple[dict[str, Any], str]] = [
    ({"improved": 3}, "improved counts the facts improved, 2 of 3"),
    ({"form": "10-K"}, "a 10-K's quarter is the fourth"),
    ({"quarter": "Q4 FY2026"}, "a 10-K's quarter is the fourth"),
    ({"quarter": "Q3 2026"}, "String should match pattern"),
    ({"filed": date(2026, 9, 29)}, "filed after its quarter ends"),
    ({"announced_from": None}, "an announced day says where it was found"),
    ({"announced": None}, "an announced day says where it was found"),
    ({"announced": date(2026, 11, 5)}, "announced after the quarter and by the report"),
    ({"announced": date(2026, 9, 30)}, "announced after the quarter and by the report"),
    (
        {"announced": date(2026, 11, 20), "announced_from": "ALPHA_VANTAGE"},
        "announced after the quarter and by the report",
    ),
    # Each way round: never compared without its figures, nor "unknown" beside them.
    ({"revenue_before": None}, "revenue is compared when both quarters' revenue is known"),
    ({"revenue_before": 0.0}, "revenue is compared when both quarters' revenue is known"),
    (
        {"revenue_state": "UNKNOWN", "improved": 1},
        "revenue is compared when both quarters' revenue is known",
    ),
    (
        {"operating_income_before": None},
        "a margin is compared when both quarters' figures are known",
    ),
    (
        {"margin_state": "UNKNOWN"},
        "a margin is compared when both quarters' figures are known",
    ),
    (
        {**FIGURES_PENDING, "revenue": 1061.0, "revenue_before": 1000.0},
        "revenue is compared when both quarters' revenue is known",
    ),
    ({"facts_pending_since": READ}, "figures pending, and since when, go together"),
    (
        {**FIGURES_PENDING, "facts_pending_since": None},
        "figures pending, and since when, go together",
    ),
    ({"eps_pending_since": READ}, "an estimate pending, and since when, go together"),
    ({**PENDING, "eps_pending_since": None}, "an estimate pending, and since when, go together"),
    ({"eps_estimate": None}, "EPS is compared when the figure and its estimate are known"),
    (
        {"eps_state": "PENDING", "eps_pending_since": READ, "improved": 1},
        "EPS is compared when the figure and its estimate are known",
    ),
    (
        {"eps_state": "NO_ESTIMATE", "improved": 1},
        "EPS is compared when the figure and its estimate are known",
    ),
    (
        {**PENDING, "eps_pending_since": datetime(2026, 11, 5, 14, 0)},
        "a moment carries its time zone",
    ),
    # The source's figures stand on its figures in `figures`, read at the one time (AC-14).
    ({"eps_read_at": None}, "a figure from the source says when it was read"),
    ({"figures": FILED_FIGURES}, "each of the source's figures with its source, and no other"),
    (
        {"figures": (*FILED_FIGURES, _outside("eps_reported", 1.12))},
        "each of the source's figures with its source, and no other",
    ),
    (
        {**PENDING, "figures": (*FILED_FIGURES, _outside("eps_estimate", 1.05))},
        "each of the source's figures with its source, and no other",
    ),
    (
        {**PENDING, "eps_read_at": READ},
        "a figure from the source says when it was read",
    ),
    (
        {"figures": (_outside("eps_reported", 1.12), _outside("eps_estimate", 1.0))},
        "eps_estimate is its source's figure, read at eps_read_at",
    ),
    (
        {"eps_read_at": READ + timedelta(hours=1)},
        "eps_reported is its source's figure, read at eps_read_at",
    ),
    (
        {
            "figures": (
                _outside("eps_reported", 1.12),
                _outside("eps_reported", 1.12),
                _outside("eps_estimate", 1.05),
            )
        },
        "each of the source's figures once",
    ),
    ({"report_url": "/Archives/q3.htm"}, "String should match pattern"),
    ({"accession": "1-26-42"}, "String should match pattern"),
    ({"days": 0}, "greater than or equal to 1"),
    ({"news": 1}, "Input should be a valid boolean"),  # strict: the store writes the 0 or 1
]


@pytest.mark.parametrize(("change", "says"), REFUSED)
def test_a_conclusion_that_does_not_stand_on_its_figures_is_refused(
    change: dict[str, Any], says: str
) -> None:
    with pytest.raises(ValidationError, match=says):
        _conclusion(**change)


@pytest.mark.parametrize(
    "change",
    [
        # A fact the agent cannot give counts as not improved, and says why (AC-08).
        {
            "eps_state": "NO_ESTIMATE",
            "eps_estimate": None,
            "improved": 1,
            "figures": (*FILED_FIGURES, _outside("eps_reported", 1.12)),
        },
        {**PENDING, "eps_state": "NO_ESTIMATE", "eps_pending_since": None},
        # The reported figure in, its estimate still to come.
        {
            **PENDING,
            "eps_reported": 1.12,
            "eps_read_at": READ,
            "figures": (*FILED_FIGURES, _outside("eps_reported", 1.12)),
        },
        {"revenue_state": "UNKNOWN", "margin_state": "UNKNOWN", "revenue": None, "improved": 1},
        # Revenue known, the operating income not yet readable.
        {
            "margin_state": "PENDING",
            "facts_pending_since": READ,
            "operating_income": None,
        },
        FIGURES_PENDING,
        {"announced": None, "announced_from": None},
        # The source's reported day, in the same window as an 8-K's.
        {"announced": date(2026, 11, 2), "announced_from": "ALPHA_VANTAGE"},
        # "No estimate" beside the estimate alone: the results never came from the source.
        {
            **PENDING,
            "eps_state": "NO_ESTIMATE",
            "eps_pending_since": None,
            "eps_estimate": 1.05,
            "eps_read_at": READ,
            "figures": (*FILED_FIGURES, _outside("eps_estimate", 1.05)),
        },
        {"form": "10-K", "quarter": "Q4 FY2026", "days": 98, "days_before": 91},
        {"form": "10-Q/A"},
        BOTH_PENDING,
    ],
)
def test_a_conclusion_may_lack_what_it_says_it_lacks(change: dict[str, Any]) -> None:
    _conclusion(**change)


# ------------------------------------------------------------------- the estimate's source
def _quarter(fiscal_end: date, reported: float | None, estimate: float | None) -> Estimate:
    return Estimate(
        fiscal_end=fiscal_end,
        reported_on=fiscal_end + timedelta(days=30) if reported is not None else None,
        reported_eps=reported,
        estimated_eps=estimate,
    )


def test_an_answer_keeps_its_quarters_latest_first_and_a_newer_one_replaces_them(
    store: CandidateStore,
) -> None:
    store.record_estimate_request(
        "ONE",
        "ANSWERED",
        READ,
        [_quarter(date(2026, 6, 27), 1.01, 0.98), _quarter(date(2026, 9, 30), None, 1.05)],
    )
    # After the report, the source lists the quarter with its figure — and without its estimate.
    store.record_estimate_request("ONE", "ANSWERED", LATER, [_quarter(date(2026, 9, 30), 1.12, None)])
    kept = store.estimates("ONE")
    assert [(e.fiscal_end, e.reported_eps, e.estimated_eps, e.read_at) for e in kept] == [
        (date(2026, 9, 30), 1.12, 1.05, LATER),  # the estimate kept, not erased
        (date(2026, 6, 27), 1.01, 0.98, READ),  # not in the newer answer: kept as it was
    ]
    assert kept[0].reported_on == date(2026, 10, 30)
    assert store.estimates("TWO") == []


@pytest.mark.parametrize("outcome", ["NO_QUARTERS", "LIMIT", "REFUSED", "FAILED"])
def test_every_request_is_counted_whatever_it_came_to(store: CandidateStore, outcome: Any) -> None:
    store.record_estimate_request("ONE", outcome, READ)
    assert store.requests_since(READ - timedelta(hours=24)) == 1
    assert store.estimates("ONE") == []


def test_the_requests_of_the_last_24_hours_are_counted(store: CandidateStore) -> None:
    now = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    for hours_ago in (30, 24, 23, 1):
        store.record_estimate_request("ONE", "ANSWERED", now - timedelta(hours=hours_ago))
    # One asked exactly 24 hours ago is outside the window, as the day before's.
    assert store.requests_since(now - timedelta(hours=24)) == 2
    assert store.requests_since(now) == 0
    assert CandidatesConfig().max_estimate_requests == 22


@pytest.mark.parametrize(
    ("ticker", "outcome", "quarters", "says"),
    [
        ("ONE", "LIMIT", [_quarter(date(2026, 9, 30), 1.0, 1.0)], "with an answer only"),
        (
            "ONE",
            "ANSWERED",
            [_quarter(date(2026, 9, 30), 1.0, 1.0), _quarter(date(2026, 9, 30), 1.1, 1.0)],
            "answered once a request",
        ),
        ("", "ANSWERED", [], "for a ticker"),
    ],
)
def test_a_request_that_cannot_be_is_refused_and_nothing_is_counted(
    store: CandidateStore, ticker: str, outcome: Any, quarters: list[Estimate], says: str
) -> None:
    with pytest.raises(ValueError, match=says):
        store.record_estimate_request(ticker, outcome, READ, quarters)
    assert store.requests_since(READ - timedelta(days=1)) == 0


def test_the_outcomes_stored_are_the_sources_own() -> None:
    assert set(get_args(EstimateOutcome)) == set(get_args(Outcome))


def test_a_quarter_is_kept_as_the_source_gives_it_by_the_same_names() -> None:
    # No figure mapped by hand: a reported figure and its estimate cannot be swapped on the way.
    given = QuarterEps(
        fiscal_end=date(2026, 9, 30),
        reported_on=date(2026, 11, 3),
        reported_eps=1.12,
        estimated_eps=1.05,
    )
    assert Estimate.model_validate(given.model_dump()).model_dump() == given.model_dump()


def test_the_cycle_reads_a_file_drop_1_left_and_its_conclusions_once_it_has_them(
    tmp_path: Path,
) -> None:
    # A deploy that leaves the file at 3 for the next selection to migrate leaves the tabs written,
    # the report columns empty until then (t12's review).
    assert CYCLE_READS_VERSION == 3 < CONCLUSIONS_VERSION == CANDIDATES_SCHEMA_VERSION
    db = tmp_path / "candidates.db"
    with pytest.MonkeyPatch.context() as m:
        m.setattr(migrations, "CANDIDATES_SCHEMA_VERSION", 3)
        assert apply_candidates_migrations(db) == 3
    assert unreadable_reason(db) is None
    with CandidateStore(db, read_only=True) as reader:
        assert reader.latest_conclusions([CIK], lax=True) == {}


def test_the_cycles_read_leaves_out_a_row_its_model_refuses(store: CandidateStore) -> None:
    # One bad row costs that company's report columns, never the tabs (t12's review).
    store.save_conclusion(_conclusion(), FIRST)
    store.save_conclusion(_conclusion(cik=OTHER, ticker="TWO"), FIRST)
    store.conn.execute("UPDATE report_conclusions SET improved = 3 WHERE cik = ?", (OTHER,))
    store.conn.commit()
    assert set(store.latest_conclusions([CIK, OTHER], lax=True)) == {CIK}
    with pytest.raises(ValidationError):
        store.latest_conclusions([CIK, OTHER])


def test_a_figure_from_the_source_is_read_at_a_known_time() -> None:
    with pytest.raises(ValidationError, match="carries its time zone"):
        OutsideFigure(
            name="eps_reported",
            value=1.12,
            period_end=date(2026, 9, 30),
            source="ALPHA_VANTAGE",
            read_at=datetime(2026, 11, 5, 14, 0),
        )


# --------------------------------------------------------------------- Findings: REPORT
def _selection_with_one_candidate(store: CandidateStore) -> int:
    selection_id = store.start_selection("2026-11", CandidatesConfig())
    store.finish_selection(
        selection_id,
        Funnel(universe=1, healthy=1, priced=1, reasonable=1, shown=1),
        (),
        (Company(cik=CIK, ticker="T1", name="Test Co 1", exchange="NYSE", sic=3571),),
        (_candidate(1, 1),),
    )
    return selection_id


def test_a_report_line_is_a_finding_of_its_own_kind_and_quotes_nothing(
    store: CandidateStore,
) -> None:
    selection_id = _selection_with_one_candidate(store)
    line = Finding(
        cik=CIK,
        kind="REPORT",
        what="Q3 FY2026: 2 of 3 improved · not a recommendation",
        filing_url=f"{SEC}/q3.htm",
        filed=date(2026, 11, 4),
    )
    assert store.add_finding(selection_id, line) is True
    assert store.add_finding(selection_id, line) is False
    selection = store.latest_selection()
    assert selection is not None
    assert [f.kind for f in selection.findings] == ["REPORT"]
    with pytest.raises(ValidationError, match="quotes nothing"):
        Finding(**{**line.model_dump(), "quote": "word for word"})


def test_the_findings_tab_has_a_word_for_every_kind() -> None:
    assert set(KIND_WORDS) == set(get_args(FindingKind))


# ------------------------------------------------------- stored with the selection (t10)
TWO_SHOWN: tuple[Any, ...] = (
    Funnel(universe=2, healthy=2, priced=2, reasonable=2, shown=2),
    (),
    (
        Company(cik=CIK, ticker="ONE", name="One Co", exchange="NYSE", sic=3571),
        Company(cik=OTHER, ticker="TWO", name="Two Co", exchange="NYSE", sic=3571),
    ),
    (_candidate(1, 1, ticker="ONE"), _candidate(2, 2, ticker="TWO")),
)
def test_a_selections_conclusions_are_stored_with_it_and_one_refused_is_left_alone(
    store: CandidateStore,
) -> None:
    # The quarter stored with its revenue worse; worked out again as improved with nothing pending:
    # refused, and the selection and the other company's conclusion stand.
    store.save_conclusion(_conclusion(revenue=990.0, revenue_state="WORSE", improved=1), FIRST)
    selection_id = store.start_selection("2026-12", CandidatesConfig())
    refused = store.finish_selection(
        selection_id,
        *TWO_SHOWN,
        (_conclusion(), _conclusion(cik=OTHER, ticker="TWO", news=False)),
        at=LATER,
    )
    assert [(r.cik, r.ticker) for r in refused] == [(CIK, "ONE")]
    assert "nothing pending" in refused[0].why
    assert _stored(store).revenue_state == "WORSE"
    assert (_stored(store, OTHER).change, _stored(store, OTHER).shown_at) == ("NEW", LATER)
    assert store.latest_selection() is not None


@pytest.mark.parametrize(
    ("conclusions", "at", "says"),
    [
        ((_conclusion(),), None, "with the moment they are shown"),
        # A naive moment is refused once, not taken for every conclusion's refusal.
        ((_conclusion(),), datetime(2026, 12, 5, 10, 0), "carries its time zone"),
        # A conclusion of no candidate of the selection, or under another ticker.
        ((_conclusion(cik="0000000009", ticker="NINE"),), LATER, "one of the selection's"),
        ((_conclusion(ticker="T1"),), LATER, "one of the selection's"),
    ],
)
def test_a_finish_with_conclusions_that_cannot_be_is_refused_whole(
    store: CandidateStore, conclusions: tuple[Conclusion, ...], at: datetime | None, says: str
) -> None:
    selection_id = store.start_selection("2026-12", CandidatesConfig())
    with pytest.raises(ValueError, match=says):
        store.finish_selection(selection_id, *TWO_SHOWN, conclusions, at=at)
    assert store.latest_selection() is None
    assert store.latest_conclusions([CIK, "0000000009"]) == {}


def test_an_ask_records_each_request_it_sent(store: CandidateStore) -> None:
    # Four attempts that failed, then the answer: five requests against the day's count (N3).
    store.record_estimate_request(
        "ONE", "ANSWERED", READ, [_quarter(date(2026, 9, 30), 1.12, 1.05)], sent=5
    )
    assert store.requests_since(READ - timedelta(seconds=1)) == 5
    rows = store.conn.execute("SELECT outcome FROM estimate_requests ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["FAILED"] * 4 + ["ANSWERED"]
    with pytest.raises(ValueError, match="nothing left the host"):
        store.record_estimate_request("ONE", "REFUSED", READ, sent=0)



# --------------------------------------------------------------------- the watch's (t11)
def test_a_quarter_dated_two_ways_is_one_row_keyed_by_its_figures_end(store: CandidateStore) -> None:
    # The SEC dates the 10-Q 30 September; the facts end its quarter on the 26th, a 52/53-week
    # year's Saturday. Stored from the filing while its figures wait, it moves to the facts' end.
    pending = _conclusion(**FIGURES_PENDING, period_end=date(2026, 9, 30))
    store.save_conclusion(pending, FIRST)
    assert store.conclusion(CIK, date(2026, 9, 26)) is not None  # found within the week
    came = _conclusion(period_end=date(2026, 9, 26))
    assert store.save_conclusion(came, LATER) == "FIGURES_CAME"
    rows = store.conn.execute("SELECT period_end FROM report_conclusions").fetchall()
    assert rows == [("2026-09-26",)]
    assert store.latest_conclusions([CIK])[CIK].shown_at == LATER


def test_a_conclusion_and_its_line_are_stored_together_and_a_line_once(
    store: CandidateStore,
) -> None:
    selection_id = store.start_selection("2026-12", CandidatesConfig())
    store.finish_selection(selection_id, *TWO_SHOWN)

    def line(change: Any) -> Finding:
        return Finding(cik=CIK, kind="REPORT", what=f"Q3 FY2026: {change}",
                       filing_url=f"{SEC}/q3.htm", filed=date(2026, 11, 4))

    saved = store.save_and_tell(_conclusion(**PENDING), FIRST, selection_id, line)
    assert (saved.change, saved.told) == ("NEW", True)
    # Nothing moved: no line asked for.
    saved = store.save_and_tell(_conclusion(**PENDING, eps_misses=1), LATER, selection_id, line)
    assert (saved.change, saved.told) == (None, False)
    # A line refused with its conclusion: neither is kept.
    with pytest.raises(ValueError, match="not one of selection"):
        store.save_and_tell(_conclusion(), LATER, selection_id + 1, line)
    assert _stored(store).eps_state == "PENDING"
    latest = store.latest_selection()
    assert latest is not None and [f.what for f in latest.findings] == ["Q3 FY2026: NEW"]



def test_the_reports_told_since_a_moment_are_read_with_their_tickers(store: CandidateStore) -> None:
    selection_id = store.start_selection("2026-12", CandidatesConfig())
    store.finish_selection(selection_id, *TWO_SHOWN)
    line = Finding(cik=OTHER, kind="REPORT", what="Q3 FY2026: 1 of 3 improved · not a recommendation",
                   filing_url=f"{SEC}/q3.htm", filed=date(2026, 11, 4))
    store.add_finding(selection_id, line)
    store.add_finding(selection_id, line.model_copy(update={"kind": "WARNING", "what": "late"}))
    [told] = store.reports_told_since(None)
    assert (told.ticker, told.what) == ("TWO", line.what)
    assert store.reports_told_since(told.found_at) == []
