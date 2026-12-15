"""The portfolio column (candidates t14, PRD AC-08, AC-12): each candidate against the user's own
rules, from the cycle's holdings at market value and the companies' SIC — never a size. And the SIC
major groups that name an industry, and when the next selection is due."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime

import pytest

from trading_agent.candidates.portfolio import (
    INDUSTRY_UNKNOWN,
    NO_HOLDINGS,
    NO_RULES,
    Held,
    column,
    portfolio,
    rules_line,
)
from trading_agent.candidates.schedule import first_weekday, month_of, next_due
from trading_agent.candidates.sic import MAJOR_GROUPS, industry_of
from trading_agent.state.candidate_store import CompanyIndustry

MACHINERY = 3560  # SIC major group 35
CHIPS = 3674  # 36


def _company(n: int, ticker: str, sic: int | None) -> CompanyIndustry:
    return CompanyIndustry(cik=f"{n:010d}", ticker=ticker, name=f"Test Co {n}", sic=sic)


# A $20,000 paper account: $1,600 of it in machinery (SIC 35), the rest in chips and a fund.
UNIVERSE = [_company(1, "MACH", MACHINERY), _company(2, "BRK-B", 6331), _company(3, "CHIP", CHIPS)]
HOLDINGS = [
    Held(symbol="MACH", value=1_600.0),
    Held(symbol="CHIP", value=13_400.0),
    Held(symbol="SPY", value=5_000.0),  # a fund: no company, no SIC
]


def test_the_room_on_the_worked_example():
    # $20,000 of holdings, an industry limit of 20%, $1,600 already held in that industry:
    # 8% of 20%, and $4,000 - $1,600 = $2,400 of room under the user's own limit.
    held = portfolio(HOLDINGS, UNIVERSE)
    assert held.total == 20_000.0
    assert column("NEWM", 3523, held, {"MAX_PER_INDUSTRY": 20.0}) == (
        "industry 35 Industrial and commercial machinery and computer equipment 8% of 20%, "
        "room ~$2,400"
    )


def test_a_candidate_held_shows_its_share_against_the_company_limit():
    held = portfolio(HOLDINGS, UNIVERSE)
    assert column("MACH", MACHINERY, held, {"MAX_PER_COMPANY": 10.0}) == (
        "held, 8% of 10%, room ~$400"
    )
    assert column("NEWM", MACHINERY, held, {"MAX_PER_COMPANY": 10.0}) == "not held, room ~$2,000"


def test_a_limit_already_passed_is_over_and_shows_no_room():
    held = portfolio(HOLDINGS, UNIVERSE)
    text = column("CHIP", CHIPS, held, {"MAX_PER_COMPANY": 25.0, "MAX_PER_INDUSTRY": 30.0})
    assert text == (
        "industry 36 Electronic & other electrical equipment (no computer equip) 67% of 30%, over"
        " · held, 67% of 25%, over"
    )


def test_each_rule_set_is_shown_and_a_rule_not_set_is_not():
    held = portfolio(HOLDINGS, UNIVERSE)
    both = column("NEWM", MACHINERY, held, {"MAX_PER_COMPANY": 10.0, "MAX_PER_INDUSTRY": 20.0})
    assert both.count(" · ") == 1 and both.startswith("industry 35") and "not held" in both
    assert "industry" not in column("NEWM", MACHINERY, held, {"MAX_PER_COMPANY": 10.0})
    assert column("NEWM", MACHINERY, held, {}) == NO_RULES == "no rules set"


def test_a_candidate_without_a_sic_has_an_unknown_industry():
    held = portfolio(HOLDINGS, UNIVERSE)
    assert column("NEWM", None, held, {"MAX_PER_INDUSTRY": 20.0}) == INDUSTRY_UNKNOWN


def test_a_fund_and_a_company_not_in_the_selection_count_in_no_industry():
    held = portfolio(HOLDINGS + [Held(symbol="TSM", value=1_000.0)], UNIVERSE)
    assert held.in_no_industry == 2  # SPY, a fund; TSM, outside the universe
    assert held.by_industry == {35: 1_600.0, 36: 13_400.0}
    assert held.total == 21_000.0  # still part of the holdings the shares are of


def test_holdings_are_matched_by_the_agents_symbol_rule():
    # The broker's `BRK B` is the SEC's `BRK-B`.
    held = portfolio([Held(symbol="BRK B", value=100.0)], UNIVERSE)
    assert held.by_industry == {63: 100.0}
    assert column("BRK-B", 6331, held, {"MAX_PER_COMPANY": 50.0}).startswith("held, 100% of 50%")


def test_a_holding_without_a_price_is_left_out_and_counted():
    held = portfolio([Held(symbol="MACH", value=None), *HOLDINGS[1:]], UNIVERSE)
    assert (held.total, held.unpriced) == (18_400.0, 1)
    assert rules_line(held, {"MAX_PER_INDUSTRY": 20.0}) == (
        "Portfolio column: holdings $18,400 at their last accepted prices · max per industry 20% · "
        "1 in no industry: funds, or companies outside the selection · 1 without a price yet, "
        "not counted"
    )


def test_no_holdings_at_market_value_measures_nothing():
    held = portfolio([], UNIVERSE)
    assert column("NEWM", MACHINERY, held, {"MAX_PER_COMPANY": 10.0}) == NO_HOLDINGS
    assert column("NEWM", MACHINERY, held, {}) == NO_RULES


def test_the_line_above_the_table_names_the_rules_in_force():
    held = portfolio(HOLDINGS, UNIVERSE)
    assert rules_line(held, {"MAX_PER_INDUSTRY": 20.0, "MAX_PER_COMPANY": 7.5}) == (
        "Portfolio column: holdings $20,000 at their last accepted prices · max per company 7.5% · "
        "max per industry 20% · 1 in no industry: funds, or companies outside the selection"
    )
    assert rules_line(held, {}) == "Portfolio column: no rules set — type them on the Rules tab"


@pytest.mark.parametrize(
    "rules",
    [{"MAX_PER_COMPANY": 10.0}, {"MAX_PER_INDUSTRY": 20.0},
     {"MAX_PER_COMPANY": 25.0, "MAX_PER_INDUSTRY": 30.0}],
)
def test_the_column_never_says_how_much_to_buy(rules):
    # ADR 0001; PRD §3: the room under the user's own limit, never a size, a share count or an order.
    held = portfolio(HOLDINGS, UNIVERSE)
    for ticker, sic in (("NEWM", MACHINERY), ("MACH", MACHINERY), ("CHIP", CHIPS)):
        text = column(ticker, sic, held, rules).lower()
        assert not re.search(r"\b(buy|sell|order|shares?|size|position)\b", text), text


def test_a_negative_value_is_not_a_holding():
    with pytest.raises(ValueError):
        Held(symbol="X", value=-1.0)


# ------------------------------------------------------------------------ SIC major groups
def test_an_industry_is_the_sic_major_group_named():
    machinery = industry_of(3571)
    assert machinery is not None and machinery.group == 35
    assert machinery.label == "35 Industrial and commercial machinery and computer equipment"
    crops = industry_of(100)  # the SEC writes 0100 as 100
    assert crops is not None and crops.label == "01 Agricultural production-crops"
    assert industry_of(None) is None
    odd = industry_of(9000)
    assert odd is not None and odd.label == "90 SIC major group 90"


def test_every_two_digit_group_the_secs_list_uses_is_named():
    # The prefixes of every code on the SEC's list, read 2026-10-24 (sic.py cites it).
    used = {1, 2, 7, 8, 9, 10, 12, 13, 14, 15, 16, 17, 20, 21, 22, 23, 24, 25, 26, 28, 29, 30,
            31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53,
            54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 67, 70, 72, 73, 75, 78, 79, 80, 81,
            82, 83, 86, 87, 88, 89, 97, 99}
    assert used <= set(MAJOR_GROUPS)
    assert all(name and name[0].isupper() for name in MAJOR_GROUPS.values())


# ------------------------------------------------------------------------ when the next is due
KYIV_10 = 8  # 10:00 Kyiv in UTC, in winter


def test_the_first_saturday_of_a_month():
    assert first_weekday(2026, 11, 5) == date(2026, 11, 7)
    assert first_weekday(2026, 8, 5) == date(2026, 8, 1)  # the first is itself a Saturday
    assert month_of(date(2026, 3, 9)) == "2026-03"


@pytest.mark.parametrize(
    ("now", "succeeded", "due"),
    [
        # Before the day: the day.
        (datetime(2026, 11, 2, 12, 0, tzinfo=UTC), "2026-10", datetime(2026, 11, 7, KYIV_10, tzinfo=UTC)),
        # The day, done: next month's.
        (datetime(2026, 11, 7, 9, 0, tzinfo=UTC), "2026-11", datetime(2026, 12, 5, KYIV_10, tzinfo=UTC)),
        # The day, not done after 10:00: tomorrow's retry.
        (datetime(2026, 11, 7, 9, 0, tzinfo=UTC), "2026-10", datetime(2026, 11, 8, KYIV_10, tzinfo=UTC)),
        # A retry day before 10:00: that day's.
        (datetime(2026, 11, 10, 6, 0, tzinfo=UTC), None, datetime(2026, 11, 10, KYIV_10, tzinfo=UTC)),
        # The last retry, six days on, has passed: next month's.
        (datetime(2026, 11, 13, 9, 0, tzinfo=UTC), "2026-10", datetime(2026, 12, 5, KYIV_10, tzinfo=UTC)),
        # December's done: January's, across the year.
        (datetime(2026, 12, 20, 9, 0, tzinfo=UTC), "2026-12", datetime(2027, 1, 2, KYIV_10, tzinfo=UTC)),
    ],
)
def test_the_next_selection_is_due(now, succeeded, due):
    assert next_due(now, weekday=5, hour=10, succeeded_month=succeeded) == due


def test_the_next_due_needs_a_moment_with_its_zone():
    with pytest.raises(ValueError):
        next_due(datetime(2026, 11, 7, 9, 0), weekday=5, hour=10, succeeded_month=None)
