"""The verdict (Iter 4 t19, t26; sad.md §6 *Forming the verdict*, §8, §10's second row; PRD AC-01,
AC-02, AC-05, AC-10, AC-12; ADR 0018).

Outcomes are fractions over 30 days: 0.02 is two percent better than the index. The line is
0.0025, +0.25% — the example `data-model.md` gives. Method version 2 judges the opportunistic
signals' lead over routine ones of the same months. Synthetic only (data-model.md § Test fixtures).
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trading_agent.scoring import method
from trading_agent.scoring.method import METHOD_VERSION
from trading_agent.scoring.verdict import (
    Counted,
    ScoredOutcome,
    form_snapshot,
    judge,
    read_signal,
)
from trading_agent.state.disclosure_store import (
    DisclosureStore,
    LineRecord,
    SignalRecord,
    Verdict,
    VerdictLead,
    VerdictStat,
)
from trading_agent.state import migrations
from trading_agent.state.migrations import apply_disclosures_migrations, connect

LINE = LineRecord(
    id=1,
    threshold=0.0025,
    recorded_at=datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc),
    recorded_by="owner",
)


def month(n: int) -> date:
    """The 15th of the n-th month from January 2024."""
    return date(2024 + n // 12, n % 12 + 1, 15)


def outcome(n: int = 0, value: float = 0.02, **overrides: Any) -> ScoredOutcome:
    row: dict[str, Any] = {
        "label": "OPPORTUNISTIC",
        "size_class": "LARGE",
        "living": True,
        "entry_session": month(n),
        "outcome": value,
        "purchases": 1,
        "early_exit": False,
    }
    return ScoredOutcome(**(row | overrides))


def steady(value: float, months: int = 12, **overrides: Any) -> list[ScoredOutcome]:
    """One signal a month, alternating a percent either side of ``value``: a narrow margin."""
    return [
        outcome(n, value + (0.01 if n % 2 else -0.01), **overrides) for n in range(months)
    ]


def routine_at(value: float, months: int = 12, **overrides: Any) -> list[ScoredOutcome]:
    """A control group at ``value`` every month: the lead over it is the opportunistic signals'
    own spread, shifted by ``value``."""
    return [outcome(n, value, **({"label": "ROUTINE"} | overrides)) for n in range(months)]


def routine_flat(months: int = 12) -> list[ScoredOutcome]:
    """A control group that did not move: zero every month."""
    return routine_at(0.0, months)


def stat(verdict: Verdict, label: str = "OPPORTUNISTIC", size: str = "ALL") -> VerdictStat:
    [found] = [s for s in verdict.stats if s.label == label and s.size_class == size]
    return found


def lead(verdict: Verdict, size: str = "ALL") -> VerdictLead:
    [found] = [x for x in verdict.leads if x.size_class == size]
    return found


# ------------------------------------------------------------------------ the four branches
def test_without_a_line_there_are_counts_only() -> None:
    # PRD AC-02: how many were scored, no average, no margin, no verdict — nor a lead.
    living, everything = form_snapshot([*steady(0.05), *routine_flat()], [], None)
    for v in (living, everything):
        assert v.line_id is None and v.verdict is None
        assert all(s.mean is None and s.margin is None for s in v.stats)
        assert all(x.mean is None and x.margin is None for x in v.leads)
        assert stat(v).signals == 12 and stat(v).months == 12
        assert stat(v, "ROUTINE").signals == 12
        assert lead(v).months == 12


def test_a_margin_that_reaches_the_line_cannot_tell_yet() -> None:
    # PRD AC-10: a lead of +0.5% with a margin of about ±0.66% spans +0.25%.
    living, _ = form_snapshot([*steady(0.005), *routine_flat()], [], LINE)
    x = lead(living)
    assert x.mean is not None and x.margin is not None
    assert x.mean == pytest.approx(0.005)
    assert x.mean - x.margin < LINE.threshold < x.mean + x.margin
    assert living.verdict == "CANNOT_TELL"
    assert stat(living).signals == 12  # the count it rests on is shown with it


def test_a_lead_wholly_above_the_line_works() -> None:
    living, _ = form_snapshot([*steady(0.05), *routine_flat()], [], LINE)
    x = lead(living)
    assert x.mean is not None and x.margin is not None
    assert x.mean - x.margin > LINE.threshold
    assert living.verdict == "WORKS"


def test_a_lead_wholly_below_the_line_does_not_work() -> None:
    living, _ = form_snapshot([*steady(-0.04), *routine_flat()], [], LINE)
    x = lead(living)
    assert x.mean is not None and x.margin is not None
    assert x.mean + x.margin < LINE.threshold
    assert living.verdict == "DOES_NOT_WORK"


# ------------------------------------------------------------------------ the control, subtracted
def test_a_control_group_that_moved_is_subtracted_not_a_reason_to_withhold() -> None:
    # ADR 0018: routine signals 3% above zero every month — version 1's "measurement suspect". Now
    # opportunistic ones 5% above zero lead them by 2%, which clears the line.
    living, _ = form_snapshot([*steady(0.05), *routine_at(0.03)], [], LINE)
    routine = stat(living, "ROUTINE")
    assert routine.mean is not None and routine.margin is not None
    assert abs(routine.mean) > routine.margin
    assert lead(living).mean == pytest.approx(0.02)
    assert living.verdict == "WORKS"


def test_signals_above_zero_but_below_the_control_do_not_work() -> None:
    # As on the host's first full history: opportunistic signals +2%, routine ones +3% — on their
    # own above the line, a point behind the control. Version 2 says so.
    living, _ = form_snapshot([*steady(0.02), *routine_at(0.03)], [], LINE)
    s = stat(living)
    assert s.mean is not None and s.margin is not None
    assert s.mean - s.margin > LINE.threshold
    assert lead(living).mean == pytest.approx(-0.01)
    assert living.verdict == "DOES_NOT_WORK"


def test_a_month_in_which_every_stock_rose_cancels() -> None:
    # Both labels 10% up in odd months and flat in even ones: the opportunistic average swings, the
    # lead does not — its margin is far narrower than the average's own.
    swing = [outcome(n, (0.10 if n % 2 else 0.0) + 0.01) for n in range(12)]
    control = [outcome(n, 0.10 if n % 2 else 0.0, label="ROUTINE") for n in range(12)]
    living, _ = form_snapshot([*swing, *control], [], LINE)
    own, x = stat(living), lead(living)
    assert own.margin is not None and x.margin is not None and x.mean is not None
    assert x.mean == pytest.approx(0.01)
    assert x.margin < own.margin / 100
    assert living.verdict == "WORKS"


# ------------------------------------------------------------------------ edges of the branches
def test_fewer_than_two_months_cannot_tell_yet() -> None:
    # Tracker O10: 50 signals, all in one month, +5% each — an unbounded margin.
    january = [outcome(0, 0.05) for _ in range(50)]
    living, _ = form_snapshot([*january, *routine_flat()], [], LINE)
    assert stat(living).margin == math.inf
    assert living.verdict == "CANNOT_TELL"


def test_nothing_to_average_cannot_tell_yet() -> None:
    living, _ = form_snapshot(routine_flat(), [], LINE)
    assert stat(living).signals == 0 and stat(living).mean is None
    assert lead(living).months == 0 and lead(living).mean is None
    assert living.verdict == "CANNOT_TELL"


def test_without_routine_signals_there_is_nothing_to_compare() -> None:
    # Version 1 judged these +5% alone and said "works"; version 2 has no month to compare.
    living, _ = form_snapshot(steady(0.05), [], LINE)
    assert stat(living).mean == pytest.approx(0.05)
    assert lead(living).months == 0 and lead(living).mean is None
    assert living.verdict == "CANNOT_TELL"


def test_only_the_months_with_both_labels_are_compared() -> None:
    # Opportunistic signals in twelve months, routine ones in the first six: six months compared;
    # the other six still count in the opportunistic row.
    living, _ = form_snapshot([*steady(0.05), *routine_flat(6)], [], LINE)
    assert stat(living).months == 12 and lead(living).months == 6
    assert lead(living).mean == pytest.approx(0.05)
    assert living.verdict == "WORKS"


def test_one_month_with_both_cannot_tell_yet() -> None:
    # Tracker O10 for the lead: routine signals in one month only give one difference, no spread.
    one_month = [outcome(0, 0.0, label="ROUTINE") for _ in range(20)]
    living, _ = form_snapshot([*steady(0.05), *one_month], [], LINE)
    assert lead(living).months == 1 and lead(living).margin == math.inf
    assert living.verdict == "CANNOT_TELL"


def leads(mean: float, margin: float) -> tuple[VerdictLead, ...]:
    return tuple(
        VerdictLead(
            size_class=size, signals=10, control_signals=10, months=10, mean=mean, margin=margin
        )
        for size in ("ALL", "LARGE", "SMALL")
    )


def test_an_interval_that_touches_the_line_reaches_it() -> None:
    # Binary fractions, so the ends meet exactly: 0.5 ± 0.25 against a line of 0.25 or 0.75.
    assert judge(leads(0.5, 0.25), 0.25) == "CANNOT_TELL"
    assert judge(leads(0.5, 0.25), 0.75) == "CANNOT_TELL"
    assert judge(leads(0.5, 0.25), 0.125) == "WORKS"
    assert judge(leads(0.5, 0.25), 0.875) == "DOES_NOT_WORK"
    assert judge(leads(0.5, math.inf), 0.125) == "CANNOT_TELL"


def test_the_verdict_is_judged_on_both_size_classes_together() -> None:
    # Large companies did well and small ones badly, against a control flat in both: the verdict
    # reads the two together.
    large = steady(0.05, size_class="LARGE")
    small = steady(-0.04, size_class="SMALL")
    control = [*routine_flat(), *routine_at(0.0, size_class="SMALL")]
    living, _ = form_snapshot([*large, *small, *control], [], LINE)
    assert stat(living, size="LARGE").signals == 12 and stat(living, size="SMALL").signals == 12
    assert stat(living).signals == 24
    assert stat(living).mean == pytest.approx(0.005)
    assert lead(living).mean == pytest.approx(0.005)
    assert lead(living, "LARGE").mean == pytest.approx(0.05)
    assert lead(living, "SMALL").mean == pytest.approx(-0.04)
    assert (lead(living).signals, lead(living).control_signals) == (24, 24)
    assert living.verdict == "CANNOT_TELL"


def test_signals_are_compared_within_their_size_class() -> None:
    # Routine signals only in large companies: the small opportunistic ones have nothing to be
    # compared with, and their -4% stays out of the lead.
    large = steady(0.05, size_class="LARGE")
    small = steady(-0.04, size_class="SMALL")
    living, _ = form_snapshot([*large, *small, *routine_flat()], [], LINE)
    assert lead(living).mean == pytest.approx(0.05)
    assert (lead(living).signals, lead(living).control_signals) == (12, 12)
    assert lead(living, "SMALL").months == 0 and lead(living, "SMALL").mean is None
    assert living.verdict == "WORKS"


def test_a_different_mix_of_sizes_is_no_lead() -> None:
    # The review of PR #94: alike within each size, but opportunistic signals mostly small and
    # routine ones mostly large. Pooled, the lead was -7.2% and "does not work" by the mix alone.
    signals = []
    for n in range(12):
        signals += [outcome(n, -0.04, size_class="SMALL") for _ in range(9)]
        signals += [outcome(n, 0.05, size_class="LARGE")]
        signals += [outcome(n, -0.04, size_class="SMALL", label="ROUTINE")]
        signals += [outcome(n, 0.05, size_class="LARGE", label="ROUTINE") for _ in range(9)]
    living, _ = form_snapshot(signals, [], LINE)
    for size in ("ALL", "LARGE", "SMALL"):
        assert lead(living, size).mean == pytest.approx(0.0, abs=1e-12)


def test_300_signals_in_one_month_cannot_carry_the_verdict_alone() -> None:
    # One month of 300 insiders at +5%, and one other month at -5%: two observations, not 301.
    crowd = [outcome(0, 0.05) for _ in range(300)]
    living, _ = form_snapshot([*crowd, outcome(1, -0.05), *routine_flat()], [], LINE)
    s = stat(living)
    assert (s.signals, s.months) == (301, 2)
    assert living.verdict == "CANNOT_TELL"


# ------------------------------------------------------------------------ scopes and counts
def test_living_and_all_are_two_verdicts_formed_together() -> None:
    # PRD AC-12: the verdict on living companies first, then the one including vanished ones.
    vanished = [outcome(n, -0.30, living=False) for n in range(12)]
    living, everything = form_snapshot([*steady(0.05), *vanished, *routine_flat()], [], LINE)
    assert (living.scope, everything.scope) == ("LIVING", "ALL")
    assert stat(living).signals == 12 and stat(everything).signals == 24
    assert living.verdict == "WORKS"
    assert everything.verdict != "WORKS"
    assert living.line_id == everything.line_id == LINE.id
    assert living.method_version == everything.method_version == METHOD_VERSION == 2


def test_what_was_left_out_is_counted_by_reason_and_scope() -> None:
    counted = [
        Counted(reason="UNCLASSIFIED", living=True, purchases=3),
        Counted(reason="UNCLASSIFIED", living=False),
        Counted(reason="NO_PRICE", living=False, purchases=2),
        Counted(reason="OFFERING_WORDS", living=True),
        Counted(reason="NOT_A_SESSION", living=True),
    ]
    living, everything = form_snapshot(steady(0.05), counted, LINE)
    assert (living.unclassified, everything.unclassified) == (3, 4)
    assert (living.unpriced, everything.unpriced) == (0, 2)
    by_reason = {e.reason: e.purchases for e in everything.exclusions}
    assert by_reason["OFFERING_WORDS"] == 1 and by_reason["NOT_A_SESSION"] == 1
    assert by_reason["NO_PRICE"] == 2
    # Every reason of the method is listed, zero included, so the snapshot says what it looked for.
    assert by_reason["AMENDED"] == 0 and "UNCLASSIFIED" not in by_reason
    assert len(by_reason) == 10 and by_reason["COMPANY_PLAN"] == by_reason["DATED_AFTER_FILING"] == 0


def test_every_label_and_size_class_has_a_row_even_when_empty() -> None:
    living, _ = form_snapshot([], [], LINE)
    assert {(s.label, s.size_class) for s in living.stats} == {
        (label, size)
        for label in ("OPPORTUNISTIC", "ROUTINE")
        for size in ("ALL", "LARGE", "SMALL")
    }
    assert all(s.signals == 0 and s.mean is None for s in living.stats)
    assert [x.size_class for x in living.leads] == ["ALL", "LARGE", "SMALL"]
    assert all(x.months == 0 and x.mean is None for x in living.leads)
    assert living.verdict == "CANNOT_TELL"


def test_a_counted_purchase_needs_a_reason_the_method_knows() -> None:
    not_a_reason: Any = "LATE"
    with pytest.raises(ValidationError):
        Counted(reason=not_a_reason, living=True)
    with pytest.raises(ValidationError):
        Counted(reason="NO_PRICE", living=True, purchases=0)
    with pytest.raises(ValidationError):
        outcome(value=math.inf)


# ------------------------------------------------------------------------ from the store and back
def record(**overrides: Any) -> SignalRecord:
    row: dict[str, Any] = {
        "id": 7,
        "method_version": 1,
        "issuer_cik": "0000000001",
        "label": "ROUTINE",
        "entry_session": date(2025, 11, 6),
        "living": False,
        "first_price": 10.2,
        "first_price_at": None,
        "size_class": "SMALL",
        "exit_session": date(2025, 12, 5),
        "early_exit": False,
        "entry_adj": 10.0,
        "exit_adj": 11.0,
        "index_entry_adj": 200.0,
        "index_exit_adj": 202.0,
        "outcome": 0.09,
        "excluded_reason": None,
        "scored_at": None,
    }
    return SignalRecord(**(row | overrides))


def test_a_signal_of_another_version_than_the_verdict_reads_is_refused() -> None:
    # Version 2's verdict reads version 1's signals (ADR 0018): a signal stored under 2 is not its.
    assert method.SIGNALS_VERSION == 1
    with pytest.raises(ValueError, match="method version 2, not 1"):
        read_signal(record(method_version=2), 1)
    assert read_signal(record(method_version=2), 1, signals_version=2) is not None


def test_judging_needs_the_lead_over_both_size_classes() -> None:
    only_large = [x for x in leads(0.5, 0.25) if x.size_class == "LARGE"]
    with pytest.raises(ValueError, match="lead over both size classes"):
        judge(only_large, 0.25)


def test_a_verdict_carries_its_leads_by_its_method_version() -> None:
    # The review of PR #94: version 2 always has the three leads and is never "measurement
    # suspect"; version 1, as stored before it, has none.
    living, _ = form_snapshot(steady(0.05), [], LINE)
    as_dict = living.model_dump()
    for broken in (
        {"leads": living.leads[:2]},
        {"leads": ()},
        {"verdict": "MEASUREMENT_SUSPECT"},
        {"method_version": 1},
    ):
        with pytest.raises(ValidationError, match="method version"):
            Verdict.model_validate(as_dict | broken)
    old = Verdict.model_validate(
        as_dict | {"method_version": 1, "verdict": "MEASUREMENT_SUSPECT", "leads": ()}
    )
    assert old.leads == ()
    with pytest.raises(ValidationError, match="no average before a line"):
        Verdict.model_validate(
            as_dict | {"line_id": None, "verdict": None, "stats": (), "leads": leads(0.01, 0.01)}
        )
    with pytest.raises(ValidationError, match="stored together"):
        VerdictLead(
            size_class="ALL", signals=3, control_signals=3, months=3, mean=0.01, margin=None
        )


def test_a_damaged_lead_is_refused_by_name_when_read(ds: DisclosureStore) -> None:
    # A stored version 2 verdict missing a lead row: the read says so, rather than the scorecard
    # failing halfway through its rows.
    line = ds.add_line(0.0025, "owner")
    stored = ds.store_snapshot(form_snapshot(steady(0.05), [], line))
    ds.conn.execute(
        "DELETE FROM verdict_leads WHERE verdict_id = ? AND size_class = 'SMALL'", (stored[0].id,)
    )
    with pytest.raises(ValidationError, match="one lead per size class"):
        ds.latest_snapshot()


def test_unpriced_is_the_no_price_row_repeated() -> None:
    counted = [Counted(reason="NO_PRICE", living=True, purchases=4)]
    for v in form_snapshot([], counted, LINE):
        assert v.unpriced == {e.reason: e.purchases for e in v.exclusions}["NO_PRICE"] == 4


def test_a_stored_signal_is_read_as_an_outcome_a_count_or_nothing_yet() -> None:
    assert read_signal(record(), 2) == ScoredOutcome(
        label="ROUTINE",
        size_class="SMALL",
        living=False,
        entry_session=date(2025, 11, 6),
        outcome=0.09,
        purchases=2,
        early_exit=False,
    )
    assert read_signal(record(early_exit=True), 1).early_exit is True  # type: ignore[union-attr]
    excluded = record(outcome=None, size_class=None, excluded_reason="NO_PRICE")
    assert read_signal(excluded, 2) == Counted(reason="NO_PRICE", living=False, purchases=2)
    assert read_signal(record(outcome=None, size_class=None), 1) is None
    with pytest.raises(ValueError, match="no size class"):
        read_signal(record(size_class=None), 1)


@pytest.fixture
def ds(tmp_path: Path) -> Iterator[DisclosureStore]:
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    with DisclosureStore(db) as s:
        yield s


def test_a_snapshot_is_stored_whole_and_read_back(ds: DisclosureStore) -> None:
    line = ds.add_line(0.0025, "owner")
    january = [outcome(0, 0.05) for _ in range(5)]
    formed = form_snapshot(
        [*january, *routine_flat()], [Counted(reason="NO_PRICE", living=False)], line
    )
    stored = ds.store_snapshot(formed)
    assert [v.scope for v in stored] == ["LIVING", "ALL"]
    assert [v.verdict for v in stored] == ["CANNOT_TELL", "CANNOT_TELL"]
    # An unbounded margin survives the database (tracker O10).
    [opportunistic] = [
        s for s in stored[0].stats if s.label == "OPPORTUNISTIC" and s.size_class == "ALL"
    ]
    assert opportunistic.margin == math.inf
    # The lead too: one month with both.
    assert [(x.size_class, x.months, x.mean, x.margin) for x in stored[0].leads] == [
        ("ALL", 1, pytest.approx(0.05), math.inf),
        ("LARGE", 1, pytest.approx(0.05), math.inf),
        ("SMALL", 0, None, None),
    ]
    assert stored[1].unpriced == 1
    assert ds.latest_snapshot() == stored


def test_before_a_line_the_store_keeps_the_counts(ds: DisclosureStore) -> None:
    stored = ds.store_snapshot(form_snapshot([*steady(0.05), *routine_flat(3)], [], None))
    assert all(v.verdict is None and v.line_id is None for v in stored)
    assert all(s.mean is None for v in stored for s in v.stats)
    assert [(x.months, x.mean) for x in stored[0].leads] == [(3, None), (3, None), (0, None)]
    assert stat(Verdict.model_validate(stored[0].model_dump(exclude={"id", "formed_at"}))).signals == 12


def test_a_version_1_verdict_is_read_back_without_leads(ds: DisclosureStore) -> None:
    # The host's verdicts before version 2: no lead rows, and the verdict they were given.
    line = ds.add_line(0.0025, "owner")
    living, everything = form_snapshot([*steady(0.05), *routine_at(0.03)], [], line)
    old = [
        Verdict.model_validate(
            v.model_dump() | {"method_version": 1, "verdict": "MEASUREMENT_SUSPECT", "leads": ()}
        )
        for v in (living, everything)
    ]
    stored = ds.store_snapshot(old)
    assert [(v.method_version, v.verdict, v.leads) for v in stored] == [
        (1, "MEASUREMENT_SUSPECT", ()),
        (1, "MEASUREMENT_SUSPECT", ()),
    ]
    assert ds.latest_snapshot() == stored


def test_a_file_not_yet_migrated_shows_its_version_1_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Between a deploy and the next collection the file is at version 2, and readers do not migrate
    # it (data-model.md § version 3): its verdicts are read with no leads.
    db = tmp_path / "disclosures.db"
    with monkeypatch.context() as m:
        m.setattr(migrations, "DISCLOSURES_SCHEMA_VERSION", 2)
        assert apply_disclosures_migrations(db) == 2
    conn = connect(db)
    try:
        with conn:
            conn.execute(
                "INSERT INTO lines (id, threshold, recorded_at, recorded_by) "
                "VALUES (1, 0.0025, '2026-10-17T12:15:00Z', 'owner')"
            )
            for verdict_id, scope in ((1, "LIVING"), (2, "ALL")):
                conn.execute(
                    "INSERT INTO verdicts (id, formed_at, method_version, line_id, scope, verdict, "
                    "unclassified, unpriced) VALUES (?, '2026-10-22T05:20:09Z', 1, 1, ?, "
                    "'MEASUREMENT_SUSPECT', 0, 0)",
                    (verdict_id, scope),
                )
    finally:
        conn.close()
    with DisclosureStore(db, read_only=True) as store:
        assert store.schema_version() == 2
        snapshot = store.latest_snapshot()
    assert [(v.method_version, v.verdict, v.leads) for v in snapshot] == [
        (1, "MEASUREMENT_SUSPECT", ()),
        (1, "MEASUREMENT_SUSPECT", ()),
    ]
    # The next collection migrates it; the old verdicts stay as they were.
    assert apply_disclosures_migrations(db) == 3
    with DisclosureStore(db) as store:
        assert [v.leads for v in store.latest_snapshot()] == [(), ()]
