"""The sheets client and the tabs of Iter 5 (candidates t12, t14): `Rules`' two cells read with
`Mine`, found by their labels, and Candidates and Findings written whole.

The development spreadsheet has none of the three tabs yet, so Google's answers here are built from
the recorded ones (test_sheets.py), in their shape, with the new tabs' parts added — not recorded.
The ids are the template's: Candidates 107, Findings 108, Rules 109.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.test_sheets import TABS, FakeGoogle, answer, content, recorded, sheets_on
from trading_agent.candidates.rules import RuleCell, RulesRead
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.sheets import NoSpreadsheet

IDS = TABS.model_copy(
    update={"candidates_tab_id": 107, "findings_tab_id": 108, "rules_tab_id": 109}
)
RULES_COLUMN = [["Rule"], ["Max per company %"], ["Max per industry %"]]


def _metadata(
    rules_size: tuple[int, int] = (50, 3),
    without: tuple[int, ...] = (),
    candidates_columns: int = 33,  # A to AG: template v3 (candidates-additions t12)
) -> tuple[int, Any]:
    status, body = recorded("metadata")
    body = copy.deepcopy(body)
    for sheet_id, title, (rows, columns) in (
        (107, "Candidates", (107, candidates_columns)),
        (108, "Findings", (203, 8)),
        (109, "Rules", rules_size),
    ):
        if sheet_id not in without:
            body["sheets"].append(
                {
                    "properties": {
                        "sheetId": sheet_id,
                        "title": title,
                        "gridProperties": {"rowCount": rows, "columnCount": columns},
                    }
                }
            )
    return status, body


def _header_rows(
    rules: list[list[Any]] | None = RULES_COLUMN, *, over_values: str = "Percent"
) -> tuple[int, Any]:
    """The recorded header rows with Candidates' and Findings', then `Mine`'s first row, then — with
    ``rules`` — `Rules`' column of labels and the header over its values."""
    status, body = recorded("header_rows")
    body = copy.deepcopy(body)
    tabs, mine = body["valueRanges"][:4], body["valueRanges"][4]
    new = [{"values": [list(LAYOUTS[t].header)]} for t in ("candidates", "findings")]
    ranges = tabs + new + [mine]
    if rules is not None:
        ranges.append({"values": rules} if rules else {})
        ranges.append({"values": [[over_values]]} if over_values else {})
    body["valueRanges"] = ranges
    return status, body


def _user_cells(*cells: Any) -> tuple[int, Any]:
    status, body = recorded("mine_columns")
    body = copy.deepcopy(body)
    body["valueRanges"] += [{"values": [[c]]} if c is not None else {} for c in cells]
    return status, body


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def slept() -> list[float]:
    return []


@pytest.fixture
def iter5(google: FakeGoogle) -> FakeGoogle:
    google.answers["metadata"] = [_metadata()]
    google.answers["header_rows"] = [_header_rows()]
    google.answers["mine_columns"] = [_user_cells(10, 25)]
    return google


def _cells(read: RulesRead) -> dict[str, tuple[Any, str | None]]:
    return {c.rule: (c.value, c.unread) for c in read.cells}


# ------------------------------------------------------------------------- a cycle with all three
def test_a_cycle_with_the_three_tabs_is_nine_requests_rules_read_with_mine(iter5, slept):
    sheets = sheets_on(iter5, slept, IDS)

    mine, rules = sheets.read_mine(), sheets.read_rules()
    # Iter 5's tabs and Iter 6's: the Sold tab is the post-sale watch's test (test_sold_tab.py),
    # the Progress tab portfolio progress's (test_progress_tab.py).
    outcomes = [sheets.write(content(tab)) for tab in LAYOUTS if tab not in ("sold", "progress")]

    assert mine.reason is None and len(mine.rows or ()) == 6
    assert _cells(rules) == {"MAX_PER_COMPANY": (10, None), "MAX_PER_INDUSTRY": (25, None)}
    assert all(o.written for o in outcomes)
    assert iter5.kinds() == ["metadata", "header_rows", "mine_columns"] + ["write"] * 6
    assert sheets.requests_sent == 9  # PRD N6, with Candidates and Findings


def test_the_survey_asks_for_rules_labels_and_then_only_the_cells_beside_them(iter5, slept):
    sheets = sheets_on(iter5, slept, IDS)
    sheets.read_rules()

    _, headers, user = iter5.calls
    assert headers["params"]["ranges"] == [
        "'Positions'!A3:P3",
        "'Scorecard'!A3:B3",
        "'Log'!A2:F2",
        "'Calendar'!A5:E5",
        "'Candidates'!A7:AG7",
        "'Findings'!A3:H3",
        "'Mine'!1:1",
        "'Rules'!A:A",
        "'Rules'!B1",
    ]
    assert user["params"]["ranges"] == ["'Mine'!A2:A", "'Mine'!C2:C", "'Rules'!B2", "'Rules'!B3"]
    assert user["params"]["majorDimension"] == "COLUMNS"


def test_labels_are_found_wherever_they_stand_in_column_a(iter5, slept):
    iter5.answers["header_rows"] = [
        _header_rows([[], ["  Max per industry % "], ["a note"], [], ["Max per company %"]])
    ]
    sheets = sheets_on(iter5, slept, IDS)

    rules = sheets.read_rules()

    assert iter5.calls[2]["params"]["ranges"][2:] == ["'Rules'!B5", "'Rules'!B2"]
    assert _cells(rules) == {"MAX_PER_COMPANY": (10, None), "MAX_PER_INDUSTRY": (25, None)}


@pytest.mark.parametrize(
    ("over_values", "reads"), [("Rule", 'reads "Rule"'), ("", "is empty"), ("Note", 'reads "Note"')]
)
def test_a_column_inserted_or_moved_beside_the_labels_leaves_both_rules_unread(
    iter5, slept, over_values, reads
):
    # The values are never read from a column that is not theirs: a cleared rule would follow.
    iter5.answers["header_rows"] = [_header_rows(over_values=over_values)]
    iter5.answers["mine_columns"] = [recorded("mine_columns")]
    sheets = sheets_on(iter5, slept, IDS)

    rules = sheets.read_rules()

    assert {c.unread for c in rules.cells} == {
        f'layout changed: B1 of Rules {reads} where the template has "Percent"'
    }
    assert iter5.calls[2]["params"]["ranges"] == ["'Mine'!A2:A", "'Mine'!C2:C"]


def test_a_cleared_cell_reads_as_nothing(iter5, slept):
    iter5.answers["mine_columns"] = [_user_cells(None, "")]

    rules = sheets_on(iter5, slept, IDS).read_rules()

    assert _cells(rules) == {"MAX_PER_COMPANY": (None, None), "MAX_PER_INDUSTRY": ("", None)}


@pytest.mark.parametrize(
    ("column", "company", "industry"),
    [
        (
            [["Max per industry %"]],
            'no cell labelled "Max per company %" in column A of Rules',
            None,
        ),
        (
            [["Max per company %"], ["Max per company %"], ["Max per industry %"]],
            '2 cells labelled "Max per company %" in column A of Rules',
            None,
        ),
        (
            [],
            'no cell labelled "Max per company %" in column A of Rules',
            'no cell labelled "Max per industry %" in column A of Rules',
        ),
    ],
)
def test_a_label_missing_or_typed_twice_leaves_its_rule_unread(
    iter5, slept, column, company, industry
):
    iter5.answers["header_rows"] = [_header_rows(column)]
    iter5.answers["mine_columns"] = [_user_cells(*([25] if industry is None else []))]

    rules = sheets_on(iter5, slept, IDS).read_rules()

    got = _cells(rules)
    assert got["MAX_PER_COMPANY"] == (None, company)
    assert got["MAX_PER_INDUSTRY"] == ((25, None) if industry is None else (None, industry))


def test_rules_missing_is_unread_with_the_reason_and_everything_else_goes_on(iter5, slept):
    iter5.answers["metadata"] = [_metadata(without=(109,))]
    iter5.answers["header_rows"] = [_header_rows(None)]
    iter5.answers["mine_columns"] = [recorded("mine_columns")]
    sheets = sheets_on(iter5, slept, IDS)

    rules = sheets.read_rules()

    assert rules == RulesRead.not_read("no tab with id 109 in the spreadsheet")
    assert sheets.read_mine().reason is None
    assert sheets.write(content("candidates")).written


def test_rules_too_narrow_to_hold_its_values_is_not_asked_for(iter5, slept):
    # A range past a tab's edge would fail the whole request, every tab with it.
    iter5.answers["metadata"] = [_metadata(rules_size=(50, 1))]
    iter5.answers["header_rows"] = [_header_rows(None)]
    iter5.answers["mine_columns"] = [recorded("mine_columns")]
    sheets = sheets_on(iter5, slept, IDS)

    rules = sheets.read_rules()

    assert {c.unread for c in rules.cells} == {
        "Rules has 1 columns and 50 rows: a label and the value beside it need two columns"
    }
    assert "'Rules'!A:A" not in iter5.calls[1]["params"]["ranges"]


def test_rules_unreadable_with_mines_columns_unread_alike(iter5, slept):
    iter5.answers["mine_columns"] = [answer(403, "The caller does not have permission")]
    sheets = sheets_on(iter5, slept, IDS)

    rules = sheets.read_rules()

    reason = "Google refused the request: 403 The caller does not have permission"
    assert {c.unread for c in rules.cells} == {reason}
    assert sheets.read_mine().reason == reason
    assert iter5.kinds().count("mine_columns") == 1  # one request for both, asked once


def test_rules_read_when_mine_has_no_row_under_its_header(iter5, slept):
    status, body = _metadata()
    for s in body["sheets"]:
        if s["properties"]["sheetId"] == 106:
            s["properties"]["gridProperties"]["rowCount"] = 1
    iter5.answers["metadata"] = [(status, body)]
    iter5.answers["mine_columns"] = [(200, {"valueRanges": [{"values": [[10]]}, {}]})]
    sheets = sheets_on(iter5, slept, IDS)

    assert sheets.read_mine().rows == ()
    assert _cells(sheets.read_rules()) == {
        "MAX_PER_COMPANY": (10, None),
        "MAX_PER_INDUSTRY": (None, None),
    }
    assert iter5.calls[2]["params"]["ranges"] == ["'Rules'!B2", "'Rules'!B3"]


def test_nothing_of_either_user_tab_to_ask_sends_no_request(iter5, slept):
    status, body = _metadata(without=(109,))
    body["sheets"] = [s for s in body["sheets"] if s["properties"]["sheetId"] != 106]
    iter5.answers["metadata"] = [(status, body)]
    status, rows = _header_rows(None)
    rows["valueRanges"] = rows["valueRanges"][:6]
    iter5.answers["header_rows"] = [(status, rows)]
    sheets = sheets_on(iter5, slept, IDS)

    assert sheets.read_rules().read is False
    assert "mine_columns" not in iter5.kinds()


def test_without_a_rules_id_the_client_says_which_setting(google, slept):
    rules = sheets_on(google, slept).read_rules()  # TABS names no rules_tab_id

    assert {c.unread for c in rules.cells} == {"no tab id in the settings: sheets.rules_tab_id"}
    assert len(google.calls[2]["params"]["ranges"]) == 2  # Mine's two columns only


def test_the_survey_failing_leaves_rules_unread_with_googles_reason(google, slept):
    google.answers["metadata"] = [answer(404, "Gone")]

    rules = sheets_on(google, slept, IDS).read_rules()

    assert {c.unread for c in rules.cells} == {"Google refused the request: 404 Gone"}


def test_the_header_rows_failing_leaves_rules_unread(iter5, slept):
    iter5.answers["header_rows"] = [answer(400, "Bad")]

    assert {c.unread for c in sheets_on(iter5, slept, IDS).read_rules().cells} == {
        "Google refused the request: 400 Bad"
    }


def test_no_spreadsheet_reads_no_rules():
    assert NoSpreadsheet("no spreadsheet").read_rules() == RulesRead.not_read("no spreadsheet")
    assert RulesRead.not_read("x").cells[0] == RuleCell(rule="MAX_PER_COMPANY", unread="x")


# ------------------------------------------------------------------------- the two tabs written
def test_candidates_and_findings_are_checked_by_their_header_rows(iter5, slept):
    status, body = _header_rows()
    candidates = list(LAYOUTS["candidates"].header)
    candidates[candidates.index("Portfolio")] = "Room"
    body["valueRanges"][4] = {"values": [candidates]}
    iter5.answers["header_rows"] = [(status, body)]
    sheets = sheets_on(iter5, slept, IDS)

    assert sheets.write(content("candidates")).reason == (
        'layout changed: T7 reads "Room" where the template has "Portfolio"'
    )
    assert sheets.write(content("findings")).written


# The Candidates header of template v1, as the owner's copy holds it until drop 1's deploy.
TEMPLATE_V1 = [
    "Symbol", "Company", "Industry", "Market value", "P/E", "P/FCF", "Return on capital", "Margin",
    "Margin 5y avg", "Net debt / EBITDA", "FCF years", "Revenue 5y", "Warning signs",
    "Insider buys 90d", "Next earnings", "Portfolio", "New", "10-K", "Newest filed", "Figures from",
    "Summary", "template v1",
]  # fmt: skip


TEMPLATE_V2 = [
    *LAYOUTS["candidates"].header[: LAYOUTS["candidates"].header.index("Report")], "template v2"
]


def test_the_candidates_header_of_template_v3_passes_the_check(iter5, slept):
    sheets = sheets_on(iter5, slept, IDS)
    outcome = sheets.write(content("candidates"))
    assert outcome.written and outcome.reason is None
    assert LAYOUTS["candidates"].header[-1] == "template v3"
    assert TEMPLATE_V2[-2:] == ["Summary", "template v2"] and len(TEMPLATE_V2) == 26


@pytest.mark.parametrize(
    ("header", "columns", "reason"),
    [
        # A copy as the v1 template built it: 22 columns, A to V, so its header is not even asked.
        (None, 22, "layout changed: 22 columns where the template has 33"),
        # As drop 1 left it: 26 columns, A to Z.
        (None, 26, "layout changed: 26 columns where the template has 33"),
        # Seven columns added, the header row not yet rewritten: the first name that differs.
        (
            [*TEMPLATE_V2, *[None] * 7],
            33,
            'layout changed: Z7 reads "template v2" where the template has "Report"',
        ),
        (
            [*TEMPLATE_V1, *[None] * 11],
            33,
            'layout changed: L7 reads "Revenue 5y" where the template has "Revenue 1y"',
        ),
        # The new names typed, the version cell left as it was.
        (
            [*LAYOUTS["candidates"].header[:-1], "template v2"],
            33,
            'layout changed: AG7 reads "template v2" where the template has "template v3"',
        ),
    ],
)
def test_a_candidates_header_at_an_older_template_is_not_written_into_shifted_columns(
    google, slept, header, columns, reason
):
    # candidates-additions AC-17: the tab is passed over with "layout changed" (Iter 6 AC-23), never
    # written under the old columns, and the other tabs are written all the same.
    status, body = _header_rows()
    if header is None:
        del body["valueRanges"][4]  # a tab too narrow for its header is not asked for it
    else:
        body["valueRanges"][4] = {"values": [header]}
    google.answers["metadata"] = [_metadata(candidates_columns=columns)]
    google.answers["header_rows"] = [(status, body)]
    google.answers["mine_columns"] = [_user_cells(10, 25)]
    sheets = sheets_on(google, slept, IDS)

    outcome = sheets.write(content("candidates"))

    assert not outcome.written and outcome.reason == reason
    assert sheets.write(content("findings")).written
    assert sheets.write(content("log")).written
    assert google.kinds().count("write") == 2


def test_a_tab_of_iter_5_without_an_id_is_not_written_by_the_client_and_says_which(google, slept):
    # The cycle passes over it before asking (publish.skipped); the client still says why.
    assert sheets_on(google, slept).write(content("candidates")).reason == (
        "no tab id in the settings: sheets.candidates_tab_id"
    )
    assert "'Candidates'!A7:AG7" not in google.calls[1]["params"]["ranges"]
