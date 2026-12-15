"""Signals and their outcomes (Iter 4 t18; sad.md §6 *One purchase*, §8; data-model.md R-1, R-2).

The calendar is an index fund's history for October to December 2025, weekdays without
Thanksgiving and Christmas. The story is sad.md §6's: directors of one company buy on Tuesday
4 November at 10.00, their filings are accepted on Wednesday evening, so the entry is Thursday's
open; 30 calendar days later is Saturday 6 December, so the exit is Friday's close. Synthetic
identifiers only (data-model.md § Test fixtures).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from trading_agent.scoring.labels import Label
from trading_agent.scoring.method import LARGE_INDEX, NEW_YORK, SMALL_INDEX
from trading_agent.scoring.sessions import SessionCalendar
from trading_agent.scoring.signals import (
    Candidate,
    benchmark,
    day_range,
    decide,
    first_price,
    form_signals,
    signal_size_class,
)
from trading_agent.state.disclosure_store import (
    DailyBar,
    DisclosureStore,
    Filing,
    Insider,
    Issuer,
    Purchase,
    PurchaseExclusion,
    PurchaseKey,
    SharesOutstanding,
    Signal,
    SignalScore,
)
from trading_agent.state.migrations import apply_disclosures_migrations

ACME = "0000000001"
OTHER = "0000000002"
FETCHED = datetime(2025, 12, 8, 6, 0, tzinfo=timezone.utc)
HOLIDAYS = frozenset({date(2025, 11, 27), date(2025, 12, 25)})
SESSIONS = [
    date(2025, 10, 1) + timedelta(days=n)
    for n in range(92)
    if (date(2025, 10, 1) + timedelta(days=n)).weekday() < 5
    and date(2025, 10, 1) + timedelta(days=n) not in HOLIDAYS
]
BOUGHT = date(2025, 11, 4)  # Tuesday
ENTRY = date(2025, 11, 6)  # Thursday
EXIT = date(2025, 12, 5)  # Friday: day 30 is Saturday 6 December


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NEW_YORK)


def accession(n: int) -> str:
    return f"0000000001-25-{n:06d}"


def issuer(cik: str = ACME, **overrides: Any) -> Issuer:
    row: dict[str, Any] = {
        "cik": cik,
        "name": "Test Co",
        "ticker": "TSTC",
        "exchange": "Nasdaq",
        "map_date": date(2025, 12, 1),
    }
    return Issuer(**(row | overrides))


def filing(n: int = 1, cik: str = ACME, **overrides: Any) -> Filing:
    row: dict[str, Any] = {
        "accession": accession(n),
        "issuer_cik": cik,
        "form_type": "4",
        "filed_date": date(2025, 11, 5),
        "accepted_at": at(date(2025, 11, 5), 21, 30),
    }
    return Filing(**(row | overrides))


def purchase(n: int = 1, **overrides: Any) -> Purchase:
    row: dict[str, Any] = {
        "accession": accession(n),
        "line_no": 1,
        "owner_cik": f"{100 + n:010d}",
        "role": "DIRECTOR",
        "transaction_date": BOUGHT,
        "shares": 1000.0,
        "price": 10.0,
        "ticker_as_filed": "TSTC",
        "footnotes": None,
        "held_in_paper": False,
    }
    return Purchase(**(row | overrides))


def candidate(
    n: int = 1,
    label: Label = "OPPORTUNISTIC",
    cik: str = ACME,
    accepted_at: datetime | None = None,
    company: Issuer | None = None,
) -> Candidate:
    accepted = at(date(2025, 11, 5), 21, 30) if accepted_at is None else accepted_at
    return Candidate(
        purchase=purchase(n),
        filing=filing(n, cik, accepted_at=accepted),
        issuer=company or issuer(cik),
        label=label,
    )


def bar(session: date, instrument: str = ACME, **overrides: Any) -> DailyBar:
    row: dict[str, Any] = {
        "instrument": instrument,
        "session": session,
        "raw_open": 10.2,
        "raw_high": 10.5,
        "raw_low": 9.8,
        "raw_close": 10.1,
        "adj_open": 10.2,
        "adj_close": 10.1,
        # Prices as traded come only from the free source; the store refuses them from the broker
        # (data-model.md R-2, t13).
        "source": "TIINGO",
        "fetched_at": FETCHED,
    }
    return DailyBar(**(row | overrides))


def signal(**overrides: Any) -> Signal:
    row: dict[str, Any] = {
        "issuer_cik": ACME,
        "label": "OPPORTUNISTIC",
        "entry_session": ENTRY,
        "living": True,
        "purchases": (PurchaseKey(accession=accession(1), line_no=1),),
    }
    return Signal(**(row | overrides))


@pytest.fixture
def calendar() -> SessionCalendar:
    return SessionCalendar(SESSIONS)


def test_the_calendar_is_the_story_s() -> None:
    assert SESSIONS[0] == date(2025, 10, 1) and SESSIONS[-1] == date(2025, 12, 31)
    assert date(2025, 11, 27) not in SESSIONS and date(2025, 11, 8) not in SESSIONS


# ------------------------------------------------------------------- grouping into signals
def test_five_directors_buying_on_one_day_make_one_signal(calendar: SessionCalendar) -> None:
    # Five filings, accepted from 16:05 to 21:30 on Wednesday: all public before Thursday's open.
    moments = [at(date(2025, 11, 5), 16, 5 + 10 * n) for n in range(4)]
    candidates = [candidate(n + 1, accepted_at=m) for n, m in enumerate(moments)]
    candidates.append(candidate(5))

    grouping = form_signals(candidates, calendar)

    assert len(grouping.signals) == 1
    (one,) = grouping.signals
    assert (one.issuer_cik, one.entry_session, one.label, one.living) == (
        ACME,
        ENTRY,
        "OPPORTUNISTIC",
        True,
    )
    keys = tuple(PurchaseKey(accession=accession(n), line_no=1) for n in range(1, 6))
    assert one.purchases == keys
    assert grouping.unclassified == grouping.waiting == ()


def test_a_filing_public_after_the_open_enters_a_session_later(calendar: SessionCalendar) -> None:
    late = candidate(2, accepted_at=at(ENTRY, 9, 31))
    grouping = form_signals([candidate(1), late], calendar)
    assert [s.entry_session for s in grouping.signals] == [ENTRY, date(2025, 11, 7)]


def test_each_label_and_each_company_is_a_signal_of_its_own(calendar: SessionCalendar) -> None:
    candidates = [
        candidate(1, cik=OTHER),
        candidate(2, label="ROUTINE"),
        candidate(3),
        candidate(4, label="ROUTINE"),
    ]
    grouping = form_signals(candidates, calendar)
    # In order of entry session, company and label.
    assert [(s.issuer_cik, s.label, len(s.purchases)) for s in grouping.signals] == [
        (ACME, "OPPORTUNISTIC", 1),
        (ACME, "ROUTINE", 2),
        (OTHER, "OPPORTUNISTIC", 1),
    ]


def test_an_unclassified_purchase_is_counted_and_never_priced(calendar: SessionCalendar) -> None:
    grouping = form_signals([candidate(1, label="UNCLASSIFIED"), candidate(2)], calendar)
    assert grouping.unclassified == (PurchaseKey(accession=accession(1), line_no=1),)
    assert [s.purchases for s in grouping.signals] == [
        (PurchaseKey(accession=accession(2), line_no=1),)
    ]


def test_without_an_entry_session_a_purchase_waits(calendar: SessionCalendar) -> None:
    # History from the quarterly sets has no acceptance time until it is fetched per filing.
    unaccepted = Candidate(
        purchase=purchase(1), filing=filing(1, accepted_at=None), issuer=issuer(), label="ROUTINE"
    )
    # Accepted on the calendar's last evening: the next session is past its end.
    beyond = candidate(2, accepted_at=at(date(2025, 12, 31), 20))
    grouping = form_signals([unaccepted, beyond], calendar)
    assert grouping.signals == ()
    assert grouping.waiting == tuple(PurchaseKey(accession=accession(n), line_no=1) for n in (1, 2))


def test_a_vanished_company_forms_a_signal_marked_so(calendar: SessionCalendar) -> None:
    gone = issuer(ticker=None, exchange=None)
    (one,) = form_signals([candidate(1, company=gone)], calendar).signals
    assert one.living is False


def test_one_company_given_as_living_and_vanished_is_refused(calendar: SessionCalendar) -> None:
    gone = issuer(ticker=None, exchange=None)
    with pytest.raises(ValueError, match="both living and vanished"):
        form_signals([candidate(1), candidate(2, company=gone)], calendar)


def test_a_candidate_given_twice_counts_once(calendar: SessionCalendar) -> None:
    # The purchases still waiting from the last collection, added to today's again.
    (one,) = form_signals([candidate(1), candidate(2), candidate(1)], calendar).signals
    assert len(one.purchases) == 2


def test_one_purchase_given_two_ways_is_refused(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="given two ways"):
        form_signals([candidate(1), candidate(1, label="ROUTINE")], calendar)


def test_a_candidate_whose_parts_do_not_belong_together_is_refused() -> None:
    with pytest.raises(ValueError, match="do not belong together"):
        Candidate(purchase=purchase(1), filing=filing(2), issuer=issuer(), label="ROUTINE")
    with pytest.raises(ValueError, match="do not belong together"):
        Candidate(purchase=purchase(1), filing=filing(1), issuer=issuer(OTHER), label="ROUTINE")


# ---------------------------------------------------------------------- the day's range
@pytest.mark.parametrize(
    ("price", "expected"),
    [
        pytest.param(10.0, "INSIDE", id="inside"),
        pytest.param(9.8, "INSIDE", id="at the low"),
        pytest.param(10.5, "INSIDE", id="at the high"),
        pytest.param(9.79, "OUTSIDE", id="below"),
        pytest.param(12.0, "OUTSIDE", id="above: an offering's price, say"),
    ],
)
def test_the_price_against_its_day_s_range_as_traded(
    calendar: SessionCalendar, price: float, expected: str
) -> None:
    assert day_range(ACME, purchase(price=price), [bar(BOUGHT)], calendar) == expected


def test_the_range_is_the_one_as_traded_not_adjusted(calendar: SessionCalendar) -> None:
    # After a 2-for-1 split the adjusted range would be 4.90-5.25 and refuse a price of 10.00.
    split_since = bar(BOUGHT, adj_open=5.1, adj_close=5.05)
    assert day_range(ACME, purchase(), [split_since], calendar) == "INSIDE"


@pytest.mark.parametrize(
    "day",
    [
        pytest.param(date(2025, 11, 8), id="a Saturday"),
        pytest.param(date(2025, 11, 27), id="Thanksgiving"),
    ],
)
def test_a_purchase_dated_on_no_session_is_not_a_session(
    calendar: SessionCalendar, day: date
) -> None:
    # Its own reason, not OUTSIDE_DAY_RANGE: the date is more likely wrong than the price set by an
    # offering (owner's decision, tracker O13). Even a bar for that day does not make it a session.
    assert day_range(ACME, purchase(transaction_date=day), [], calendar) == "NOT_A_SESSION"
    assert day_range(ACME, purchase(transaction_date=day), [bar(day)], calendar) == "NOT_A_SESSION"
    # Decided before the range: a price that would also be outside one is still NOT_A_SESSION.
    far = purchase(transaction_date=day, price=99.0)
    assert day_range(ACME, far, [bar(day)], calendar) == "NOT_A_SESSION"


def test_the_owner_s_example_saturday_14_march_at_25() -> None:
    march = SessionCalendar(
        date(2026, 3, 2) + timedelta(days=n)
        for n in range(30)
        if (date(2026, 3, 2) + timedelta(days=n)).weekday() < 5
    )
    saturday = purchase(transaction_date=date(2026, 3, 14), price=25.0)
    friday = bar(date(2026, 3, 13), raw_low=24.0, raw_high=26.0)
    assert day_range(ACME, saturday, [friday], march) == "NOT_A_SESSION"


@pytest.mark.parametrize(
    ("day", "bars"),
    [
        pytest.param(BOUGHT, [], id="no bar for the day yet"),
        pytest.param(BOUGHT, [bar(BOUGHT, raw_low=None, raw_high=None)], id="no raw range"),
        pytest.param(date(2026, 1, 5), [], id="past the calendar"),
    ],
)
def test_without_the_day_s_range_as_traded_it_is_not_yet_known(
    calendar: SessionCalendar, day: date, bars: list[DailyBar]
) -> None:
    assert day_range(ACME, purchase(transaction_date=day), bars, calendar) == "NOT_YET"


def test_day_range_refuses_what_it_cannot_judge(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="NOT_A_PRICE"):
        day_range(ACME, purchase(price=None), [bar(BOUGHT)], calendar)
    # The index's range, or another company's, would judge the price against the wrong market.
    with pytest.raises(ValueError, match="a bar of SPY passed as 0000000001's"):
        day_range(ACME, purchase(), [bar(BOUGHT, instrument="SPY")], calendar)
    with pytest.raises(ValueError, match="passed as"):
        day_range(OTHER, purchase(), [bar(BOUGHT)], calendar)
    with pytest.raises(ValueError, match="two bars"):
        day_range(ACME, purchase(), [bar(BOUGHT), bar(BOUGHT, raw_low=1.0)], calendar)
    with pytest.raises(ValueError, match="before the calendar"):
        day_range(ACME, purchase(transaction_date=date(2025, 9, 30)), [], calendar)


# --------------------------------------------------------------------------- size class
def test_a_signal_is_sized_at_its_earliest_purchase(calendar: SessionCalendar) -> None:
    # A 10-Q filed on Monday 3 November says 40 million: small at $100. Monday's purchase cannot
    # know it, and uses the summer's 60 million: large. Tuesday's could; the signal is Monday's.
    reports = [
        SharesOutstanding(
            issuer_cik=ACME,
            as_of=date(2025, 7, 25),
            shares=60_000_000.0,
            accession=None,
            filed_date=date(2025, 8, 1),
            basis="COVER",
        ),
        SharesOutstanding(
            issuer_cik=ACME,
            as_of=date(2025, 10, 31),
            shares=40_000_000.0,
            accession=None,
            filed_date=date(2025, 11, 3),
            basis="COVER",
        ),
    ]
    bars = [bar(date(2025, 10, 31), raw_close=100.0), bar(date(2025, 11, 3), raw_close=100.0)]
    purchases = [purchase(1, transaction_date=date(2025, 11, 3)), purchase(2)]
    grouped = signal(
        purchases=tuple(PurchaseKey(accession=accession(n), line_no=1) for n in (1, 2))
    )
    assert signal_size_class(grouped, purchases, reports, bars, calendar) == "LARGE"
    alone = signal(purchases=(PurchaseKey(accession=accession(2), line_no=1),))
    assert signal_size_class(alone, purchases, reports, bars, calendar) == "SMALL"


def test_sizing_needs_exactly_the_signal_s_purchases(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="not the signal's"):
        signal_size_class(signal(), [purchase(2)], [], [], calendar)


def test_the_benchmark_follows_the_size_class() -> None:
    assert (benchmark("LARGE"), benchmark("SMALL")) == (LARGE_INDEX, SMALL_INDEX) == ("SPY", "IWM")


# --------------------------------------------------------------------------- first price
def test_the_first_price_is_the_entry_open_as_traded() -> None:
    bars = [bar(BOUGHT, raw_open=9.9), bar(ENTRY, raw_open=10.4, adj_open=10.35)]
    assert first_price(signal(), bars) == 10.4


def test_without_an_open_as_traded_there_is_no_first_price() -> None:
    # An adjusted open read late, after a 2-for-1 split, would be half the price anyone paid.
    assert first_price(signal(), [bar(ENTRY, raw_open=None, adj_open=5.2)]) is None


def test_no_first_price_before_the_entry_session_is_fetched() -> None:
    assert first_price(signal(), [bar(BOUGHT)]) is None


def test_first_price_refuses_another_company_s_bars() -> None:
    with pytest.raises(ValueError, match="passed as"):
        first_price(signal(), [bar(ENTRY, instrument=OTHER)])
    with pytest.raises(ValueError, match="two bars"):
        first_price(signal(), [bar(ENTRY), bar(ENTRY, raw_open=1.0)])


# ------------------------------------------------------------------------------ outcomes
def stock(entry: float = 10.0, exit_: float = 11.0, fetched: datetime = FETCHED) -> list[DailyBar]:
    return [
        bar(ENTRY, adj_open=entry, fetched_at=fetched),
        bar(EXIT, adj_close=exit_, fetched_at=fetched),
    ]


def index(
    entry: float = 600.0, exit_: float = 612.0, fund: str = LARGE_INDEX, fetched: datetime = FETCHED
) -> list[DailyBar]:
    return [
        bar(ENTRY, fund, adj_open=entry, fetched_at=fetched),
        bar(EXIT, fund, adj_close=exit_, fetched_at=fetched),
    ]


def test_the_outcome_is_the_stock_s_change_minus_the_index_s(calendar: SessionCalendar) -> None:
    # +10% for the stock, +2% for its index, from Thursday's open to Friday 5 December's close.
    score = decide(signal(), calendar, "LARGE", stock(), index(), vanished=False)
    assert isinstance(score, SignalScore)
    assert score.exit_session == EXIT
    assert (score.entry_adj, score.exit_adj, score.index_entry_adj, score.index_exit_adj) == (
        10.0,
        11.0,
        600.0,
        612.0,
    )
    assert score.outcome == pytest.approx(0.08)
    assert score.size_class == "LARGE"


def test_a_small_company_is_measured_against_the_small_company_fund(
    calendar: SessionCalendar,
) -> None:
    small = index(200.0, 190.0, SMALL_INDEX)
    score = decide(signal(), calendar, "SMALL", stock(), small, vanished=False)
    assert isinstance(score, SignalScore)
    assert score.outcome == pytest.approx(0.15)
    with pytest.raises(ValueError, match="only IWM"):
        decide(signal(), calendar, "SMALL", stock(), index(), vanished=False)


def test_before_its_thirty_days_have_passed_a_signal_stays_open() -> None:
    short = SessionCalendar(s for s in SESSIONS if s <= date(2025, 12, 4))
    assert decide(signal(), short, "LARGE", stock(), index(), vanished=False) is None


def test_no_size_class_leaves_a_signal_unscored_at_once(calendar: SessionCalendar) -> None:
    assert decide(signal(), calendar, None, stock(), index(), vanished=False) == "NO_SIZE_CLASS"
    # Waiting 30 days cannot give it one, so it is not kept open, nor fetched again, until then.
    short = SessionCalendar(s for s in SESSIONS if s <= date(2025, 11, 10))
    assert decide(signal(), short, None, [], [], vanished=False) == "NO_SIZE_CLASS"


@pytest.mark.parametrize(
    "bars",
    [
        pytest.param([bar(EXIT)], id="no entry"),
        pytest.param([], id="no price at all"),
    ],
)
def test_no_price_on_the_entry_leaves_a_signal_unscored(
    calendar: SessionCalendar, bars: list[DailyBar]
) -> None:
    assert decide(signal(), calendar, "LARGE", bars, index(), vanished=False) == "NO_PRICE"


DELISTED = date(2025, 11, 26)  # day 20 after the entry, the Wednesday before Thanksgiving
SETTLED = datetime(2025, 12, 7, 12, 0, tzinfo=timezone.utc)  # Sunday 7 December: two days on
DAY_AFTER = datetime(2025, 12, 6, 23, 0, tzinfo=timezone.utc)  # Saturday 6 December, 18:00 in NY


def delisted(fetched: datetime = FETCHED) -> list[DailyBar]:
    """Entry $10; trading ends on day 20 at $1."""
    return [
        bar(ENTRY, adj_open=10.0, fetched_at=fetched),
        bar(date(2025, 11, 14), fetched_at=fetched),
        bar(DELISTED, adj_close=1.0, fetched_at=fetched),
    ]


FUNDS = [
    bar(ENTRY, LARGE_INDEX, adj_open=600.0),
    bar(DELISTED, LARGE_INDEX, adj_close=606.0),
    bar(EXIT, LARGE_INDEX, adj_close=612.0),
]


def test_a_vanished_stock_that_stopped_trading_is_scored_at_its_last_close(
    calendar: SessionCalendar,
) -> None:
    # The owner's example (tracker O12): entry $10, delisted on day 20 with a last close of $1. The
    # stock is −90%; the index is measured to the same session, 600 → 606, +1%.
    score = decide(signal(living=False), calendar, "LARGE", delisted(), FUNDS, vanished=True)
    assert isinstance(score, SignalScore)
    assert score.early_exit is True
    assert score.exit_session == DELISTED
    assert (score.exit_adj, score.index_exit_adj) == (1.0, 606.0)
    assert score.outcome == pytest.approx(-0.90 - 0.01)


def test_a_living_stock_without_its_exit_bar_is_a_gap_not_an_end(
    calendar: SessionCalendar,
) -> None:
    # Still listed, so it still trades: the missing bar is the fetch's, and nothing is guessed.
    assert decide(signal(), calendar, "LARGE", delisted(), FUNDS, vanished=False) == "NO_PRICE"


def test_a_vanished_stock_with_a_bar_after_its_exit_traded_on(calendar: SessionCalendar) -> None:
    # It vanished later — merged in January, say — and its exit day's bar alone is missing.
    bars = [*delisted(), bar(date(2025, 12, 8))]
    assert decide(signal(), calendar, "LARGE", bars, FUNDS, vanished=True) == "NO_PRICE"


@pytest.mark.parametrize(
    "fetched",
    [
        pytest.param(datetime(2025, 12, 5, 15, 0, tzinfo=timezone.utc), id="on the exit day"),
        pytest.param(DAY_AFTER, id="the day after, before its source has settled"),
    ],
)
def test_a_fetch_too_recent_to_tell_leaves_the_signal_open(
    calendar: SessionCalendar, fetched: datetime
) -> None:
    # The collection runs again tomorrow; it is not an error, and nothing is decided.
    assert decide(signal(), calendar, "LARGE", delisted(fetched), FUNDS, vanished=True) is None
    score = decide(signal(), calendar, "LARGE", delisted(SETTLED), FUNDS, vanished=True)
    assert isinstance(score, SignalScore) and score.early_exit


def test_a_stock_with_its_exit_bar_is_not_an_early_exit(calendar: SessionCalendar) -> None:
    score = decide(signal(), calendar, "LARGE", stock(), index(), vanished=True)
    assert isinstance(score, SignalScore)
    assert score.early_exit is False


def test_a_stock_that_stopped_on_its_entry_day_is_scored_open_to_close(
    calendar: SessionCalendar,
) -> None:
    funds = [bar(ENTRY, LARGE_INDEX, adj_open=600.0, adj_close=603.0), *index()[1:]]
    only = [bar(ENTRY, adj_open=10.0, adj_close=5.0)]
    score = decide(signal(), calendar, "LARGE", only, funds, vanished=True)
    assert isinstance(score, SignalScore)
    assert (score.exit_session, score.early_exit) == (ENTRY, True)
    assert score.outcome == pytest.approx(-0.5 - 0.005)


def test_an_early_exit_from_two_fetches_is_refused(calendar: SessionCalendar) -> None:
    # The day-20 bar comes from a later fetch than the entry: R-1 holds for an early exit too.
    bars = [*delisted()[:2], bar(DELISTED, adj_close=1.0, fetched_at=SETTLED)]
    with pytest.raises(ValueError, match="two fetches"):
        decide(signal(), calendar, "LARGE", bars, FUNDS, vanished=True)


def test_an_early_exit_s_index_must_have_that_session(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match=f"SPY has no bar on {ENTRY} or {DELISTED}"):
        decide(signal(), calendar, "LARGE", delisted(), index(), vanished=True)


def test_a_recorded_split_between_entry_and_exit_leaves_the_outcome_right(
    calendar: SessionCalendar,
) -> None:
    # A 2-for-1 split on 20 November. Fetched before it, the entry open read 10.00; the fetch after
    # it restates the same open as 5.00 and gives the exit close as 5.50: +10%, as traded 10 → 11
    # before the split. An entry of 10.00 against an exit of 5.50 would read as a 45% loss.
    after = FETCHED
    before = FETCHED - timedelta(days=25)
    mixed = [bar(ENTRY, adj_open=10.0, fetched_at=before), bar(EXIT, adj_close=5.5)]
    with pytest.raises(ValueError, match="two fetches"):
        decide(signal(), calendar, "LARGE", mixed, index(), vanished=False)

    score = decide(signal(), calendar, "LARGE", stock(5.0, 5.5, after), index(), vanished=False)
    assert isinstance(score, SignalScore)
    assert score.outcome == pytest.approx(0.08)


def test_the_index_s_entry_and_exit_come_from_one_fetch_too(calendar: SessionCalendar) -> None:
    mixed = [
        bar(ENTRY, LARGE_INDEX, adj_open=600.0, fetched_at=FETCHED - timedelta(days=25)),
        bar(EXIT, LARGE_INDEX, adj_close=612.0),
    ]
    with pytest.raises(ValueError, match="SPY's entry and exit come from two fetches"):
        decide(signal(), calendar, "LARGE", stock(), mixed, vanished=False)


def test_decide_refuses_bars_it_cannot_use(calendar: SessionCalendar) -> None:
    with pytest.raises(ValueError, match="passed as"):
        decide(signal(), calendar, "LARGE", [bar(ENTRY, OTHER)], index(), vanished=False)
    with pytest.raises(ValueError, match="SPY has no bar"):
        decide(signal(), calendar, "LARGE", stock(), index()[:1], vanished=False)
    with pytest.raises(ValueError, match="two bars"):
        twice = [*stock(), bar(EXIT, adj_close=1.0)]
        decide(signal(), calendar, "LARGE", twice, index(), vanished=False)


# ------------------------------------------------- one purchase, from filing to outcome
def test_five_directors_end_to_end_through_the_store(
    tmp_path: Path, calendar: SessionCalendar
) -> None:
    """sad.md §6, with five directors, one of whom paid an offering's 12.00: that purchase is
    excluded as OUTSIDE_DAY_RANGE, the other four make one signal, its first price is recorded
    live, and its outcome is scored from the bars as stored after a split the later fetch
    restated."""
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    candidates = [candidate(n) for n in range(1, 5)]
    candidates.append(
        Candidate(
            purchase=purchase(5, price=12.0),
            filing=filing(5),
            issuer=issuer(),
            label="OPPORTUNISTIC",
        )
    )
    with DisclosureStore(db) as ds:
        ds.store_issuers([issuer()])
        ds.store_insiders(
            [Insider(cik=c.purchase.owner_cik, name="Test Director") for c in candidates]
        )
        ds.store_filings([c.filing for c in candidates])
        ds.store_purchases([c.purchase for c in candidates])

        # Tuesday's range, read the first collection after Thursday's session.
        week = FETCHED - timedelta(days=30)
        ds.store_bars([bar(BOUGHT, fetched_at=week), bar(ENTRY, raw_open=10.4, fetched_at=week)])
        ranges = {c.key: day_range(ACME, c.purchase, [bar(BOUGHT)], calendar) for c in candidates}
        outside = [k for k, r in ranges.items() if r == "OUTSIDE"]
        assert ds.store_purchase_exclusions(
            1, [PurchaseExclusion(purchase=k, reason="OUTSIDE_DAY_RANGE") for k in outside]
        ) == 1
        kept = [c for c in candidates if ranges[c.key] == "INSIDE"]
        (formed,) = form_signals(kept, calendar).signals
        signal_id = ds.store_signal(1, formed)
        opened = first_price(formed, [bar(ENTRY, raw_open=10.4)])
        assert opened is not None
        assert ds.record_first_price(signal_id, opened, week)

        # 30 days on: one fetch from entry to exit, after a 2-for-1 split, replaces the stored bars.
        ds.store_bars([*stock(5.0, 5.5), *index()])
        rows = ds.conn.execute(
            "SELECT instrument, session, adj_open, adj_close, fetched_at FROM daily_bars "
            "WHERE session IN (?, ?) ORDER BY instrument, session",
            (ENTRY.isoformat(), EXIT.isoformat()),
        ).fetchall()
        stored = [
            bar(
                date.fromisoformat(s),
                i,
                adj_open=o,
                adj_close=c,
                fetched_at=datetime.fromisoformat(f),
            )
            for i, s, o, c, f in rows
        ]
        stock_bars = [b for b in stored if b.instrument == ACME]
        index_bars = [b for b in stored if b.instrument == LARGE_INDEX]
        score = decide(formed, calendar, "LARGE", stock_bars, index_bars, vanished=False)
        assert isinstance(score, SignalScore)
        ds.score_signal(signal_id, score)

        (record,) = ds.signals(1)
        assert len(ds.signal_purchases(signal_id)) == 4
        excluded = ds.conn.execute(
            "SELECT p.accession, e.reason FROM purchase_exclusions AS e "
            "JOIN purchases AS p ON p.id = e.purchase_id"
        ).fetchall()
        assert excluded == [(accession(5), "OUTSIDE_DAY_RANGE")]
        assert record.first_price == 10.4
        assert record.outcome == pytest.approx(0.08)
        assert record.exit_session == EXIT
