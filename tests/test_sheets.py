"""The sheets client (Iter 6 t08), on Google's answers recorded from the development spreadsheet.

``tests/fixtures/sheets/`` holds what Google answered the client's own requests
(``scripts/proofs/record_sheets.py``). The tests run the whole stack — ``Sheets`` over
``GspreadApi`` over gspread's lower-level client — on a session that replays those answers, so
what gspread makes of them is tested too; a test changes an answer only where it says so.
"""

from __future__ import annotations

import ast
import copy
import json
from http.client import RemoteDisconnected
from pathlib import Path
from typing import Any

import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth.exceptions import RefreshError, TransportError
from gspread.http_client import HTTPClient
from structlog.testing import capture_logs

from trading_agent.config import SheetsConfig
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.layout import LAYOUTS
from trading_agent.sheets import (
    GspreadApi,
    KeyRefused,
    MineRead,
    Sheets,
    connect,
)
from trading_agent.sheets.api import SCOPES, TIMEOUT_S
from trading_agent.sheets.client import _column, write_request
from trading_agent.state.store import Tab
from trading_agent.trailing import resolve

FIXTURES = Path(__file__).parent / "fixtures" / "sheets"
TABS = SheetsConfig(
    positions_tab_id=101,
    scorecard_tab_id=103,
    log_tab_id=104,
    calendar_tab_id=105,
    mine_tab_id=106,
)
ALL_TABS: tuple[Tab, ...] = ("positions", "scorecard", "log", "calendar")
# The retired Congress tab (ADR 0019): still in the template's copy until the user deletes it.
CONGRESS_TAB_ID = 102


def recorded(name: str) -> tuple[int, Any]:
    record = json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))
    return record["status"], record["body"]


class FakeGoogle(requests.Session):
    """Answers each kind of request from its queue — the recorded answer unless a test says
    otherwise; the last answer of a queue stands for every later request — and keeps every call."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []
        self.answers: dict[str, list[Any]] = {
            "metadata": [recorded("metadata")],
            "header_rows": [recorded("header_rows")],
            "mine_columns": [recorded("mine_columns")],
            "write": [recorded("write_log")],
        }

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        params = kwargs.get("params") or {}
        if method.upper() == "POST":
            kind = "write"
        elif "values:batchGet" in url:
            kind = "mine_columns" if params.get("majorDimension") == "COLUMNS" else "header_rows"
        else:
            kind = "metadata"
        self.calls.append({"kind": kind, "url": url, **kwargs})
        queue = self.answers[kind]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, BaseException):
            raise answer
        status, body = answer
        response = requests.Response()
        response.status_code = status
        response.url = url
        if isinstance(body, str):
            response._content = body.encode()
            response.headers["Content-Type"] = "text/html"
        else:
            response._content = json.dumps(body).encode()
            response.headers["Content-Type"] = "application/json"
        return response

    def kinds(self) -> list[str]:
        return [c["kind"] for c in self.calls]

    def writes(self) -> list[dict[str, Any]]:
        return [c["json"] for c in self.calls if c["kind"] == "write"]


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def slept() -> list[float]:
    return []


def sheets_on(google: FakeGoogle, slept: list[float], tabs: SheetsConfig = TABS) -> Sheets:
    http = HTTPClient(None, session=google)  # type: ignore[arg-type]
    http.set_timeout(TIMEOUT_S)
    return Sheets(GspreadApi(http, "SPREADSHEET_ID"), tabs, sleep=slept.append)


def content(tab: Tab, rows: tuple[tuple[Any, ...], ...] = ()) -> TabContent:
    lines = tuple(f"line {n}" for n in range(1, LAYOUTS[tab].top_lines + 1))
    return TabContent(tab=tab, lines=lines, rows=rows)


def header_rows_with(tab_index: int, row: list[Any]) -> tuple[int, Any]:
    status, body = recorded("header_rows")
    body = copy.deepcopy(body)
    body["valueRanges"][tab_index]["values"] = [row]
    return status, body


def metadata_without(
    *ids: int,
    retitle: dict[int, str] | None = None,
    size: dict[int, tuple[int, int]] | None = None,
) -> tuple[int, Any]:
    """The recorded tabs, less ``ids``, with titles and (rows, columns) changed as given."""
    status, body = recorded("metadata")
    body = copy.deepcopy(body)
    body["sheets"] = [s for s in body["sheets"] if s["properties"]["sheetId"] not in ids]
    for s in body["sheets"]:
        props = s["properties"]
        new = (retitle or {}).get(props["sheetId"])
        if new is not None:
            props["title"] = new
        if props["sheetId"] in (size or {}):
            rows, columns = size[props["sheetId"]]
            props["gridProperties"] = {"rowCount": rows, "columnCount": columns}
    return status, body


def answer(status: int, message: str) -> tuple[int, Any]:
    return status, {"error": {"code": status, "message": message, "status": "X"}}


# ------------------------------------------------------------------------- a cycle, recorded
def test_a_whole_cycle_is_seven_requests_mine_read_and_four_tabs_written(google, slept):
    sheets = sheets_on(google, slept)

    mine = sheets.read_mine()
    outcomes = [sheets.write(content(tab)) for tab in ALL_TABS]

    assert mine.reason is None
    assert all(o.written for o in outcomes)
    assert google.kinds() == ["metadata", "header_rows", "mine_columns"] + ["write"] * 4
    assert sheets.requests_sent == 7  # PRD N6
    assert slept == []


def test_the_retired_congress_tab_is_neither_read_nor_written(google, slept):
    # The spreadsheet still has it (the recorded tabs list 102): the agent passes over it (ADR 0019).
    sheets = sheets_on(google, slept)
    sheets.read_mine()
    for tab in ALL_TABS:
        sheets.write(content(tab))

    assert not any("Congress" in r for r in google.calls[1]["params"]["ranges"])
    written = {w["requests"][0]["updateCells"]["range"]["sheetId"] for w in google.writes()}
    assert written == {101, 103, 104, 105}
    assert CONGRESS_TAB_ID not in written
    assert "congress" not in LAYOUTS


def test_the_survey_asks_for_the_tabs_ids_titles_and_sizes_then_every_header_row_at_once(
    google, slept
):
    sheets_on(google, slept).read_mine()

    metadata, headers, mine = google.calls
    assert metadata["params"] == {
        "fields": "sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))"
    }
    assert headers["params"]["ranges"] == [
        "'Positions'!A3:P3",
        "'Scorecard'!A3:B3",
        "'Log'!A2:F2",
        "'Calendar'!A5:E5",
        "'Mine'!1:1",
    ]
    assert headers["params"]["valueRenderOption"] == "UNFORMATTED_VALUE"
    assert mine["params"]["ranges"] == ["'Mine'!A2:A", "'Mine'!C2:C"]
    assert mine["params"]["majorDimension"] == "COLUMNS"
    assert all(c["timeout"] == 20.0 for c in google.calls)


def test_mine_is_read_as_typed_and_its_rows_feed_the_trailing_rules(google, slept):
    mine = sheets_on(google, slept).read_mine()

    assert [(r.symbol, r.value) for r in mine.rows] == [
        ("brk.b", 12),
        ("key", ""),
        ("AAPL", "abc"),
        ("", ""),
        ("MSFT", 0.12),
        (" nuko ", "8,5"),
    ]
    outcome = resolve(["BRK B", "KEY", "AAPL", "MSFT", "NUKO"], mine.rows, {}, 8.0)
    got = {
        r.symbol: (r.in_force.pct, r.refusal.reason if r.refusal else None) for r in outcome.held
    }
    assert got == {
        "BRK B": (12.0, None),
        "KEY": (8.0, None),  # a blank percent: the default
        "AAPL": (8.0, "not_a_number"),
        "MSFT": (8.0, "below_minimum"),  # 12% typed is 0.12 (t01's Findings 4)
        "NUKO": (8.5, None),  # a decimal comma, spaces around the symbol
    }


def test_a_written_tab_is_recorded_as_written(google, slept):
    outcome = sheets_on(google, slept).write(content("log"))

    assert (outcome.tab, outcome.written, outcome.reason) == ("log", True, None)


# ------------------------------------------------------------------------- header rows (AC-23)
def test_a_header_row_with_a_column_inserted_fails_the_tab_before_any_write(google, slept):
    status, body = recorded("header_rows")
    positions = body["valueRanges"][0]["values"][0]
    google.answers["header_rows"] = [header_rows_with(0, ["", *positions[:-1]])]
    sheets = sheets_on(google, slept)

    outcome = sheets.write(content("positions"))

    assert not outcome.written
    assert outcome.reason == 'layout changed: A3 is empty where the template has "Symbol"'
    assert "write" not in google.kinds()
    assert sheets.write(content("log")).written  # the other tabs are written all the same


def test_a_renamed_header_and_a_template_of_another_version_are_layout_changes(google, slept):
    status, body = recorded("header_rows")
    positions = list(body["valueRanges"][0]["values"][0])
    positions[2] = "Dist %"
    log_row = ["Time", "Process", "Level", "Event", "Detail", "template v2"]
    google.answers["header_rows"] = [
        (
            status,
            {
                **body,
                "valueRanges": [
                    {"values": [positions]},
                    *body["valueRanges"][1:2],
                    {"values": [log_row]},
                    *body["valueRanges"][3:],
                ],
            },
        )
    ]
    sheets = sheets_on(google, slept)

    assert sheets.write(content("positions")).reason == (
        'layout changed: C3 reads "Dist %" where the template has "Dist%"'
    )
    assert sheets.write(content("log")).reason == (
        'layout changed: F2 reads "template v2" where the template has "template v1"'
    )
    assert google.kinds().count("write") == 0


def test_a_header_row_missing_its_version_cell_is_a_layout_change(google, slept):
    google.answers["header_rows"] = [
        header_rows_with(2, ["Time", "Process", "Level", "Event", "Detail"])
    ]

    reason = sheets_on(google, slept).write(content("log")).reason

    assert reason == 'layout changed: F2 is empty where the template has "template v1"'


# ------------------------------------------------------------------------- tabs by id (AC-12)
def test_a_tab_id_that_is_gone_fails_that_tab_only_with_a_reason_naming_it(google, slept):
    google.answers["metadata"] = [metadata_without(105)]
    status, body = recorded("header_rows")
    google.answers["header_rows"] = [
        (status, {**body, "valueRanges": body["valueRanges"][:3] + body["valueRanges"][4:]})
    ]
    sheets = sheets_on(google, slept)

    outcomes = {tab: sheets.write(content(tab)) for tab in ALL_TABS}

    assert outcomes["calendar"].reason == "no tab with id 105 in the spreadsheet"
    assert all(outcomes[t].written for t in ALL_TABS if t != "calendar")
    assert "'Calendar'!A5:E5" not in google.calls[1]["params"]["ranges"]


def test_a_renamed_tab_is_still_found_by_its_id_and_its_title_quoted(google, slept):
    google.answers["metadata"] = [metadata_without(retitle={104: "Bob's log"})]
    sheets = sheets_on(google, slept)

    assert sheets.write(content("log")).written
    assert "'Bob''s log'!A2:F2" in google.calls[1]["params"]["ranges"]


def test_a_tab_without_an_id_in_the_settings_is_not_written_and_says_which(google, slept):
    tabs = TABS.model_copy(update={"scorecard_tab_id": None})
    sheets = sheets_on(google, slept, tabs)

    assert sheets.write(content("scorecard")).reason == (
        "no tab id in the settings: sheets.scorecard_tab_id"
    )


def test_no_tab_found_at_all_asks_for_no_header_rows(google, slept):
    google.answers["metadata"] = [(200, {"sheets": []})]
    sheets = sheets_on(google, slept)

    assert not sheets.write(content("log")).written
    assert sheets.read_mine().reason == "no tab with id 106 in the spreadsheet"
    assert google.kinds() == ["metadata"]


def test_a_tab_deleted_after_the_survey_fails_with_googles_words_and_is_not_retried(google, slept):
    google.answers["write"] = [recorded("write_gone_tab")]
    sheets = sheets_on(google, slept)

    outcome = sheets.write(content("log"))

    assert outcome.reason == (
        "Google refused the request: 400 Invalid requests[0].updateCells: No grid with id: "
        "2000000000"
    )
    assert google.kinds().count("write") == 1
    assert slept == []


# ------------------------------------------------------------------------- Mine (AC-06, AC-23)
def test_mine_missing_is_not_read_with_the_reason_and_the_tabs_are_written(google, slept):
    google.answers["metadata"] = [metadata_without(106)]
    status, body = recorded("header_rows")
    google.answers["header_rows"] = [(status, {**body, "valueRanges": body["valueRanges"][:4]})]
    sheets = sheets_on(google, slept)

    mine = sheets.read_mine()

    assert mine == MineRead(rows=None, reason="no tab with id 106 in the spreadsheet")
    assert "mine_columns" not in google.kinds()
    assert sheets.write(content("positions")).written


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (["Symbol", "Avg Cost", "Trail", "Note"], 'no column headed "Trail %" in row 1 of Mine'),
        (["Ticker", "Trail %"], 'no column headed "Symbol" in row 1 of Mine'),
        (["Symbol", "Trail %", "Symbol"], '2 columns headed "Symbol" in row 1 of Mine'),
        ([], 'no column headed "Symbol" in row 1 of Mine'),
    ],
)
def test_mine_without_its_two_headers_once_each_is_not_read(google, slept, row, reason):
    google.answers["header_rows"] = [header_rows_with(4, row)]

    mine = sheets_on(google, slept).read_mine()

    assert mine == MineRead(rows=None, reason=reason)
    assert "mine_columns" not in google.kinds()


def test_mines_columns_are_found_by_their_headers_wherever_they_stand(google, slept):
    google.answers["header_rows"] = [header_rows_with(4, ["Note", " Trail % ", "", "Symbol"])]

    sheets_on(google, slept).read_mine()

    assert google.calls[2]["params"]["ranges"] == ["'Mine'!D2:D", "'Mine'!B2:B"]


def test_mine_with_no_rows_and_columns_of_unequal_length(google, slept):
    google.answers["mine_columns"] = [(200, {"valueRanges": [{"values": [["AAPL", "MSFT"]]}, {}]})]

    mine = sheets_on(google, slept).read_mine()

    assert [(r.symbol, r.value) for r in mine.rows] == [("AAPL", None), ("MSFT", None)]


def test_mine_unreadable_is_not_read_with_googles_reason(google, slept):
    google.answers["mine_columns"] = [answer(403, "The caller does not have permission")]

    mine = sheets_on(google, slept).read_mine()

    assert mine.reason == "Google refused the request: 403 The caller does not have permission"


# ------------------------------------------------------------- the post-sale watch (ADR 0024)
SOLD_HEADER = ["Symbol", "Avg Cost", "Trail %", "Note", "Sold at"]


def test_without_a_sold_at_column_nothing_is_watched_and_nothing_said(google, slept):
    # The recorded `Mine`: Symbol, Avg Cost, Trail %, Note — two columns read, as before.
    mine = sheets_on(google, slept).read_mine()

    assert (mine.sold, mine.sold_reason) == (None, None)
    assert google.calls[2]["params"]["ranges"] == ["'Mine'!A2:A", "'Mine'!C2:C"]


@pytest.mark.parametrize(
    "header", [SOLD_HEADER, ["Symbol", "Trail %", "Note", "Sold at"]], ids=["with-cost", "alone"]
)
def test_with_a_sold_at_column_the_sale_price_is_read_in_the_same_request(google, slept, header):
    # Avg Cost is no longer read, there or not (ADR 0027): the cost is the broker's.
    google.answers["header_rows"] = [header_rows_with(4, header)]
    google.answers["mine_columns"] = [
        (
            200,
            {
                "valueRanges": [
                    {"values": [["RUNE", "WEBO", "nuko", "CEZ"]]},
                    {"values": [["", 12]]},
                    {"values": [["225,50", "", 140, "no"]]},
                ]
            },
        )
    ]

    mine = sheets_on(google, slept).read_mine()

    sold_at = "E" if header == SOLD_HEADER else "D"
    trail = "C" if header == SOLD_HEADER else "B"
    assert google.calls[2]["params"]["ranges"] == [
        "'Mine'!A2:A", f"'Mine'!{trail}2:{trail}", f"'Mine'!{sold_at}2:{sold_at}",
    ]  # fmt: skip
    assert google.kinds().count("mine_columns") == 1
    assert [(r.symbol, r.value) for r in mine.rows] == [
        ("RUNE", ""),
        ("WEBO", 12),
        ("nuko", None),
        ("CEZ", None),
    ]
    assert [(c.symbol, c.sold_at) for c in mine.sold] == [
        ("RUNE", "225,50"),
        ("WEBO", ""),
        ("nuko", 140),
        ("CEZ", "no"),
    ]
    assert mine.sold_reason is None


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (
            ["Symbol", "Avg Cost", "Trail %", "Sold at", "Sold at"],
            '2 columns headed "Sold at" in row 1 of Mine',
        ),
    ],
)
def test_two_sold_at_columns_are_not_read_and_the_percents_are(
    google, slept, row, reason
):
    google.answers["header_rows"] = [header_rows_with(4, row)]

    mine = sheets_on(google, slept).read_mine()

    assert mine.rows is not None and mine.reason is None
    assert (mine.sold, mine.sold_reason) == (None, reason)
    assert len(google.calls[2]["params"]["ranges"]) == 2


def test_with_no_row_under_the_header_a_sold_at_column_is_an_empty_list(google, slept):
    google.answers["metadata"] = [metadata_without(retitle={}, size={106: (1, 5)})]
    google.answers["header_rows"] = [header_rows_with(4, SOLD_HEADER)]

    mine = sheets_on(google, slept).read_mine()

    assert (mine.rows, mine.sold, mine.sold_reason) == ((), (), None)
    assert "mine_columns" not in google.kinds()


def test_sale_prices_are_read_only_with_mine():
    with pytest.raises(ValueError, match="only with Mine"):
        MineRead(rows=None, reason="not read", sold=())
    with pytest.raises(ValueError, match="or not read with a reason"):
        MineRead(rows=(), sold=(), sold_reason="both")


def test_mine_read_or_not_read_never_both():
    with pytest.raises(ValueError, match="with a reason"):
        MineRead(rows=None)
    with pytest.raises(ValueError, match="with a reason"):
        MineRead(rows=(), reason="both")


# ------------------------------------------------------------------------- the write itself
def test_a_string_beginning_with_equals_plus_minus_or_at_is_sent_as_a_string_value():
    detail = '=HYPERLINK("http://example.invalid","x")'
    row = (46316.5, "cycle", "warning", "+1", detail)
    other = (46316, "-minus", "info", "@at", "plain")

    body = write_request(104, content("log", rows=(row, other)))

    cells = body["requests"][1]["updateCells"]["rows"][0]["values"]
    assert cells[0] == {"userEnteredValue": {"numberValue": 46316.5}}
    assert cells[3] == {"userEnteredValue": {"stringValue": "+1"}}
    assert cells[4] == {"userEnteredValue": {"stringValue": detail}}
    second = body["requests"][1]["updateCells"]["rows"][1]["values"]
    assert second[0] == {"userEnteredValue": {"numberValue": 46316}}
    assert second[1] == {"userEnteredValue": {"stringValue": "-minus"}}
    assert second[3] == {"userEnteredValue": {"stringValue": "@at"}}
    assert "formulaValue" not in json.dumps(body)


@pytest.mark.parametrize("tab", ALL_TABS)
def test_a_write_touches_only_the_agents_ranges_values_only(tab):
    layout = LAYOUTS[tab]
    width = layout.agent_columns
    body = write_request(7, content(tab, rows=(("x",) * width,)))

    lines, rows = (r["updateCells"] for r in body["requests"])
    assert lines["range"] == {
        "sheetId": 7,
        "startRowIndex": 0,
        "endRowIndex": layout.top_lines,
        "startColumnIndex": 0,
        "endColumnIndex": 1,
    }
    assert rows["range"] == {
        "sheetId": 7,
        "startRowIndex": layout.header_row,  # the row under the header, 0-based
        "endRowIndex": layout.last_data_row,
        "startColumnIndex": 0,
        "endColumnIndex": width,
    }
    assert {r["updateCells"]["fields"] for r in body["requests"]} == {"userEnteredValue"}
    assert [list(r) for r in body["requests"]] == [["updateCells"], ["updateCells"]]


def test_empty_cells_are_cleared_and_a_number_must_be_finite():
    row = ("", None, "x", 1, 2.5)
    body = write_request(104, content("log", rows=(row,)))
    assert body["requests"][1]["updateCells"]["rows"][0]["values"][:2] == [{}, {}]
    with pytest.raises(ValueError, match="finite"):
        write_request(104, content("log", rows=(("a", "b", "c", "d", float("nan")),)))


def test_an_empty_line_above_the_table_is_cleared():
    body = write_request(101, TabContent(tab="positions", lines=("Written", ""), rows=()))

    assert body["requests"][0]["updateCells"]["rows"] == [
        {"values": [{"userEnteredValue": {"stringValue": "Written"}}]},
        {"values": [{}]},
    ]
    assert body["requests"][1]["updateCells"]["rows"] == []  # every data row cleared


# ------------------------------------------------------------------------- retries (sad.md §8)
def test_too_many_requests_and_googles_own_trouble_are_asked_again_after_2_and_8_seconds(
    google, slept
):
    google.answers["write"] = [
        answer(429, "Quota exceeded"),
        answer(503, "Unavailable"),
        recorded("write_log"),
    ]
    sheets = sheets_on(google, slept)

    with capture_logs() as logs:
        outcome = sheets.write(content("log"))

    assert outcome.written
    assert slept == [2.0, 8.0]
    assert sheets.requests_sent == 2 + 3  # retries counted
    retried = [e for e in logs if e["event"] == "sheets_request_retried"]
    assert [(e["request"], e["attempt"], e["wait_s"]) for e in retried] == [
        ("write log", 2, 2.0),
        ("write log", 3, 8.0),
    ]
    assert retried[0]["why"] == "Google refused the request: 429 Quota exceeded"
    assert all(e["log_level"] == "warning" for e in retried)


def test_three_failed_attempts_fail_the_tab_naming_them(google, slept):
    google.answers["write"] = [answer(500, "Internal error")]
    sheets = sheets_on(google, slept)

    outcome = sheets.write(content("log"))

    assert outcome.reason == "Google refused the request: 500 Internal error (3 attempts)"
    assert slept == [2.0, 8.0]
    assert google.kinds().count("write") == 3


def test_a_connection_dropped_before_the_answer_and_a_timeout_are_asked_again(google, slept):
    dropped = requests.ConnectionError(RemoteDisconnected("Remote end closed connection"))
    google.answers["metadata"] = [
        dropped,
        requests.ReadTimeout("read timed out"),
        recorded("metadata"),
    ]

    assert sheets_on(google, slept).write(content("log")).written
    assert slept == [2.0, 8.0]


def test_a_502_page_that_is_not_json_is_asked_again(google, slept):
    # gspread reads such an answer as code -1; the client goes by the response's own status.
    google.answers["write"] = [(502, "<html>Bad Gateway</html>"), recorded("write_log")]

    assert sheets_on(google, slept).write(content("log")).written
    assert slept == [2.0]


@pytest.mark.parametrize(("status", "message"), [(400, "Bad"), (403, "No"), (404, "Gone")])
def test_a_refusal_that_will_not_pass_is_not_asked_again(google, slept, status, message):
    google.answers["metadata"] = [answer(status, message)]
    sheets = sheets_on(google, slept)

    outcomes = [sheets.write(content(tab)) for tab in ALL_TABS]

    reason = f"Google refused the request: {status} {message}"
    assert {o.reason for o in outcomes} == {reason}
    assert sheets.read_mine().reason == reason
    assert google.kinds() == ["metadata"]
    assert slept == []


def test_a_spreadsheet_that_does_not_exist_fails_every_tab_with_googles_404(google, slept):
    google.answers["metadata"] = [recorded("no_spreadsheet")]

    reason = sheets_on(google, slept).write(content("positions")).reason

    assert reason == "Google refused the request: 404 Requested entity was not found."


def test_a_refused_key_fails_everything_at_once_and_is_not_asked_again(google, slept):
    google.answers["metadata"] = [RefreshError("invalid_grant: Invalid JWT Signature.")]
    sheets = sheets_on(google, slept)

    outcome = sheets.write(content("log"))

    assert outcome.reason == (
        "the service account's key was refused: invalid_grant: Invalid JWT Signature."
    )
    assert sheets.read_mine().reason == outcome.reason
    assert google.kinds() == ["metadata"]


def test_a_token_refused_for_the_servers_own_trouble_and_a_transport_error_pass(google, slept):
    google.answers["header_rows"] = [
        RefreshError("server error", retryable=True),
        TransportError("connection reset"),
        recorded("header_rows"),
    ]

    assert sheets_on(google, slept).write(content("log")).written
    assert slept == [2.0, 8.0]


def test_header_rows_refused_block_every_tab_and_mine(google, slept):
    # A row past one tab's edge fails the whole request (recorded) — which is why the client never
    # asks for one: the next tests.
    google.answers["header_rows"] = [recorded("row_past_the_edge")]
    sheets = sheets_on(google, slept)

    reason = sheets.write(content("log")).reason
    assert reason == (
        "Google refused the request: 400 Range (Calendar!A106:E106) exceeds grid limits. "
        "Max rows: 105, max columns: 5"
    )
    assert sheets.read_mine().reason == reason


@pytest.mark.parametrize(
    "body",
    [{"sheets": [{"properties": {"title": "no id"}}]}, {"valueRanges": "x"}],
)
def test_an_answer_not_in_the_form_expected_is_a_reason_not_an_exception(google, slept, body):
    if "sheets" in body:
        google.answers["metadata"] = [(200, body)]
    else:
        google.answers["header_rows"] = [(200, body)]

    reason = sheets_on(google, slept).write(content("log")).reason

    assert reason == "Google's answer was not in the form expected"


def test_an_answer_with_too_few_ranges_is_not_in_the_form_expected(google, slept):
    google.answers["mine_columns"] = [(200, {"valueRanges": [{}]})]

    assert sheets_on(google, slept).read_mine().reason == (
        "Google's answer was not in the form expected"
    )


def test_googles_long_message_is_kept_on_one_line_and_trimmed(google, slept):
    google.answers["write"] = [answer(400, "a\n  b " + "x" * 300)]

    reason = sheets_on(google, slept).write(content("log")).reason

    assert reason.startswith("Google refused the request: 400 a b xxx")
    assert reason.endswith("…")
    assert len(reason) == len("Google refused the request: 400 ") + 200


# ------------------------------------------------------------------------- a tab's size
def test_a_tab_with_a_column_deleted_fails_alone_and_its_header_is_not_asked(google, slept):
    google.answers["metadata"] = [metadata_without(size={105: (105, 4)})]
    status, body = recorded("header_rows")
    google.answers["header_rows"] = [
        (status, {**body, "valueRanges": body["valueRanges"][:3] + body["valueRanges"][4:]})
    ]
    sheets = sheets_on(google, slept)

    outcomes = {tab: sheets.write(content(tab)) for tab in ALL_TABS}

    assert outcomes["calendar"].reason == "layout changed: 4 columns where the template has 5"
    assert all(outcomes[t].written for t in ALL_TABS if t != "calendar")
    assert "'Calendar'!A5:E5" not in google.calls[1]["params"]["ranges"]


def test_a_tab_too_short_to_hold_its_header_fails_alone(google, slept):
    google.answers["metadata"] = [metadata_without(size={105: (4, 5)})]
    status, body = recorded("header_rows")
    google.answers["header_rows"] = [
        (status, {**body, "valueRanges": body["valueRanges"][:3] + body["valueRanges"][4:]})
    ]

    reason = sheets_on(google, slept).write(content("calendar")).reason

    assert reason == "layout changed: 4 rows, and the header is row 5"


def test_a_tab_with_a_data_row_deleted_is_written_while_its_rows_fit(google, slept):
    google.answers["metadata"] = [metadata_without(size={104: (501, 6)})]
    sheets = sheets_on(google, slept)
    row = (46316.5, "cycle", "info", "run_finished", "ok")

    assert sheets.write(content("log", rows=(row,) * 3)).written
    sent = google.writes()[0]["requests"][1]["updateCells"]["range"]
    assert (sent["startRowIndex"], sent["endRowIndex"]) == (2, 501)  # to the tab's last row

    full = sheets.write(content("log", rows=(row,) * 500))
    assert full.reason == (
        "layout changed: room for 499 rows under the header, 500 to write; the template has 500"
    )
    assert len(google.writes()) == 1


def test_mine_with_no_row_under_its_header_is_read_as_empty_without_asking(google, slept):
    google.answers["metadata"] = [metadata_without(size={106: (1, 8)})]

    mine = sheets_on(google, slept).read_mine()

    assert mine == MineRead(rows=())
    assert "mine_columns" not in google.kinds()


def test_a_tab_on_its_own_chart_has_no_grid_and_is_a_layout_change(google, slept):
    status, body = recorded("metadata")
    body = copy.deepcopy(body)
    for s in body["sheets"]:
        if s["properties"]["sheetId"] == 103:
            del s["properties"]["gridProperties"]
    google.answers["metadata"] = [(status, body)]
    status, rows = recorded("header_rows")
    google.answers["header_rows"] = [
        (status, {**rows, "valueRanges": rows["valueRanges"][:1] + rows["valueRanges"][2:]})
    ]

    reason = sheets_on(google, slept).write(content("scorecard")).reason

    assert reason == "layout changed: 0 columns where the template has 2"


# ------------------------------------------------------------------------- what a tab holds
def test_a_number_that_is_not_finite_fails_its_tab_only(google, slept):
    sheets = sheets_on(google, slept)

    bad = sheets.write(content("log", rows=(("a", "b", "c", "d", float("nan")),)))

    assert bad.reason == "not written: a cell's number is finite, not nan"
    assert sheets.write(content("positions")).written
    assert google.kinds().count("write") == 1


# ------------------------------------------------------------------------- Google down
def test_once_a_request_fails_after_every_attempt_the_rest_are_not_sent(google, slept):
    google.answers["mine_columns"] = [requests.ReadTimeout("read timed out")]
    sheets = sheets_on(google, slept)

    mine = sheets.read_mine()
    outcomes = [sheets.write(content(tab)) for tab in ALL_TABS]

    assert mine.reason == "Google did not answer: ReadTimeout: read timed out (3 attempts)"
    assert {o.reason for o in outcomes} == {
        "not asked, since an earlier request failed: "
        "Google did not answer: ReadTimeout: read timed out (3 attempts)"
    }
    assert google.kinds() == ["metadata", "header_rows"] + ["mine_columns"] * 3
    assert slept == [2.0, 8.0]
    assert sheets.requests_sent == 5


def test_a_refusal_for_one_tab_does_not_stop_the_others(google, slept):
    google.answers["write"] = [recorded("write_gone_tab"), recorded("write_log")]
    sheets = sheets_on(google, slept)

    assert not sheets.write(content("log")).written
    assert sheets.write(content("positions")).written


@pytest.mark.parametrize(
    "failure",
    [
        requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead"),
        requests.exceptions.ContentDecodingError("cannot decode"),
    ],
)
def test_a_connection_that_breaks_mid_answer_is_asked_again(google, slept, failure):
    google.answers["metadata"] = [failure, recorded("metadata")]

    assert sheets_on(google, slept).write(content("log")).written
    assert slept == [2.0]


def test_an_answer_of_200_that_is_not_json_is_asked_again_then_fails(google, slept):
    google.answers["metadata"] = [(200, "<html>a proxy's page</html>")]

    reason = sheets_on(google, slept).write(content("log")).reason

    assert reason.startswith("Google did not answer: JSONDecodeError")
    assert reason.endswith("(3 attempts)")


def test_the_spreadsheet_id_never_reaches_a_reason_or_a_log_line(google, slept):
    url = "/v4/spreadsheets/SPREADSHEET_ID?fields=sheets.properties"
    google.answers["metadata"] = [
        requests.ConnectionError(
            f"HTTPSConnectionPool(host='x'): Max retries exceeded with url: {url}"
        )
    ]

    with capture_logs() as logs:
        reason = sheets_on(google, slept).write(content("log")).reason

    assert "SPREADSHEET_ID" not in reason
    assert "/v4/spreadsheets/<spreadsheet>?fields" in reason
    assert all("SPREADSHEET_ID" not in e["why"] for e in logs)


def test_a_refused_token_is_worded_by_google_auth_s_words_alone(google, slept):
    data = {"error": "invalid_grant", "error_description": "Invalid JWT Signature."}
    google.answers["metadata"] = [RefreshError("invalid_grant: Invalid JWT Signature.", data)]

    reason = sheets_on(google, slept).write(content("log")).reason

    assert reason == "the service account's key was refused: invalid_grant: Invalid JWT Signature."


# ------------------------------------------------------------------------- the key (connect)
def _key_file(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    info = {
        "type": "service_account",
        "project_id": "test",
        "private_key_id": "0",
        "private_key": pem,
        "client_email": "agent@test.invalid",
        "client_id": "0",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    path = tmp_path / "key.json"
    path.write_text(json.dumps(info))
    return path


def test_connect_asks_for_the_spreadsheets_scope_only_with_a_20_second_timeout(tmp_path):
    api = connect(_key_file(tmp_path), "SPREADSHEET_ID")

    http = api._http
    assert http.auth.scopes == ["https://www.googleapis.com/auth/spreadsheets"]
    assert SCOPES == ("https://www.googleapis.com/auth/spreadsheets",)
    assert http.timeout == 20.0


def test_a_key_file_missing_or_unreadable_is_refused_without_its_content(tmp_path):
    with pytest.raises(KeyRefused, match=r"cannot be read \(FileNotFoundError\)"):
        connect(tmp_path / "missing.json", "SPREADSHEET_ID")
    for text in ("[1, 2]", '"abc"', "not json"):
        wrong = tmp_path / "wrong.json"
        wrong.write_text(text)
        with pytest.raises(KeyRefused, match="cannot be read"):
            connect(wrong, "SPREADSHEET_ID")
    secret = tmp_path / "secret.json"
    secret.write_text('{"type": "service_account", "private_key": "SECRET-CONTENT"}')
    with pytest.raises(KeyRefused) as refused:
        connect(secret, "SPREADSHEET_ID")
    assert "SECRET" not in refused.value.reason


@pytest.mark.parametrize(("number", "letters"), [(1, "A"), (26, "Z"), (27, "AA"), (53, "BA")])
def test_column_letters(number, letters):
    assert _column(number) == letters


# ------------------------------------------------------------------------- the boundary
SRC = Path(__file__).resolve().parents[1] / "src" / "trading_agent"
GOOGLE_CLIENTS = {"gspread", "google", "requests"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found & GOOGLE_CLIENTS


def test_google_and_its_clients_are_imported_nowhere_but_the_sheets_package():
    importers = {str(p.relative_to(SRC)): _imports(p) for p in SRC.rglob("*.py") if _imports(p)}

    assert importers, "the scan found nothing: it would pass whatever the code did"
    assert all(name.startswith("sheets/") for name in importers), sorted(importers)
