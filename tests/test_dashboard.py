"""The dashboard's rows (Iter 6 t07): the layout, the freshness line, Positions and Log."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import get_args

import pytest

from trading_agent.dashboard.cells import (
    NO_CALENDAR,
    NO_DATE,
    dated_in_kyiv,
    day_in_words,
    in_kyiv,
    in_words,
    month_in_words,
    percent,
    serial,
    serial_date,
    two_places,
)
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.freshness import freshness_line, next_write_by
from trading_agent.dashboard.layout import CONTRACT_VERSION, LAYOUTS, version_cell
from trading_agent.dashboard.log import (
    LOG_EVENTS,
    Notices,
    from_collection,
    from_run,
    from_selection,
    log_tab,
)
from trading_agent.state.notification_store import Message
from trading_agent.dashboard.positions import (
    NO_HOLDINGS,
    PositionView,
    positions_tab,
)
from trading_agent.state.candidate_store import Attempt
from trading_agent.state.disclosure_store import CollectionRecord
from trading_agent.state.store import (
    CycleEvent,
    EventRecord,
    RepairRecord,
    RunRecord,
    TrailChangeRecord,
)
from trading_agent.trailing import InForce

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs" / "contracts" / "sheets-template.md"
CATALOGUE = ROOT / "docs" / "contracts" / "log-events.md"
UTC = timezone.utc
# Monday 19 October 2026, 17:46 Kyiv (14:46 UTC, 10:46 New York): just after the 10:45 ET cycle.
MONDAY = datetime(2026, 10, 19, 14, 46, tzinfo=UTC)


# ------------------------------------------------------------------------------- the contract


def _section(heading: str) -> str:
    text = CONTRACT.read_text(encoding="utf-8")
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _contract_header(heading: str) -> tuple[str, ...]:
    """Every column of the tab's column table, A onwards, the version cell included."""
    rows = [_cells(line) for line in _section(heading).splitlines() if line.startswith("|")]
    return tuple(c[1].strip("`") for c in rows if re.fullmatch(r"[A-Z]{1,2}", c[0]))


def _contract_rows(heading: str) -> tuple[int, int, int, int]:
    """(lines above, header row, first data row, last data row) from the tab's row table."""
    lines = header = first = last = 0
    for line in _section(heading).splitlines():
        if not line.startswith("|"):
            continue
        row, holds = _cells(line)[:2]
        if re.fullmatch(r"\d+-\d+", row):
            first, last = map(int, row.split("-"))
        elif row.isdigit():
            if holds.startswith("the header row"):
                header = int(row)
            elif holds.startswith("`A"):
                lines = max(lines, int(row))
    return lines, header, first, last


HEADINGS = {
    "positions": "Positions",
    "scorecard": "Scorecard",
    "log": "Log",
    "calendar": "Calendar",
    "candidates": "Candidates",
    "findings": "Findings",
    "sold": "Sold",
    "progress": "Progress",
}
RETIRED_CONGRESS = "Congress — retired 2026-10-24"


def test_the_congress_tab_is_retired_in_the_contract_and_has_no_layout() -> None:
    # ADR 0019: the agent neither writes nor reads it, and the contract tells the user it may go.
    assert set(LAYOUTS) == set(HEADINGS)
    retired = _section(RETIRED_CONGRESS)
    assert "no longer writes or reads it" in retired and "may delete it" in retired
    assert not [line for line in retired.splitlines() if line.startswith("|")]  # no layout left


@pytest.mark.parametrize(
    "tab", ["positions", "log", "calendar", "candidates", "findings", "sold", "progress"]
)
def test_the_header_rows_are_the_contracts(tab: str) -> None:
    assert LAYOUTS[tab].header == _contract_header(HEADINGS[tab])  # type: ignore[index]


@pytest.mark.parametrize("tab", list(HEADINGS))
def test_the_rows_and_limits_are_the_contracts(tab: str) -> None:
    layout = LAYOUTS[tab]  # type: ignore[index]
    lines, header, first, last = _contract_rows(HEADINGS[tab])
    assert (layout.top_lines, layout.header_row) == (lines, header)
    assert (layout.first_data_row, layout.last_data_row) == (first, last)


def test_every_header_row_closes_with_its_own_tabs_version_cell() -> None:
    # candidates-additions sad.md §8: a version cell per tab.
    for layout in LAYOUTS.values():
        assert layout.header[-1] == version_cell(layout.version) == f"template v{layout.version}"
        assert layout.agent_columns < len(layout.header)  # the agent never writes the version cell
    assert "`B3` `template v1`" in _section("Scorecard")


def test_the_layout_is_the_contracts_version_the_newest_of_its_tabs() -> None:
    assert CONTRACT_VERSION == max(layout.version for layout in LAYOUTS.values())
    assert f"contract_version: {CONTRACT_VERSION}" in CONTRACT.read_text(encoding="utf-8")


def test_only_the_candidates_header_moved_to_version_3() -> None:
    # Candidates t12 added tabs and changed no header row; candidates-additions drop 1 and drop 2
    # changed Candidates' alone, so the owner edits that one header row and keeps every other
    # version cell.
    versions = {tab: layout.version for tab, layout in LAYOUTS.items()}
    assert versions == {**dict.fromkeys(LAYOUTS, 1), "candidates": 3}
    assert CONTRACT_VERSION == 3
    assert "Revenue 5y" not in LAYOUTS["candidates"].header
    # The five columns of drop 1 stand where Revenue 5y stood, after FCF years.
    names = LAYOUTS["candidates"].header
    at = names.index("FCF years") + 1
    assert names[at : at + 5] == ("Revenue 1y", "Revenue 3y/yr", "Growth", "Dividend", "Div yield")
    # Drop 2's seven after Summary, so no column before them moved.
    at = names.index("Summary") + 1
    assert names[at:-1] == (
        "Report",
        "EPS vs estimate",
        "Revenue vs year ago",
        "Margin vs year ago",
        "Improved",
        "Report figures from",
        "Report link",
    )
    assert len(names) == 33 and names[-1] == "template v3"  # A to AG


def test_the_rules_tab_is_the_users_with_the_labels_the_client_finds() -> None:
    from trading_agent.candidates.rules import RULE_LABELS

    rules = _section("Rules — the user's")
    labels = [
        _cells(line)[1].strip("`")
        for line in rules.splitlines()
        if line.startswith("| 2") or line.startswith("| 3")
    ]
    assert labels == list(RULE_LABELS.values())
    from trading_agent.sheets.client import RULES_VALUES_HEADER

    [header] = [_cells(line) for line in rules.splitlines() if line.startswith("| 1 ")]
    assert header[2] == f"`{RULES_VALUES_HEADER}`"  # the header B1 the client checks
    assert "never writes it" in rules
    assert "rules" not in LAYOUTS and "mine" not in LAYOUTS  # the user's: no layout to write


def test_a_tab_holds_exactly_its_layout() -> None:
    with pytest.raises(ValueError):
        TabContent(tab="log", lines=("a", "b"), rows=())
    with pytest.raises(ValueError):
        TabContent(tab="log", lines=("a",), rows=((1, 2, 3, 4, 5, 6),))
    with pytest.raises(ValueError):  # a narrower row would leave old cells beside it
        TabContent(tab="log", lines=("a",), rows=((1, 2),))


# ----------------------------------------------------------------------------- cells and time


def test_dates_and_times_are_the_spreadsheets_serial_numbers_in_kyiv() -> None:
    assert serial_date(date(2026, 1, 1)) == 46023
    # Midnight in Kyiv is 22:00 UTC the day before, in winter.
    assert serial(datetime(2025, 12, 31, 22, 0, tzinfo=UTC)) == 46023.0
    assert serial(datetime(2026, 1, 1, 10, 0, tzinfo=UTC)) == pytest.approx(46023.5)
    with pytest.raises(ValueError):
        serial(datetime(2026, 1, 1))


def test_kyiv_times_are_english_whatever_the_locale_and_never_naive() -> None:
    assert in_kyiv(datetime(2026, 10, 5, 14, 46, tzinfo=UTC)) == "Mon 5 Oct 17:46 Kyiv"
    with pytest.raises(ValueError):
        in_kyiv(datetime(2026, 10, 5, 14, 46))
    with pytest.raises(ValueError):
        freshness_line(datetime(2026, 10, 5, 14, 46))


def test_a_moment_that_may_lie_months_back_carries_its_year_in_kyiv() -> None:
    # 23:30 UTC on 31 Dec is already 1 Jan in Kyiv: the day and the year are Kyiv's.
    new_year = datetime(2025, 12, 31, 23, 30, tzinfo=UTC)
    assert dated_in_kyiv(new_year) == "1 Jan 2026 01:30 Kyiv"
    assert dated_in_kyiv(new_year, with_time=False) == "1 Jan 2026"
    assert in_words(date(2026, 10, 12)) == "12 Oct 2026"
    with pytest.raises(ValueError):
        dated_in_kyiv(datetime(2026, 10, 5, 14, 46))


def test_the_next_write_is_due_ten_minutes_after_the_next_start() -> None:
    # 10:46 ET: the next start is 11:45 ET, 18:45 Kyiv; due by 18:55.
    assert next_write_by(MONDAY) == datetime(2026, 10, 19, 15, 55, tzinfo=UTC)
    assert freshness_line(MONDAY) == "Written Mon 19 Oct 17:46 Kyiv · next write by 18:55 Kyiv"


def test_after_fridays_last_cycle_the_next_write_is_mondays_first() -> None:
    friday_late = datetime(2026, 10, 16, 20, 20, tzinfo=UTC)  # 16:20 ET, after the 16:15 cycle
    due = next_write_by(friday_late)
    assert due == datetime(2026, 10, 19, 13, 55, tzinfo=UTC)  # 09:55 ET on Monday
    assert "next write by Mon 19 Oct 16:55 Kyiv" in freshness_line(friday_late)


def test_in_the_week_the_clocks_part_kyiv_sees_the_market_an_hour_earlier() -> None:
    # Europe left summer time on 25 October; New York only on 1 November.
    sunday = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
    assert in_kyiv(next_write_by(sunday)) == "Mon 26 Oct 15:55 Kyiv"


def test_prices_are_labelled_delayed_on_positions() -> None:
    assert freshness_line(MONDAY, prices=True).endswith("prices delayed about 15 minutes")


# ---------------------------------------------------------------------------------- Positions


def _view(symbol: str, dist: float | None, **over: object) -> PositionView:
    base: dict[str, object] = {
        "symbol": symbol,
        "flag": "OK",
        "dist": dist,
        "last": 131.0,
        "last_as_of": datetime(2026, 10, 16, 19, 59, tzinfo=UTC),
        "stop": 128.8,
        "peak": 140.0,
        "pct": 8.0,
        "qty": 10.0,
    }
    return PositionView.model_validate({**base, **over})


def test_holdings_are_shown_nearest_to_their_stop_first_and_without_a_stop_last() -> None:
    tab = positions_tab(
        [_view("KO", 0.30), _view("NEW1", None, flag="NEW", stop=None), _view("NUKO", 0.017)],
        MONDAY,
        calendar_known=True,
    )
    assert [r[0] for r in tab.rows] == ["NUKO", "KO", "NEW1"]


def test_a_row_carries_every_agent_column_typed() -> None:
    [row] = positions_tab(
        [
            _view(
                "NUKO",
                0.017,
                flag="WATCH",
                earnings=date(2026, 11, 18),
                price_note=None,
                avg_cost=118.42,
            )
        ],
        MONDAY,
        calendar_known=True,
    ).rows
    assert len(row) == len(LAYOUTS["positions"].columns)
    symbol, flag, dist, last, price_at, stop, peak, trail, qty, earnings, note, cost = row
    assert (symbol, flag, dist, last, stop, peak, qty, note) == (
        "NUKO",
        "WATCH",
        0.017,
        131.0,
        128.8,
        140.0,
        10.0,
        None,
    )
    assert trail == pytest.approx(0.08)  # a fraction, shown as 8.0% by the template
    assert price_at == pytest.approx(serial(datetime(2026, 10, 16, 19, 59, tzinfo=UTC)))
    assert earnings == serial_date(date(2026, 11, 18))
    # The broker's average cost, in the agent's twelfth column (portfolio progress t08).
    assert cost == 118.42


def test_no_date_and_no_calendar_are_told_apart() -> None:
    [known] = positions_tab([_view("NUKO", 0.1)], MONDAY, calendar_known=True).rows
    [unknown] = positions_tab([_view("NUKO", 0.1)], MONDAY, calendar_known=False).rows
    assert known[9] == NO_DATE and unknown[9] == NO_CALENDAR


def test_an_empty_paper_account_says_so_above_the_table_not_in_a_row() -> None:
    tab = positions_tab([], MONDAY, calendar_known=True)
    assert tab.rows == ()
    assert tab.lines[0].startswith("Written ") and tab.lines[1] == NO_HOLDINGS


def test_beyond_the_limit_the_nearest_their_stop_are_kept_and_the_rest_counted() -> None:
    views = [_view(f"S{i:03d}", i / 1000) for i in range(103)]
    tab = positions_tab(views, MONDAY, calendar_known=True)
    assert len(tab.rows) == 100 and tab.rows[-1][0] == "S099"
    assert tab.lines[1] == "100 shown, 3 more not shown: the 100 nearest their stop"


def test_a_stock_below_its_stop_leads() -> None:
    tab = positions_tab([_view("A", 0.01), _view("B", -0.10)], MONDAY, calendar_known=True)
    assert [r[0] for r in tab.rows] == ["B", "A"]


# ---------------------------------------------------------------------------------------- Log


def _run(status: str, started: datetime, **over: object) -> RunRecord:
    base: dict[str, object] = {
        "id": 1,
        "started_at": started,
        "finished_at": started + timedelta(seconds=4),
        "status": status,
        "error": None,
        "not_written": (),
    }
    return RunRecord.model_validate({**base, **over})


def test_each_run_reads_as_its_outcome() -> None:
    t0 = MONDAY - timedelta(hours=1)
    ok = from_run(_run("OK", t0), MONDAY)
    partial = from_run(_run("PARTIAL", t0, not_written=(("calendar", "HTTP 503"),)), MONDAY)
    failed = from_run(_run("FAILED", t0, error="BrokerUnreachable: 4002"), MONDAY)
    assert ok is not None and (ok.event, ok.level) == ("cycle_finished", "info")
    assert ok.detail.startswith("the broker read and stored")  # a run before the dashboard
    with_tabs = from_run(_run("OK", t0, tabs_written=5), MONDAY)
    assert with_tabs is not None and with_tabs.detail.startswith("every tab written")
    assert partial is not None and "calendar: HTTP 503" in partial.detail
    assert failed is not None and (failed.event, failed.detail) == (
        "run_failed",
        "BrokerUnreachable: 4002",
    )


def test_a_run_still_marked_running_is_the_cycle_at_work_or_a_dead_one() -> None:
    at_work = _run("RUNNING", MONDAY - timedelta(minutes=1), finished_at=None)
    dead = _run("RUNNING", MONDAY - timedelta(hours=2), finished_at=None)
    assert from_run(at_work, MONDAY) is None
    entry = from_run(dead, MONDAY)
    assert entry is not None and entry.event == "run_unfinished"


def _collection(status: str, **over: object) -> CollectionRecord:
    base: dict[str, object] = {
        "id": 3,
        "started_at": MONDAY - timedelta(hours=10),
        "finished_at": MONDAY - timedelta(hours=8),
        "status": status,
        "alive_at": MONDAY - timedelta(hours=8),
        "failed": (),
    }
    return CollectionRecord.model_validate({**base, **over})


def test_a_collection_reads_as_the_catalogue_names_its_ending() -> None:
    [ok] = from_collection(_collection("OK"), MONDAY)
    finished, source = from_collection(
        _collection("FAILED", failed=(("house", "timeout"),)), MONDAY
    )
    [stopped] = from_collection(_collection("FAILED"), MONDAY)
    at_work = from_collection(
        _collection("RUNNING", finished_at=None, alive_at=MONDAY - timedelta(minutes=2)), MONDAY
    )
    [dead] = from_collection(
        _collection("RUNNING", finished_at=None, alive_at=MONDAY - timedelta(hours=3)), MONDAY
    )
    assert (ok.event, ok.level) == ("collection_finished", "info")
    assert (finished.event, finished.level, finished.detail) == (
        "collection_finished",
        "info",
        "failed: house",
    )
    assert (source.event, source.level, source.detail) == (
        "source_failed",
        "error",
        "house: timeout",
    )
    assert (stopped.event, stopped.level) == ("collection_stopped", "warning")
    assert at_work == []
    assert dead.event == "collection_unfinished"


def test_a_collection_without_a_sign_of_life_has_its_units_twenty_hours() -> None:
    running = _collection(
        "RUNNING", finished_at=None, alive_at=None, started_at=MONDAY - timedelta(hours=3)
    )
    assert from_collection(running, MONDAY) == []
    old = running.model_copy(update={"started_at": MONDAY - timedelta(hours=21)})
    assert [e.event for e in from_collection(old, MONDAY)] == ["collection_unfinished"]


def _attempt(status: str, **over: object) -> Attempt:
    base: dict[str, object] = {
        "id": 4,
        "month": "2026-11",
        "started_at": MONDAY - timedelta(hours=6),
        "finished_at": MONDAY - timedelta(hours=5),
        "status": status,
        "reason": None,
    }
    return Attempt.model_validate({**base, **over})


def test_a_selection_reads_as_a_collection_does() -> None:
    # Candidates AC-10, t11: the Log tab records each failure, with its reason.
    ok = from_selection(_attempt("OK"), MONDAY)
    failed = from_selection(
        _attempt("FAILED", reason="0 of 4 healthy companies priced, fewer than half"), MONDAY
    )
    at_work = from_selection(
        _attempt("RUNNING", finished_at=None, started_at=MONDAY - timedelta(hours=1)), MONDAY
    )
    dead = from_selection(_attempt("RUNNING", finished_at=None), MONDAY)
    assert ok is not None and (ok.process, ok.event, ok.level) == (
        "selection",
        "selection_finished",
        "info",
    )
    assert ok.detail == "the November 2026 selection made"
    assert failed is not None and (failed.event, failed.level) == ("selection_failed", "error")
    assert failed.detail == (
        "the November 2026 selection failed: 0 of 4 healthy companies priced, fewer than half"
    )
    assert at_work is None  # within the unit's two hours, and the hour after
    assert dead is not None and (dead.event, dead.level) == ("selection_unfinished", "error")
    assert dead.at == MONDAY - timedelta(hours=6) and "did not finish: started" in dead.detail


def test_a_stopped_selection_reads_as_a_stop_not_a_failure() -> None:
    # As a collection's stop is worded (collection_stopped): `systemctl stop`, the two hours.
    entry = from_selection(
        _attempt("FAILED", reason="stopped before it finished (SystemExit)"), MONDAY
    )
    assert entry is not None
    assert (entry.event, entry.level) == ("selection_stopped", "warning")
    assert entry.detail == "the November 2026 selection stopped before it finished (SystemExit)"


def test_the_log_shows_the_selections_among_the_rest() -> None:
    tab = log_tab(
        MONDAY,
        runs=[],
        events=[],
        trail_changes=[],
        repairs=[],
        collections=[_collection("OK")],
        selections=[_attempt("FAILED", reason="the SEC: refused with HTTP 503")],
    )
    assert [(r[1], r[3]) for r in tab.rows] == [
        ("selection", "selection_failed"),
        ("collection", "collection_finished"),
    ]


def _waiting_message(n: int, attempts: int = 0, error: str | None = None) -> Message:
    at = MONDAY - timedelta(hours=1, minutes=-n)
    return Message(
        id=n,
        process="cycle",
        kind="PRICE_REFUSED",
        happened_at=at,
        queued_at=at,
        text=f"message {n}",
        carries=None,
        once_key=None,
        delivered_at=None,
        attempts=attempts,
        last_error=error,
    )


@pytest.mark.parametrize(
    ("notices", "rows"),
    [
        pytest.param(
            Notices(off="no TELEGRAM_BOT_TOKEN in the secrets yet (Iter 7)"),
            [
                (
                    "info",
                    "notifications_off",
                    "notifications off: no TELEGRAM_BOT_TOKEN in the secrets yet (Iter 7)",
                )
            ],
            id="off",
        ),
        pytest.param(
            Notices(waiting=2, head=_waiting_message(1, 2, "no answer within 3 s")),
            [
                (
                    "warning",
                    "notifications_waiting",
                    "as of this cycle's start, 2 messages wait for the chat, the oldest of Mon 19 Oct "
                    "16:47 Kyiv; not delivered after 2 attempts: no answer within 3 s",
                )
            ],
            id="the chat refused the head of the line",
        ),
        pytest.param(
            Notices(waiting=1, head=_waiting_message(1, 1)),
            [
                (
                    "warning",
                    "notifications_waiting",
                    "as of this cycle's start, 1 message waits for the chat, the oldest of Mon 19 Oct "
                    "16:47 Kyiv; not delivered after 1 attempt",
                )
            ],
            id="tried, no cause recorded",
        ),
        pytest.param(
            Notices(waiting=1, head=_waiting_message(1)),
            [
                (
                    "warning",
                    "notifications_waiting",
                    "as of this cycle's start, 1 message waits for the chat, the oldest of Mon 19 Oct "
                    "16:47 Kyiv; not sent yet",
                )
            ],
            id="not sent yet",
        ),
        pytest.param(
            Notices(unread="notifications.db could not be read this cycle: database is locked"),
            [
                (
                    "warning",
                    "notifications_waiting",
                    "the messages waiting were not read: notifications.db could not be read this "
                    "cycle: database is locked",
                )
            ],
            id="the outbox not read",
        ),
        pytest.param(Notices(), [], id="nothing waits"),
    ],
)
def test_the_log_tab_says_what_waits_for_the_chat_at_its_top(
    notices: Notices, rows: list[tuple[str, str, str]]
) -> None:
    # Iter 7 AC-03 and AC-19: the outbox as of the cycle's start, pinned above the rest — even a
    # row whose time is later than the tab's own (the review of PR #133).
    later = _run("OK", MONDAY + timedelta(minutes=5))
    earlier = _run("PARTIAL", MONDAY - timedelta(hours=1), not_written=(("log", "HTTP 503"),))
    tab = log_tab(
        MONDAY,
        runs=[earlier, later],
        events=[],
        trail_changes=[],
        repairs=[],
        collections=[],
        notices=notices,
    )
    assert [(r[2], r[3], r[4]) for r in tab.rows[: len(rows)]] == rows
    assert [r[3] for r in tab.rows[len(rows) :]] == ["cycle_finished", "cycle_partial"]


def test_a_run_says_each_reason_it_left_tabs_for_once() -> None:
    # A cycle that stopped leaves every tab after it for the same reason: said once, with its tabs.
    stopped = "not written: the cycle stopped — RuntimeError: boom"
    run = _run("PARTIAL", MONDAY, not_written=(
        ("calendar", "HTTP 503"), ("log", stopped), ("scorecard", stopped),
    ))  # fmt: skip
    entry = from_run(run, MONDAY)
    assert entry is not None
    assert (
        entry.detail == f"stored, but not written — calendar: HTTP 503; log, scorecard: {stopped}"
    )


def test_the_log_is_newest_first_from_every_record_and_capped() -> None:
    runs = [_run("OK", MONDAY - timedelta(hours=h), id=h) for h in range(1, 600)]
    events = [
        EventRecord(
            run_id=1,
            at=MONDAY - timedelta(minutes=30),
            event="mine_unread",
            level="warning",
            symbol=None,
            detail="the Mine tab is missing",
        )
    ]
    changes = [
        TrailChangeRecord(
            at=MONDAY - timedelta(minutes=20),
            symbol="NUKO",
            old=InForce(pct=8.0, source="DEFAULT"),
            new=InForce(pct=12.0, source="MINE"),
            old_stop=128.8,
            new_stop=123.2,
        )
    ]
    repairs = [
        RepairRecord(
            at=MONDAY - timedelta(minutes=10),
            symbol="NUKO",
            old_price=140.0,
            new_price=100.0,
            repaired_by="operator",
        )
    ]
    tab = log_tab(
        MONDAY,
        runs=runs,
        events=events,
        trail_changes=changes,
        repairs=repairs,
        collections=[_collection("OK")],
    )
    assert len(tab.rows) == LAYOUTS["log"].max_rows
    assert [r[3] for r in tab.rows[:3]] == ["hwm_repaired", "trail_pct_changed", "mine_unread"]
    assert tab.rows[1][4] == "NUKO: trail 8% → 12% (mine), stop 128.80 → 123.20"
    times = [r[0] for r in tab.rows]
    assert times == sorted(times, reverse=True)


def test_every_event_the_log_shows_is_catalogued() -> None:
    catalogued = set(re.findall(r"^\| `([a-z_]+)` \|", CATALOGUE.read_text(encoding="utf-8"), re.M))
    assert set(get_args(CycleEvent)) <= LOG_EVENTS
    assert LOG_EVENTS <= catalogued, sorted(LOG_EVENTS - catalogued)


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (118.2, "118.20"),
        (119.094, "119.09"),
        (1.005, "1.01"),  # half away from zero on the shortest decimal form, as a spreadsheet does
        (2.675, "2.68"),
        (-1.005, "-1.01"),
        (877.55, "877.55"),
        (0.0, "0.00"),
    ],
)
def test_two_places_rounds_as_the_templates_format(value: float, shown: str) -> None:
    assert two_places(value) == shown


def test_percent_and_dates_in_words() -> None:
    assert percent(0.0185) == "1.85%"
    assert percent(0.08) == "8.00%"
    assert percent(-0.0076) == "-0.76%"
    # Half-way on the fraction's decimal form, as the tab rounds it: 0.00035 × 100 in binary is
    # 0.034999…, which would have read 0.03%.
    assert percent(0.00035) == "0.04%"
    assert percent(-0.00035) == "-0.04%"
    assert day_in_words(date(2026, 11, 19)) == "Thu 19 Nov 2026"
    assert month_in_words(date(2026, 11, 7)) == "Nov 2026"
