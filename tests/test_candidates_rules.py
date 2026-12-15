"""The user's portfolio rules from the `Rules` tab (candidates t14, PRD AC-19): each cell checked as
`Mine`'s percent is, and recorded through the store — a change at once with its old and new
percent, a refusal once while it stays, a cell not read every cycle while the rule in force stays —
and the Log tab's words for each."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trading_agent.candidates.rules import (
    ABOVE_MAXIMUM,
    BELOW_MINIMUM,
    NOT_A_NUMBER,
    RULE_LABELS,
    RuleCell,
    RuleDecision,
    RulesRead,
    check_value,
    decide,
    still_refused,
)
from trading_agent.dashboard.log import from_rule_events, log_tab
from trading_agent.publish import record_rules
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.store import RuleInForce, StateStore
from trading_agent.trailing import PERCENT_FORMAT_HINT

NOW = datetime(2026, 11, 16, 15, 46, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StateStore]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def _read(company: Any = None, industry: Any = None, **unread: str) -> RulesRead:
    cells = []
    for rule, value in (("MAX_PER_COMPANY", company), ("MAX_PER_INDUSTRY", industry)):
        why = unread.get(rule)
        cells.append(RuleCell(rule=rule, unread=why) if why else RuleCell(rule=rule, value=value))
    return RulesRead(cells=tuple(cells))


def _cycle(store: StateStore, read: RulesRead) -> Any:
    run = store.start_run()
    recorded = record_rules(store, run, read)
    store.finish_run(run, status="OK")
    return recorded


def _kinds(store: StateStore) -> list[tuple[str, str, Any]]:
    return [(e.rule, e.kind, e.value or e.new_pct) for e in reversed(store.recent_rule_events(50))]


# ------------------------------------------------------------------------- a cell, checked
@pytest.mark.parametrize(
    ("value", "checked"),
    [
        (10, 10.0),
        (7.5, 7.5),
        ("12", 12.0),
        ("8,5", 8.5),
        (" 25 ", 25.0),
        (1, 1.0),
        (100, 100.0),
        (None, None),  # cleared: unsets the rule
        ("", None),
        ("   ", None),
        (0.1, BELOW_MINIMUM),  # 10% in a cell formatted as a percentage
        (0, BELOW_MINIMUM),
        (100.5, ABOVE_MAXIMUM),
        ("ten", NOT_A_NUMBER),
        ("10%", NOT_A_NUMBER),
        (True, NOT_A_NUMBER),  # a tick box
        ("1,000", NOT_A_NUMBER),
    ],
)
def test_a_value_is_checked_as_mines_percent_is(value: Any, checked: Any) -> None:
    assert check_value(value) == checked


def test_below_one_is_refused_with_the_same_hint_as_on_mine() -> None:
    assert BELOW_MINIMUM == f"below 1 — {PERCENT_FORMAT_HINT}"
    assert "type 12 for 12%" in BELOW_MINIMUM
    assert ABOVE_MAXIMUM == "above 100"


def test_each_rule_has_its_label_and_is_read_once() -> None:
    assert RULE_LABELS == {
        "MAX_PER_COMPANY": "Max per company %",
        "MAX_PER_INDUSTRY": "Max per industry %",
    }
    with pytest.raises(ValidationError, match="once"):
        RulesRead(cells=(RuleCell(rule="MAX_PER_COMPANY", value=1),))
    with pytest.raises(ValidationError, match="no value"):
        RuleCell(rule="MAX_PER_COMPANY", value=5, unread="gone")
    assert not RulesRead.not_read("gone").read and _read(10).read


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "SET", "reason": "x"},
        {"kind": "REFUSED", "reason": "x"},
        {"kind": "UNREAD", "reason": "x", "value": "1"},
        {"kind": "UNREAD", "reason": "x", "pct": 5.0},
        {"kind": "UNREAD"},
    ],
)
def test_a_decision_says_what_its_kind_needs(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RuleDecision(rule="MAX_PER_COMPANY", **fields)


def test_each_cell_becomes_its_decision() -> None:
    decisions = decide(_read("0.5", None))
    assert decisions == [
        RuleDecision(rule="MAX_PER_COMPANY", kind="REFUSED", value="0.5", reason=BELOW_MINIMUM),
        RuleDecision(rule="MAX_PER_INDUSTRY", kind="SET", pct=None),
    ]
    [company, industry] = decide(RulesRead.not_read("no tab"))
    assert (company.kind, industry.reason) == ("UNREAD", "no tab")


# ------------------------------------------------------------------------- recorded (AC-19)
def test_a_value_typed_is_in_force_at_once_and_its_change_recorded(store: StateStore) -> None:
    recorded = _cycle(store, _read(10, 25))
    assert [(c.rule, c.old_pct, c.new_pct) for c in recorded.changes] == [
        ("MAX_PER_COMPANY", None, 10.0),
        ("MAX_PER_INDUSTRY", None, 25.0),
    ]
    assert {r: v.pct for r, v in store.rules_in_force().items()} == {
        "MAX_PER_COMPANY": 10.0,
        "MAX_PER_INDUSTRY": 25.0,
    }
    again = _cycle(store, _read(10, 25))  # read again every cycle: nothing changes
    assert again.changes == () and len(store.recent_rule_events(10)) == 2


def test_a_refused_value_leaves_the_rule_in_force_and_is_recorded_once_while_it_stays(
    store: StateStore,
) -> None:
    _cycle(store, _read(10, None))
    first = _cycle(store, _read("0.1", None))
    second = _cycle(store, _read("0.1", None))
    assert [d.value for d in first.refused] == ["0.1"] and second.refused == ()
    assert store.rules_in_force()["MAX_PER_COMPANY"].pct == 10.0  # the rule in force stays
    # Another value refused — or the same value for another reason — is new again.
    third = _cycle(store, _read("abc", None))
    assert [(d.value, d.reason) for d in third.refused] == [("abc", NOT_A_NUMBER)]
    assert [k for k in _kinds(store) if k[1] == "REFUSED"] == [
        ("MAX_PER_COMPANY", "REFUSED", "0.1"),
        ("MAX_PER_COMPANY", "REFUSED", "abc"),
    ]


def test_a_refused_value_that_comes_back_after_another_is_recorded_again(
    store: StateStore,
) -> None:
    _cycle(store, _read("0.1", None))
    _cycle(store, _read(12, None))  # accepted: a change, recorded
    back = _cycle(store, _read("0.1", None))
    assert [d.value for d in back.refused] == ["0.1"]
    assert store.rules_in_force()["MAX_PER_COMPANY"].pct == 12.0


def test_the_accepted_edge_a_value_that_changed_nothing_in_between_leaves_no_trace(
    store: StateStore,
) -> None:
    # rules.py's note: 10 in force, 0.1 refused, 10 again — the percent in force, so no event —
    # then 0.1 again. The second refusal is not recorded; the rule in force is right throughout.
    _cycle(store, _read(10, None))
    _cycle(store, _read("0.1", None))
    _cycle(store, _read(10, None))
    again = _cycle(store, _read("0.1", None))
    assert again.refused == ()
    assert store.rules_in_force()["MAX_PER_COMPANY"].pct == 10.0


def test_a_cleared_cell_unsets_its_rule_recorded_alike(store: StateStore) -> None:
    _cycle(store, _read(10, 25))
    recorded = _cycle(store, _read(10, ""))
    assert [(c.rule, c.old_pct, c.new_pct) for c in recorded.changes] == [
        ("MAX_PER_INDUSTRY", 25.0, None)
    ]
    assert set(store.rules_in_force()) == {"MAX_PER_COMPANY"}


def test_rules_not_read_keep_the_rules_last_read_and_say_so_every_cycle(store: StateStore) -> None:
    _cycle(store, _read(10, 25))
    before = store.rules_in_force()
    for _ in range(2):
        recorded = _cycle(store, RulesRead.not_read("no tab with id 109 in the spreadsheet"))
        assert [d.rule for d in recorded.unread] == ["MAX_PER_COMPANY", "MAX_PER_INDUSTRY"]
    assert store.rules_in_force() == before
    unread = [e for e in store.recent_rule_events(10) if e.kind == "UNREAD"]
    assert len(unread) == 4 and {e.reason for e in unread} == {
        "no tab with id 109 in the spreadsheet"
    }


def test_a_still_refused_value_is_said_again_after_the_tab_was_not_read(store: StateStore) -> None:
    _cycle(store, _read("0.1", None))
    _cycle(store, RulesRead.not_read("Google did not answer"))
    assert [d.value for d in _cycle(store, _read("0.1", None)).refused] == ["0.1"]


def test_still_refused_is_judged_by_the_rules_newest_event_alone() -> None:
    refusal = RuleDecision(rule="MAX_PER_COMPANY", kind="REFUSED", value="0", reason=BELOW_MINIMUM)
    assert not still_refused(refusal, None)
    set_ = RuleDecision(rule="MAX_PER_COMPANY", kind="SET", pct=5.0)
    assert not still_refused(set_, None)


def test_one_label_missing_reads_the_other(store: StateStore) -> None:
    read = _read(None, 20, MAX_PER_COMPANY='no cell labelled "Max per company %" in column A')
    recorded = _cycle(store, read)
    assert [d.rule for d in recorded.unread] == ["MAX_PER_COMPANY"]
    assert store.rules_in_force() == {
        "MAX_PER_INDUSTRY": RuleInForce(pct=20.0, since_run=store.recent_runs(1)[0].id)
    }


# ------------------------------------------------------------------------- the store's reads
def test_each_rules_newest_event_and_the_log_reads_them_with_their_runs_time(
    store: StateStore,
) -> None:
    assert store.latest_rule_events() == {} and store.recent_rule_log(10) == []
    _cycle(store, _read(10, None))
    _cycle(store, _read("0.1", None))
    latest = store.latest_rule_events()
    assert latest["MAX_PER_COMPANY"].kind == "REFUSED" and "MAX_PER_INDUSTRY" not in latest
    log = store.recent_rule_log(10)
    assert [r.event.kind for r in log] == ["REFUSED", "CHANGED"]
    runs = {r.id: r.started_at for r in store.recent_runs(10)}
    assert all(r.at == runs[r.event.run_id] for r in log)


# ------------------------------------------------------------------------- the Log tab's words
def test_the_log_tab_words_each_rules_event(store: StateStore) -> None:
    _cycle(store, _read(10, 25))
    _cycle(store, _read(7.5, ""))
    _cycle(store, _read("0.1", 25))
    _cycle(store, RulesRead.not_read("no tab with id 109 in the spreadsheet"))
    _cycle(store, _read(None, 20, MAX_PER_COMPANY='2 cells labelled "Max per company %"'))

    entries = from_rule_events(store.recent_rule_log(50))
    words = sorted((e.event, e.level, e.detail) for e in entries)
    assert words == sorted(
        [
            ("rules_changed", "info", "Max per company: not set → 10%"),
            ("rules_changed", "info", "Max per industry: not set → 25%"),
            ("rules_changed", "info", "Max per company: 10% → 7.5%"),
            ("rules_changed", "info", "Max per industry: 25% → not set (cell cleared)"),
            ("rules_changed", "info", "Max per industry: not set → 25%"),
            (
                "rules_value_refused",
                "warning",
                f'Max per company: "0.1" — {BELOW_MINIMUM}; the rule in force stays',
            ),
            (
                "rules_unread",
                "warning",
                "Rules not read: no tab with id 109 in the spreadsheet; the rules last read stay "
                "in force",
            ),
            ("rules_changed", "info", "Max per industry: 25% → 20%"),
            (
                "rules_unread",
                "warning",
                'Max per company: not read — 2 cells labelled "Max per company %"; the rule last '
                "read stays in force",
            ),
        ]
    )
    tab = log_tab(
        NOW,
        runs=[],
        events=[],
        trail_changes=[],
        repairs=[],
        collections=[],
        rule_events=store.recent_rule_log(50),
    )
    assert {r[3] for r in tab.rows} == {"rules_changed", "rules_value_refused", "rules_unread"}
