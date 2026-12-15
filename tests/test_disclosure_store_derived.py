"""The derived rows and the decisions of disclosures.db (Iter 4 t17; data-model.md rules R-3, R-4).

Derived rows are replaced only within their own method version; lines and verdicts are only ever
added. Rows are built by t07's typed factories, with synthetic identifiers only.
"""

from __future__ import annotations

import ast
import math
import re
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.test_disclosure_store import (
    FILING,
    INSIDER,
    ISSUER,
    filing,
    insider,
    issuer,
    purchase,
)
from trading_agent.state import disclosure_store as store_module
from trading_agent.state.disclosure_store import (
    DailyBar,
    DisclosureStore,
    InsiderLabel,
    PurchaseExclusion,
    PurchaseKey,
    Signal,
    SignalScore,
    TradeMonth,
    Verdict,
    VerdictExclusion,
    VerdictLead,
    VerdictStat,
)
from trading_agent.state.migrations import apply_disclosures_migrations

OTHER_ISSUER = "0000000003"
OTHER_FILING = "0000000003-26-000001"
ENTRY = date(2026, 10, 13)
EXIT = date(2026, 11, 12)


@pytest.fixture
def ds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DisclosureStore]:
    """A migrated file with one company, one insider and one filing of five purchase lines, and a
    clock one second further at every reading."""
    start = datetime(2026, 10, 12, 3, 30, tzinfo=timezone.utc)
    ticks: list[datetime] = []

    def tick() -> str:
        ticks.append(start + timedelta(seconds=len(ticks)))
        return ticks[-1].isoformat(timespec="microseconds")

    monkeypatch.setattr(store_module, "utcnow", tick)
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as s:
        s.store_issuers([issuer(), issuer(cik=OTHER_ISSUER, name="Other Co", ticker="OTHR")])
        s.store_insiders([insider()])
        s.store_filings([filing(), filing(accession=OTHER_FILING, issuer_cik=OTHER_ISSUER)])
        s.store_purchases([purchase(line_no=n) for n in range(1, 6)])
        s.store_purchases([purchase(accession=OTHER_FILING)])
        yield s


def key(line_no: int = 1, accession: str = FILING) -> PurchaseKey:
    return PurchaseKey(accession=accession, line_no=line_no)


def label(year: int = 2026, value: str = "OPPORTUNISTIC", owner: str = INSIDER) -> InsiderLabel:
    return InsiderLabel(**{"owner_cik": owner, "year": year, "label": value})


def exclusion(line_no: int = 1, reason: str = "AMENDED") -> PurchaseExclusion:
    return PurchaseExclusion(**{"purchase": key(line_no), "reason": reason})


def signal(*lines: int, **overrides: Any) -> Signal:
    row: dict[str, Any] = {
        "issuer_cik": ISSUER,
        "label": "OPPORTUNISTIC",
        "entry_session": ENTRY,
        "living": True,
        "purchases": tuple(key(n) for n in (lines or (1,))),
    }
    return Signal(**(row | overrides))


def score(**overrides: Any) -> SignalScore:
    row: dict[str, Any] = {
        "size_class": "SMALL",
        "exit_session": EXIT,
        "entry_adj": 10.0,
        "exit_adj": 11.0,
        "index_entry_adj": 200.0,
        "index_exit_adj": 202.0,
        "outcome": 0.09,
    }
    return SignalScore(**(row | overrides))


def stat(**overrides: Any) -> VerdictStat:
    row: dict[str, Any] = {
        "label": "OPPORTUNISTIC",
        "size_class": "ALL",
        "signals": 120,
        "purchases": 150,
        "early_exits": 3,
        "months": 40,
        "mean": 0.012,
        "margin": 0.004,
    }
    return VerdictStat(**(row | overrides))


def verdict(scope: str = "LIVING", **overrides: Any) -> Verdict:
    row: dict[str, Any] = {
        "method_version": 1,
        "line_id": 1,
        "scope": scope,
        "verdict": "WORKS",
        "unclassified": 7,
        "unpriced": 3,
        "stats": (stat(), stat(label="ROUTINE", mean=0.001)),
        "exclusions": (VerdictExclusion(reason="AMENDED", purchases=4),),
    }
    return Verdict(**(row | overrides))


def counts_only(scope: str) -> Verdict:
    """A verdict before any line: counts, no average, no margin (PRD AC-02)."""
    return verdict(
        scope,
        line_id=None,
        verdict=None,
        stats=(stat(mean=None, margin=None),),
    )


def _rows(ds: DisclosureStore, sql: str) -> list[tuple[Any, ...]]:
    return ds.conn.execute(sql).fetchall()


# ===================================================================== derived: replaced only
# within their own method version (rule R-4)
def test_a_label_is_replaced_within_its_version_and_not_counted_again(ds: DisclosureStore) -> None:
    assert ds.store_labels(1, [label(2025), label(2026)]) == 2
    # A backfill fills in the years before: the same key under the same version is replaced.
    assert ds.store_labels(1, [label(2026, "ROUTINE")]) == 0
    assert ds.label(1, INSIDER, 2026) == "ROUTINE"
    assert ds.label(1, INSIDER, 2025) == "OPPORTUNISTIC"
    assert ds.label(1, INSIDER, 2024) is None


def test_labels_of_one_version_survive_replacing_another_versions(ds: DisclosureStore) -> None:
    ds.store_labels(1, [label(2026, "OPPORTUNISTIC")])
    assert ds.store_labels(2, [label(2026, "UNCLASSIFIED")]) == 1
    ds.store_labels(2, [label(2026, "ROUTINE")])
    assert ds.label(1, INSIDER, 2026) == "OPPORTUNISTIC"
    assert ds.label(2, INSIDER, 2026) == "ROUTINE"


def test_an_exclusion_reason_is_replaced_within_its_version_only(ds: DisclosureStore) -> None:
    assert ds.store_purchase_exclusions(1, [exclusion(1, "AMENDED"), exclusion(2)]) == 2
    assert ds.store_purchase_exclusions(2, [exclusion(1, "NOT_A_PRICE")]) == 1
    first = _rows(ds, "SELECT * FROM purchase_exclusions ORDER BY purchase_id, method_version")

    # The same reason again changes nothing, not even when it was decided.
    assert ds.store_purchase_exclusions(1, [exclusion(1, "AMENDED")]) == 0
    assert _rows(ds, "SELECT * FROM purchase_exclusions ORDER BY 1, 2") == first

    # A different reason replaces version 2's row, with its new decision time; version 1 stays.
    assert ds.store_purchase_exclusions(2, [exclusion(1, "OUTSIDE_DAY_RANGE")]) == 0
    rows = _rows(ds, "SELECT purchase_id, method_version, reason, decided_at "
                     "FROM purchase_exclusions ORDER BY 1, 2")
    assert [r[:3] for r in rows] == [
        (1, 1, "AMENDED"),
        (1, 2, "OUTSIDE_DAY_RANGE"),
        (2, 1, "AMENDED"),
    ]
    assert rows[1][3] > first[1][3]
    assert rows[0] == first[0]


def test_signals_of_one_version_survive_replacing_another_versions(ds: DisclosureStore) -> None:
    one = ds.store_signal(1, signal(1))
    ds.score_signal(one, score(outcome=0.09))
    two = ds.store_signal(2, signal(1))
    assert two != one
    ds.score_signal(two, score(outcome=0.05))
    ds.exclude_signal(two, "NO_PRICE")
    [kept] = ds.signals(1)
    assert kept.outcome == 0.09 and kept.excluded_reason is None
    [replaced] = ds.signals(2)
    assert replaced.outcome is None and replaced.excluded_reason == "NO_PRICE"
    # The same purchase in one signal per version: version 2's grouping did not move version 1's.
    assert ds.signal_purchases(one) == ds.signal_purchases(two) == [key(1)]


# ------------------------------------------------------------------------ derived: refusals
@pytest.mark.parametrize("version", [0, -1, True, 1.0, "1"])
def test_a_method_version_is_a_whole_number_from_one(ds: DisclosureStore, version: Any) -> None:
    with pytest.raises(ValueError, match="method version"):
        ds.store_labels(version, [label()])
    with pytest.raises(ValueError, match="method version"):
        ds.signals(version)


def test_an_exclusion_for_a_purchase_never_stored_is_refused_and_nothing_written(
    ds: DisclosureStore,
) -> None:
    with pytest.raises(ValueError, match="no purchase .* line 9"):
        ds.store_purchase_exclusions(1, [exclusion(1), exclusion(9)])
    assert _rows(ds, "SELECT * FROM purchase_exclusions") == []


def test_a_label_for_an_insider_never_stored_is_refused_and_nothing_written(
    ds: DisclosureStore,
) -> None:
    with pytest.raises(ValueError, match="no insider 0000000009"):
        ds.store_labels(1, [label(), label(owner="0000000009")])
    assert _rows(ds, "SELECT * FROM insider_labels") == []


def test_the_purchases_of_a_signal_never_stored_are_refused(ds: DisclosureStore) -> None:
    with pytest.raises(ValueError, match="no signal 99"):
        ds.signal_purchases(99)


def test_one_write_naming_a_key_twice_is_refused(ds: DisclosureStore) -> None:
    with pytest.raises(ValueError, match="two labels"):
        ds.store_labels(1, [label(2026), label(2026, "ROUTINE")])
    with pytest.raises(ValueError, match="twice"):
        ds.store_purchase_exclusions(1, [exclusion(1), exclusion(1, "NOT_A_PRICE")])
    with pytest.raises(ValueError, match="twice"):
        ds.store_signal(1, signal(1, 1))
    assert _rows(ds, "SELECT * FROM insider_labels") == []
    assert _rows(ds, "SELECT * FROM purchase_exclusions") == []
    assert _rows(ds, "SELECT * FROM signals") == []


def test_a_reason_outside_the_methods_list_is_refused() -> None:
    with pytest.raises(ValidationError):
        exclusion(reason="FELT_WRONG")
    with pytest.raises(ValidationError):
        label(value="LUCKY")


# --------------------------------------------------------------------------------- signals
def test_five_directors_buying_on_one_day_make_one_signal(ds: DisclosureStore) -> None:
    first = ds.store_signal(1, signal(1, 2, 3))
    # Two more filings for the same entry session, stored by a later step: added, not a new signal.
    again = ds.store_signal(1, signal(3, 4, 5))
    assert again == first
    assert len(ds.signals(1)) == 1
    assert ds.signal_purchases(first) == [key(n) for n in range(1, 6)]


def test_storing_a_signal_again_updates_only_whether_the_company_trades(
    ds: DisclosureStore,
) -> None:
    signal_id = ds.store_signal(1, signal(1))
    ds.record_first_price(signal_id, 10.25, datetime(2026, 10, 13, 13, 31, tzinfo=timezone.utc))
    before = ds.signals(1)[0]
    ds.store_signal(1, signal(1, living=False))
    after = ds.signals(1)[0]
    assert after.living is False
    assert after.model_copy(update={"living": True}) == before


def test_a_purchase_in_another_company_is_refused(ds: DisclosureStore) -> None:
    with pytest.raises(ValueError, match="another company"):
        ds.store_signal(1, signal(purchases=(key(1, OTHER_FILING),)))
    assert _rows(ds, "SELECT * FROM signals") == []


def test_a_purchase_already_in_another_signal_of_its_version_is_refused(
    ds: DisclosureStore,
) -> None:
    ds.store_signal(1, signal(1, 2))
    # The same purchases under a routine label, or on another session, would be scored twice.
    with pytest.raises(ValueError, match="already belongs to signal 1"):
        ds.store_signal(1, signal(2, 3, label="ROUTINE"))
    assert len(ds.signals(1)) == 1
    assert _rows(ds, "SELECT signal_id, purchase_id FROM signal_purchases ORDER BY 2") == [
        (1, 1),
        (1, 2),
    ]


def test_a_signal_without_purchases_is_refused() -> None:
    with pytest.raises(ValidationError):
        signal(purchases=())


def test_the_first_price_is_written_once_and_never_replaced(ds: DisclosureStore) -> None:
    signal_id = ds.store_signal(1, signal(1))
    live = datetime(2026, 10, 13, 9, 31, tzinfo=timezone(timedelta(hours=-4)))
    assert ds.record_first_price(signal_id, 10.25, live) is True
    assert ds.record_first_price(signal_id, 99.0, live + timedelta(days=1)) is False
    stored = ds.signals(1)[0]
    assert stored.first_price == 10.25
    assert stored.first_price_at == live
    assert _rows(ds, "SELECT first_price_at FROM signals") == [("2026-10-13T13:31:00.000000+00:00",)]


@pytest.mark.parametrize("price", [0.0, -1.0, math.inf, math.nan, True, "10"])
def test_a_first_price_that_is_not_a_price_is_refused(ds: DisclosureStore, price: Any) -> None:
    signal_id = ds.store_signal(1, signal(1))
    with pytest.raises(ValueError, match="price"):
        ds.record_first_price(signal_id, price, datetime(2026, 10, 13, 13, 31, tzinfo=timezone.utc))


def test_a_first_price_without_a_time_zone_or_signal_is_refused(ds: DisclosureStore) -> None:
    signal_id = ds.store_signal(1, signal(1))
    with pytest.raises(ValueError, match="time zone"):
        ds.record_first_price(signal_id, 10.0, datetime(2026, 10, 13, 9, 31))
    with pytest.raises(ValueError, match="no signal 99"):
        ds.record_first_price(99, 10.0, datetime(2026, 10, 13, 13, 31, tzinfo=timezone.utc))


def test_a_score_is_stored_whole_in_one_statement(ds: DisclosureStore) -> None:
    signal_id = ds.store_signal(1, signal(1))
    ds.score_signal(signal_id, score())
    [scored] = ds.signals(1)
    assert (
        scored.size_class,
        scored.exit_session,
        scored.entry_adj,
        scored.exit_adj,
        scored.index_entry_adj,
        scored.index_exit_adj,
        scored.outcome,
    ) == ("SMALL", EXIT, 10.0, 11.0, 200.0, 202.0, 0.09)
    assert scored.scored_at is not None
    assert scored.early_exit is False
    assert not scored.is_open
    # One UPDATE writes the outcome and all four prices (rule R-1): no second statement can part them.
    source = Path(store_module.__file__).read_text()
    [statement] = [s for s in _sql_literals(source) if "outcome = ?" in s]
    assert all(f"{column} = ?" in statement for column in ("entry_adj", "exit_adj",
                                                            "index_entry_adj", "index_exit_adj",
                                                            "early_exit", "scored_at"))


def test_an_exit_past_the_window_is_refused(ds: DisclosureStore) -> None:
    signal_id = ds.store_signal(1, signal(1))
    with pytest.raises(ValueError, match="more than 30 days after entry"):
        ds.score_signal(signal_id, score(exit_session=ENTRY + timedelta(days=31)))
    ds.score_signal(signal_id, score(exit_session=ENTRY + timedelta(days=30)))


def test_an_early_exit_is_stored_and_may_be_the_entry_session(ds: DisclosureStore) -> None:
    # A stock that stopped trading on its entry day (O12): its exit is the entry session itself.
    signal_id = ds.store_signal(1, signal(1))
    ds.score_signal(signal_id, score(exit_session=ENTRY, early_exit=True, outcome=-0.5))
    [scored] = ds.signals(1)
    assert (scored.exit_session, scored.early_exit, scored.outcome) == (ENTRY, True, -0.5)


@pytest.mark.parametrize("exit_session", [ENTRY, ENTRY - timedelta(days=1)])
def test_an_exit_not_after_the_entry_is_refused(ds: DisclosureStore, exit_session: date) -> None:
    signal_id = ds.store_signal(1, signal(1))
    with pytest.raises(ValueError, match="not after entry"):
        ds.score_signal(signal_id, score(exit_session=exit_session))
    assert ds.signals(1)[0].is_open
    with pytest.raises(ValueError, match="not after entry"):
        ds.score_signal(signal_id, score(exit_session=ENTRY - timedelta(days=1), early_exit=True))


@pytest.mark.parametrize(
    "field", ["entry_adj", "exit_adj", "index_entry_adj", "index_exit_adj"]
)
@pytest.mark.parametrize("value", [0.0, -1.0, math.inf, math.nan])
def test_a_score_from_a_price_that_is_not_one_is_refused(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        score(**{field: value})


def test_an_exclusion_clears_a_score_and_a_score_clears_an_exclusion(ds: DisclosureStore) -> None:
    signal_id = ds.store_signal(1, signal(1))
    ds.score_signal(signal_id, score())
    ds.exclude_signal(signal_id, "NO_SIZE_CLASS")
    [excluded] = ds.signals(1)
    assert excluded.excluded_reason == "NO_SIZE_CLASS"
    assert excluded.outcome is None and excluded.size_class is None
    assert excluded.entry_adj is None and excluded.exit_session is None
    assert excluded.early_exit is None
    ds.score_signal(signal_id, score(outcome=-0.02))
    [scored] = ds.signals(1)
    assert scored.outcome == -0.02 and scored.excluded_reason is None


def test_an_unknown_signal_or_reason_is_refused(ds: DisclosureStore) -> None:
    signal_id = ds.store_signal(1, signal(1))
    not_a_signal_reason: Any = "OUTSIDE_DAY_RANGE"
    with pytest.raises(ValueError, match="not a reason"):
        ds.exclude_signal(signal_id, not_a_signal_reason)
    with pytest.raises(ValueError, match="no signal 99"):
        ds.exclude_signal(99, "NO_PRICE")
    with pytest.raises(ValueError, match="no signal 99"):
        ds.score_signal(99, score())


def test_open_signals_are_those_with_neither_an_outcome_nor_an_exclusion(
    ds: DisclosureStore,
) -> None:
    scored = ds.store_signal(1, signal(1))
    excluded = ds.store_signal(1, signal(2, entry_session=ENTRY + timedelta(days=1)))
    still_open = ds.store_signal(1, signal(3, entry_session=ENTRY + timedelta(days=2)))
    ds.score_signal(scored, score())
    ds.exclude_signal(excluded, "NO_PRICE")
    assert [s.id for s in ds.signals(1)] == [scored, excluded, still_open]
    assert [s.id for s in ds.signals(1, open_only=True)] == [still_open]
    assert ds.signals(2) == []


# =========================================================== decisions: only ever added (R-4)
def _sql_literals(source: str) -> list[str]:
    """Every string in the module, adjacent literals joined as Python joins them."""
    return [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


DECISIONS = r"(lines|verdicts|verdict_stats|verdict_exclusions)\b"


def test_the_store_has_no_statement_that_changes_or_removes_a_line_or_a_verdict() -> None:
    statements = _sql_literals(Path(store_module.__file__).read_text())
    changing = re.compile(
        rf"\b(UPDATE\s+{DECISIONS}|DELETE\s+FROM\s+{DECISIONS}|REPLACE\s+INTO\s+{DECISIONS}"
        rf"|INSERT\s+OR\s+\w+\s+INTO\s+{DECISIONS}|DROP\s+TABLE)",
        re.IGNORECASE,
    )
    assert [s for s in statements if changing.search(s)] == []
    inserts = [s for s in statements if re.search(rf"\bINSERT\s+INTO\s+{DECISIONS}", s)]
    assert len(inserts) == 4
    assert [s for s in inserts if "ON CONFLICT" in s.upper()] == []


def test_a_new_line_is_added_beside_the_old_one(ds: DisclosureStore) -> None:
    assert ds.current_line() is None
    first = ds.add_line(0.0025, "owner")
    second = ds.add_line(0.005, "owner")
    assert ds.current_line() == second
    assert first.threshold == 0.0025 and first.recorded_by == "owner"
    assert first.recorded_at < second.recorded_at
    assert _rows(ds, "SELECT id, threshold FROM lines ORDER BY id") == [(1, 0.0025), (2, 0.005)]


@pytest.mark.parametrize("threshold", [math.nan, math.inf, True, "0.0025", None])
def test_a_line_that_is_not_a_number_is_refused(ds: DisclosureStore, threshold: Any) -> None:
    with pytest.raises(ValueError, match="line is"):
        ds.add_line(threshold, "owner")
    assert ds.current_line() is None


def test_a_line_names_who_recorded_it(ds: DisclosureStore) -> None:
    with pytest.raises(ValueError, match="who recorded"):
        ds.add_line(0.0025, "  ")


def test_an_average_for_a_verdict_without_a_line_is_refused(ds: DisclosureStore) -> None:
    # By the model, so it cannot be built at all.
    with pytest.raises(ValidationError, match="no average before a line"):
        verdict(line_id=None, verdict=None)
    # And by the store, for one built around the model's checks.
    bypassed = Verdict.model_construct(
        **(counts_only("ALL").model_dump() | {"stats": (stat(),)})
    )
    with pytest.raises(ValueError, match="no average before a line"):
        ds.store_snapshot([counts_only("LIVING"), bypassed])
    assert _rows(ds, "SELECT * FROM verdicts") == []


def test_before_a_line_a_snapshot_holds_counts_only(ds: DisclosureStore) -> None:
    living, everything = ds.store_snapshot([counts_only("LIVING"), counts_only("ALL")])
    assert (living.scope, everything.scope) == ("LIVING", "ALL")
    assert living.line_id is None and living.verdict is None
    assert [(s.signals, s.months, s.mean, s.margin) for s in living.stats] == [(120, 40, None, None)]


def test_a_verdict_and_its_line_go_together() -> None:
    with pytest.raises(ValidationError, match="against a line"):
        verdict(verdict=None)
    with pytest.raises(ValidationError, match="against a line"):
        verdict(line_id=None, verdict="WORKS", stats=())


def test_a_snapshot_is_stored_with_its_rows_and_read_back_whole(ds: DisclosureStore) -> None:
    line = ds.add_line(0.0025, "owner")
    stored = ds.store_snapshot([verdict("ALL"), verdict("LIVING", verdict="CANNOT_TELL")])
    assert ds.latest_snapshot() == stored
    by_scope = {v.scope: v for v in stored}
    assert by_scope["LIVING"].verdict == "CANNOT_TELL"
    assert by_scope["ALL"].line_id == line.id
    assert by_scope["ALL"].stats == (stat(), stat(label="ROUTINE", mean=0.001))
    assert by_scope["ALL"].exclusions == (VerdictExclusion(reason="AMENDED", purchases=4),)
    assert by_scope["ALL"].formed_at == by_scope["LIVING"].formed_at


def test_a_new_snapshot_is_added_beside_the_old_one(ds: DisclosureStore) -> None:
    old_line = ds.add_line(0.0025, "owner")
    old = ds.store_snapshot([verdict("LIVING"), verdict("ALL")])
    new_line = ds.add_line(0.005, "owner")
    new = ds.store_snapshot(
        [verdict("LIVING", line_id=new_line.id, verdict="DOES_NOT_WORK"),
         verdict("ALL", line_id=new_line.id, verdict="DOES_NOT_WORK")]
    )
    assert ds.latest_snapshot() == new
    # Every earlier verdict keeps the line it was judged against (PRD AC-02).
    assert _rows(ds, "SELECT id, line_id, verdict FROM verdicts ORDER BY id") == [
        (old[0].id, old_line.id, "WORKS"),
        (old[1].id, old_line.id, "WORKS"),
        (new[0].id, new_line.id, "DOES_NOT_WORK"),
        (new[1].id, new_line.id, "DOES_NOT_WORK"),
    ]


def test_an_unbounded_margin_is_kept_and_a_margin_that_is_not_a_number_refused(
    ds: DisclosureStore,
) -> None:
    ds.add_line(0.0025, "owner")
    # Too few months give no interval at all: an unbounded margin reaches both sides of any line.
    wide = verdict("ALL", verdict="CANNOT_TELL", stats=(stat(months=1, margin=math.inf),))
    ds.store_snapshot([verdict("LIVING"), wide])
    [kept] = [v for v in ds.latest_snapshot() if v.scope == "ALL"]
    assert kept.stats[0].margin == math.inf
    for margin in (math.nan, -0.001):
        with pytest.raises(ValidationError):
            stat(margin=margin)
    with pytest.raises(ValidationError):
        stat(mean=math.inf)
    with pytest.raises(ValidationError, match="together"):
        stat(margin=None)


@pytest.mark.parametrize(
    "verdicts",
    [
        [verdict("LIVING")],
        [verdict("LIVING"), verdict("LIVING")],
        [verdict("LIVING"), verdict("ALL"), verdict("ALL")],
    ],
    ids=["one scope", "the same scope twice", "three"],
)
def test_a_snapshot_is_one_verdict_per_scope(ds: DisclosureStore, verdicts: list[Verdict]) -> None:
    ds.add_line(0.0025, "owner")
    with pytest.raises(ValueError, match="living stocks and one on all"):
        ds.store_snapshot(verdicts)


def test_both_verdicts_of_a_snapshot_share_a_line_and_a_method_version(
    ds: DisclosureStore,
) -> None:
    ds.add_line(0.0025, "owner")
    ds.add_line(0.005, "owner")
    # Method version 2 carries a lead per size class (ADR 0018).
    leads = tuple(
        VerdictLead(size_class=size, signals=1, control_signals=1, months=1, mean=0.0, margin=0.1)
        for size in ("ALL", "LARGE", "SMALL")
    )
    for other in (verdict("ALL", line_id=2), verdict("ALL", method_version=2, leads=leads)):
        with pytest.raises(ValueError, match="share a line"):
            ds.store_snapshot([verdict("LIVING"), other])
    assert _rows(ds, "SELECT * FROM verdicts") == []


def test_a_verdict_against_a_line_never_recorded_is_refused(ds: DisclosureStore) -> None:
    with pytest.raises(ValueError, match="against line 1, but the current line is None"):
        ds.store_snapshot([verdict("LIVING"), verdict("ALL")])
    assert ds.latest_snapshot() == []


def test_a_verdict_against_a_line_no_longer_current_is_refused(ds: DisclosureStore) -> None:
    # A collection read line 1; the owner recorded line 2 before the collection stored its verdict.
    ds.add_line(0.0025, "owner")
    ds.add_line(0.005, "owner")
    with pytest.raises(ValueError, match="against line 1, but the current line is 2"):
        ds.store_snapshot([verdict("LIVING"), verdict("ALL")])
    # Counts only, formed before the first line and stored after it, is refused the same way.
    with pytest.raises(ValueError, match="against line None, but the current line is 2"):
        ds.store_snapshot([counts_only("LIVING"), counts_only("ALL")])
    assert _rows(ds, "SELECT * FROM verdicts") == []


def test_the_latest_snapshot_is_found_by_id_whatever_the_clock_says(
    ds: DisclosureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds.add_line(0.0025, "owner")
    # A clock that does not move: two snapshots formed at the same moment stay two.
    monkeypatch.setattr(store_module, "utcnow", lambda: "2026-10-12T06:30:00.000000+00:00")
    first = ds.store_snapshot([verdict("LIVING"), verdict("ALL")])
    second = ds.store_snapshot(
        [verdict("LIVING", verdict="CANNOT_TELL"), verdict("ALL", verdict="CANNOT_TELL")]
    )
    assert len(first) == len(second) == 2
    assert ds.latest_snapshot() == second
    assert {v.verdict for v in second} == {"CANNOT_TELL"}


def test_newest_verdicts_that_are_not_one_snapshot_are_reported(ds: DisclosureStore) -> None:
    ds.conn.execute(
        "INSERT INTO verdicts (formed_at, method_version, line_id, scope, verdict, unclassified, "
        "unpriced) VALUES ('2026-10-12T06:30:00.000000+00:00', 1, NULL, 'ALL', NULL, 0, 0)"
    )
    ds.conn.commit()
    with pytest.raises(RuntimeError, match="not one snapshot"):
        ds.latest_snapshot()


def test_a_verdict_has_one_row_per_label_size_and_reason() -> None:
    with pytest.raises(ValidationError, match="one row per"):
        verdict(stats=(stat(), stat()))
    twice = VerdictExclusion(reason="AMENDED", purchases=1)
    with pytest.raises(ValidationError, match="one row per"):
        verdict(exclusions=(twice, twice))


# ------------------------------------------------------------- what the collection reads (t20)


def test_open_purchases_are_those_neither_excluded_nor_in_a_signal(ds: DisclosureStore) -> None:
    ds.store_purchase_exclusions(1, [exclusion(1)])
    ds.store_signal(1, signal(2))
    open_ = list(ds.open_purchases(1, date(2016, 1, 1)))
    assert [(o.purchase.accession, o.purchase.line_no) for o in open_] == [
        (FILING, 3), (FILING, 4), (FILING, 5), (OTHER_FILING, 1)
    ]
    first = open_[0]
    assert (first.filing.issuer_cik, first.issuer.ticker) == (ISSUER, "TSTC")
    # Built once and shared: a first collection holds some 235,000 of these (t23).
    assert open_[1].filing is open_[2].filing is first.filing
    assert all(o.issuer is first.issuer for o in open_ if o.issuer.cik == first.issuer.cik)
    assert first.filing.accepted_at is not None and first.filing.accepted_at.utcoffset() is not None
    # Another version decides nothing for this one.
    assert len(list(ds.open_purchases(2, date(2016, 1, 1)))) == 6
    assert list(ds.open_purchases(1, date(2027, 1, 1))) == []


def test_open_purchases_come_company_by_company_and_oldest_first_within_each(
    ds: DisclosureStore,
) -> None:
    # Dates interleaved across the two companies: still one company's purchases, then the other's —
    # a collection holds one company's prices at a time (t23).
    early, later = "0000000001-26-000007", "0000000003-26-000007"
    ds.store_filings([
        filing(accession=early, filed_date=date(2026, 9, 1)),
        filing(accession=later, issuer_cik=OTHER_ISSUER, filed_date=date(2026, 9, 2)),
    ])
    ds.store_purchases([
        purchase(accession=early, transaction_date=date(2026, 9, 1)),
        purchase(accession=later, transaction_date=date(2026, 9, 2)),
    ])
    found = ds.open_purchases(1, date(2016, 1, 1))
    order = [(o.issuer.cik, o.purchase.transaction_date) for o in found]
    assert order == sorted(order) and len(order) == 8
    assert order != sorted(order, key=lambda o: o[1])  # not merely oldest first


def test_a_purchase_filed_before_the_period_is_not_in_it_whatever_its_typed_date(
    ds: DisclosureStore,
) -> None:
    # O19: a 2014 filing whose purchase is typed 2024 is out of the period, as its real date is.
    typo = "0000000001-14-000009"
    ds.store_filings([filing(accession=typo, filed_date=date(2014, 11, 18))])
    ds.store_purchases([purchase(accession=typo, transaction_date=date(2024, 11, 18))])
    assert typo not in {o.purchase.accession for o in ds.open_purchases(1, date(2016, 1, 1))}
    assert typo in {o.purchase.accession for o in ds.open_purchases(1, date(2014, 1, 1))}


def test_a_signals_living_mark_follows_the_latest_ticker_map(ds: DisclosureStore) -> None:
    ds.store_signal(1, signal(1))
    assert ds.refresh_signal_living(1) == 0
    ds.store_issuers([issuer(ticker=None, exchange=None, map_date=date(2026, 12, 1))])
    assert ds.refresh_signal_living(1) == 1
    assert [s.living for s in ds.signals(1)] == [False]


def test_the_purchases_of_keys_and_the_tickers_filed(ds: DisclosureStore) -> None:
    got = ds.purchases_of([key(3), key(1)])
    assert [p.line_no for p in got] == [3, 1]
    with pytest.raises(ValueError, match="no purchase"):
        ds.purchases_of([key(9)])
    assert ds.filed_tickers(ISSUER) == ["TSTC"]
    assert ds.filed_tickers("0000000099") == []


def test_trade_months_bars_by_source_and_the_first_collection(ds: DisclosureStore) -> None:
    assert ds.first_collection_started() is None
    collection = ds.start_collection()
    assert ds.first_collection_started() is not None
    ds.finish_collection(collection, "OK")
    ds.store_trade_months([TradeMonth(owner_cik=INSIDER, year=2024, month=m) for m in (3, 1)])
    assert [m.month for m in ds.trade_months_of(INSIDER)] == [1, 3]
    at = datetime(2026, 10, 12, tzinfo=timezone.utc)
    common: dict[str, Any] = {
        "instrument": ISSUER, "session": date(2026, 10, 9), "adj_open": 1.0, "adj_close": 1.0,
        "fetched_at": at,
    }
    ds.store_bars([
        DailyBar(**common, raw_open=None, raw_high=None, raw_low=None, raw_close=None,
                 split_close=2.0, source="BROKER"),
        DailyBar(**common, raw_open=3.0, raw_high=3.0, raw_low=3.0, raw_close=3.0,
                 source="TIINGO"),
    ])
    assert [b.split_close for b in ds.bars_of(ISSUER, "BROKER")] == [2.0]
    assert [b.raw_close for b in ds.bars_of(ISSUER, "TIINGO")] == [3.0]
