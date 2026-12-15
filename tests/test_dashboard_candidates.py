"""The Candidates and Findings tabs (candidates t13): each acceptance criterion's text on a built tab,
the empty and failed cases, and outside text written raw. Built from models alone, as the other
tabs' tests are; the cycle's part is test_main's."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import pytest

from tests.candidates_data import (
    MADE,
    NOVEMBER,
    candidate,
    cik,
    companies,
    failed_attempt,
    figure,
    selection,
    warning,
)
from trading_agent.config import CandidatesConfig
from trading_agent.dashboard.candidates import (
    NEW_WARNING,
    NOT_ADVICE,
    NOTHING_PASSED,
    NO_SELECTION,
    RowContext,
    SelectionRead,
    candidates_tab,
    failures_line,
    funnel_line,
)
from trading_agent.dashboard.cells import NO_CALENDAR, NO_DATE, serial, serial_date
from trading_agent.dashboard.findings import findings_tab
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.earnings.models import EarningsDate
from trading_agent.sheets.client import write_request
from trading_agent.state.disclosure_store import InsiderBuying

# Monday 16 November 2026, 17:46 Kyiv: a cycle in the month after the selection of 7 November.
NOW = datetime(2026, 11, 16, 15, 46, tzinfo=UTC)
SCHEDULE = CandidatesConfig()
COLUMNS = LAYOUTS["candidates"].columns


def _context(**over: Any) -> RowContext:
    base: dict[str, Any] = {
        "portfolio": {},
        "portfolio_line": "Portfolio column: no rules set — type them on the Rules tab",
        "earnings": {},
        "calendar_known": True,
        "insiders": {},
    }
    return RowContext(**{**base, **over})


def _read(sel: Any = None, **over: Any) -> SelectionRead:
    base: dict[str, Any] = {
        "selection": sel,
        "latest_attempt": None,
        "previous": frozenset({cik(1)}),
        "companies": companies(1, 2, 3),
    }
    return SelectionRead(**{**base, **over})


def _cells(row: tuple[Any, ...]) -> dict[str, Any]:
    return dict(zip(COLUMNS, row, strict=True))


def _tab(read: SelectionRead, context: RowContext | None = None, now: datetime = NOW) -> Any:
    return candidates_tab(read, now, schedule=SCHEDULE, context=context or _context())


# ------------------------------------------------------------------- AC-07: above the table
def test_the_tab_opens_with_when_made_the_next_due_the_funnel_the_failures_and_what_it_is_not():
    tab = _tab(_read(selection((candidate(1, 1), candidate(2, 2)))))

    freshness, made, funnel, failures, not_advice, portfolio = tab.lines
    assert freshness.startswith("Written Mon 16 Nov 17:46 Kyiv · next write by ")
    assert made == "Selection made 7 Nov 2026 10:52 Kyiv · next due Sat 5 Dec 10:00 Kyiv"
    assert funnel == (
        "Universe 3,012 → healthy 214 → priced 208 → reasonably priced 96 → shown 2 · "
        "median P/E 18.4 · median P/FCF 21.0"
    )
    assert failures == (
        "Failing each check (failed / unknown): return on capital 1,204 / 37 · debt 310 / 402 · "
        "going concern 4 / 0 · new kind 2 / 1"
    )
    assert (
        not_advice
        == NOT_ADVICE
        == (
            "Companies that passed established checks, cheapest first. Not advice, and not measured "
            "against the market."
        )
    )
    assert portfolio == "Portfolio column: no rules set — type them on the Rules tab"


def test_a_funnel_line_shows_only_the_stages_reached_and_the_medians_known():
    from trading_agent.state.candidate_store import Funnel

    assert funnel_line(Funnel(universe=10, healthy=0, priced=0, reasonable=0, shown=0)) == (
        "Universe 10 → healthy 0 → priced 0 → reasonably priced 0 → shown 0"
    )
    assert failures_line(()) == "Failing each check: none"


# ------------------------------------------------------------------- AC-06: a row to check
def test_a_row_holds_every_figure_of_ac_06_with_its_filing():
    paying = candidate(2, 2, **DROP_1)
    row = _cells(
        _tab(
            _read(selection((candidate(1, 1), paying))),
            _context(
                portfolio={cik(2): "industry 35 X 8% of 20%, room ~$2,400"},
                earnings={
                    "T2": EarningsDate(
                        symbol="T2",
                        report_date=date(2026, 12, 3),
                        time_of_day=None,
                        fiscal_date_ending=None,
                    )
                },
                insiders={cik(2): InsiderBuying(purchases=3, insiders=2)},
            ),
        ).rows[1]
    )

    assert row == {
        "Symbol": "T2",
        "Company": "Test Co 2",
        "Industry": "35 Industrial and commercial machinery and computer equipment",
        "Market value": 5.0e9,
        "P/E": 12.0,
        "P/FCF": 12.0,
        "Return on capital": 0.15,
        "Margin": 0.21,
        "Margin 5y avg": 0.20,
        "Net debt / EBITDA": -0.4,
        "FCF years": "5 of 5",
        # candidates-additions drop 1 (template v2): in place of Revenue 5y.
        "Revenue 1y": 0.124,
        "Revenue 3y/yr": 0.131,
        "Growth": "growing",
        "Dividend": "yes",
        "Div yield": 0.027,
        "Warning signs": "no warning sign, checked 7 Nov 2026",
        "Insider buys 90d": "3 purchases by 2 insiders",
        "Next earnings": serial_date(date(2026, 12, 3)),
        "Portfolio": "industry 35 X 8% of 20%, room ~$2,400",
        "New": "new",  # not among the selection's before: only T1 was
        "10-K": "https://www.sec.gov/Archives/edgar/data/2/000000000226000002/10k.htm",
        "Newest filed": serial_date(date(2026, 8, 1)),
        "Figures from": (
            "10-Q filed 1 Aug 2026, 0000000001-26-000001: net income · "
            "10-K filed 20 Feb 2026, 0000000002-26-000002: revenue, operating income"
        ),
        "Summary": None,  # step 2 (AC-15)
        # No report concluded yet for the company (candidates-additions drop 2).
        "Report": "no report read yet",
        "EPS vs estimate": None,
        "Revenue vs year ago": None,
        "Margin vs year ago": None,
        "Improved": None,
        "Report figures from": None,
        "Report link": None,
    }


def test_no_figure_appears_without_its_filing():
    # PRD N5: every figure a row uses is named, with its filing's accession, form and date.
    figures = (
        figure("revenue", date(2025, 2, 20), "0000000002-25-000002", "10-K"),
        figure("revenue", date(2021, 2, 18), "0000000002-21-000001", "10-K"),
        figure("free_cash_flow", date(2026, 8, 1)),
    )
    sel = selection((candidate(1, 1, figures=figures),))
    [row] = _tab(_read(sel)).rows
    cells = _cells(row)
    for f in figures:
        assert f.accession in cells["Figures from"]
    assert "free cash flow" in cells["Figures from"] and cells["10-K"].startswith("https://")
    assert cells["Newest filed"] == serial_date(max(f.filed for f in figures))


def test_net_cash_with_no_ratio_says_so():
    # t11: a candidate may pass T4 on net cash with no earnings to divide by: no number, and the row
    # says so. T6's five-year growth is no longer on the tab (candidates-additions AC-04).
    sel = selection((candidate(1, 1, net_debt_to_ebitda=None, revenue_growth5=None),))
    [row] = _tab(_read(sel)).rows
    cells = _cells(row)
    assert cells["Net debt / EBITDA"] == "net cash"
    assert "Revenue 5y" not in cells


# ------------------------------------------- candidates-additions drop 1: growth and dividend
DROP_1: dict[str, Any] = {
    "dividend": "YES",
    "dividend_yield": 0.027,
    "revenue_growth1": 0.124,
    "revenue_cagr3": 0.131,
    "growth_label": "GROWING",
}
DROP_1_COLUMNS = ("Revenue 1y", "Revenue 3y/yr", "Growth", "Dividend", "Div yield")


@pytest.mark.parametrize(
    ("change", "cells"),
    [
        # AC-01, AC-04: the PRD's examples — 2.7%; +12.4%, +13.1% a year, growing.
        ({}, (0.124, 0.131, "growing", "yes", 0.027)),
        # AC-03: a jump or a cut is marked beside the yield, never hidden.
        ({"dividend_mark": "ONE_OFF"},
         (0.124, 0.131, "growing", "yes · may include a one-off payment", 0.027)),
        ({"dividend_mark": "CUT"}, (0.124, 0.131, "growing", "yes · may have been cut", 0.027)),
        # AC-02: "no" and "unknown" carry no yield.
        ({"dividend": "NO", "dividend_yield": None, "revenue_growth1": 0.05,
          "revenue_cagr3": 0.04, "growth_label": "STEADY"}, (0.05, 0.04, "steady", "no", None)),
        ({"dividend": "UNKNOWN", "dividend_yield": None, "revenue_growth1": -0.02,
          "revenue_cagr3": -0.03, "growth_label": "SHRINKING"},
         (-0.02, -0.03, "shrinking", "unknown", None)),
        # AC-05: what can be worked out is shown, the rest says why, and no label is given.
        ({"revenue_cagr3": None, "revenue_cagr3_why": "TOO_FEW_YEARS", "growth_label": None},
         (0.124, "too few years", None, "yes", 0.027)),
        ({"revenue_growth1": None, "revenue_growth1_why": "UNKNOWN", "revenue_cagr3": None,
          "revenue_cagr3_why": "UNKNOWN", "growth_label": None},
         ("unknown", "unknown", None, "yes", 0.027)),
    ],
)  # fmt: skip
def test_growth_and_the_dividend_in_each_state(change: dict[str, Any], cells: tuple[Any, ...]):
    [row] = _tab(_read(selection((candidate(1, 1, **{**DROP_1, **change}),)))).rows
    shown = _cells(row)
    assert tuple(shown[c] for c in DROP_1_COLUMNS) == cells
    # Never a rating, a forecast or advice (PRD §2).
    assert not {"buy", "sell", "score"} & set(" ".join(map(str, cells)).split())


def test_a_row_of_a_selection_before_drop_1_says_from_the_next_selection():
    # sad.md §7: rows made before drop 1 have no dividend or growth until 5 December's selection;
    # nothing is guessed, and the figures stay empty.
    [row] = _tab(_read(selection((candidate(1, 1),)))).rows
    shown = _cells(row)
    assert tuple(shown[c] for c in DROP_1_COLUMNS) == (
        None, None, "from the next selection", "from the next selection", None,
    )  # fmt: skip


def test_a_growth_figure_with_no_reason_is_a_broken_row_never_shown_as_unknown():
    # The models refuse such a row; one that slipped past them is an error, not a made-up reason.
    good = candidate(1, 1, **DROP_1)
    broken = good.model_copy(update={"revenue_cagr3": None, "growth_label": None})
    sel = selection((good,)).model_copy(update={"candidates": (broken,)})
    with pytest.raises(ValueError, match="no reason"):
        _tab(_read(sel))


def test_the_dividends_figures_are_named_in_words_with_their_filings():
    # PRD AC-14, N7: each figure the dividend stands on, by its filing.
    figures = (
        figure("revenue", date(2026, 2, 20), "0000000002-26-000002", "10-K"),
        figure("dividends_paid", date(2026, 8, 1)),
        figure("dividends_quarter", date(2026, 8, 1)),
        figure("dividends_quarter_year_before", date(2026, 8, 1)),
        figure("dividends_paid_before", date(2026, 2, 20), "0000000002-26-000002", "10-K"),
    )
    paying = candidate(1, 1, figures=figures, dividend_mark="CUT", **DROP_1)
    none = candidate(
        2, 2, figures=(figure("no_dividend_reported", date(2026, 8, 1)),),
        **{**DROP_1, "dividend": "NO", "dividend_yield": None},
    )  # fmt: skip
    rows = _tab(_read(selection((paying, none)))).rows
    assert _cells(rows[0])["Figures from"] == (
        "10-Q filed 1 Aug 2026, 0000000001-26-000001: dividends paid, latest quarter's dividends, "
        "same quarter's dividends a year before · "
        "10-K filed 20 Feb 2026, 0000000002-26-000002: revenue, "
        "dividends paid the twelve months before"
    )
    assert _cells(rows[1])["Figures from"] == (
        "10-Q filed 1 Aug 2026, 0000000001-26-000001: no dividend reported"
    )


def test_the_floors_of_stage_two_are_named_after_the_checks():
    from trading_agent.state.candidate_store import CheckFailures

    line = failures_line(
        (
            CheckFailures(check_name="trading", failed=3, unknown=0),
            CheckFailures(check_name="market_value", failed=5, unknown=0),
            CheckFailures(check_name="roc", failed=7, unknown=1),
        )
    )
    assert line == (
        "Failing each check (failed / unknown): return on capital 7 / 1 · market value 5 / 0 · "
        "trading 3 / 0"
    )


def test_rows_are_by_rank_the_cheapest_first():
    sel = selection((candidate(2, 2), candidate(1, 3), candidate(3, 1)))
    assert [r[0] for r in _tab(_read(sel)).rows] == ["T3", "T2", "T1"]


def test_a_company_the_sec_gives_no_industry_says_so():
    [row] = _tab(_read(selection((candidate(1, 1),)), companies=companies(1, sic=None))).rows
    assert _cells(row)["Industry"] == "industry unknown"


def test_new_marks_a_company_not_in_the_selection_before_and_nothing_on_the_first_list():
    sel = selection((candidate(1, 1), candidate(2, 2)))
    later = _tab(_read(sel, previous=frozenset({cik(1)})))
    assert [_cells(r)["New"] for r in later.rows] == [None, "new"]

    first = _tab(_read(sel, previous=None))
    assert [_cells(r)["New"] for r in first.rows] == [None, None]
    assert "the first, so no row is marked new" in first.lines[1]


def test_earnings_and_insiders_say_why_when_their_source_is_missing():
    sel = selection((candidate(1, 1),))
    none_kept = _cells(_tab(_read(sel), _context(calendar_known=False)).rows[0])
    no_date = _cells(_tab(_read(sel)).rows[0])
    not_read = _cells(
        _tab(
            _read(sel),
            _context(
                calendar_note="calendar not read this cycle", insiders_note="not read this cycle"
            ),
        ).rows[0]
    )
    assert (none_kept["Next earnings"], no_date["Next earnings"]) == (NO_CALENDAR, NO_DATE)
    assert no_date["Insider buys 90d"] == "none"
    assert (not_read["Next earnings"], not_read["Insider buys 90d"]) == (
        "calendar not read this cycle",
        "not read this cycle",
    )
    one = _cells(
        _tab(_read(sel), _context(insiders={cik(1): InsiderBuying(purchases=1, insiders=1)})).rows[
            0
        ]
    )
    assert one["Insider buys 90d"] == "1 purchase by 1 insider"


# ------------------------------------------------------------------- AC-11: a sign after it
def test_a_warning_sign_found_after_the_selection_marks_the_row_and_is_on_findings():
    sel = selection((candidate(1, 1), candidate(2, 2)), findings=(warning(2),))
    rows = _tab(_read(sel)).rows
    assert [_cells(r)["Warning signs"] for r in rows] == [
        "no warning sign, checked 7 Nov 2026",
        NEW_WARNING,
    ]
    assert NEW_WARNING == "⚠ new warning sign"
    # The row's figures stay the selection day's: only the mark changes.
    assert _cells(rows[1])["Newest filed"] == serial_date(date(2026, 8, 1))

    findings = findings_tab(_read(sel), NOW)
    assert findings.lines[1] == "Found since the selection of 7 Nov 2026, the newest first"
    [row] = findings.rows
    assert row == (
        "T2",
        "warning sign",
        "a notice of late filing: NT 10-Q",
        "https://www.sec.gov/Archives/edgar/data/2/000000000326000009/nt10q.htm",
        serial_date(date(2026, 11, 13)),
        serial(datetime(2026, 11, 14, 8, 1, tzinfo=UTC)),
        None,
    )


def test_findings_are_newest_first_and_capped_at_the_tabs_limit():
    many = tuple(
        warning(1, id=i).model_copy(
            update={
                "found_at": datetime(2026, 11, 8, tzinfo=UTC).replace(minute=i % 60, hour=i // 60)
            }
        )
        for i in range(205)
    )
    tab = findings_tab(_read(selection((candidate(1, 1),), findings=many)), NOW)
    assert len(tab.rows) == LAYOUTS["findings"].max_rows
    assert tab.lines[1].endswith("200 shown of 205")
    founds = [r[5] for r in tab.rows]
    assert founds == sorted(founds, reverse=True)


def test_a_note_of_step_2_shows_its_quote():
    note = warning(1).model_copy(update={"kind": "NOTE", "quote": "substantial doubt"})
    [row] = findings_tab(_read(selection((candidate(1, 1),), findings=(note,))), NOW).rows
    assert (row[1], row[6]) == ("note", "substantial doubt")


def test_findings_with_nothing_found_or_no_selection_say_so():
    assert findings_tab(_read(selection((candidate(1, 1),))), NOW).lines[1] == (
        "Nothing found since the selection of 7 Nov 2026"
    )
    empty = findings_tab(_read(), NOW)
    assert (empty.lines[1], empty.rows) == (NO_SELECTION, ())


# ------------------------------------------------------------------- the empty and failed cases
def test_before_any_selection_the_tab_reads_no_selection_yet_never_blank():
    tab = _tab(_read(None, previous=None, companies=()))
    assert tab.rows == ()
    assert tab.lines[1] == "No selection yet · next due Sat 5 Dec 10:00 Kyiv"
    assert tab.lines[4] == NOT_ADVICE  # what it is not, always


def test_before_the_months_day_the_next_due_is_this_month():
    tab = _tab(_read(None), now=datetime(2026, 11, 2, 12, 0, tzinfo=UTC))
    assert tab.lines[1] == "No selection yet · next due Sat 7 Nov 10:00 Kyiv"


def test_a_selection_in_which_nothing_passed_says_so_with_the_funnel():
    # AC-09: never blank, never "nothing to buy".
    tab = _tab(_read(selection(())))
    assert tab.rows == ()
    assert tab.lines[1].startswith(f"{NOTHING_PASSED} · Selection made 7 Nov 2026 10:52 Kyiv")
    assert NOTHING_PASSED == "No company passed this month's checks"
    assert tab.lines[2].endswith("shown 0 · median P/E 18.4 · median P/FCF 21.0")
    assert "buy" not in " ".join(tab.lines)


def test_a_failed_attempt_leaves_the_selection_before_with_why():
    # AC-10: December's failed; November's stays, with its date, and the reason is named.
    december = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)  # Saturday 5 Dec, 11:00 Kyiv
    read = _read(selection((candidate(1, 1),)), latest_attempt=failed_attempt())
    tab = _tab(read, now=december)
    assert tab.lines[1] == (
        "Selection made 7 Nov 2026 10:52 Kyiv · this month's selection failed: SEC: HTTP 503 · "
        "next due Sun 6 Dec 10:00 Kyiv"
    )
    assert [r[0] for r in tab.rows] == ["T1"]


def test_a_failed_attempt_of_another_month_is_named_by_its_month():
    january = datetime(2027, 1, 2, 6, 0, tzinfo=UTC)  # before January's day
    read = _read(selection((candidate(1, 1),)), latest_attempt=failed_attempt())
    assert "the December 2026 selection failed: SEC: HTTP 503" in _tab(read, now=january).lines[1]


def test_a_failed_attempt_older_than_the_selection_shown_is_not_named():
    read = _read(selection((candidate(1, 1),), id=5), latest_attempt=failed_attempt(id=4))
    assert "failed" not in _tab(read).lines[1]


def test_no_selection_yet_and_a_failed_first_attempt():
    read = _read(None, latest_attempt=failed_attempt(month=NOVEMBER))
    line = _tab(read, now=datetime(2026, 11, 7, 10, 0, tzinfo=UTC)).lines[1]
    assert line == (
        "No selection yet · this month's selection failed: SEC: HTTP 503 · next due Sun 8 Nov "
        "10:00 Kyiv"
    )


# ------------------------------------------------------------------- AC-13, AC-14: raw text
@pytest.mark.parametrize("text", ['=HYPERLINK("http://x","y")', "+1", "-2", "@me"])
def test_outside_text_is_written_as_text_never_a_formula(text: str):
    sel = selection(
        (candidate(1, 1),), findings=(warning(1, what=text).model_copy(update={"quote": text}),)
    )
    read = _read(
        sel,
        companies=(companies(1)[0].model_copy(update={"name": text}),),
    )
    for content in (_tab(read), findings_tab(read, NOW)):
        body = write_request(7, content)
        assert {"userEnteredValue": {"stringValue": text}} in [
            cell
            for request in body["requests"]
            for row in request["updateCells"]["rows"]
            for cell in row["values"]
        ]
        assert "formulaValue" not in json.dumps(body)


def test_both_tabs_write_only_their_agent_columns_values_only():
    sel = selection((candidate(1, 1),), findings=(warning(1),))
    for content in (_tab(_read(sel)), findings_tab(_read(sel), NOW)):
        layout = LAYOUTS[content.tab]
        body = write_request(7, content)
        lines, rows = (r["updateCells"] for r in body["requests"])
        assert rows["range"]["endColumnIndex"] == layout.agent_columns
        assert rows["range"]["startRowIndex"] == layout.header_row
        assert lines["range"]["endRowIndex"] == layout.top_lines
        assert {r["updateCells"]["fields"] for r in body["requests"]} == {"userEnteredValue"}


def test_the_lines_are_dated_by_the_selection_not_by_the_cycle():
    # A month on, the made line still names the selection's own day (AC-10: "with its date").
    later = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    line = _tab(_read(selection((candidate(1, 1),))), now=later).lines[1]
    assert line.startswith(f"Selection made {MADE.day} Nov 2026 10:52 Kyiv")



# ------------------------------------------------------------ the report columns (drop 2, t12)
def _conclusion(**change: Any) -> Any:
    """The PRD's worked example as stored for candidate 1: 2 of 3 improved."""
    from trading_agent.state.candidate_store import ConclusionRecord, Figure, OutsideFigure

    read = datetime(2026, 11, 5, 14, 0, tzinfo=UTC)
    row: dict[str, Any] = {
        "cik": cik(1),
        "period_end": date(2026, 9, 26),
        "ticker": "T1",
        "quarter": "Q3 FY2026",
        "form": "10-Q",
        "accession": "0000000001-26-000042",
        "report_url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000042/q3.htm",
        "filed": date(2026, 11, 4),
        "announced": date(2026, 11, 3),
        "announced_from": "8-K",
        "days": 91,
        "days_before": 91,
        "revenue": 1061.0,
        "revenue_before": 1000.0,
        "operating_income": 192.041,
        "operating_income_before": 183.0,
        "revenue_state": "IMPROVED",
        "margin_state": "UNCHANGED",
        "facts_pending_since": None,
        "facts_misses": 0,
        "eps_reported": 1.12,
        "eps_estimate": 1.05,
        "eps_state": "IMPROVED",
        "eps_read_at": read,
        "eps_pending_since": None,
        "eps_misses": 0,
        "improved": 2,
        "figures": (
            Figure(name="revenue", value=1061.0, period_end=date(2026, 9, 26),
                   accession="0000000001-26-000042", form="10-Q", filed=date(2026, 11, 4)),
            Figure(name="revenue_before", value=1000.0, period_end=date(2025, 9, 27),
                   accession="0000000001-26-000042", form="10-Q", filed=date(2026, 11, 4)),
            OutsideFigure(name="eps_reported", value=1.12, period_end=date(2026, 9, 30),
                          source="ALPHA_VANTAGE", read_at=read),
            OutsideFigure(name="eps_estimate", value=1.05, period_end=date(2026, 9, 30),
                          source="ALPHA_VANTAGE", read_at=read),
        ),
        "news": True,
        "change": "NEW",
        "shown_at": read,
    }
    return ConclusionRecord(**{**row, **change})


def _report_cells(conclusion: Any) -> dict[str, Any]:
    content = candidates_tab(
        _read(selection((candidate(1, 1),)), conclusions={cik(1): conclusion}), NOW, schedule=SCHEDULE,
        context=_context(),
    )
    cells = _cells(content.rows[0])
    names = LAYOUTS["candidates"].header
    return {k: cells[k] for k in names[names.index("Report") : -1]}


def test_the_prds_example_reads_on_the_row_with_every_figures_source():
    # AC-06, AC-14: the quarter, its days, three facts with sizes and states, the count, sources.
    assert _report_cells(_conclusion()) == {
        "Report": "Q3 FY2026 · 10-Q filed 4 Nov 2026 · results announced 3 Nov 2026",
        "EPS vs estimate": "1.12 against an estimate of 1.05, +6.7% · improved",
        "Revenue vs year ago": "+6.1% · improved",
        "Margin vs year ago": "18.1% against 18.3%, -0.2 points · unchanged",
        "Improved": "2 of 3 improved · not a recommendation",
        "Report figures from": (
            "10-Q filed 4 Nov 2026, 0000000001-26-000042: revenue, revenue a year before · "
            "EPS and its estimate: Alpha Vantage, read 5 Nov 2026"
        ),
        "Report link": "https://www.sec.gov/Archives/edgar/data/1/000000000126000042/q3.htm",
    }


@pytest.mark.parametrize(
    ("change", "column", "words"),
    [
        # The facts not readable yet (AC-12); then settled unknown.
        (
            {"days": None, "days_before": None, "revenue": None, "revenue_before": None,
             "operating_income": None, "operating_income_before": None,
             "revenue_state": "PENDING", "margin_state": "PENDING",
             "facts_pending_since": datetime(2026, 11, 5, tzinfo=UTC), "improved": 1,
             "figures": ()},
            "Report",
            "Q3 FY2026 · report filed 4 Nov 2026, figures not readable yet",
        ),
        ({"revenue_state": "UNKNOWN", "revenue": None, "margin_state": "UNKNOWN",
          "improved": 1, "figures": ()}, "Revenue vs year ago", "unknown"),
        ({"revenue_state": "UNKNOWN", "revenue": None, "margin_state": "UNKNOWN",
          "improved": 1, "figures": ()}, "Margin vs year ago", "unknown"),
        # The source's announced day, and none found.
        ({"announced_from": "ALPHA_VANTAGE"}, "Report",
         "Q3 FY2026 · 10-Q filed 4 Nov 2026 · results announced 3 Nov 2026 (Alpha Vantage)"),
        ({"announced": None, "announced_from": None}, "Report",
         "Q3 FY2026 · 10-Q filed 4 Nov 2026 · announcement not found"),
        # 14 weeks against 13, and the reverse (AC-09).
        ({"days": 98}, "Revenue vs year ago", "+6.1% · improved · 14 weeks against 13"),
        ({"days_before": 98}, "Revenue vs year ago", "+6.1% · improved · 13 weeks against 14"),
        # A calendar of four-week periods: 13 weeks against 12, named as they are.
        ({"days": 91, "days_before": 84}, "Revenue vs year ago",
         "+6.1% · improved · 13 weeks against 12"),
        # Its days up with the figures never given: no longer "yet".
        (
            {"days": None, "days_before": None, "revenue": None, "revenue_before": None,
             "operating_income": None, "operating_income_before": None,
             "revenue_state": "UNKNOWN", "margin_state": "UNKNOWN", "improved": 1,
             "figures": ()},
            "Report",
            "Q3 FY2026 · report filed 4 Nov 2026, its figures not given",
        ),
    ],
)
def test_a_fact_without_a_comparison_says_why(change: dict[str, Any], column: str, words: str):
    from trading_agent.state.candidate_store import OutsideFigure

    if change.get("figures") == ():
        # No filing's figure read: only the source's two stand.
        outside = tuple(f for f in _conclusion().figures if isinstance(f, OutsideFigure))
        change = {**change, "figures": outside}
    assert _report_cells(_conclusion(**change))[column] == words


EPS_ALONE: dict[str, Any] = {"eps_reported": None, "eps_estimate": None, "eps_read_at": None,
                             "improved": 1}


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({**EPS_ALONE, "eps_state": "PENDING",
          "eps_pending_since": datetime(2026, 11, 5, tzinfo=UTC)}, "estimate pending"),
        ({**EPS_ALONE, "eps_state": "NO_ESTIMATE"}, "no estimate"),
        ({**EPS_ALONE, "eps_state": "NO_ESTIMATE", "eps_reported": 1.12,
          "eps_read_at": datetime(2026, 11, 5, tzinfo=UTC)}, "1.12 · no estimate"),
        ({**EPS_ALONE, "eps_state": "NO_ESTIMATE", "eps_estimate": 1.05,
          "eps_read_at": datetime(2026, 11, 5, tzinfo=UTC)},
         "no result from the source · estimate 1.05"),
        ({**EPS_ALONE, "eps_state": "PENDING", "eps_estimate": 1.05,
          "eps_read_at": datetime(2026, 11, 5, tzinfo=UTC),
          "eps_pending_since": datetime(2026, 11, 5, tzinfo=UTC)},
         "result pending · estimate 1.05"),
        # An estimate of zero has no size: the side alone.
        ({"eps_estimate": 0.0}, "1.12 against an estimate of 0.00 · improved"),
    ],
)
def test_eps_says_its_state_or_why_it_has_none(change: dict[str, Any], words: str):
    from trading_agent.state.candidate_store import OutsideFigure

    # The source's figures in `figures` stand on the conclusion's own.
    full = {"eps_reported": 1.12, "eps_estimate": 1.05,
            "eps_read_at": datetime(2026, 11, 5, 14, 0, tzinfo=UTC), **change}
    kept = tuple(f for f in _conclusion().figures if not isinstance(f, OutsideFigure))
    outside = tuple(
        OutsideFigure(name=name, value=full[name], period_end=date(2026, 9, 30),
                      source="ALPHA_VANTAGE", read_at=full["eps_read_at"])
        for name in ("eps_reported", "eps_estimate")
        if full[name] is not None
    )
    conclusion = _conclusion(**change, figures=kept + outside)
    assert _report_cells(conclusion)["EPS vs estimate"] == words



@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"eps_estimate": None, "eps_state": "NO_ESTIMATE", "improved": 1},
         "EPS: Alpha Vantage, read 5 Nov 2026"),
        ({"eps_reported": None, "eps_state": "NO_ESTIMATE", "improved": 1},
         "the estimate: Alpha Vantage, read 5 Nov 2026"),
    ],
)
def test_only_what_the_source_gave_is_named_after_it(change: dict[str, Any], named: str):
    from trading_agent.state.candidate_store import OutsideFigure

    base = _conclusion()
    kept = tuple(
        f for f in base.figures
        if not isinstance(f, OutsideFigure) or change.get(f.name, getattr(base, f.name)) is not None
    )
    sources = _report_cells(_conclusion(**change, figures=kept))["Report figures from"]
    assert sources.endswith(named)
