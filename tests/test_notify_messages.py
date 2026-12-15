"""The catalogue (Iter 7 t08; PRD AC-01, AC-04, AC-05, AC-07 - AC-14, AC-17; sad §8).

Moments are fixed: Monday 26 October 2026, when New York is six hours behind Kyiv.
"""

from __future__ import annotations

import re
import subprocess
import sys
from datetime import date, datetime, timezone
from typing import get_args

import pytest
from pydantic import ValidationError

from trading_agent.config import NotifyConfig
from trading_agent.dashboard.cells import in_kyiv, percent, two_places
from trading_agent.dashboard.positions import positions_tab
from trading_agent.dashboard.view import PositionView
from trading_agent.notify import messages as m
from trading_agent.notify.schedule import promise
from trading_agent.trailing import Refusal, recommend

NOW = datetime(2026, 10, 26, 19, 46, tzinfo=timezone.utc)  # 21:46 Kyiv
AS_OF = datetime(2026, 10, 26, 19, 30, tzinfo=timezone.utc)  # 21:30 Kyiv
YESTERDAY = datetime(2026, 10, 23, 20, 15, tzinfo=timezone.utc)  # Fri 23 Oct 23:15 Kyiv
LAST_GOOD = datetime(2026, 10, 26, 15, 45, tzinfo=timezone.utc)  # 17:45 Kyiv
W = m.Written(now=NOW, notify=NotifyConfig())


def _view(flag: str = "STOP TRIGGERED", **kw: object) -> PositionView:
    values: dict[str, object] = {
        "symbol": "NUKO",
        "flag": flag,
        "dist": -0.0076,
        "last": 118.2,
        "last_as_of": AS_OF,
        "stop": 119.094,
        "peak": 129.45,
        "pct": 8.0,
        "qty": 10,
    }
    values.update(kw)
    return PositionView.model_validate(values)


def _every_kind(written: m.Written = W) -> list[m.Message]:
    """One message of every kind, from representative inputs."""
    return [
        m.flag_message(m.FlagChange(old="OK", view=_view(avg_cost=101.37)), written),
        m.flag_message(
            m.FlagChange(old="OK", view=_view("WATCH", dist=0.0185, avg_cost=101.37)), written
        ),
        m.flag_message(m.FlagChange(old="STOP TRIGGERED", view=_view("OK", dist=0.05)), written),
        m.flag_message(
            m.FlagChange(
                old="STOP TRIGGERED",
                view=_view("OK", dist=0.1),
                because=m.TrailShift(old_pct=8.0, new_pct=18.0),
            ),
            written,
        ),
        m.holdings_message(
            m.HoldingsChange(
                new=(m.NewHolding(symbol="AMD", qty=15, stop=130.73),), gone=("TSM",)
            ),
            written,
        ),
        m.holdings_message(m.EmptyReading(), written),
        m.holdings_message(m.EmptyReading(closed=3), written),
        m.price_refused_message(
            m.PriceRefusal(
                symbol="AAPL", refused=80.0, last_accepted=182.1, reason="implausible_move"
            ),
            written,
        ),
        m.mine_refused_message(
            m.MineRefusal(
                refusal=Refusal(symbol="NUKO", value="80", reason="above_maximum"), in_force=8.0
            ),
            written,
        ),
        m.trail_changed_message(
            m.TrailChange(
                symbol="NUKO", old_pct=8.0, new_pct=18.0, old_stop=119.09, new_stop=106.15
            ),
            written,
        ),
        m.earnings_message(
            m.EarningsAhead(symbol="NUKO", report_date=date(2026, 11, 19), time_of_day="post-market"),
            written,
        ),
        m.run_failed_message(
            m.RunFailure(
                process="cycle",
                at=datetime(2026, 10, 26, 16, 45, tzinfo=timezone.utc),
                reason="the broker did not answer",
                holds=f"the stops shown are as of {in_kyiv(LAST_GOOD)}",
            ),
            written,
        ),
        m.run_back_message(
            m.RunReturn(
                process="cycle",
                at=datetime(2026, 10, 26, 19, 45, tzinfo=timezone.utc),
                failing_since=datetime(2026, 10, 26, 16, 45, tzinfo=timezone.utc),
                failed_runs=2,
            ),
            written,
        ),
        m.selection_ready_message(m.SelectionReady(month=date(2026, 11, 7), shown=20), written),
        m.selection_failed_message(
            m.SelectionFailed(
                month=date(2026, 10, 3), reason="1 of 255 healthy companies priced", weekday=0
            ),
            written,
        ),
        m.day_summary_message(
            m.DaySummary(
                day=date(2026, 10, 26),
                cycles_ok=8,
                cycles_scheduled=8,
                watch=("AMD",),
                collection="Collection finished Mon 26 Oct 05:43 Kyiv",
            ),
            written,
        ),
        # Iter 7 t09's holdings variants: last, so the indices above stay what the tests read.
        m.holdings_message(
            m.HoldingsStart(
                held=(
                    m.NewHolding(symbol="AMD", qty=15, stop=130.73),
                    m.NewHolding(symbol="TSM", qty=23, stop=None),
                )
            ),
            written,
        ),
        m.holdings_message(m.ListedAgain(), written),
        # The post-sale watch's two kinds (ADR 0024): last, so the indices above stay.
        m.reentry_message(_signal(), written),
        m.watch_note_message(m.WatchNote(symbol="RUNE", what="waiting", sale_price=225), written),
        m.watch_note_message(
            m.WatchNote(
                symbol="RUNE", what="begun", sale_price=225, avg_cost=205, low=225, level=243
            ),
            written,
        ),
        # Portfolio progress t09: the broker's sales of holdings gone, and a typed price not used.
        m.holdings_message(
            m.HoldingsChange(
                gone=("CEZ", "ILKA", "TSM"),
                sold=(
                    m.GoneSale(symbol="CEZ", net_price=110.68, realized=-10.63),
                    m.GoneSale(symbol="ILKA", net_price=97.0, realized=-7.84, watched=False),
                ),
                unwatched=("TSM",),
            ),
            written,
        ),
        m.sold_refused_message(
            m.SoldRefusal(symbol="CEZ", value="110", why="used", used=110.68), written
        ),
        m.sold_refused_message(
            m.SoldRefusal(symbol="DEF", value="53.10", why="too many", sale=True), written
        ),
    ]


def test_every_kind_renders_and_ends_with_the_promise() -> None:
    messages = _every_kind()
    assert {msg.kind for msg in messages} == set(get_args(m.MessageKind))
    for msg in messages:
        assert msg.text.splitlines()[-1] == promise(NOW, NotifyConfig())


def test_the_stop_shows_the_numbers_positions_shows() -> None:
    # AC-04: verdict, symbol, last and stop first; then the price's time and delay; then the proof.
    view = _view()
    row = positions_tab([view], NOW, calendar_known=True).rows[0]
    last, stop, peak, pct = row[3], row[5], row[6], row[7]
    assert isinstance(last, float) and isinstance(stop, float)
    assert isinstance(peak, float) and isinstance(pct, float)
    text = m.flag_message(m.FlagChange(old="OK", view=view), W).text
    lines = text.splitlines()
    assert lines[0] == f"🔴 STOP TRIGGERED NUKO {two_places(last)} ≤ stop {two_places(stop)}"
    assert lines[1] == "was OK · price at Mon 26 Oct 21:30 Kyiv, 15 minutes delayed"
    assert lines[2] == f"stop {two_places(stop)} = peak {two_places(peak)} × (1 − {percent(pct)})"
    assert "119.09" in lines[0] and "8.00%" in lines[2]


def test_a_price_from_another_day_names_its_day() -> None:
    text = m.flag_message(m.FlagChange(old="OK", view=_view(last_as_of=YESTERDAY)), W).text
    assert "price at Fri 23 Oct 23:15 Kyiv, 15 minutes delayed" in text


_TIME = re.compile(r"(\S+ \d{1,2} \S+ )?\d{2}:\d{2} Kyiv")


def test_every_time_names_its_day_so_a_late_message_is_unambiguous() -> None:
    # AC-03: written on Monday, a message may reach the phone on Tuesday. Every time it gives — the
    # change's, the next try's, the promise — names its day, so none reads as Tuesday's.
    for msg in _every_kind():
        times = list(_TIME.finditer(msg.text))
        assert times, msg.text
        for found in times:
            assert found.group(1), (found.group(), msg.text)
    stop = m.flag_message(m.FlagChange(old="OK", view=_view()), W).text
    assert "price at Mon 26 Oct 21:30 Kyiv" in stop
    assert stop.splitlines()[-1] == "next by Mon 26 Oct 22:30 Kyiv"


def test_a_price_without_its_time_says_so() -> None:
    text = m.flag_message(m.FlagChange(old="OK", view=_view(last_as_of=None)), W).text
    assert "the broker gave no time for this price" in text


def test_watch_and_back_to_ok() -> None:
    watch = m.flag_message(m.FlagChange(old="OK", view=_view("WATCH", dist=0.0185)), W).text
    assert watch.splitlines()[0] == "🟡 NUKO: OK → WATCH"
    assert watch.splitlines()[1:3] == [
        "last 118.20 · price at Mon 26 Oct 21:30 Kyiv, 15 minutes delayed",
        "stop 119.09 · 1.85% above it · peak 129.45",
    ]
    back = m.flag_message(m.FlagChange(old="WATCH", view=_view("OK", dist=0.05)), W).text
    assert back.splitlines()[0] == "🟢 NUKO: WATCH → OK"
    unpriced = m.flag_message(m.FlagChange(old=None, view=_view("NEW", last=None)), W).text
    assert unpriced.splitlines()[:2] == ["🆕 NUKO: none → NEW", "no price yet"]


def test_a_watch_says_what_the_holding_cost_and_what_it_keeps_at_the_stop() -> None:
    # AC-01 amended (owner, 2026-12-12): the cost, the gain or loss now, and at the stop.
    view = _view(
        "WATCH", symbol="AOX", last=109.5, stop=107.61, peak=116.97, dist=0.0176, qty=7,
        avg_cost=114.2,
    )
    text = m.flag_message(m.FlagChange(old="OK", view=view), W).text
    assert text.splitlines()[:5] == [
        "🟡 AOX: OK → WATCH",
        "last 109.50 · price at Mon 26 Oct 21:30 Kyiv, 15 minutes delayed",
        "stop 107.61 · 1.76% above it · peak 116.97",
        "bought at 114.20 · P&L now -32.90 (-4.12%) on 7 shares",
        "at the stop: -46.13 (-5.77%)",
    ]
    gain = _view("OK", last=51.5, stop=50.6, peak=55.0, dist=0.0178, qty=1, avg_cost=45.3)
    back = m.flag_message(m.FlagChange(old="WATCH", view=gain), W).text
    assert "bought at 45.30 · P&L now +6.20 (+13.69%) on 1 share\n" in back
    assert "at the stop: +5.30 (+11.70%)\n" in back


def test_the_gain_is_the_one_positions_shows() -> None:
    # The template's `P&L $` and `P&L %`: (Last - Avg Cost) × Qty and (Last - Avg Cost) / Avg Cost.
    view = _view(avg_cost=101.37)
    row = positions_tab([view], NOW, calendar_known=True).rows[0]
    last, qty, cost = row[3], row[8], row[11]
    assert isinstance(last, float) and isinstance(qty, float | int) and cost == 101.37
    text = m.flag_message(m.FlagChange(old="OK", view=view), W).text
    dollars, share = two_places((last - cost) * qty), percent((last - cost) / cost)
    assert text.splitlines()[3] == f"bought at 101.37 · P&L now +{dollars} (+{share}) on 10 shares"
    assert "at the stop" not in text  # the price is already below it
    assert text.splitlines()[4].startswith("A prompt to look at NUKO")


def test_a_holding_without_its_cost_says_so() -> None:
    for view in (_view(), _view("WATCH", dist=0.0185), _view(avg_cost=0.0)):
        text = m.flag_message(m.FlagChange(old="OK", view=view), W).text
        assert "purchase price not given by the broker" in text
        assert "P&L" not in text and "at the stop" not in text
    unpriced = _view("NEW", last=None, avg_cost=50.0)
    assert "\nbought at 50.00\n" in m.flag_message(m.FlagChange(old=None, view=unpriced), W).text


def test_no_gain_has_no_sign_and_a_part_share_is_counted() -> None:
    even = _view("OK", last=100.0, stop=92.0, dist=0.087, avg_cost=100.0015, qty=2.5)
    text = m.flag_message(m.FlagChange(old="WATCH", view=even), W).text
    assert "P&L now 0.00 (0.00%) on 2.5 shares" in text


def test_dist_is_rounded_as_the_tab_rounds_it() -> None:
    # 217.39 at 8% is a stop of 200.00; 200.07 is 0.00035 above it. The tab's `0.00%` shows 0.04%;
    # the fraction times 100 in binary is 0.034999…, which would have said 0.03%.
    rec = recommend(217.39, 8.0, 200.07, new=False)
    assert (rec.stop, rec.dist, rec.flag) == (200.0, 0.00035, "WATCH")
    view = _view("WATCH", dist=rec.dist, last=200.07, stop=rec.stop, peak=217.39)
    row = positions_tab([view], NOW, calendar_known=True).rows[0]
    assert row[2] == 0.00035  # the cell the tab formats as 0.04%
    text = m.flag_message(m.FlagChange(old="OK", view=view), W).text
    assert "stop 200.00 · 0.04% above it" in text


def test_a_flag_turned_by_the_users_percent_says_so() -> None:
    text = _every_kind()[3].text
    assert "turned by your trailing percent on Mine: 8.00% → 18.00%" in text


def test_holdings_new_gone_and_the_empty_reading() -> None:
    messages = _every_kind()
    assert messages[4].text.splitlines()[:3] == [
        "📋 Holdings changed",
        "new: AMD 15, first stop 130.73",
        "gone: TSM",
    ]
    assert messages[5].text.startswith("⚠️ The broker listed no positions: every position")
    assert "3 open peaks closed for good" in messages[6].text
    fractional = m.holdings_message(
        m.HoldingsChange(new=(m.NewHolding(symbol="X", qty=2.5, stop=None),)), W
    ).text
    assert "new: X 2.5, no price yet" in fractional


@pytest.mark.parametrize(
    ("qty", "shown"),
    [(15, "15"), (2.5, "2.5"), (12345.25, "12345.25"), (1234567.5, "1234567.5"),
     (0.1234567, "0.1234567"), (1e-7, "0.0000001"), (-3, "-3")],
)
def test_a_quantity_reads_as_positions_shows_it(qty: float, shown: str) -> None:
    # Never six significant digits, never an exponent.
    text = m.holdings_message(
        m.HoldingsChange(new=(m.NewHolding(symbol="X", qty=qty, stop=None),)), W
    ).text
    assert f"new: X {shown}, no price yet" in text


def test_the_holdings_when_notifications_start_are_listed_as_they_are_now() -> None:
    text = m.holdings_message(
        m.HoldingsStart(
            held=(
                m.NewHolding(symbol="AMD", qty=15, stop=130.73),
                m.NewHolding(symbol="TSM", qty=23.5, stop=None),
            )
        ),
        W,
    ).text
    assert text.startswith(
        "📋 Notifications start: you hold 2 positions —\nAMD 15, stop now 130.73\n"
        "TSM 23.5, no price yet\n"
    )
    one = m.holdings_message(m.HoldingsStart(held=(m.NewHolding(symbol="AMD", qty=1, stop=None),)), W)
    assert "you hold 1 position —" in one.text


def test_the_reading_that_lists_the_positions_again_says_nothing_closed() -> None:
    text = m.holdings_message(m.ListedAgain(), W).text
    assert text.startswith(
        "✅ The broker lists the positions again: the empty reading before closed nothing (ADR 0023)"
    )


def test_the_summary_names_the_holdings_not_priced_yet_only_when_there_are_some() -> None:
    def summary(unpriced: tuple[str, ...]) -> str:
        return m.day_summary_message(
            m.DaySummary(
                day=date(2026, 10, 26), cycles_ok=8, cycles_scheduled=8, unpriced=unpriced,
                collection="x",
            ),
            W,
        ).text

    assert "not priced yet: TSM\ncollection: x" in summary(("TSM",))
    assert "not priced yet" not in summary(())


def test_a_confirmed_empty_reading_that_closed_no_peak_is_still_told() -> None:
    # The positions kept had only their percents: nothing to close, and they are gone all the same.
    text = m.holdings_message(m.EmptyReading(closed=0), W).text
    assert text.startswith(
        "⚠️ The broker listed no positions a second time: the positions kept are gone, with their "
        "percents; no open peak was left to close (ADR 0023)"
    )
    one = m.holdings_message(m.EmptyReading(closed=1), W).text
    assert "1 open peak closed for good" in one


@pytest.mark.parametrize(
    ("model", "kwargs"),
    [
        (m.HoldingsChange, {}),
        (m.HoldingsStart, {"held": ()}),
        (m.Written, {"now": datetime(2026, 10, 26, 19, 46), "notify": NotifyConfig()}),
        (m.RunFailure, {"process": "cycle", "at": datetime(2026, 10, 26, 16, 45), "reason": "x"}),
        (m.EmptyReading, {"closed": -1}),
        (m.NewHolding, {"symbol": "X", "qty": float("inf"), "stop": None}),
        (m.NewHolding, {"symbol": "X", "qty": float("nan"), "stop": None}),
        (m.PriceRefusal, {"symbol": "X", "refused": 1.0, "last_accepted": None,
                          "reason": "implausible_mov"}),
        (m.RunReturn, {"process": "cycle", "at": NOW, "failing_since": NOW, "failed_runs": 0}),
        (m.SelectionReady, {"month": date(2026, 11, 1), "shown": -1}),
        (m.SelectionFailed, {"month": date(2026, 11, 1), "reason": "x", "weekday": 7}),
    ],
)
def test_what_cannot_be_told_is_not_built(model: type[m.BaseModel], kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(kwargs)


def test_refusals_and_the_users_change() -> None:
    messages = _every_kind()
    price = messages[7].text
    assert "AAPL: the broker's price 80.00 was not taken — a move too large" in price
    assert "last accepted 182.10 · its stop and Flag were not recomputed" in price
    assert "Check the price at the broker." in price
    assert messages[8].text.startswith('⚠️ Mine: NUKO "80" not taken — ')
    assert "the percent in force stays 8.00%" in messages[8].text
    assert messages[9].text.splitlines()[0] == (
        "✏️ NUKO: your trailing percent 8.00% → 18.00% · stop 119.09 → 106.15"
    )
    first = m.price_refused_message(
        m.PriceRefusal(symbol="X", refused=-1.0, last_accepted=None, reason="not_positive"), W
    ).text
    assert "no price accepted before" in first and "was not positive" in first


def test_earnings_ahead_is_expected() -> None:
    text = _every_kind()[10].text
    assert text.splitlines()[:2] == [
        "📅 NUKO reports Thu 19 Nov 2026, after the close",
        "expected, not confirmed by the company",
    ]
    untimed = m.earnings_message(
        m.EarningsAhead(symbol="NUKO", report_date=date(2026, 11, 19), time_of_day=None), W
    ).text
    assert "time not given" in untimed


def test_a_run_failed_and_back() -> None:
    messages = _every_kind()
    # The next try is the timer's next start after the message is written: 21:46 → 22:15 Kyiv.
    assert messages[11].text.splitlines()[:3] == [
        "⚠️ The cycle of Mon 26 Oct 18:45 Kyiv failed: the broker did not answer",
        "the stops shown are as of Mon 26 Oct 17:45 Kyiv",
        "next try Mon 26 Oct 22:15 Kyiv",
    ]
    assert messages[12].text.splitlines()[:2] == [
        "✅ The cycle is back after 2 failed runs since Mon 26 Oct 18:45 Kyiv",
        "this run started Mon 26 Oct 21:45 Kyiv",
    ]
    night = m.run_failed_message(
        m.RunFailure(
            process="collection",
            at=datetime(2026, 10, 26, 2, 30, tzinfo=timezone.utc),
            reason="the SEC's check failed: 503",
        ),
        W,
    ).text
    assert "The nightly collection of Mon 26 Oct 04:30 Kyiv failed: the SEC's check failed: 503" in night
    assert "next try Tue 27 Oct 04:30 Kyiv" in night
    selection = m.run_failed_message(
        m.RunFailure(process="selection", at=NOW, reason="the SEC did not answer"), W
    ).text
    assert "next try Tue 27 Oct 10:00 Kyiv" in selection
    one = m.run_back_message(
        m.RunReturn(process="selection", at=NOW, failing_since=YESTERDAY, failed_runs=1), W
    ).text
    assert "✅ The selection is back after 1 failed run since Fri 23 Oct 23:15 Kyiv" in one


def test_the_selection_finished_failed_or_empty() -> None:
    messages = _every_kind()
    assert messages[13].text.startswith(
        "🗂 The Nov 2026 selection is ready: 20 candidates on the Candidates tab"
    )
    # October's day was Monday 5 Oct with the weekday 0; on Monday 26 Oct its retries are long
    # spent, so the next is November's.
    assert messages[14].text.splitlines()[:2] == [
        "⚠️ The Oct 2026 selection failed: 1 of 255 healthy companies priced",
        "not tried again: its retries are spent; the Nov 2026 selection Mon 2 Nov 10:00 Kyiv",
    ]
    none = m.selection_ready_message(m.SelectionReady(month=date(2026, 11, 1), shown=0), W).text
    assert "no company passed the checks" in none
    one = m.selection_ready_message(m.SelectionReady(month=date(2026, 11, 1), shown=1), W).text
    assert "is ready: 1 candidate on the Candidates tab" in one
    assert "failed" not in one  # the first try
    # AC-08: the success after failed tries says it recovered — in the one message.
    after = m.SelectionReady(month=date(2026, 11, 1), shown=18, failed_tries=2)
    assert m.selection_ready_message(after, W).text.splitlines()[:2] == [
        "🗂 The Nov 2026 selection is ready: 18 candidates on the Candidates tab",
        "after 2 failed tries",
    ]
    once = m.SelectionReady(month=date(2026, 11, 1), shown=18, failed_tries=1)
    assert "after 1 failed try" in m.selection_ready_message(once, W).text


def test_a_percent_cleared_back_to_the_default_is_not_called_the_users() -> None:
    # AC-11 (the review of PR #131): the new percent is the settings', never "your … 8%".
    back = m.TrailChange(
        symbol="NUKO", old_pct=10.0, new_pct=8.0, old_stop=90.0, new_stop=92.0, to_default=True
    )
    text = m.trail_changed_message(back, W).text
    assert text.splitlines()[0] == (
        "✏️ NUKO: trailing percent 10.00% → 8.00% (the default) · stop 90.00 → 92.00"
    )
    assert "your" not in text
    shift = m.TrailShift(old_pct=10.0, new_pct=8.0, to_default=True)
    view = PositionView(
        symbol="NUKO", flag="WATCH", dist=0.01, last=93.0, last_as_of=AS_OF, stop=92.0, peak=100.0,
        pct=8.0, qty=1,
    )  # fmt: skip
    turned = m.flag_message(m.FlagChange(old="OK", view=view, because=shift), W).text
    assert "turned by your trailing percent on Mine, cleared: 10.00% → 8.00% (the default)" in (
        turned
    )


@pytest.mark.parametrize(
    ("now", "retry"),
    [
        # Its day, Saturday 7 Nov, after the run: tried again the next day.
        (datetime(2026, 11, 7, 9, 0, tzinfo=timezone.utc), "tried again Sun 8 Nov 10:00 Kyiv"),
        # The last of its six retries, Friday 13 Nov: the next is December's.
        (
            datetime(2026, 11, 13, 9, 0, tzinfo=timezone.utc),
            "not tried again: its retries are spent; the Dec 2026 selection Sat 5 Dec 10:00 Kyiv",
        ),
    ],
)
def test_a_failed_selection_says_when_it_is_tried_again(now: datetime, retry: str) -> None:
    # AC-14: by the selection's own rule, never a time the caller may leave out.
    written = m.Written(now=now, notify=NotifyConfig())
    text = m.selection_failed_message(
        m.SelectionFailed(month=now.date(), reason="the SEC did not answer", weekday=5), written
    ).text
    assert text.splitlines()[1] == retry


def test_the_day_summary() -> None:
    assert _every_kind()[15].text.splitlines()[:4] == [
        "✅ Mon 26 Oct 2026: 8 of 8 cycles",
        "STOP TRIGGERED: none",
        "WATCH: AMD",
        "collection: Collection finished Mon 26 Oct 05:43 Kyiv",
    ]
    short = m.day_summary_message(
        m.DaySummary(
            day=date(2026, 10, 26), cycles_ok=7, cycles_scheduled=8, stop=("NUKO",), collection="x"
        ),
        W,
    ).text
    assert short.splitlines()[:2] == ["⚠️ Mon 26 Oct 2026: 7 of 8 cycles", "STOP TRIGGERED: NUKO"]
    with pytest.raises(ValidationError):
        m.DaySummary(day=date(2026, 10, 26), cycles_ok=9, cycles_scheduled=8, collection="x")


_TRADE_WORDS = re.compile(
    r"\b(sell|selling|sold|buy|buying|bought|продай|продати|продавай|купи|купити|купуй)\b",
    re.IGNORECASE,
)


# ADR 0024: the post-sale watch's own words, and only these — "if you buy", the column `Sold at`,
# the sale's "no more shares than were sold" — may name a trade; never "buy" on its own.
_WATCH_WORDS = re.compile(r"\bif you buy\b|(?-i:\bSold at\b)|\bwere sold\b", re.IGNORECASE)
# What a holding or a sale cost and fetched, a past fact with its price (owner, 2026-12-12): a Flag
# message's "bought at 114.20" (AC-01 amended), the watch's "bought at 180.46 · sold at 156.74".
_FACT_WORDS: dict[str, re.Pattern[str]] = {
    "FLAG": re.compile(r"(?m)^bought at \d"),
    "REENTRY": re.compile(r"(?m)^bought at \d|· sold at \d"),
    "SOLD_WATCH": re.compile(r"(?m)^bought at \d"),
    # A holding the broker's record shows sold: "CEZ sold at 110.68 a share net of commission".
    "HOLDINGS": re.compile(r"(?m)^\S+ sold at \d"),
}


def test_no_message_tells_the_user_to_trade() -> None:
    # AC-17: no word that trades, no link, no button — a STOP TRIGGERED is a prompt to look.
    for msg in _every_kind():
        facts = _FACT_WORDS.get(msg.kind)
        said = facts.sub("", msg.text) if facts else msg.text
        if msg.kind in ("REENTRY", "SOLD_WATCH", "HOLDINGS", "MINE_REFUSED"):
            said = _WATCH_WORDS.sub("", said)
        assert not _TRADE_WORDS.search(said), msg.text
        assert not re.search(r"https?://|www\.|t\.me/", msg.text), msg.text
    assert "A prompt to look at NUKO at the broker, not an order." in _every_kind()[0].text


_LINKABLE = re.compile(r"://|\w\.\w|(?<!\w)[@/]\w")


def test_outside_text_never_becomes_a_link_a_mention_or_a_command() -> None:
    # sad §8, AC-17: sent without a parse mode, markup is shown as it is; and the chat's own
    # parser, which links a bare address even in plain text, finds nothing to link.
    odd = (
        "<b>*bold*</b> _x_ [a](https://evil.example/x) `code` 503 for url "
        "http://efts.sec.gov/LATEST www.example.org t.me/somebot evil.example @someone /start "
        "me@host.net tg://resolve?domain=x"
    )
    reason = m.run_failed_message(m.RunFailure(process="selection", at=NOW, reason=odd), W).text
    first = reason.splitlines()[0]
    assert "<b>*bold*" in first and "_x_ [a](" in first and "`code`" in first  # never markup
    assert not _LINKABLE.search(first.removeprefix("⚠️ The selection of ")), first
    assert "https:∕∕evil․example/x" in first and "＠someone" in first and "∕start" in first
    # Every caller's text goes through it: a symbol, a typed value, a source's words, a list.
    outside = "evil.example"
    texts = [
        m.flag_message(m.FlagChange(old="OK", view=_view(symbol=outside)), W).text,
        m.holdings_message(
            m.HoldingsChange(new=(m.NewHolding(symbol=outside, qty=1, stop=None),), gone=(outside,)),
            W,
        ).text,
        m.price_refused_message(
            m.PriceRefusal(symbol=outside, refused=1.0, last_accepted=None, reason="not_positive"),
            W,
        ).text,
        m.mine_refused_message(
            m.MineRefusal(
                refusal=Refusal(symbol=outside, value="@x", reason="not_a_number"), in_force=None
            ),
            W,
        ).text,
        m.trail_changed_message(
            m.TrailChange(symbol=outside, old_pct=8, new_pct=9, old_stop=None, new_stop=None), W
        ).text,
        m.earnings_message(
            m.EarningsAhead(symbol=outside, report_date=date(2026, 11, 19), time_of_day=None), W
        ).text,
        m.run_failed_message(
            m.RunFailure(process="cycle", at=NOW, reason="x", holds=outside), W
        ).text,
        m.selection_failed_message(
            m.SelectionFailed(month=date(2026, 11, 1), reason=outside, weekday=5), W
        ).text,
        m.day_summary_message(
            m.DaySummary(
                day=date(2026, 10, 26), cycles_ok=8, cycles_scheduled=8, stop=(outside,),
                collection=outside,
            ),
            W,
        ).text,
    ]
    for text in texts:
        # The agent's own numbers keep their dots; the outside text loses the ones that would link.
        assert outside not in text and "@x" not in text, text
        assert "evil․example" in text or "＠x" in text, text


def test_plain_breaks_only_what_the_chat_would_link() -> None:
    assert m.plain("https://evil.example/x") == "https:∕∕evil․example/x"
    assert m.plain("www.example.org") == "www․example․org"
    assert m.plain("@someone and /start") == "＠someone and ∕start"
    assert m.plain("me@host.net") == "me@host․net"  # no mention: the domain is what is broken
    # What links nothing is left as it is.
    assert m.plain("the SEC's check failed: 503 — try later. Or not, 1/2") == (
        "the SEC's check failed: 503 — try later. Or not, 1/2"
    )


def test_a_lone_surrogate_does_not_stop_the_message() -> None:
    # An OS error decoded with surrogateescape can carry half a pair; the failure is still told.
    assert m.length("\udcff") == 1
    text = m.run_failed_message(
        m.RunFailure(process="cycle", at=NOW, reason="read /data/\udcff.db failed"), W
    ).text
    assert "\ufffd" in text and "\udcff" not in text
    text.encode("utf-8")  # storable: SQLite takes UTF-8


def test_the_mark_comes_first() -> None:
    dev = m.Written(now=NOW, notify=NotifyConfig(mark="DEV"))
    for msg in _every_kind(dev):
        assert msg.text.startswith("DEV "), msg.text


def test_long_lists_are_counted_not_named() -> None:
    symbols = tuple(f"S{i:04d}" for i in range(1000))
    text = m.day_summary_message(
        m.DaySummary(
            day=date(2026, 10, 26), cycles_ok=8, cycles_scheduled=8, watch=symbols, collection="x"
        ),
        W,
    ).text
    assert f"and {1000 - m.MAX_NAMED} more" in text
    assert m.length(text) <= m.MAX_LENGTH
    many = m.holdings_message(
        m.HoldingsChange(
            new=tuple(m.NewHolding(symbol=s, qty=1, stop=1.0) for s in symbols), gone=symbols
        ),
        W,
    ).text
    assert f"new: {1000 - m.MAX_NAMED} more" in many and m.length(many) <= m.MAX_LENGTH
    start = m.holdings_message(
        m.HoldingsStart(held=tuple(m.NewHolding(symbol=s, qty=1, stop=1.0) for s in symbols)), W
    ).text
    assert "you hold 1000 positions —" in start
    assert f"and {1000 - m.MAX_NAMED} more" in start and m.length(start) <= m.MAX_LENGTH
    back = m.run_back_message(
        m.RunReturn(process="cycle", at=NOW, failing_since=YESTERDAY, failed_runs=100), W
    ).text
    assert "back after 100 failed runs since Fri 23 Oct 23:15 Kyiv" in back


def test_the_limit_is_counted_in_utf16_units_as_the_chat_counts_it() -> None:
    # An emoji counts as two (sad §8): 4,000 characters, 100 of them emoji, is 4,100 units.
    reason = "🔴" * 100 + "x" * 3900
    assert len(reason) == 4000 and m.length(reason) == 4100
    text = m.run_failed_message(m.RunFailure(process="cycle", at=NOW, reason=reason), W).text
    assert m.length(text) <= m.MAX_LENGTH
    assert text.splitlines()[-1] == promise(NOW, NotifyConfig())
    assert text.splitlines()[-2].endswith("…")
    emoji_end = m.run_failed_message(
        m.RunFailure(process="cycle", at=NOW, reason="x" * 4000 + "🔴" * 50), W
    ).text
    assert m.length(emoji_end) <= m.MAX_LENGTH
    with pytest.raises(ValidationError):
        m.Message(kind="FLAG", text="🔴" * 2049)
    assert m.Message(kind="FLAG", text="🔴" * 2048).text


def test_the_catalogue_never_loads_the_position_state() -> None:
    # PRD N7: the collection and the selection import this module and never the cycle's store; the
    # check is on what a fresh interpreter loads, so an import through another module counts too.
    probe = (
        "import sys, trading_agent.notify.messages; "
        "print(sorted(m for m in ('trading_agent.state.store', 'trading_agent.publish', 'sqlite3') "
        "if m in sys.modules))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert loaded == "[]"



# ------------------------------------------------------------- the post-sale watch (ADR 0024)
def _signal(**change: object) -> m.ReentrySignal:
    base: dict[str, object] = {
        "symbol": "RUNE",
        "low": 210.0,
        "level": 226.8,
        "price": 227.1,
        "price_at": datetime(2026, 11, 20, 15, 29, tzinfo=timezone.utc),
        "profit": 20.0,
        "sale_price": 225.0,
        "avg_cost": 205.0,
        "kind": "CAPPED",
        "pct": 8.0,
        "stop": 208.656,
        "risk": 18.144,
        "own": 0.0,
    }
    return m.ReentrySignal(**{**base, **change})  # type: ignore[arg-type]


def _text(msg: m.Message) -> list[str]:
    return msg.text.splitlines()[:-1]  # the promise aside


def test_a_signal_gives_the_level_the_percent_and_the_conditions_never_an_order() -> None:
    written = m.Written(now=NOW, notify=NotifyConfig())
    lines = _text(m.reentry_message(_signal(), written))
    assert lines[0] == "📈 RUNE up from its low 210.00 to 227.10: re-entry level 226.80 reached"
    assert lines[1].startswith("price at Fri 20 Nov 17:29 Kyiv")
    assert lines[2] == "bought at 205.00 · sold at 225.00 · the sale: +20.00 a share (+9.76%)"
    assert lines[3] == "since the sale: +2.10 a share (+0.93%)"
    assert lines[4] == (
        "If you buy near 226.80: Trail % 8.00 on Mine puts the stop at 208.66, risking 18.14 a "
        "share of the 20.00 the sale earned."
    )
    assert "a gap past the stop can take more. A suggestion, not an order." in lines[5]
    text = " ".join(lines).lower()
    # AC-11: never "buy" on its own, never a number of shares, never "no risk".
    assert "buy now" not in text and "shares to buy" not in text and "no risk" not in text
    assert "if you buy" in text


def test_a_signal_with_too_little_profit_or_none_shows_the_own_money() -> None:
    written = m.Written(now=NOW, notify=NotifyConfig())
    small = _text(
        m.reentry_message(
            _signal(kind="TOO_SMALL", profit=5.0, avg_cost=220.0, own=13.144), written
        )
    )
    assert small[2] == "bought at 220.00 · sold at 225.00 · the sale: +5.00 a share (+2.27%)"
    assert "too little for a protective stop" in small[4]
    assert "5.00 earned and 13.14 your own money" in small[4]
    none = _text(
        m.reentry_message(
            _signal(kind="NO_PROFIT", profit=-23.72, own=17.71, risk=17.71, sale_price=156.74,
                    avg_cost=180.46, price=178.82),
            written,
        )
    )
    # A sale at a loss is signed as one; the price above the sale's, as a gain.
    assert none[2] == "bought at 180.46 · sold at 156.74 · the sale: -23.72 a share (-13.14%)"
    assert none[3] == "since the sale: +22.08 a share (+14.09%)"
    assert "earned nothing to risk" in none[4] and "17.71 a share of your own money" in none[4]
    lower = _text(m.reentry_message(_signal(before_watch=True, price=224.0), written))
    assert lower[3] == "since the sale: -1.00 a share (-0.44%)"


def test_a_level_passed_before_the_watch_began_says_so() -> None:
    written = m.Written(now=NOW, notify=NotifyConfig())
    first = _text(m.reentry_message(_signal(before_watch=True, price=230.0), written))[0]
    assert first == "📈 RUNE is already above its re-entry level 226.80: 230.00"


@pytest.mark.parametrize(
    ("note", "first", "second"),
    [
        (
            m.WatchNote(symbol="RUNE", what="waiting", sale_price=225),
            "👁 RUNE: Sold at 225.00 waits — the account still holds RUNE",
            "The watch begins once the account no longer holds it.",
        ),
        (
            m.WatchNote(symbol="RUNE", what="split", ratio=2.0),
            "⚠️ RUNE: a 2-for-1 split found in the broker's history",
            "the sale price, cost and low are divided by 2; Mine stays as you typed it",
        ),
        (
            m.WatchNote(symbol="RUNE", what="split", ratio=0.1),
            "⚠️ RUNE: a 1-for-10 split found in the broker's history",
            "the sale price, cost and low are divided by 0.1; Mine stays as you typed it",
        ),
        (
            m.WatchNote(
                symbol="RUNE",
                what="unpriced",
                since=datetime(2026, 11, 13, 14, 45, tzinfo=timezone.utc),
            ),
            "⚠️ RUNE: no price since Fri 13 Nov 16:45 Kyiv",
            "It may have changed its symbol or stopped trading. Type no in its Sold at on Mine to "
            "stop watching.",
        ),
    ],
)
def test_a_watch_note_says_what_happened(note: m.WatchNote, first: str, second: str) -> None:
    msg = m.watch_note_message(note, m.Written(now=NOW, notify=NotifyConfig()))
    assert msg.kind == "SOLD_WATCH" and _text(msg) == [first, second]


def test_a_refused_sale_price_is_a_mine_refusal() -> None:
    refusal = m.SoldRefusal(
        symbol="RUNE", column="Sold at", value="22.5", why="too far from the last price"
    )
    msg = m.sold_refused_message(refusal, m.Written(now=NOW, notify=NotifyConfig()))
    assert msg.kind == "MINE_REFUSED"
    assert _text(msg) == [
        # A typed value goes through plain(): its point is a look-alike, never a link (AC-17).
        f'⚠️ Mine: RUNE Sold at "{m.plain("22.5")}" not taken — too far from the last price',
        "no watch begins or changes",
    ]


def test_a_price_typed_beside_the_brokers_sale_is_told_not_used() -> None:
    # Portfolio progress AC-07: both values, once; the watch follows the broker's.
    refusal = m.SoldRefusal(
        symbol="CEZ", value="110", why="the broker's own sale price is used", used=110.678
    )
    msg = m.sold_refused_message(refusal, m.Written(now=NOW, notify=NotifyConfig()))
    assert msg.kind == "MINE_REFUSED"
    assert _text(msg) == [
        f'⚠️ Mine: CEZ Sold at "{m.plain("110")}" not used — the broker\'s own sale price 110.68 is',
        "the watch follows the broker's sale",
    ]


def test_a_brokers_sale_not_watched_for_the_cap_names_nothing_typed() -> None:
    refusal = m.SoldRefusal(
        symbol="DEF", value="53.10", why="the most stocks watched at once are watched already",
        sale=True,
    )  # fmt: skip
    assert _text(m.sold_refused_message(refusal, m.Written(now=NOW, notify=NotifyConfig()))) == [
        "⚠️ DEF: not watched after the sale at 53.10 — the most stocks watched at once are "
        "watched already",
        "no in the Sold at of a stock watched on Mine ends its watch and makes room",
    ]


def test_a_holding_gone_whose_sale_the_plan_did_not_watch_says_nothing_of_a_watch() -> None:
    change = m.HoldingsChange(
        gone=("DEF",), sold=(m.GoneSale(symbol="DEF", net_price=53.1, realized=2.0, watched=None),)
    )
    lines = _text(m.holdings_message(change, m.Written(now=NOW, notify=NotifyConfig())))
    assert lines[-1].startswith("DEF sold at 53.10") and not any("watched" in x for x in lines)


def test_a_watch_begun_says_what_the_sale_made() -> None:
    # Owner, 2026-12-12: the cost typed on Mine, and the sale's result a share.
    note = m.WatchNote(
        symbol="RUNE", what="begun", sale_price=156.74, avg_cost=180.46, low=156.74, level=169.28
    )
    assert _text(m.watch_note_message(note, W)) == [
        "👁 RUNE: watched after the sale at 156.74",
        "bought at 180.46 · the sale: -23.72 a share (-13.14%)",
        "low so far 156.74 · re-entry at 169.28 · priced from the next cycle",
    ]


def test_a_holding_gone_with_no_sale_found_is_told_how_to_watch_it() -> None:
    written = m.Written(now=NOW, notify=NotifyConfig())
    msg = m.holdings_message(m.HoldingsChange(gone=("RUNE", "WEBO"), unwatched=("RUNE",)), written)
    assert _text(msg)[-1] == (
        "No sale of RUNE found in the broker's record yet: to watch it after the sale, type its "
        "sale price in Sold at on Mine."
    )
    quiet = m.holdings_message(m.HoldingsChange(gone=("RUNE",)), written)
    assert "No sale" not in quiet.text


def test_a_holding_gone_with_its_sale_says_the_brokers_figures_and_the_watch() -> None:
    # Portfolio progress AC-18: the broker's price net of commission and realized profit, and how
    # the watch is stopped — or that a `no` stands.
    written = m.Written(now=NOW, notify=NotifyConfig())
    change = m.HoldingsChange(
        gone=("CEZ", "ILKA"),
        sold=(
            m.GoneSale(symbol="CEZ", net_price=110.678, realized=-10.631807),
            m.GoneSale(symbol="ILKA", net_price=96.998, realized=7.5, watched=False),
        ),
    )
    assert _text(m.holdings_message(change, written)) == [
        "📋 Holdings changed",
        "gone: CEZ, ILKA",
        "CEZ sold at 110.68 a share net of commission · realized -10.63 $, the broker's",
        "CEZ watched after the sale from the next cycle; no in its Sold at on Mine stops it",
        "ILKA sold at 97.00 a share net of commission · realized +7.50 $, the broker's",
        "ILKA not watched: no stands in its Sold at on Mine",
    ]


def test_the_day_summary_lists_the_watched_stocks() -> None:
    summary = m.DaySummary(
        day=date(2026, 11, 20),
        cycles_ok=8,
        cycles_scheduled=8,
        collection="Collection finished Fri 20 Nov 05:43 Kyiv",
        watched=(
            m.WatchedStock(symbol="NUKO", level=151.2, to_level=-0.01),
            m.WatchedStock(symbol="RUNE", level=226.8, to_level=0.039),
            m.WatchedStock(symbol="AMD", level=162.0, to_level=None),
        ),
    )
    lines = _text(m.day_summary_message(summary, m.Written(now=NOW, notify=NotifyConfig())))
    assert "watched after a sale: NUKO reached 151.20, RUNE 3.90% to 226.80, AMD not priced yet" in lines



def test_the_day_summary_names_the_candidates_reported_in_one_line() -> None:
    # candidates-additions AC-10: one line, each once with its count in AC-06's words, "not a
    # recommendation" once at its end; no message of its own.
    summary = m.DaySummary(
        day=date(2026, 11, 20),
        cycles_ok=8,
        cycles_scheduled=8,
        collection="Collection finished Fri 20 Nov 05:43 Kyiv",
        reported=("ACME 2 of 3 improved", "XYZ 0 of 3 improved (estimate came)"),
    )
    lines = _text(m.day_summary_message(summary, m.Written(now=NOW, notify=NotifyConfig())))
    assert (
        "Candidates reported: ACME 2 of 3 improved · XYZ 0 of 3 improved (estimate came) · "
        "not a recommendation"
    ) in lines
    quiet = summary.model_copy(update={"reported": ()})
    assert "Candidates reported" not in _text(
        m.day_summary_message(quiet, m.Written(now=NOW, notify=NotifyConfig()))
    )


def test_a_signal_and_a_watch_begun_refuse_numbers_that_disagree() -> None:
    # One profit: the sale's line and "the profit the sale earned" never show two numbers.
    with pytest.raises(ValidationError, match="the sale price less the cost"):
        _signal(profit=5.0)
    # A watch begun always says what the sale made.
    with pytest.raises(ValidationError, match="its sale price and its cost"):
        m.WatchNote(symbol="RUNE", what="begun", sale_price=225, low=225, level=243)



# --- market-or-stock t04: the market reading, the stop messages' second line ---------------------

_LINE = "Today: NUKO -5.5% · S&P 500 -2.9% → with the market (1.9× its fall)"


def test_a_stop_message_carries_the_market_reading_second() -> None:
    # AC-08: under the headline, so a phone's lock screen shows it.
    text = m.flag_message(m.FlagChange(old="WATCH", view=_view(), market_line=_LINE), W).text
    lines = text.splitlines()
    assert lines[0].startswith("🔴 STOP TRIGGERED NUKO")
    assert lines[1] == _LINE
    assert lines[2].startswith("was WATCH")
    # The prompt to look stays the last word of the stop itself (AC-06).
    assert "A prompt to look at NUKO at the broker, not an order." in text


def test_a_watch_message_carries_the_market_reading_second() -> None:
    view = _view("WATCH", dist=0.0185)
    text = m.flag_message(m.FlagChange(old="OK", view=view, market_line=_LINE), W).text
    assert text.splitlines()[:2] == ["🟡 NUKO: OK → WATCH", _LINE]


def test_an_ok_message_never_carries_a_reading() -> None:
    # AC-08: only WATCH and STOP TRIGGERED.
    view = _view("OK", dist=0.05)
    text = m.flag_message(m.FlagChange(old="WATCH", view=view, market_line=_LINE), W).text
    assert _LINE not in text


def test_a_stop_message_without_a_reading_says_nothing_of_it() -> None:
    # AC-09: the message goes without the line, and nothing in it says the line is missing.
    with_line = m.flag_message(m.FlagChange(old="WATCH", view=_view(), market_line=_LINE), W)
    without = m.flag_message(m.FlagChange(old="WATCH", view=_view()), W)
    assert without.text == with_line.text.replace(_LINE + "\n", "")
    assert "Today:" not in without.text
