"""What changed for the holdings since the user was last told (Iter 7 t09).

PRD AC-01 (a Flag change is told), AC-02 (only on a change, against what was delivered), AC-11 (a
Flag turned by the user's percent says so), AC-12 (a holding came or went; the empty reading, ADR
0023), AC-18 (`WATCH` does not flicker; the day summary). The tests run against a real
``notifications.db``: what one cycle queues is delivered — or not — through the store's own outbox,
and the next cycle is judged against what the store then says was told. Synthetic values only.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from trading_agent.config import NotifyConfig
from trading_agent.dashboard.view import PositionView
from trading_agent.notify import changes as c
from trading_agent.notify.messages import DayFailure, TrailShift, Written
from trading_agent.state.migrations import apply_notifications_migrations
from trading_agent.state.notification_store import NotificationStore, Outgoing, ToldFlag
from trading_agent.trailing import Flag, recommend

ACCOUNT = "DU1000001"
# Monday 26 October 2026, New York on daylight time (UTC-4): the 10:45 and 15:45 cycles.
MON_1045 = datetime(2026, 10, 26, 14, 45, tzinfo=timezone.utc)
MON_1545 = datetime(2026, 10, 26, 19, 45, tzinfo=timezone.utc)
MON_1615 = datetime(2026, 10, 26, 20, 15, tzinfo=timezone.utc)  # the day's last cycle
# 20:30 in New York on Monday — already Tuesday in UTC: still Monday's day for WATCH.
MON_LATE = datetime(2026, 10, 27, 0, 30, tzinfo=timezone.utc)
TUE_0945 = datetime(2026, 10, 27, 13, 45, tzinfo=timezone.utc)
MONDAY = date(2026, 10, 26)

# A holding's last price for each Flag, at peak 100 and 8% — stop 92.
_LAST: dict[Flag, float | None] = {"OK": 99.0, "WATCH": 93.0, "STOP TRIGGERED": 91.0, "NEW": None}


def _view(
    symbol: str = "NUKO",
    flag: Flag = "OK",
    qty: float = 10,
    *,
    pct: float = 8.0,
    last: float | None = None,
) -> PositionView:
    """A holding's row, its numbers the trailing calculator's own."""
    price = last if last is not None else _LAST[flag]
    if price is None:
        return PositionView(
            symbol=symbol, flag="NEW", dist=None, last=None, last_as_of=None,
            stop=None, peak=None, pct=pct, qty=qty,
        )  # fmt: skip
    rec = recommend(100.0, pct, price, new=False)
    assert rec.flag == flag
    return PositionView(
        symbol=symbol,
        flag=rec.flag,
        dist=rec.dist,
        last=price,
        last_as_of=MON_1045 - timedelta(minutes=15),
        stop=rec.stop,
        peak=100.0,
        pct=pct,
        qty=qty,
    )


def _w(now: datetime) -> Written:
    return Written(now=now, notify=NotifyConfig())


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NotificationStore]:
    path = tmp_path / "notifications.db"
    apply_notifications_migrations(path)
    with NotificationStore(path) as s:
        yield s


def _cycle(
    store: NotificationStore,
    views: Sequence[PositionView],
    now: datetime,
    *,
    kept: bool = False,
    confirmed: bool = False,
    closed: int = 0,
    listed_again: bool = False,
    shifts: dict[str, TrailShift] | None = None,
) -> list[Outgoing]:
    """One cycle's step: judge against what the store says was told, queue what changed."""
    out = c.of_holdings(
        views,
        store.told(ACCOUNT),
        _w(now),
        kept=kept,
        confirmed=confirmed,
        closed=closed,
        listed_again=listed_again,
        shifts=shifts,
    )
    store.queue(out)
    return out


def _summary(store: NotificationStore, views: Sequence[PositionView], now: datetime) -> Outgoing:
    """The day summary of a day with every cycle done and the collection well, queued."""
    out = c.day_summary(
        views,
        store.told(ACCOUNT),
        _w(now),
        day=MONDAY,
        fresh=True,
        cycles_ok=8,
        cycles_scheduled=8,
        collection="success",
    )
    store.queue([out])
    return out


def _deliver(store: NotificationStore) -> int:
    """The chat confirms everything waiting."""
    sent = 0
    with store.sending(ACCOUNT) as outbox:
        while (message := outbox.next_waiting()) is not None:
            outbox.delivered(message.id)
            sent += 1
    return sent


def _refuse(store: NotificationStore) -> None:
    """The chat does not answer: the oldest message is refused, the rest wait."""
    with store.sending(ACCOUNT) as outbox:
        message = outbox.next_waiting()
        assert message is not None
        outbox.refused(message.id, "timed out")


def _delivered(store: NotificationStore) -> dict[str, Flag]:
    return {s: row.flag for s, row in store.flags_delivered(ACCOUNT).items()}


def _baseline(store: NotificationStore, **flags: Flag) -> None:
    """The user was told of these holdings and their Flags — or, with none, that there were none —
    and nothing waits: a summary delivered the priced ones, a holdings message the `NEW` ones."""
    at = MON_1045 - timedelta(days=3)
    new = tuple((s, f) for s, f in sorted(flags.items()) if f == "NEW")
    priced = tuple((s, f) for s, f in sorted(flags.items()) if f != "NEW")
    told = [Outgoing(process="cycle", kind="DAY_SUMMARY", happened_at=at, text="t", carries=priced)]
    if new:
        told.append(
            Outgoing(process="cycle", kind="HOLDINGS", happened_at=at, text="t", carries=new)
        )
    store.queue(told)
    _deliver(store)


def _kinds(out: Sequence[Outgoing]) -> list[str]:
    return [o.kind for o in out]


# ---- AC-01 / AC-02: a Flag change, against what was told ----------------------------------------


def test_an_unchanged_flag_tells_nothing_however_many_cycles_run(
    store: NotificationStore,
) -> None:
    _baseline(store, NUKO="OK")
    for hour in range(5):
        assert _cycle(store, [_view("NUKO", "OK")], MON_1045 + timedelta(hours=hour)) == []
    assert store.waiting() == []


@pytest.mark.parametrize("flag", ["WATCH", "STOP TRIGGERED"])
def test_a_change_from_ok_is_told_with_the_old_and_new_flag(
    store: NotificationStore, flag: Flag
) -> None:
    _baseline(store, NUKO="OK")
    [out] = _cycle(store, [_view("NUKO", flag)], MON_1045)
    assert out.kind == "FLAG"
    assert out.process == "cycle"
    assert out.happened_at == MON_1045
    assert out.carries == (("NUKO", flag),)
    if flag == "WATCH":
        assert "NUKO: OK → WATCH" in out.text
    else:
        assert "STOP TRIGGERED NUKO" in out.text and "was OK" in out.text
    _deliver(store)
    assert _delivered(store) == {"NUKO": flag}


def test_a_change_waiting_in_the_outbox_is_not_queued_again(store: NotificationStore) -> None:
    # The chat is down for three cycles: the stop is told once, and goes when the chat is back.
    _baseline(store, NUKO="OK")
    assert _kinds(_cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1045)) == ["FLAG"]
    _refuse(store)
    for hour in (1, 2):
        later = MON_1045 + timedelta(hours=hour)
        assert _cycle(store, [_view("NUKO", "STOP TRIGGERED")], later) == []
        _refuse(store)
    assert _delivered(store) == {"NUKO": "OK"}  # none counts as delivered before it was
    assert _deliver(store) == 1
    assert _delivered(store) == {"NUKO": "STOP TRIGGERED"}


def test_a_change_whose_message_never_arrived_is_queued_again(store: NotificationStore) -> None:
    # Judged against what was delivered, not the last cycle: a change queued, never delivered and
    # then cleared from the outbox by hand is a change at the next cycle.
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1045)
    with store.conn:
        store.conn.execute("DELETE FROM messages WHERE delivered_at IS NULL")
    [again] = _cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1545)
    assert again.carries == (("NUKO", "STOP TRIGGERED"),)
    assert "was OK" in again.text


def test_a_change_undone_before_delivery_is_judged_against_the_queue(
    store: NotificationStore,
) -> None:
    # OK → STOP waits; the price recovers: the return from the stop is told after it, in order.
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1045)
    [back] = _cycle(store, [_view("NUKO", "OK")], MON_1545)
    assert "STOP TRIGGERED → OK" in back.text
    _deliver(store)
    assert _delivered(store) == {"NUKO": "OK"}


def test_a_moment_without_its_zone_is_refused() -> None:
    with pytest.raises(ValidationError):
        Written(now=datetime(2026, 10, 26, 14, 45), notify=NotifyConfig())


# ---- AC-18: WATCH does not flicker --------------------------------------------------------------


def test_watch_is_told_on_its_first_entry_of_the_day_only(store: NotificationStore) -> None:
    _baseline(store, NUKO="OK")
    assert _kinds(_cycle(store, [_view("NUKO", "WATCH")], MON_1045)) == ["FLAG"]
    _deliver(store)
    # back to OK: not told on its own
    assert _cycle(store, [_view("NUKO", "OK")], MON_1045 + timedelta(hours=1)) == []
    # stays told as WATCH, so a second entry is no change either
    assert _cycle(store, [_view("NUKO", "WATCH")], MON_1545) == []
    assert _delivered(store) == {"NUKO": "WATCH"}


def test_a_second_entry_the_same_day_after_a_summary_is_not_told(
    store: NotificationStore,
) -> None:
    # WATCH told, back to OK, a summary delivers OK; a later entry the same New York day is not
    # told — the day's first entry was.
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "WATCH")], MON_1045)
    _deliver(store)
    _summary(store, [_view("NUKO", "OK")], MON_1545)
    _deliver(store)
    assert _delivered(store) == {"NUKO": "OK"}
    assert _cycle(store, [_view("NUKO", "WATCH")], MON_LATE) == []


def test_the_day_is_new_yorks_not_utcs(store: NotificationStore) -> None:
    # 20:30 in New York is already Tuesday in UTC, and still Monday for WATCH.
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "WATCH")], MON_1045)
    _deliver(store)
    _summary(store, [_view("NUKO", "OK")], MON_1615)
    _deliver(store)
    assert _cycle(store, [_view("NUKO", "WATCH")], MON_LATE) == []
    assert _kinds(_cycle(store, [_view("NUKO", "WATCH")], TUE_0945)) == ["FLAG"]


def test_back_to_ok_by_the_summary_is_told_again_at_the_next_days_entry(
    store: NotificationStore,
) -> None:
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "WATCH")], MON_1045)
    _deliver(store)
    assert _cycle(store, [_view("NUKO", "OK")], MON_1545) == []  # the return: summary only
    summary = _summary(store, [_view("NUKO", "OK")], MON_1615)
    assert summary.carries == (("NUKO", "OK"),)
    _deliver(store)
    [entry] = _cycle(store, [_view("NUKO", "WATCH")], TUE_0945)
    assert "OK → WATCH" in entry.text


def test_watch_held_through_the_summary_is_not_told_again_the_next_day(
    store: NotificationStore,
) -> None:
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "WATCH")], MON_1045)
    _deliver(store)
    _summary(store, [_view("NUKO", "WATCH")], MON_1615)
    _deliver(store)
    assert _cycle(store, [_view("NUKO", "WATCH")], TUE_0945) == []


def test_every_change_to_or_from_a_stop_is_told_whatever_watch_was_told(
    store: NotificationStore,
) -> None:
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "WATCH")], MON_1045)  # WATCH told today
    [stop] = _cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1045 + timedelta(hours=1))
    assert "was WATCH" in stop.text
    [watch] = _cycle(store, [_view("NUKO", "WATCH")], MON_1545)  # from the stop: told
    assert "STOP TRIGGERED → WATCH" in watch.text
    [again] = _cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1615)
    assert again.carries == (("NUKO", "STOP TRIGGERED"),)
    assert _deliver(store) == 4


def test_a_waiting_watch_counts_as_told_that_day(store: NotificationStore) -> None:
    # WATCH queued and not yet delivered; back to OK, and WATCH again: still one message.
    _baseline(store, NUKO="OK")
    _cycle(store, [_view("NUKO", "WATCH")], MON_1045)
    _refuse(store)
    assert _cycle(store, [_view("NUKO", "OK")], MON_1045 + timedelta(hours=1)) == []
    assert _cycle(store, [_view("NUKO", "WATCH")], MON_1545) == []
    assert len(store.waiting()) == 1


# ---- AC-12: holdings new and gone ---------------------------------------------------------------


def test_a_new_holding_is_listed_and_its_new_delivered(store: NotificationStore) -> None:
    _baseline(store, NUKO="OK")
    [out] = _cycle(store, [_view("NUKO", "OK"), _view("AAPL", "NEW", qty=5)], MON_1045)
    assert out.kind == "HOLDINGS"
    assert out.carries == (("AAPL", "NEW"),)
    assert "new: AAPL 5, no price yet" in out.text
    _deliver(store)
    assert _delivered(store) == {"AAPL": "NEW", "NUKO": "OK"}


def test_a_new_holdings_turning_ok_is_not_told(store: NotificationStore) -> None:
    _baseline(store)
    _cycle(store, [_view("AAPL", "NEW")], MON_1045)
    _deliver(store)
    assert _cycle(store, [_view("AAPL", "NEW")], MON_1045 + timedelta(hours=1)) == []  # unpriced
    assert _cycle(store, [_view("AAPL", "OK")], MON_1545) == []


@pytest.mark.parametrize("flag", ["WATCH", "STOP TRIGGERED"])
def test_a_new_holdings_turning_watch_or_stop_is_told(
    store: NotificationStore, flag: Flag
) -> None:
    _baseline(store)
    _cycle(store, [_view("AAPL", "NEW")], MON_1045)
    _deliver(store)
    [out] = _cycle(store, [_view("AAPL", flag)], MON_1545)
    assert out.kind == "FLAG"
    assert out.carries == (("AAPL", flag),)
    if flag == "WATCH":
        assert "NEW → WATCH" in out.text


def test_a_holding_gone_is_listed_and_forgotten_on_delivery(store: NotificationStore) -> None:
    _baseline(store, NUKO="OK", AAPL="WATCH")
    [out] = _cycle(store, [_view("NUKO", "OK")], MON_1045)
    assert out.kind == "HOLDINGS"
    assert out.carries == (("AAPL", None),)
    assert "gone: AAPL" in out.text
    _deliver(store)
    assert _delivered(store) == {"NUKO": "OK"}


def test_new_and_gone_in_one_message(store: NotificationStore) -> None:
    _baseline(store, AAPL="OK")
    [out] = _cycle(store, [_view("TSM", "NEW", qty=23)], MON_1045)
    assert out.carries == (("AAPL", None), ("TSM", "NEW"))
    assert "new: TSM 23" in out.text and "gone: AAPL" in out.text


def test_a_holding_gone_and_back_before_delivery_is_new_again(store: NotificationStore) -> None:
    _baseline(store, AAPL="OK")
    _cycle(store, [_view("TSM", "OK")], MON_1045)  # AAPL gone, waiting
    [back] = _cycle(store, [_view("TSM", "OK"), _view("AAPL", "NEW")], MON_1545)
    assert back.carries == (("AAPL", "NEW"),)


# ---- AC-12: when notifications start ------------------------------------------------------------


def test_the_first_cycle_lists_what_is_held_as_it_is_now(store: NotificationStore) -> None:
    out = _cycle(store, [_view("NUKO", "WATCH"), _view("AAPL", "OK", qty=5)], MON_1045)
    assert _kinds(out) == ["HOLDINGS", "FLAG"]
    start, watch = out
    assert "📋 Notifications start: you hold 2 positions —" in start.text
    assert "AAPL 5, stop now 92.00" in start.text
    assert "NUKO 10, stop now 92.00" in start.text
    assert "new" not in start.text and "first stop" not in start.text
    # Each delivered as NEW, so a holding already on WATCH or a stop is told right after.
    assert start.carries == (("AAPL", "NEW"), ("NUKO", "NEW"))
    assert watch.carries == (("NUKO", "WATCH"),)
    assert "NEW → WATCH" in watch.text
    _deliver(store)
    assert _delivered(store) == {"AAPL": "NEW", "NUKO": "WATCH"}
    # From then on a holding not told of is a new one.
    [new] = _cycle(store, [_view("NUKO", "WATCH"), _view("AAPL", "OK"), _view("TSM", "NEW")], MON_1545)
    assert "new: TSM 10" in new.text


def test_one_position_held_when_notifications_start(store: NotificationStore) -> None:
    [start] = _cycle(store, [_view("TSM", "NEW", qty=23)], MON_1045)
    assert "you hold 1 position —" in start.text
    assert "TSM 23, no price yet" in start.text


def test_an_account_empty_when_notifications_start_then_buys(store: NotificationStore) -> None:
    # The day summary of an empty account told the user there was nothing: a holding bought
    # after it is new.
    _summary(store, [], MON_1615)
    _deliver(store)
    [out] = _cycle(store, [_view("AAPL", "NEW")], TUE_0945)
    assert "new: AAPL" in out.text


# ---- AC-12 / ADR 0023: a reading with no positions ----------------------------------------------


def test_an_empty_reading_kept_is_told_and_changes_nothing(store: NotificationStore) -> None:
    _baseline(store, NUKO="OK", AAPL="WATCH")
    # The kept holdings come back as Positions rows; no Flag of theirs is judged.
    [out] = _cycle(store, [_view("NUKO", "STOP TRIGGERED")], MON_1045, kept=True)
    assert out.kind == "HOLDINGS"
    assert out.carries == ()
    assert "kept until the next reading confirms it" in out.text
    _deliver(store)
    assert _delivered(store) == {"AAPL": "WATCH", "NUKO": "OK"}


def test_the_reading_that_lists_them_again_says_nothing_was_closed(
    store: NotificationStore,
) -> None:
    _baseline(store, NUKO="OK", AAPL="WATCH")
    _cycle(store, [_view("NUKO", "OK"), _view("AAPL", "WATCH")], MON_1045, kept=True)
    out = _cycle(
        store, [_view("NUKO", "STOP TRIGGERED"), _view("AAPL", "WATCH")], MON_1545,
        listed_again=True,
    )  # fmt: skip
    assert _kinds(out) == ["HOLDINGS", "FLAG"]
    assert "lists the positions again: the empty reading before closed nothing" in out[0].text
    assert out[0].carries == ()
    assert out[1].carries == (("NUKO", "STOP TRIGGERED"),)


def test_the_confirming_reading_says_what_it_closed_and_forgets_every_holding(
    store: NotificationStore,
) -> None:
    _baseline(store, NUKO="OK", AAPL="WATCH")
    [out] = _cycle(store, [], MON_1545, confirmed=True, closed=2)
    assert out.carries == (("AAPL", None), ("NUKO", None))
    assert "2 open peaks closed for good" in out.text
    _deliver(store)
    assert _delivered(store) == {}
    # the next empty reading: nothing held, nothing told of — quiet
    assert _cycle(store, [], MON_1615) == []


def test_the_confirming_reading_that_closed_no_peak_is_still_told(
    store: NotificationStore,
) -> None:
    # A holding never priced kept only its percent: the user was told it was kept, and is told it
    # is gone (the review of PR #127).
    _baseline(store, AAPL="NEW")
    [out] = _cycle(store, [], MON_1545, confirmed=True, closed=0)
    assert "no open peak was left to close" in out.text
    assert out.carries == (("AAPL", None),)


def test_the_confirming_reading_is_told_when_nothing_had_been_told_yet(
    store: NotificationStore,
) -> None:
    # Kept and confirmed before notifications had told of any holding: still said.
    [kept] = _cycle(store, [_view("WEBO", "OK")], MON_1045, kept=True)
    [out] = _cycle(store, [], MON_1545, confirmed=True, closed=1)
    assert out.kind == "HOLDINGS" and out.carries == ()
    assert "1 open peak closed for good" in out.text
    assert "kept until" in kept.text


def test_an_empty_reading_with_nothing_held_lets_the_holdings_told_of_go(
    store: NotificationStore,
) -> None:
    # Neither kept nor confirmed — the state store held nothing — yet the user was told of AAPL:
    # it is gone, said as any holding gone is.
    _baseline(store, AAPL="OK")
    [out] = _cycle(store, [], MON_1045)
    assert "gone: AAPL" in out.text
    assert out.carries == (("AAPL", None),)


# ---- the rest of a cycle's messages -------------------------------------------------------------


def test_the_holdings_message_first_then_the_stops_then_the_rest(
    store: NotificationStore,
) -> None:
    _baseline(store, AAPL="OK", MSFT="STOP TRIGGERED", NUKO="OK", ZM="OK")
    views = [
        _view("ZM", "STOP TRIGGERED"),
        _view("AAPL", "WATCH"),
        _view("MSFT", "OK"),
        _view("NUKO", "STOP TRIGGERED"),
        _view("TSM", "NEW"),
    ]
    out = _cycle(store, views, MON_1045)
    assert [(o.kind, o.carries) for o in out] == [
        ("HOLDINGS", (("TSM", "NEW"),)),
        ("FLAG", (("NUKO", "STOP TRIGGERED"),)),
        ("FLAG", (("ZM", "STOP TRIGGERED"),)),
        ("FLAG", (("AAPL", "WATCH"),)),
        ("FLAG", (("MSFT", "OK"),)),
    ]


def test_a_flag_turned_by_the_users_percent_says_so(store: NotificationStore) -> None:
    # 10% → 8% raised the stop from 90 to 92: at 93 the holding was OK and is now on WATCH.
    _baseline(store, NUKO="OK", AAPL="OK")
    shift = TrailShift(old_pct=10.0, new_pct=8.0)
    out = _cycle(
        store,
        [_view("NUKO", "WATCH"), _view("AAPL", "OK")],
        MON_1045,
        shifts={"NUKO": shift, "AAPL": shift},
    )
    [watch] = out  # AAPL's percent changed but its Flag did not: nothing to say of it here
    assert "turned by your trailing percent on Mine: 10.00% → 8.00%" in watch.text


def test_a_price_that_crossed_both_stops_was_not_turned_by_the_percent(
    store: NotificationStore,
) -> None:
    # 8% → 10% lowered the stop from 92 to 90, and the price fell to 85: a stop under either.
    _baseline(store, NUKO="OK")
    shift = TrailShift(old_pct=8.0, new_pct=10.0)
    view = _view("NUKO", "STOP TRIGGERED", pct=10.0, last=85.0)
    [stop] = _cycle(store, [view], MON_1045, shifts={"NUKO": shift})
    assert "turned by your trailing percent" not in stop.text


def test_a_holding_read_new_again_tells_nothing(store: NotificationStore) -> None:
    # A peak not set yet reads NEW; a holding already told of is not told it again.
    _baseline(store, NUKO="OK")
    assert _cycle(store, [_view("NUKO", "NEW")], MON_1045) == []


# ---- the day summary ----------------------------------------------------------------------------


def test_the_summary_delivers_every_flag_told_of_and_names_the_rest(
    store: NotificationStore,
) -> None:
    _baseline(store, AAPL="OK", MSFT="OK", NUKO="OK", TSM="NEW")
    views = [
        _view("AAPL", "WATCH"),
        _view("MSFT", "OK"),
        _view("NUKO", "STOP TRIGGERED"),
        _view("TSM", "NEW"),
        _view("ZM", "OK"),  # never told of: left to its holdings message
    ]
    out = c.day_summary(
        views, store.told(ACCOUNT), _w(MON_1615), day=MONDAY, fresh=True, cycles_ok=7,
        cycles_scheduled=8, collection="success",
    )  # fmt: skip
    assert out.kind == "DAY_SUMMARY"
    assert out.happened_at == MON_1615
    assert out.carries == (("AAPL", "WATCH"), ("MSFT", "OK"), ("NUKO", "STOP TRIGGERED"))
    assert "Mon 26 Oct 2026: 7 of 8 cycles" in out.text
    assert "STOP TRIGGERED: NUKO" in out.text
    assert "WATCH: AAPL" in out.text
    assert "not priced yet: TSM" in out.text
    store.queue([out])
    _deliver(store)
    assert _delivered(store) == {"AAPL": "WATCH", "MSFT": "OK", "NUKO": "STOP TRIGGERED", "TSM": "NEW"}


def test_a_summary_with_no_holdings_delivers_nothing_and_still_goes(
    store: NotificationStore,
) -> None:
    out = _summary(store, [], MON_1615)
    assert out.carries == ()
    assert "STOP TRIGGERED: none" in out.text
    assert "not priced yet" not in out.text


@pytest.mark.parametrize(
    ("views", "fresh"),
    [
        # The broker not read: the holdings as the last reading left them, nothing delivered.
        pytest.param([_view("NUKO", "WATCH")], False, id="no reading"),
        # Read, but none of them told yet — they wait for their holdings message.
        pytest.param([_view("NUKO", "WATCH")], True, id="nothing told of"),
        pytest.param([], False, id="no reading, no holdings"),
    ],
)
def test_a_summary_that_delivers_no_flag_is_nothing_told(
    store: NotificationStore, views: list[PositionView], fresh: bool
) -> None:
    # The review of PR #133: a summary after a cycle that read no holdings must not count as the
    # start, or the first good cycle would call every holding new instead of "notifications start".
    out = c.day_summary(
        views, store.told(ACCOUNT), _w(MON_1615), day=MONDAY, fresh=fresh, cycles_ok=1,
        cycles_scheduled=8, collection="success",
    )  # fmt: skip
    store.queue([out])
    assert out.carries is None
    assert not store.told(ACCOUNT).started


def test_a_summary_names_the_days_failed_cycles_by_reason(store: NotificationStore) -> None:
    # The review of PR #133: a row of failures is told once (AC-07); the evening names each.
    failed = (
        DayFailure(started=(MON_1045, MON_1545), reason="candidates: HTTP 503"),
        DayFailure(started=(MON_1615,), reason="BrokerUnreachable: Connection refused"),
    )
    out = c.day_summary(
        [], store.told(ACCOUNT), _w(MON_1615), day=MONDAY, fresh=True, cycles_ok=5,
        cycles_scheduled=8, collection="success", failed=failed,
    )  # fmt: skip
    assert "failed 16:45 Kyiv, 21:45 Kyiv: candidates: HTTP 503" in out.text
    assert "failed 22:15 Kyiv: BrokerUnreachable: Connection refused" in out.text


# ---- what was told, before and after delivery ---------------------------------------------------


def test_what_waits_is_told_as_the_delivery_will_record_it(store: NotificationStore) -> None:
    # The store's `told` with the outbox full equals `told` once all of it is delivered: one rule,
    # read once, for the overlay and the delivery — gone then back, a WATCH on a New York day, a
    # waiting summary included.
    _baseline(store, NUKO="OK", AAPL="OK")
    _cycle(store, [_view("NUKO", "WATCH"), _view("TSM", "NEW")], MON_1045)  # AAPL gone
    _cycle(store, [_view("NUKO", "OK"), _view("TSM", "OK"), _view("AAPL", "NEW")], MON_1545)
    _summary(store, [_view("NUKO", "OK"), _view("TSM", "OK"), _view("AAPL", "NEW")], MON_1615)
    _cycle(store, [_view("NUKO", "STOP TRIGGERED"), _view("TSM", "WATCH")], MON_LATE)  # AAPL gone
    before = store.told(ACCOUNT)
    assert len(store.waiting()) == 7
    _deliver(store)
    after = store.told(ACCOUNT)
    assert after == before
    assert after.flags == {
        "NUKO": ToldFlag(flag="STOP TRIGGERED", watch_told_on=MONDAY),
        "TSM": ToldFlag(flag="WATCH", watch_told_on=MONDAY),
    }


# ---- what it loads -------------------------------------------------------------------------------


def test_changes_never_loads_the_position_state() -> None:
    # PRD N7: what the collection and the selection will import of this module (t10) must not
    # bring in the cycle's store; checked on a fresh interpreter, so an indirect import counts too.
    probe = (
        "import sys, trading_agent.notify.changes; "
        "print(sorted(m for m in ('trading_agent.state.store', 'trading_agent.publish') "
        "if m in sys.modules))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert loaded == "[]"
