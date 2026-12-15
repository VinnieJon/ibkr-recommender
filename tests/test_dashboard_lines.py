"""The lines above the tables (Iter 6 t14; PRD AC-10, AC-17): each source's check, the collection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from trading_agent.dashboard.lines import check_line, collection_line, collection_state
from trading_agent.state.disclosure_store import (
    CheckRecord,
    CollectionRecord,
    OffSince,
    SourceState,
)

UTC = timezone.utc
NOW = datetime(2026, 10, 19, 14, 46, tzinfo=UTC)  # Mon 17:46 Kyiv


def _check(outcome: str, at: datetime, **over: object) -> CheckRecord:
    base: dict[str, object] = {
        "id": 1, "collection_id": 1, "source": "sec", "checked_at": at, "outcome": outcome,
        "reason": None if outcome == "OK" else "timeout", "new_items": 3 if outcome == "OK" else None,
        "covered_through": None,
    }
    return CheckRecord.model_validate({**base, **over})


def _state(**over: object) -> SourceState:
    base: dict[str, object] = {"source": "sec", "latest": None, "last_success": None,
                               "previous_success": None, "off": None}
    return SourceState.model_validate({**base, **over})


# ----------------------------------------------------------------------------- check lines


def test_a_successful_check_says_how_many_new_even_none() -> None:
    ok = _check("OK", NOW - timedelta(hours=8), new_items=0)
    previous = _check("OK", NOW - timedelta(days=1, hours=8))
    line = check_line(_state(latest=ok, last_success=ok, previous_success=previous))
    assert line == "SEC: checked at Mon 19 Oct 09:46 Kyiv, 0 new since Sun 18 Oct 09:46 Kyiv"
    first = check_line(_state(latest=ok, last_success=ok))
    assert first == "SEC: checked at Mon 19 Oct 09:46 Kyiv, 0 new since the first check"


def test_a_failed_check_never_reads_as_an_empty_one_and_dates_both_moments() -> None:
    good = _check("OK", datetime(2026, 7, 1, 3, 40, tzinfo=UTC), new_items=0)
    failed = _check("FAILED", NOW - timedelta(hours=8))
    line = check_line(_state(latest=failed, last_success=good))
    assert line == (
        "SEC: last succeeded at 1 Jul 2026 06:40 Kyiv; "
        "latest failed at 19 Oct 2026 09:46 Kyiv: timeout"
    )
    assert "0 new" not in line
    assert check_line(_state(latest=failed)) == (
        "SEC: never succeeded; latest failed at 19 Oct 2026 09:46 Kyiv: timeout"
    )


def test_a_source_switched_off_says_since_when_and_why() -> None:
    off = _check("OFF", NOW, source="prices", reason="the paid month is over")
    since = OffSince(since=datetime(2026, 10, 12, 4, 0, tzinfo=UTC), reason="the paid month is over")
    line = check_line(_state(source="prices", latest=off, off=since))
    assert line == "Prices: not collected since 12 Oct 2026: the paid month is over"


def test_a_source_never_checked_says_so() -> None:
    assert check_line(_state(source="earnings")) == "Earnings: never checked"


# ------------------------------------------------------------------------- the collection line


def _collection(status: str, **over: object) -> CollectionRecord:
    base: dict[str, object] = {
        "id": 1, "started_at": NOW - timedelta(hours=11), "finished_at": NOW - timedelta(hours=8),
        "status": status, "alive_at": NOW - timedelta(hours=8), "failed": (),
    }
    return CollectionRecord.model_validate({**base, **over})


FAILED_HOUSE = (("house", "timeout"),)


@pytest.mark.parametrize(
    ("record", "state", "line"),
    [
        (_collection("OK"), "finished", "Collection finished Mon 19 Oct 09:46 Kyiv"),
        (
            _collection("FAILED", failed=FAILED_HOUSE),
            "failed",
            "Collection finished Mon 19 Oct 09:46 Kyiv — a source failed",
        ),
        (
            _collection("FAILED"),  # recorded as failed on its way out, with no check failed
            "stopped",
            "Last collection was stopped before it finished: started Mon 19 Oct 06:46 Kyiv, "
            "stopped Mon 19 Oct 09:46 Kyiv",
        ),
        (
            _collection("RUNNING", finished_at=None, alive_at=NOW - timedelta(minutes=1)),
            "running",
            "Collection running since Mon 19 Oct 06:46 Kyiv: this tab shows what is stored so far",
        ),
        (
            _collection("RUNNING", finished_at=None, alive_at=NOW - timedelta(minutes=16)),
            "unfinished",
            "Last collection did not finish: started Mon 19 Oct 06:46 Kyiv, "
            "last sign of life Mon 19 Oct 17:30 Kyiv",
        ),
    ],
)
def test_the_collection_line_tells_each_ending_apart(
    record: CollectionRecord, state: str, line: str
) -> None:
    assert collection_state(record, NOW) == state
    assert collection_line(record, NOW, None) == line


def test_a_collection_without_a_sign_of_life_is_dead_only_past_its_units_limit() -> None:
    young = _collection("RUNNING", finished_at=None, alive_at=None)
    assert collection_state(young, NOW) == "running"
    old = young.model_copy(update={"started_at": NOW - timedelta(hours=21)})
    assert collection_state(old, NOW) == "unfinished"
    assert collection_line(old, NOW, None).endswith("last sign of life Sun 18 Oct 20:46 Kyiv")


def test_no_collection_and_no_disclosures_say_so() -> None:
    assert collection_line(None, NOW, None) == "No collection yet"
    assert collection_line(None, NOW, "no disclosures.db yet") == (
        "Disclosures not available yet: no disclosures.db yet"
    )
