"""A verdict on each full sale (portfolio progress t14; PRD AC-14, AC-15). Synthetic values."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from trading_agent.notify.holidays import is_trading_day
from trading_agent.progress.sales import Sale
from trading_agent.progress.verdicts import ReBuy, Verdict, judge
from trading_agent.reentry import split_ratio

SOLD_ON = date(2026, 12, 3)  # a Thursday
SALE = Sale(
    symbol="RUNE",
    sold_on=SOLD_ON,
    source="BROKER",
    kind="FULL",
    quantity=2.0,
    net_price=205.0,
    commission=1.0,
    realized=-11.86,
)


def sessions_after(start: date, closes: list[float | None]) -> list[tuple[date, float | None]]:
    """The exchange's sessions after ``start`` — Christmas and New Year's Day not among them —
    one per close given."""
    out: list[tuple[date, float | None]] = []
    day = start
    for close in closes:
        day += timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
        out.append((day, close))
    return out


def test_the_verdict_is_fixed_at_the_close_of_the_20th_session_after_the_sale() -> None:
    # The sale's own day and the one before are not counted.
    before = [(date(2026, 12, 2), 230.0), (SOLD_ON, 206.0)]
    after = sessions_after(SOLD_ON, [200.0] * 19 + [195.0, 260.0])
    verdict = judge(SALE, before + after, sessions=20)
    assert verdict is not None
    assert verdict.model_dump() == {
        "fixed": True,
        "price": 195.0,
        "on": after[19][0],
        "compared_with": "CLOSE",
        "sessions": 20,
        "value": pytest.approx(20.0),  # (205 - 195) x 2: the sale saved 20 $
    }


def test_until_then_it_is_pending_with_the_figure_at_the_last_close() -> None:
    after = sessions_after(SOLD_ON, [200.0, 210.0, 212.5])
    verdict = judge(SALE, after, sessions=20)
    assert verdict is not None
    assert (verdict.fixed, verdict.price, verdict.on, verdict.sessions) == (
        False,
        212.5,
        after[-1][0],
        3,
    )
    assert verdict.value == pytest.approx(-15.0)  # so far it cost 15 $


def test_no_close_after_the_sale_yet() -> None:
    assert judge(SALE, [(SOLD_ON, 206.0)], sessions=20) == Verdict(fixed=False)
    # A history with no split-restated closes at all: pending, never fixed at nothing.
    gaps = sessions_after(SOLD_ON, [None] * 25)
    assert judge(SALE, gaps, sessions=20) == Verdict(fixed=False, sessions=20)


def test_a_session_without_a_close_counts_and_the_last_known_close_is_shown() -> None:
    after = sessions_after(SOLD_ON, [200.0, None])
    verdict = judge(SALE, after, sessions=20)
    assert verdict is not None
    assert (verdict.price, verdict.on, verdict.sessions) == (200.0, after[0][0], 2)


def test_a_buy_back_the_same_day_is_judged_at_once_against_the_rebuy_price() -> None:
    back = SALE.model_copy(update={"kind": "BOUGHT_BACK", "rebuy_price": 207.0})
    verdict = judge(back, [], sessions=20)
    assert verdict is not None
    assert verdict.model_dump() == {
        "fixed": True,
        "price": 207.0,
        "on": SOLD_ON,
        "compared_with": "REBUY",
        "sessions": 0,
        "value": pytest.approx(-4.0),  # bought back dearer: the sale cost 4 $
    }


def test_a_buy_back_within_the_sessions_fixes_it_against_the_rebuy_price() -> None:
    after = sessions_after(SOLD_ON, [200.0] * 25)
    rebuy = ReBuy(on=after[4][0], price=199.0)
    verdict = judge(SALE, after, sessions=20, rebuy=rebuy)
    assert verdict is not None
    assert verdict.model_dump() == {
        "fixed": True,
        "price": 199.0,
        "on": after[4][0],
        "compared_with": "REBUY",
        "sessions": 5,
        "value": pytest.approx(12.0),
    }


def test_a_buy_back_on_the_20th_session_counts_but_not_after_it() -> None:
    after = sessions_after(SOLD_ON, [200.0] * 19 + [195.0, 190.0])
    on_the_day = judge(SALE, after, sessions=20, rebuy=ReBuy(on=after[19][0], price=201.0))
    assert on_the_day is not None and on_the_day.compared_with == "REBUY"
    later = judge(SALE, after, sessions=20, rebuy=ReBuy(on=after[20][0], price=201.0))
    assert later is not None and (later.compared_with, later.price) == ("CLOSE", 195.0)


def test_a_buy_back_before_a_close_is_known_still_fixes_it() -> None:
    # Bought back the next session, before the history has its bar.
    rebuy = ReBuy(on=date(2026, 12, 4), price=203.0)
    verdict = judge(SALE, [(SOLD_ON, 206.0)], sessions=20, rebuy=rebuy)
    assert verdict is not None
    assert (verdict.fixed, verdict.compared_with, verdict.sessions) == (True, "REBUY", 1)


def test_a_split_before_the_20th_close_is_allowed_for() -> None:
    # A 2-for-1 split after the sale: the history restates every close, the sale's day's too.
    restated_on_sale_day = 103.0
    traded = SALE.net_price + SALE.commission / SALE.quantity
    ratio = split_ratio(traded, restated_on_sale_day, 10.0)
    assert ratio == 2.0
    after = sessions_after(SOLD_ON, [100.0] * 19 + [97.5])
    verdict = judge(SALE, [(SOLD_ON, restated_on_sale_day), *after], sessions=20, split_ratio=ratio)
    assert verdict is not None
    assert (verdict.fixed, verdict.price) == (True, 195.0)  # on the sale's basis, not a crash
    assert verdict.value == pytest.approx(20.0)


def test_a_part_sold_gets_no_verdict() -> None:
    part = SALE.model_copy(update={"kind": "PART"})
    assert judge(part, sessions_after(SOLD_ON, [200.0] * 25), sessions=20) is None


def test_a_typed_sale_is_judged_like_any_full_sale() -> None:
    typed = SALE.model_copy(update={"source": "TYPED", "commission": 0.0})
    verdict = judge(typed, sessions_after(SOLD_ON, [210.0] * 20), sessions=20)
    assert verdict is not None and verdict.fixed and verdict.value == pytest.approx(-10.0)


# --------------------------------------------------------------------------- the review of t14
def test_a_rebuy_after_a_split_is_put_on_the_sales_basis() -> None:
    # Sold at 205, a 2-for-1 split, bought back at 100 as traded: 200 on the sale's basis.
    after = sessions_after(SOLD_ON, [102.0] * 5)
    verdict = judge(
        SALE, after, sessions=20, split_ratio=2.0, rebuy=ReBuy(on=after[4][0], price=100.0)
    )
    assert verdict is not None
    assert (verdict.price, verdict.value) == (200.0, pytest.approx(10.0))


def test_no_close_on_the_20th_session_fixes_it_at_the_next_close_known() -> None:
    after = sessions_after(SOLD_ON, [200.0] * 19 + [None, 190.0])
    verdict = judge(SALE, after, sessions=20)
    assert verdict is not None
    assert (verdict.fixed, verdict.price, verdict.on) == (True, 190.0, after[20][0])


def test_a_rebuy_after_the_verdicts_session_is_none_whatever_the_history_holds() -> None:
    # Only ten sessions of history after the sale, and a re-buy thirty sessions after it.
    after = sessions_after(SOLD_ON, [200.0] * 30)
    late = ReBuy(on=after[29][0], price=150.0)
    verdict = judge(SALE, after[:10], sessions=20, rebuy=late)
    assert verdict is not None
    assert (verdict.fixed, verdict.compared_with, verdict.price) == (False, "CLOSE", 200.0)


@pytest.mark.parametrize("sessions", [0, -1])
def test_a_verdict_is_due_after_one_session_or_more(sessions: int) -> None:
    with pytest.raises(ValueError, match="one session or more"):
        judge(SALE, sessions_after(SOLD_ON, [200.0] * 3), sessions=sessions)


def test_a_bought_back_sale_without_its_price_is_refused_plainly() -> None:
    back = SALE.model_copy(update={"kind": "BOUGHT_BACK"})
    with pytest.raises(ValueError, match="without its price"):
        judge(back, [], sessions=20)


def test_a_same_day_rebuy_the_readings_saw_fixes_it_at_once() -> None:
    # Before the fills are read (t05) a re-buy the same day is seen only by a later reading.
    verdict = judge(SALE, [], sessions=20, rebuy=ReBuy(on=SOLD_ON, price=204.0))
    assert verdict is not None
    assert (verdict.fixed, verdict.compared_with, verdict.sessions) == (True, "REBUY", 0)
