"""What changed besides the Flags (Iter 7 t10): refused prices, the user's own percents, earnings
ahead, a run failed and back, the month's selection — each as the messages a run queues, against a
real ``notifications.db`` and, for `Mine`, a real ``state.db`` (PRD AC-07, AC-08, AC-10, AC-11,
AC-13, AC-14)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import structlog

from trading_agent.config import NotifyConfig
from trading_agent.earnings.models import EarningsDate
from trading_agent.notify import changes as c
from trading_agent.dashboard.view import PositionView
from trading_agent.notify.messages import (
    PriceRefusal,
    RunFailure,
    SelectionFailed,
    SelectionReady,
    TrailShift,
    Written,
    stops_shown_as_of,
)
from trading_agent.state.migrations import apply_migrations, apply_notifications_migrations
from trading_agent.state.notification_store import (
    NotificationStore,
    Outgoing,
    Standing,
    Told,
    ToldFlag,
)
from trading_agent.state.store import Holding, StateStore, StopChange, TrailChangeRecord
from trading_agent.trailing import InForce, MineRow, Outcome, recommend, resolve

ACCOUNT = "DU1000001"
# Monday 26 October 2026: Kyiv on winter time (UTC+2) since the 25th, New York still on summer time.
MON_1745_KYIV = datetime(2026, 10, 26, 15, 45, tzinfo=timezone.utc)
MON_1845_KYIV = datetime(2026, 10, 26, 16, 45, tzinfo=timezone.utc)
MON_1945_KYIV = datetime(2026, 10, 26, 17, 45, tzinfo=timezone.utc)
MON_2045_KYIV = datetime(2026, 10, 26, 18, 45, tzinfo=timezone.utc)
# November, New York on winter time (UTC-5): each day's 15:45 cycle.
NOV_1545 = {day: datetime(2026, 11, day, 20, 45, tzinfo=timezone.utc) for day in range(16, 28)}
THU_19_NOV = date(2026, 11, 19)
EIGHT = InForce(pct=8.0, source="DEFAULT")
TEN = InForce(pct=10.0, source="MINE")


def _w(now: datetime) -> Written:
    return Written(now=now, notify=NotifyConfig())


@pytest.fixture
def outbox(tmp_path: Path) -> Iterator[NotificationStore]:
    path = tmp_path / "notifications.db"
    apply_notifications_migrations(path)
    with NotificationStore(path) as s:
        yield s


@pytest.fixture
def state(tmp_path: Path) -> Iterator[StateStore]:
    path = tmp_path / "state.db"
    apply_migrations(path)
    with StateStore(path) as s:
        yield s


# ---- a refused price (AC-10) --------------------------------------------------------------------


def _refused(symbol: str = "NUKO", refused: float = 70.0) -> PriceRefusal:
    return PriceRefusal(
        symbol=symbol, refused=refused, last_accepted=100.0, reason="implausible_move"
    )


def test_each_refused_price_is_told_with_the_last_accepted_one() -> None:
    out = c.of_refused_prices([_refused("TSM", 140.0), _refused("NUKO")], _w(MON_1745_KYIV))

    assert [m.kind for m in out] == ["PRICE_REFUSED", "PRICE_REFUSED"]
    assert ["NUKO" in out[0].text, "TSM" in out[1].text] == [True, True]  # by symbol
    first = out[0]
    assert (first.process, first.carries, first.once_key) == ("cycle", None, None)
    assert first.happened_at == MON_1745_KYIV
    assert "70.00" in first.text and "last accepted 100.00" in first.text
    assert "not recomputed" in first.text and "Check the price at the broker." in first.text


def test_a_price_refused_again_after_a_reading_is_told_again(outbox: NotificationStore) -> None:
    # A refusal lasts a reading; one at each of two readings is two refusals — no once-only key.
    outbox.queue(c.of_refused_prices([_refused()], _w(MON_1745_KYIV)))
    outbox.queue(c.of_refused_prices([_refused()], _w(MON_1845_KYIV)))
    assert [m.kind for m in outbox.waiting()] == ["PRICE_REFUSED", "PRICE_REFUSED"]


def test_no_refused_price_tells_nothing() -> None:
    assert c.of_refused_prices([], _w(MON_1745_KYIV)) == []


# ---- a value refused on Mine (AC-11) ------------------------------------------------------------


def _percents(
    state: StateStore,
    mine: list[MineRow] | None,
    *,
    held: tuple[str, ...] = ("NUKO",),
    default: float = 8.0,
    stop: StopChange | None = None,
) -> Outcome:
    """A cycle's percents as the cycle stores them: the reading, `Mine` resolved, the percents —
    each change recorded with ``stop``, the stop it moved."""
    run = state.start_run()
    holdings = [Holding(symbol=s, quantity=1, average_cost=1, price=None) for s in held]
    state.apply_reading(ACCOUNT, holdings, run_id=run)
    outcome = resolve(list(held), mine, state.percents_in_force(ACCOUNT), default)
    moved = stop or StopChange(old_stop=92.0, new_stop=90.0)
    stops = {r.symbol: moved for r in outcome.held if r.change is not None}
    state.apply_percents(run, ACCOUNT, outcome, stops)
    return outcome


def _mine(
    state: StateStore,
    outbox: NotificationStore,
    mine: list[MineRow] | None,
    now: datetime,
    *,
    held: tuple[str, ...] = ("NUKO",),
    empty: bool = False,
) -> list[int | None]:
    """A cycle's percents stored, and the refusals they tell queued."""
    outcome = _percents(state, mine, held=held)
    since = state.refused_since(ACCOUNT)
    return outbox.queue(c.of_mine(outcome, since, _w(now), empty_reading=empty))


def _told(outbox: NotificationStore, kind: str) -> list[str]:
    return [m.text for m in outbox.waiting() if m.kind == kind]


def test_a_value_refused_on_mine_is_told_once_while_it_stays(
    state: StateStore, outbox: NotificationStore
) -> None:
    eighty = [MineRow(symbol="NUKO", value=80)]
    assert _mine(state, outbox, eighty, MON_1745_KYIV) != [None]
    # The same cell, refused the same way, at the next cycles: its key is the same — told once.
    assert _mine(state, outbox, eighty, MON_1845_KYIV) == [None]
    assert _mine(state, outbox, eighty, MON_1945_KYIV) == [None]
    told = _told(outbox, "MINE_REFUSED")
    assert len(told) == 1
    assert '⚠️ Mine: NUKO "80" not taken — above 50' in told[0]
    assert "the percent in force stays 8.00%" in told[0]


def test_a_refusals_key_is_when_it_began_as_the_store_keeps_it(
    state: StateStore, outbox: NotificationStore
) -> None:
    _mine(state, outbox, [MineRow(symbol="NUKO", value=80)], MON_1745_KYIV)
    (stored,) = state.conn.execute("SELECT since FROM mine_refusals").fetchone()
    assert [m.once_key for m in outbox.waiting()] == [f"MINE NUKO {stored}"]


def test_a_value_put_right_and_refused_again_is_a_new_episode(
    state: StateStore, outbox: NotificationStore
) -> None:
    _mine(state, outbox, [MineRow(symbol="NUKO", value=80)], MON_1745_KYIV)
    _mine(state, outbox, [MineRow(symbol="NUKO", value=12)], MON_1845_KYIV)  # put right
    _mine(state, outbox, [MineRow(symbol="NUKO", value=80)], MON_1945_KYIV)  # refused again
    keys = [m.once_key for m in outbox.waiting() if m.kind == "MINE_REFUSED"]
    assert len(keys) == 2 and keys[0] != keys[1]
    assert all(str(k).startswith("MINE NUKO ") for k in keys)


def test_a_cell_changed_to_another_refused_value_is_told_again(
    state: StateStore, outbox: NotificationStore
) -> None:
    # Until the cell changes (AC-11): 80, then 90 — both above the bound, two refusals.
    _mine(state, outbox, [MineRow(symbol="NUKO", value=80)], MON_1745_KYIV)
    _mine(state, outbox, [MineRow(symbol="NUKO", value=90)], MON_1845_KYIV)
    told = _told(outbox, "MINE_REFUSED")
    assert len(told) == 2 and '"90"' in told[1]


def test_rows_of_mine_sorted_differently_are_the_same_refusal(
    state: StateStore, outbox: NotificationStore
) -> None:
    # The review of PR #131: a symbol's values are kept in one order whatever the rows' order.
    rows = [MineRow(symbol="TSLA", value=15), MineRow(symbol="TSLA", value=9)]
    _mine(state, outbox, rows, MON_1745_KYIV)
    assert _mine(state, outbox, rows[::-1], MON_1845_KYIV) == [None]
    assert len(_told(outbox, "MINE_REFUSED")) == 1


def test_mine_unread_tells_no_refusal_and_keeps_the_one_told(
    state: StateStore, outbox: NotificationStore
) -> None:
    eighty = [MineRow(symbol="NUKO", value=80)]
    _mine(state, outbox, eighty, MON_1745_KYIV)
    assert _mine(state, outbox, None, MON_1845_KYIV) == []  # nothing known of `Mine`
    assert _mine(state, outbox, eighty, MON_1945_KYIV) == [None]  # the same episode
    assert len(_told(outbox, "MINE_REFUSED")) == 1


def test_a_refusal_for_a_stock_not_held_has_no_percent_in_force(
    state: StateStore, outbox: NotificationStore
) -> None:
    _mine(state, outbox, [MineRow(symbol="aapl", value=12)], MON_1745_KYIV)
    (text,) = _told(outbox, "MINE_REFUSED")
    assert 'aapl "12" not taken — not held in the account' in text  # as typed
    assert "no percent of its own is in force" in text
    (key,) = [m.once_key for m in outbox.waiting()]
    assert str(key).startswith("MINE AAPL ")  # keyed as the store keeps it


def test_a_refusal_whose_reason_changes_is_told_again(
    state: StateStore, outbox: NotificationStore
) -> None:
    # 60 for a stock not held, then above the bound once it is bought: the store keeps "why: value",
    # so the refusal is new — and so is its key.
    _mine(state, outbox, [MineRow(symbol="AAPL", value=60)], MON_1745_KYIV)
    _mine(state, outbox, [MineRow(symbol="AAPL", value=60)], MON_1845_KYIV, held=("NUKO", "AAPL"))
    told = _told(outbox, "MINE_REFUSED")
    assert len(told) == 2
    assert "not held" in told[0] and "above 50" in told[1]


def test_an_empty_reading_tells_no_row_of_mine_as_not_held(
    state: StateStore, outbox: NotificationStore
) -> None:
    # The broker listed none (ADR 0023): every row on `Mine` reads "not held", which the holdings
    # message already says — none of the four is told; a refusal of its own still would be.
    rows = [
        MineRow(symbol="NUKO", value=10),
        MineRow(symbol="KO", value=12),
        MineRow(symbol="TSM", value=9),
        MineRow(symbol="AAPL", value=15),
    ]
    assert _mine(state, outbox, rows, MON_1745_KYIV, held=(), empty=True) == []
    outcome = _percents(state, rows, held=())
    assert len(outcome.unheld_refusals) == 4
    since = state.refused_since(ACCOUNT)
    told = c.of_mine(outcome, since, _w(MON_1845_KYIV), empty_reading=False)
    assert len(told) == 4  # the same rows, the reading not empty: each is told


def test_a_refusal_with_no_record_is_left_out_with_a_warning(state: StateStore) -> None:
    # A notification never fails a run (sad §4): one that cannot be keyed is skipped and logged.
    outcome = _percents(state, [MineRow(symbol="NUKO", value=80), MineRow(symbol="KO", value=99)],
                        held=("NUKO", "KO"))  # fmt: skip
    only_ko = {k: v for k, v in state.refused_since(ACCOUNT).items() if k == "KO"}
    with structlog.testing.capture_logs() as logs:
        out = c.of_mine(outcome, only_ko, _w(MON_1745_KYIV), empty_reading=False)
    assert [m.once_key.split()[1] for m in out if m.once_key] == ["KO"]
    assert logs == [
        {
            "event": "notification_skipped",
            "log_level": "warning",
            "kind": "MINE_REFUSED",
            "symbol": "NUKO",
            "reason": "no record of when the refusal began",
        }
    ]


def test_the_state_store_keeps_when_each_refusal_began(state: StateStore) -> None:
    before = datetime.now(timezone.utc)
    _percents(state, [MineRow(symbol="brk.b", value=80)], held=("BRK B",))
    ((symbol, since),) = state.refused_since(ACCOUNT).items()
    assert symbol == "BRK B" and since >= before and since.tzinfo is not None
    _percents(state, [], held=("BRK B",))
    assert state.refused_since(ACCOUNT) == {}  # put right: no longer kept


# ---- a percent of the user's applied (AC-11) ----------------------------------------------------


def _change(
    old: InForce = EIGHT,
    new: InForce = TEN,
    *,
    at: datetime = MON_1745_KYIV,
    symbol: str = "NUKO",
    old_stop: float | None = 92.0,
    new_stop: float | None = 90.0,
) -> TrailChangeRecord:
    return TrailChangeRecord(
        at=at, symbol=symbol, old=old, new=new, old_stop=old_stop, new_stop=new_stop
    )


def _trails(state: StateStore, outbox: NotificationStore) -> list[int | None]:
    """A cycle's step for its percents, as t12 runs it: the changes recorded within the look-back,
    the keys queued before, what is left told."""
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    rows = state.trail_changes_since(ACCOUNT, now - c.TRAIL_LOOK_BACK)
    queued = outbox.queued_keys(c.trail_key(r) for r in rows)
    return outbox.queue(c.of_trail_changes(rows, queued, _w(now)))


def test_a_percent_the_user_applied_is_told_with_the_stop_it_moved(
    state: StateStore, outbox: NotificationStore
) -> None:
    _percents(state, [])  # on the default: nothing changed
    assert _trails(state, outbox) == []
    _percents(state, [MineRow(symbol="NUKO", value=10)])
    assert _trails(state, outbox) != []
    (message,) = outbox.waiting()
    assert message.kind == "TRAIL_CHANGED" and message.carries is None
    assert "✏️ NUKO: your trailing percent 8.00% → 10.00% · stop 92.00 → 90.00" in message.text
    (changed_at,) = state.conn.execute("SELECT changed_at FROM trail_changes").fetchone()
    assert message.once_key == f"TRAIL NUKO {changed_at}"
    assert message.happened_at == datetime.fromisoformat(changed_at)  # the change's own time


def test_a_change_a_cycle_stored_and_never_told_is_told_by_the_next(
    state: StateStore, outbox: NotificationStore
) -> None:
    _percents(state, [])  # on the default
    _percents(state, [MineRow(symbol="NUKO", value=10)])  # the cycle dies here, nothing queued
    _percents(state, [MineRow(symbol="NUKO", value=10)])  # the next cycle: no change of its own
    assert len(_trails(state, outbox)) == 1
    assert _trails(state, outbox) == []  # and once only
    assert len(_told(outbox, "TRAIL_CHANGED")) == 1


def test_a_cell_cleared_back_to_the_default_names_the_default(
    state: StateStore, outbox: NotificationStore
) -> None:
    _percents(state, [])
    _percents(state, [MineRow(symbol="NUKO", value=10)])
    _trails(state, outbox)
    _percents(state, [], stop=StopChange(old_stop=90.0, new_stop=92.0))
    _trails(state, outbox)
    text = _told(outbox, "TRAIL_CHANGED")[1]
    assert "✏️ NUKO: trailing percent 10.00% → 8.00% (the default) · stop 90.00 → 92.00" in text
    assert "your" not in text


def test_no_stop_moved_no_message(state: StateStore, outbox: NotificationStore) -> None:
    # AC-11: a percent that moves a stop is told — no peak, no stop, no message.
    _percents(state, [])
    _percents(
        state, [MineRow(symbol="NUKO", value=10)], stop=StopChange(old_stop=None, new_stop=None)
    )
    assert _trails(state, outbox) == []
    rows = [
        _change(old_stop=None, new_stop=90.0),  # a first peak, not a stop moved
        _change(old_stop=92.0, new_stop=None),
        _change(old_stop=92.0, new_stop=92.0),
    ]
    assert c.of_trail_changes(rows, frozenset(), _w(MON_1845_KYIV)) == []
    assert c.shifts(rows, frozenset(), _w(MON_1845_KYIV)) == {}


def test_the_default_changed_in_the_settings_is_not_the_users(state: StateStore) -> None:
    _percents(state, [])
    _percents(state, [], default=9.0)  # recorded as a change ...
    rows = state.trail_changes_since(ACCOUNT, datetime.now(timezone.utc) - timedelta(hours=1))
    assert len(rows) == 1
    now = _w(datetime.now(timezone.utc))
    assert c.of_trail_changes(rows, frozenset(), now) == []  # ... not the user's
    assert c.shifts(rows, frozenset(), now) == {}


def test_a_change_of_source_alone_is_not_told() -> None:
    mine_eight = InForce(pct=8.0, source="MINE")
    rows = [_change(mine_eight, EIGHT)]  # MINE 8 → DEFAULT 8
    assert c.of_trail_changes(rows, frozenset(), _w(MON_1845_KYIV)) == []


def test_changes_past_the_look_back_or_queued_before_are_not_told() -> None:
    now = MON_1745_KYIV
    old = _change(at=now - c.TRAIL_LOOK_BACK - timedelta(seconds=1))
    told = _change(at=now - timedelta(hours=1), symbol="KO")
    fresh = _change(at=now - timedelta(minutes=5), symbol="TSM")
    out = c.of_trail_changes([old, told, fresh], {c.trail_key(told)}, _w(now))
    assert [m.once_key for m in out] == [c.trail_key(fresh)]
    assert c.trail_key(fresh) == "TRAIL TSM 2026-10-26T15:40:00.000000+00:00"


def test_shifts_are_the_changes_told_for_a_flags_cause() -> None:
    now = MON_1845_KYIV
    first = _change(at=now - timedelta(hours=2))  # NUKO 8 → 10, from a cycle that died
    second = _change(TEN, InForce(pct=12.0, source="MINE"), at=now - timedelta(minutes=5))
    cleared = _change(TEN, EIGHT, at=now - timedelta(minutes=5), symbol="KO")
    told = _change(at=now - timedelta(minutes=5), symbol="TSM")
    rows = [first, second, cleared, told]
    assert c.shifts(rows, {c.trail_key(told)}, _w(now)) == {
        "NUKO": TrailShift(old_pct=8.0, new_pct=12.0),
        "KO": TrailShift(old_pct=10.0, new_pct=8.0, to_default=True),
    }


def test_a_shift_names_the_cause_only_when_it_turned_the_flag() -> None:
    # A Flag's message names the user's change only when the old percent would give another Flag.
    told = Told(flags={"NUKO": ToldFlag(flag="OK")}, started=True)
    rec = recommend(100.0, 10.0, 91.0, new=False)  # WATCH at 10%; STOP at 8%
    view = PositionView(
        symbol="NUKO", flag=rec.flag, dist=rec.dist, last=91.0, last_as_of=MON_1745_KYIV,
        stop=rec.stop, peak=100.0, pct=10.0, qty=1,
    )  # fmt: skip
    shift = c.shifts([_change(at=MON_1745_KYIV)], frozenset(), _w(MON_1845_KYIV))
    (flag,) = c.of_holdings(
        [view], told, _w(MON_1845_KYIV), kept=False, confirmed=False, closed=0,
        listed_again=False, shifts=shift,
    )  # fmt: skip
    assert "turned by your trailing percent on Mine: 8.00% → 10.00%" in flag.text


# ---- earnings ahead (AC-13) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("report", "notice"),
    [
        (date(2026, 11, 19), date(2026, 11, 17)),  # Thu → Tue
        (date(2026, 11, 23), date(2026, 11, 19)),  # Mon → Thu, over the weekend
        (date(2026, 11, 24), date(2026, 11, 20)),  # Tue → Fri
        (date(2026, 11, 22), date(2026, 11, 19)),  # a Sunday's report → Thu
        # Thanksgiving, Thu 26 Nov, is not counted (owner, 2026-10-26): told Tue, two trading days.
        (date(2026, 11, 27), date(2026, 11, 24)),
        # A Monday report after Good Friday, 3 Apr 2026: Thu 2 and Wed 1 are the two trading days.
        (date(2026, 4, 6), date(2026, 4, 1)),
        # Over a Monday holiday: Tue 8 Sep 2026, after Labor Day → Thu 3 Sep.
        (date(2026, 9, 8), date(2026, 9, 3)),
        # Over New Year's Day, Fri 1 Jan 2027: a Tuesday report → Thu 31 Dec 2026, a Monday report
        # → Wed 30 Dec.
        (date(2027, 1, 5), date(2026, 12, 31)),
        (date(2027, 1, 4), date(2026, 12, 30)),
    ],
)
def test_the_notice_day_is_the_second_trading_day_before(report: date, notice: date) -> None:
    assert c.notice_day(report) == notice


def _reports(day: date | None, time: str | None = "post-market") -> dict[str, EarningsDate | None]:
    if day is None:
        return {"NUKO": None}
    return {
        "NUKO": EarningsDate.model_validate(
            {"symbol": "NUKO", "report_date": day, "time_of_day": time, "fiscal_date_ending": None}
        )
    }


def _earnings(outbox: NotificationStore, day: date | None, now: datetime) -> list[int | None]:
    return outbox.queue(c.of_earnings(_reports(day), _w(now)))


def test_earnings_are_told_on_the_second_trading_day_before_once_per_date(
    outbox: NotificationStore,
) -> None:
    assert _earnings(outbox, THU_19_NOV, NOV_1545[16]) == []  # Monday: not yet
    assert _earnings(outbox, THU_19_NOV, NOV_1545[17]) != [None]  # Tuesday: told
    assert _earnings(outbox, THU_19_NOV, NOV_1545[18]) == [None]  # Wednesday: told already
    (message,) = outbox.waiting()
    assert message.kind == "EARNINGS" and message.once_key == "EARNINGS NUKO 2026-11-19"
    assert message.process == "cycle" and message.carries is None
    assert "📅 NUKO reports Thu 19 Nov 2026, after the close" in message.text
    assert "expected, not confirmed by the company" in message.text


def test_a_date_that_moves_is_told_again(outbox: NotificationStore) -> None:
    _earnings(outbox, THU_19_NOV, NOV_1545[17])
    moved = date(2026, 11, 24)  # its notice day: Fri 20 Nov
    assert _earnings(outbox, moved, NOV_1545[19]) == []
    assert _earnings(outbox, moved, NOV_1545[20]) != [None]
    assert [m.once_key for m in outbox.waiting()] == [
        "EARNINGS NUKO 2026-11-19",
        "EARNINGS NUKO 2026-11-24",
    ]


def test_a_notice_day_missed_is_told_at_the_next_cycle(outbox: NotificationStore) -> None:
    # No cycle ran on Tuesday, or the date moved closer: Wednesday tells it.
    assert _earnings(outbox, THU_19_NOV, NOV_1545[18]) != [None]


def test_across_a_holiday_two_trading_days_ahead(outbox: NotificationStore) -> None:
    # Fri 27 Nov 2026, after Thanksgiving (Thu 26): Monday's cycle is too early, Tuesday's tells it.
    friday = date(2026, 11, 27)
    assert _earnings(outbox, friday, NOV_1545[23]) == []
    assert _earnings(outbox, friday, NOV_1545[24]) != [None]
    assert [m.once_key for m in outbox.waiting()] == ["EARNINGS NUKO 2026-11-27"]


# Thursday 19 November in New York (UTC-5): the first cycle, the last before the close, the last.
THU_0945 = datetime(2026, 11, 19, 14, 45, tzinfo=timezone.utc)
THU_1545 = NOV_1545[19]
THU_1615 = datetime(2026, 11, 19, 21, 15, tzinfo=timezone.utc)


def test_on_its_date_only_a_report_after_the_close_and_only_before_it() -> None:
    # A date that moved to today: after the close, still ahead until 16:00 New York.
    assert len(c.of_earnings(_reports(THU_19_NOV), _w(THU_0945))) == 1
    assert len(c.of_earnings(_reports(THU_19_NOV), _w(THU_1545))) == 1
    assert c.of_earnings(_reports(THU_19_NOV), _w(THU_1615)) == []  # the close is past


@pytest.mark.parametrize("day", [date(2026, 11, 27), date(2026, 12, 24)])
def test_on_an_early_close_day_the_close_is_13_00(day: date) -> None:
    # The day after Thanksgiving and Christmas Eve close at 13:00 New York (EST, UTC-5).
    at = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    noon, half_past_one = at + timedelta(hours=17), at + timedelta(hours=18, minutes=30)
    assert len(c.of_earnings(_reports(day), _w(noon))) == 1
    assert c.of_earnings(_reports(day), _w(half_past_one)) == []  # its 13:00 close is past


@pytest.mark.parametrize("time", ["pre-market", None])
def test_on_its_date_a_report_before_the_open_or_at_no_time_is_not_told(time: str | None) -> None:
    # The review of PR #131: a date moved to today, before the open — or at a time not given — may
    # be behind already; the Calendar tab shows it.
    assert c.of_earnings(_reports(THU_19_NOV, time), _w(THU_0945)) == []
    assert len(c.of_earnings(_reports(THU_19_NOV, time), _w(NOV_1545[18]))) == 1  # the day before


def test_a_date_past_or_none_tells_nothing() -> None:
    assert c.of_earnings(_reports(None), _w(NOV_1545[17])) == []
    assert c.of_earnings(_reports(date(2026, 11, 18)), _w(NOV_1545[19])) == []


def test_the_day_is_new_yorks(outbox: NotificationStore) -> None:
    # 01:30 UTC on Tuesday is still Monday 20:30 in New York: not yet the notice day.
    late_monday = datetime(2026, 11, 17, 1, 30, tzinfo=timezone.utc)
    assert c.of_earnings(_reports(THU_19_NOV), _w(late_monday)) == []


def test_earnings_say_before_the_open_or_no_time() -> None:
    (pre,) = c.of_earnings({"BRK B": _reports(THU_19_NOV, "pre-market")["NUKO"]}, _w(NOV_1545[17]))
    assert pre.once_key == "EARNINGS BRK B 2026-11-19"
    (none,) = c.of_earnings(_reports(THU_19_NOV, None), _w(NOV_1545[17]))
    assert "time not given" in none.text


def test_several_holdings_report_in_symbol_order() -> None:
    nuko = _reports(THU_19_NOV)["NUKO"]
    assert nuko is not None
    out = c.of_earnings({"TSM": nuko, "AAPL": nuko, "KO": None}, _w(NOV_1545[17]))
    assert [m.once_key for m in out] == ["EARNINGS AAPL 2026-11-19", "EARNINGS TSM 2026-11-19"]


# ---- a run failed and back (AC-07, AC-08) -------------------------------------------------------


def _failure(
    at: datetime, process: str = "cycle", reason: str = "broker unreachable"
) -> RunFailure:
    # What still holds: the stops of the last cycle that wrote Positions — an hour before.
    holds = stops_shown_as_of(MON_1745_KYIV - timedelta(hours=1)) if process == "cycle" else None
    return RunFailure.model_validate(
        {"process": process, "at": at, "reason": reason, "holds": holds}
    )


def test_three_failed_cycles_give_one_failure_and_one_return_naming_them(
    outbox: NotificationStore,
) -> None:
    for at in (MON_1745_KYIV, MON_1845_KYIV, MON_1945_KYIV):
        outbox.record_failure(
            "cycle", c.failed(_failure(at), _w(at + timedelta(minutes=1))), {"broker"}
        )
    standing = outbox.standing("cycle")
    assert (standing.failing_since, standing.failed_runs) == (MON_1745_KYIV, 3)

    returned = c.back(standing, MON_2045_KYIV, _w(MON_2045_KYIV + timedelta(minutes=1)))
    assert returned is not None
    assert outbox.record_return(returned) is not None
    failure, back = outbox.waiting()
    assert (failure.kind, back.kind) == ("RUN_FAILED", "RUN_BACK")
    assert failure.happened_at == MON_1745_KYIV and back.happened_at == MON_2045_KYIV
    assert "The cycle of Mon 26 Oct 17:45 Kyiv failed: broker unreachable" in failure.text
    assert "the stops shown are as of Mon 26 Oct 16:45 Kyiv" in failure.text
    assert "next try Mon 26 Oct 18:45 Kyiv" in failure.text
    assert "The cycle is back after 3 failed runs since Mon 26 Oct 17:45 Kyiv" in back.text
    assert c.back(outbox.standing("cycle"), MON_2045_KYIV, _w(MON_2045_KYIV)) is None  # well


def test_a_partial_cycle_that_wrote_positions_holds_its_own_stops() -> None:
    # A cycle PARTIAL for a tab after Positions: the stops shown are this cycle's.
    failure = RunFailure(
        process="cycle",
        at=MON_1745_KYIV,
        reason="the Log tab was not written",
        holds=stops_shown_as_of(MON_1745_KYIV),
    )
    build = c.failed(failure, _w(MON_1745_KYIV + timedelta(minutes=2)))
    text = build(Standing(process="cycle")).text
    assert "the stops shown are as of Mon 26 Oct 17:45 Kyiv" in text
    assert "failing since" not in text


def test_a_failure_within_a_row_says_since_when_the_run_fails() -> None:
    # A class not told yet, within a row (AC-07, the owner, 2026-10-26): the builder writes the row's
    # start from the standing the store hands it.
    failure = RunFailure(process="cycle", at=MON_1945_KYIV, reason="BrokerUnreachable: refused")
    failing = Standing(
        process="cycle", failing_since=MON_1745_KYIV, failed_runs=2, failing_kinds=("tabs",)
    )
    text = c.failed(failure, _w(MON_1945_KYIV + timedelta(minutes=1)))(failing).text
    assert text.splitlines()[:2] == [
        "⚠️ The cycle of Mon 26 Oct 19:45 Kyiv failed for another reason: "
        "BrokerUnreachable: refused",
        "failing since Mon 26 Oct 17:45 Kyiv",
    ]


def test_a_process_well_has_nothing_to_say_back(outbox: NotificationStore) -> None:
    assert c.back(outbox.standing("collection"), MON_1745_KYIV, _w(MON_1745_KYIV)) is None


def test_the_collection_fails_and_recovers_on_its_own_standing(outbox: NotificationStore) -> None:
    night = datetime(2026, 10, 27, 2, 30, tzinfo=timezone.utc)  # 03:30 Berlin, 04:30 Kyiv
    build = c.failed(_failure(night, "collection", "SEC: 503"), _w(night + timedelta(hours=1)))
    failure = build(outbox.standing("collection"))
    assert failure.process == "collection" and failure.once_key is None
    outbox.record_failure("collection", build, {"check:sec"})
    assert not outbox.standing("cycle").failing
    (message,) = outbox.waiting()
    assert "The nightly collection of Tue 27 Oct 04:30 Kyiv failed: SEC: 503" in message.text
    assert "next try Wed 28 Oct 04:30 Kyiv" in message.text

    morning = night + timedelta(days=1)
    back = c.back(outbox.standing("collection"), morning, _w(morning + timedelta(hours=1)))
    assert back is not None and back.process == "collection"
    assert "back after 1 failed run since" in back.text


# ---- the month's selection (AC-14) --------------------------------------------------------------

SAT_7_NOV = datetime(2026, 11, 7, 8, 0, tzinfo=timezone.utc)  # 10:00 Kyiv, the first Saturday
NOVEMBER = date(2026, 11, 1)


def _try_failed(at: datetime, selection_id: int, month: date = NOVEMBER) -> Outgoing:
    failed = SelectionFailed(month=month, reason="1 of 255 priced", weekday=5)
    return c.selection_failed(
        failed, at, _w(at + timedelta(minutes=25)), selection_id=selection_id
    )


def test_a_selection_made_is_told_with_its_month_and_count(outbox: NotificationStore) -> None:
    made = c.selection_made(
        SelectionReady(month=NOVEMBER, shown=20),
        SAT_7_NOV,
        _w(SAT_7_NOV + timedelta(minutes=25)),
        selection_id=42,
    )
    # Keyed by its row in candidates.db: whichever run reads the row first tells it, once (t13).
    assert (made.process, made.kind, made.once_key) == (
        "selection",
        "SELECTION",
        "SELECTION 2026-11 READY 42",
    )
    assert made.happened_at == SAT_7_NOV
    assert "The Nov 2026 selection is ready: 20 candidates on the Candidates tab" in made.text
    assert "failed" not in made.text
    assert outbox.queue([made]) != [None]
    assert outbox.queue([made]) == [None]


def test_each_failed_try_is_told_with_its_own_next_try(outbox: NotificationStore) -> None:
    # The tries are a day apart, each with its own next try: each is news — never the standing.
    sunday = SAT_7_NOV + timedelta(days=1)
    assert outbox.queue([_try_failed(SAT_7_NOV, 41)]) != [None]
    assert outbox.queue([_try_failed(SAT_7_NOV, 41)]) == [None]  # the same row, read again
    assert outbox.queue([_try_failed(sunday, 43)]) != [None]
    saturday, sunday_told = outbox.waiting()
    assert saturday.once_key == "SELECTION 2026-11 FAILED 41"
    assert sunday_told.once_key == "SELECTION 2026-11 FAILED 43"
    assert "The Nov 2026 selection failed: 1 of 255 priced" in saturday.text
    assert "tried again Sun 8 Nov 10:00 Kyiv" in saturday.text
    assert "tried again Mon 9 Nov 10:00 Kyiv" in sunday_told.text
    assert not outbox.standing("selection").failing


def test_the_last_try_says_the_retries_are_spent() -> None:
    told = _try_failed(SAT_7_NOV + timedelta(days=6), 46)  # Fri 13 Nov, the sixth retry
    assert "not tried again: its retries are spent; the Dec 2026 selection" in told.text


def test_a_try_failed_after_the_months_success_says_the_next_is_next_months() -> None:
    # A hand run's (`make select NOW=1`) after the month's selection was made: no retry tomorrow.
    failed = SelectionFailed(month=NOVEMBER, reason="1 of 255 priced", weekday=5, succeeded=True)
    sunday = SAT_7_NOV + timedelta(days=1)
    told = c.selection_failed(failed, sunday, _w(sunday + timedelta(minutes=25)), selection_id=44)
    assert (
        "not tried again: the month's selection was made before it; the Dec 2026 selection "
        "Sat 5 Dec 10:00 Kyiv"
    ) in told.text


def test_a_new_months_failure_is_told_as_well(outbox: NotificationStore) -> None:
    december = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    outbox.queue([_try_failed(SAT_7_NOV, 41), _try_failed(december, 50, date(2026, 12, 1))])
    assert [m.once_key for m in outbox.waiting()] == [
        "SELECTION 2026-11 FAILED 41",
        "SELECTION 2026-12 FAILED 50",
    ]


def test_the_success_after_failed_tries_is_one_message(outbox: NotificationStore) -> None:
    # AC-14 with AC-08: ready, the count, and that it recovered — no RUN_BACK for the selection.
    outbox.queue([_try_failed(SAT_7_NOV, 41), _try_failed(SAT_7_NOV + timedelta(days=1), 42)])
    monday = SAT_7_NOV + timedelta(days=2)
    ready = SelectionReady(month=NOVEMBER, shown=18, failed_tries=2)
    outbox.queue(
        [c.selection_made(ready, monday, _w(monday + timedelta(minutes=25)), selection_id=43)]
    )
    assert c.back(outbox.standing("selection"), monday, _w(monday)) is None
    *_, made = outbox.waiting()
    assert [m.kind for m in outbox.waiting()] == ["SELECTION"] * 3
    assert made.text.splitlines()[:2] == [
        "🗂 The Nov 2026 selection is ready: 18 candidates on the Candidates tab",
        "after 2 failed tries",
    ]


def test_a_ready_selection_cannot_take_the_failure_path() -> None:
    ready = SelectionReady(month=NOVEMBER, shown=18)
    failed = SelectionFailed(month=NOVEMBER, reason="x", weekday=5)
    with pytest.raises(TypeError, match="a selection failed is a SelectionFailed"):
        c.selection_failed(ready, SAT_7_NOV, _w(SAT_7_NOV), selection_id=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="a selection made is a SelectionReady"):
        c.selection_made(failed, SAT_7_NOV, _w(SAT_7_NOV), selection_id=1)  # type: ignore[arg-type]


def test_a_watch_that_fails_keeps_the_selections_standing(outbox: NotificationStore) -> None:
    # The selection's other failures — the watch, a crash before a selection began — are told as
    # the collection's are.
    sunday = SAT_7_NOV + timedelta(days=8)
    build = c.failed(_failure(sunday, "selection", "SEC: 503"), _w(sunday))
    outbox.record_failure("selection", build, {"crash"})
    assert outbox.standing("selection").failing
