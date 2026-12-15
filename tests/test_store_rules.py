"""The user's portfolio rules in state.db (candidates t02, PRD AC-19): in force, set and cleared with
each change recorded in the same transaction, refusals and an unread tab recorded beside them."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from trading_agent.state.migrations import apply_migrations
from trading_agent.state.store import (
    RuleChange,
    RuleEvent,
    RuleEventRecord,
    RuleInForce,
    StateStore,
)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[StateStore]:
    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as s:
        yield s


def _events(store: StateStore) -> list[tuple[Any, ...]]:
    return [
        (e.run_id, e.rule, e.kind, e.old_pct, e.new_pct, e.value, e.reason)
        for e in reversed(store.recent_rule_events(100))
    ]


def test_no_rule_is_in_force_until_the_user_sets_one(store: StateStore) -> None:
    # AC-08: a rule the user has not set is not shown; with none, "no rules set".
    assert store.rules_in_force() == {}
    assert store.recent_rule_events(10) == []


def test_a_rule_set_changed_and_cleared_is_recorded_each_time(store: StateStore) -> None:
    first, second, third = (store.start_run() for _ in range(3))
    assert store.set_rule(first, "MAX_PER_COMPANY", 10) == RuleChange(
        rule="MAX_PER_COMPANY", old_pct=None, new_pct=10.0
    )
    assert store.set_rule(first, "MAX_PER_INDUSTRY", 25.0) is not None
    assert store.rules_in_force() == {
        "MAX_PER_COMPANY": RuleInForce(pct=10.0, since_run=first),
        "MAX_PER_INDUSTRY": RuleInForce(pct=25.0, since_run=first),
    }
    assert store.set_rule(second, "MAX_PER_COMPANY", 7.5) == RuleChange(
        rule="MAX_PER_COMPANY", old_pct=10.0, new_pct=7.5
    )
    # A cleared cell unsets its rule, recorded alike (AC-19).
    assert store.set_rule(third, "MAX_PER_INDUSTRY", None) == RuleChange(
        rule="MAX_PER_INDUSTRY", old_pct=25.0, new_pct=None
    )
    assert store.rules_in_force() == {"MAX_PER_COMPANY": RuleInForce(pct=7.5, since_run=second)}
    assert _events(store) == [
        (first, "MAX_PER_COMPANY", "CHANGED", None, 10.0, None, None),
        (first, "MAX_PER_INDUSTRY", "CHANGED", None, 25.0, None, None),
        (second, "MAX_PER_COMPANY", "CHANGED", 10.0, 7.5, None, None),
        (third, "MAX_PER_INDUSTRY", "CHANGED", 25.0, None, None, None),
    ]


def test_the_value_already_in_force_changes_nothing_and_records_nothing(store: StateStore) -> None:
    first, later = store.start_run(), store.start_run()
    store.set_rule(first, "MAX_PER_COMPANY", 10.0)
    assert store.set_rule(later, "MAX_PER_COMPANY", 10) is None  # read again each cycle
    assert store.set_rule(later, "MAX_PER_INDUSTRY", None) is None  # never set, still clear
    assert store.rules_in_force() == {"MAX_PER_COMPANY": RuleInForce(pct=10.0, since_run=first)}
    assert len(store.recent_rule_events(10)) == 1


@pytest.mark.parametrize("pct", [0.5, 0.1, 100.5, -5, float("nan"), float("inf"), True, "10"])
def test_a_percent_outside_1_to_100_is_refused_and_nothing_is_written(
    store: StateStore, pct: Any
) -> None:
    run = store.start_run()
    store.set_rule(run, "MAX_PER_COMPANY", 10.0)
    with pytest.raises(ValueError, match="rule's percent"):
        store.set_rule(run, "MAX_PER_COMPANY", pct)
    assert store.rules_in_force()["MAX_PER_COMPANY"].pct == 10.0
    assert len(store.recent_rule_events(10)) == 1


@pytest.mark.parametrize("pct", [1, 100.0])
def test_the_bounds_themselves_are_rules(store: StateStore, pct: float) -> None:
    store.set_rule(store.start_run(), "MAX_PER_INDUSTRY", pct)
    assert store.rules_in_force()["MAX_PER_INDUSTRY"].pct == pct


def test_only_the_two_rules_are_known(store: StateStore) -> None:
    with pytest.raises(ValueError, match="not a portfolio rule"):
        store.set_rule(store.start_run(), "MAX_PER_SECTOR", 10.0)  # type: ignore[arg-type]


def test_a_change_without_its_run_is_not_kept_half(store: StateStore) -> None:
    # The change and its event are one transaction: refused together, for a run that does not exist.
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        store.set_rule(99, "MAX_PER_COMPANY", 10.0)
    assert store.rules_in_force() == {}
    assert store.recent_rule_events(10) == []


def test_a_refusal_and_an_unread_tab_are_recorded_beside_the_rule_that_stays(
    store: StateStore,
) -> None:
    run = store.start_run()
    store.set_rule(run, "MAX_PER_COMPANY", 10.0)
    refused = RuleEvent(
        rule="MAX_PER_COMPANY", kind="REFUSED", value="ten", reason="not a number"
    )
    store.record_rule_event(run, refused)
    store.record_rule_event(
        run, RuleEvent(rule="MAX_PER_INDUSTRY", kind="UNREAD", reason="no Rules tab")
    )
    assert store.rules_in_force()["MAX_PER_COMPANY"].pct == 10.0  # the rule in force stays
    newest, refusal, change = store.recent_rule_events(3)
    assert isinstance(newest, RuleEventRecord)
    assert (newest.kind, newest.rule, newest.value, newest.reason) == (
        "UNREAD",
        "MAX_PER_INDUSTRY",
        None,
        "no Rules tab",
    )
    assert (refusal.kind, refusal.value, refusal.reason, refusal.old_pct) == (
        "REFUSED",
        "ten",
        "not a number",
        None,
    )
    assert change.kind == "CHANGED"
    assert newest.id > refusal.id > change.id
    assert [e.id for e in store.recent_rule_events(1)] == [newest.id]


@pytest.mark.parametrize(
    "fields",
    [
        {"rule": "MAX_PER_COMPANY", "kind": "REFUSED", "reason": "not a number"},  # no value
        {"rule": "MAX_PER_COMPANY", "kind": "UNREAD", "value": "10", "reason": "unreadable"},
        {"rule": "MAX_PER_COMPANY", "kind": "UNREAD", "reason": ""},
        {"rule": "MAX_PER_COMPANY", "kind": "CHANGED", "reason": "x"},  # only with the change
        {"rule": "MAX_PER_SECTOR", "kind": "UNREAD", "reason": "x"},
        {"rule": "MAX_PER_COMPANY", "kind": "REFUSED", "value": 120, "reason": "above 100"},
    ],
)
def test_an_event_says_what_its_kind_needs(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RuleEvent(**fields)
