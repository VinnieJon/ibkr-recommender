"""The spreadsheet template: built on a new spreadsheet, and the proofs on a development one.

Not part of the agent: it lives outside ``src/`` and nothing imports it. Its key is the service
account's JSON key, and the spreadsheet must be shared with that account as Editor.

``build`` lays the template out as ``contracts/sheets-template.md`` gives it — the header rows from
``dashboard.layout``, so the two cannot drift — with the template's own formulas, formats, colours
and charts: the one place anything writes a format. All ten tabs: the eight the agent writes and the
user's own two, Mine and Rules. It ends by printing the tab ids for the settings' ``sheets:``.
**Building replaces every tab of the spreadsheet, data included**: run it on a new, empty one (the
public runbook, § The spreadsheet). The first template was proven in Iter 6 t01, on a development
spreadsheet; Sold and Progress were added for the public copy (public-copy t01).

``prove`` checks what the contract relies on (t01's list) on a scratch tab and on test holdings,
on a template built afresh, then rebuilds it to leave it clean, whatever happened. ``compare`` holds
a copy of the spreadsheet against the original, tab by tab, by id. Both exit 1 when a check fails.
``build`` and ``prove`` refuse a spreadsheet whose ``Mine`` holds anything but the proof's own
holdings: a working spreadsheet, shared with this account by mistake, would lose every tab.

    python -I scripts/proofs/sheets_template.py build   SPREADSHEET_ID KEY_FILE
    python -I scripts/proofs/sheets_template.py prove   SPREADSHEET_ID KEY_FILE
    python -I scripts/proofs/sheets_template.py compare SPREADSHEET_ID COPY_ID KEY_FILE
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import gspread
from gspread.exceptions import APIError

from trading_agent.candidates.rules import RULE_LABELS
from trading_agent.dashboard.layout import LAYOUTS, TabLayout
from trading_agent.sheets.client import RULES_VALUES_HEADER
from trading_agent.state.store import MAX_RULE_PCT, MIN_RULE_PCT, Tab
from trading_agent.trailing import MINE_MAX_PCT, MINE_MIN_PCT, normalize_symbol

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]  # nothing else: no Drive (research §2)

# The tabs' ids, fixed so a rebuilt development spreadsheet and the owner's copy carry the same
# ones into the settings (`sheets.*_tab_id`). Ordered as the owner reads them on the phone. 102 was
# the Congress tab's, retired with congressional trades on 2026-10-24 (ADR 0019): a template built
# now has no such tab, and the id is not given to another.
TAB_IDS: dict[str, int] = {
    "Positions": 101,
    "Mine": 106,
    "Calendar": 105,
    "Scorecard": 103,
    "Log": 104,
    # Iter 5 (candidates t12): two tabs the agent writes, and Rules, the user's.
    "Candidates": 107,
    "Findings": 108,
    "Rules": 109,
    # The post-sale watch (ADR 0024) and portfolio progress (ADR 0027): the owner's copy got them
    # by hand; a template built from here lays them out as the contract gives them.
    "Sold": 110,
    "Progress": 111,
}
LAYOUT_OF: dict[str, Tab] = {"Positions": "positions", "Scorecard": "scorecard", "Log": "log",
                             "Calendar": "calendar", "Candidates": "candidates",
                             "Findings": "findings", "Sold": "sold", "Progress": "progress"}
# Each tab's line in the settings (`config/settings.yaml`, `sheets:`), printed after a build.
SETTING_OF: dict[str, str] = {title: f"{title.lower()}_tab_id" for title in TAB_IDS}
PROOF_ID = 990
BUILD_ID = 999

MINE_HEADER = ("Symbol", "Avg Cost", "Trail %", "Note", "Sold at")
MINE_ROWS = 500
MINE_COLUMNS = 8  # room for the owner's own columns

# Rules: a label in column A, the user's value beside it in B, what it means in C (the contract's
# § Rules — the user's). The agent finds the labels, so rows may move; the template puts them here.
RULES_HEADER = ("Rule", RULES_VALUES_HEADER, "What it means")
RULES_ROWS = 20
RULES_MEANING: dict[str, str] = {
    "MAX_PER_COMPANY": "The most one company may be of the paper account's holdings at market "
                       "value. A plain number: 10 for 10%. Empty: no limit.",
    "MAX_PER_INDUSTRY": "The most one industry — the SIC's major group — may be of them. A plain "
                        "number: 25 for 25%. Empty: no limit.",
}



def spaces() -> str:
    r"""Python's `\s`, which the agent's rule uses, spelled out for Sheets: its `\s` is the ASCII
    five and it knows no `\p{Z}` (the proof). So a symbol pasted with a no-break space is one stock
    to both."""
    runs: list[list[int]] = []
    for c in (c for c in range(sys.maxunicode + 1) if re.match(r"\s", chr(c))):
        if runs and c == runs[-1][1] + 1:
            runs[-1][1] = c
        else:
            runs.append([c, c])
    return "[" + "".join(f"\\x{{{a:X}}}" + ("" if a == b else f"-\\x{{{b:X}}}") for a, b in runs) + "]+"


SPACES = spaces()


def key(ref: str) -> str:
    """The agent's symbol rule (t04) as a formula: `BRK.B`, `brk-b` and `BRK B` are one stock."""
    return 'UPPER(TRIM(REGEXREPLACE(REGEXREPLACE(' + ref + ',"[./-]"," "),"' + SPACES + '"," ")))'


def mine_row(n: int) -> str:
    """Row ``n``'s stock on Mine, by KEY(): whole columns, row 1 left out — the header is never a
    stock, and a range starting at row 2 would slip to row 3 when a row goes in under the header."""
    keys = f'ARRAYFORMULA(IF(ROW(Mine!A:A)=1,"",IFERROR({key("Mine!A:A")},"")))'
    return f"MATCH({key(f'$A{n}')},{keys},0)"


RED = {"red": 0.96, "green": 0.80, "blue": 0.80}
AMBER = {"red": 1.0, "green": 0.90, "blue": 0.70}
GREEN = {"red": 0.85, "green": 0.94, "blue": 0.83}
BLUE = {"red": 0.81, "green": 0.89, "blue": 0.97}
GREY = {"red": 0.93, "green": 0.93, "blue": 0.93}

HEADER_NOTE = (
    "The agent checks this row before every write: a column inserted, moved or renamed here, or a "
    "row inserted above it, stops that tab until the template is put back. Rows inserted INSIDE "
    "the data are the one change it cannot see — please do not insert rows below this one."
)
PLACEHOLDER = "Not written yet: the agent fills this line every cycle"


# ----------------------------------------------------------------------------- requests
def grid(sheet: int, r0: int, r1: int, c0: int, c1: int) -> dict[str, int]:
    """Rows and columns 0-based, the end excluded, as the API takes them."""
    return {"sheetId": sheet, "startRowIndex": r0, "endRowIndex": r1,
            "startColumnIndex": c0, "endColumnIndex": c1}


def cell(value: object) -> dict[str, Any]:
    if value is None:
        return {}  # cleared
    if isinstance(value, str) and value.startswith("="):
        return {"userEnteredValue": {"formulaValue": value}}
    if isinstance(value, (int, float)):
        return {"userEnteredValue": {"numberValue": value}}
    return {"userEnteredValue": {"stringValue": str(value)}}


def write(sheet: int, row: int, col: int, rows: list[list[Any]]) -> dict[str, Any]:
    return {"updateCells": {
        "start": {"sheetId": sheet, "rowIndex": row, "columnIndex": col},
        "rows": [{"values": [cell(v) for v in r]} for r in rows],
        "fields": "userEnteredValue",
    }}


def number_format(sheet: int, r0: int, r1: int, col: int, kind: str, pattern: str) -> dict[str, Any]:
    return {"repeatCell": {
        "range": grid(sheet, r0, r1, col, col + 1),
        "cell": {"userEnteredFormat": {"numberFormat": {"type": kind, "pattern": pattern}}},
        "fields": "userEnteredFormat.numberFormat",
    }}


def bold_header(sheet: int, row: int, width: int) -> dict[str, Any]:
    return {"repeatCell": {
        "range": grid(sheet, row, row + 1, 0, width),
        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "backgroundColor": GREY}},
        "fields": "userEnteredFormat.textFormat.bold,userEnteredFormat.backgroundColor",
    }}


def colour_when(sheet: int, r0: int, r1: int, col: int, text: str, colour: dict[str, float],
                index: int, *, bold: bool = False, test: str = "TEXT_EQ") -> dict[str, Any]:
    fmt: dict[str, Any] = {"backgroundColor": colour}
    if bold:
        fmt["textFormat"] = {"bold": True}
    return {"addConditionalFormatRule": {"index": index, "rule": {
        "ranges": [grid(sheet, r0, r1, col, col + 1)],
        "booleanRule": {"condition": {"type": test, "values": [{"userEnteredValue": text}]},
                        "format": fmt},
    }}}


def widths(sheet: int, pixels: list[int]) -> list[dict[str, Any]]:
    return [{"updateDimensionProperties": {
        "range": {"sheetId": sheet, "dimension": "COLUMNS", "startIndex": i, "endIndex": i + 1},
        "properties": {"pixelSize": px}, "fields": "pixelSize",
    }} for i, px in enumerate(pixels)]


def frozen(sheet: int, rows: int, cols: int = 0) -> dict[str, Any]:
    return {"updateSheetProperties": {
        "properties": {"sheetId": sheet,
                       "gridProperties": {"frozenRowCount": rows, "frozenColumnCount": cols}},
        "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
    }}


# ------------------------------------------------------------------------------ the tabs
def agent_tab(title: str) -> tuple[TabLayout, int, list[dict[str, Any]]]:
    """What every agent tab shares: its header row, bold and frozen, the version cell closing it,
    the note about inserted rows, and a placeholder where the freshness line goes."""
    layout = LAYOUTS[LAYOUT_OF[title]]
    sid = TAB_IDS[title]
    h = layout.header_row - 1
    reqs = [
        write(sid, h, 0, [list(layout.header)]),
        bold_header(sid, h, len(layout.header)),
        frozen(sid, layout.header_row, 1 if title in ("Positions", "Calendar", "Candidates") else 0),
        {"updateCells": {"start": {"sheetId": sid, "rowIndex": h, "columnIndex": 0},
                         "rows": [{"values": [{"note": HEADER_NOTE}]}], "fields": "note"}},
        write(sid, 0, 0, [[PLACEHOLDER]]),
    ]
    return layout, sid, reqs


def positions(*, cost_formula: bool = False) -> list[dict[str, Any]]:
    """Positions as the contract lays it out. Avg Cost (L) is the agent's from portfolio progress
    t08 (ADR 0027), so the template leaves it empty; ``cost_formula`` puts back version 1's formula
    over ``Mine``, which t01's proof of ``Mine``'s references was made on and still proves."""
    layout, sid, reqs = agent_tab("Positions")
    first, last = layout.first_data_row - 1, layout.last_data_row  # 0-based, end excluded
    formulas = []
    for n in range(layout.first_data_row, layout.last_data_row + 1):
        cost = f'LET(c,INDEX(Mine!B:B,{mine_row(n)}),IF(ISNUMBER(c),c,"no cost on Mine"))'
        formulas.append([
            f'=IF($A{n}="","",IFERROR({cost},"no cost on Mine"))' if cost_formula else None,
            f'=IF(AND(ISNUMBER(D{n}),ISNUMBER(L{n})),(D{n}-L{n})*I{n},"")',
            f'=IF(AND(ISNUMBER(D{n}),ISNUMBER(L{n}),L{n}<>0),(D{n}-L{n})/L{n},"")',
            f'=IF($A{n}="","",IFERROR(INDEX(Mine!D:D,{mine_row(n)}),""))',
        ])
    reqs += [
        write(sid, 0, 11, [["TOTAL", f"=SUM(M{layout.first_data_row}:M{layout.last_data_row})"]]),
        {"repeatCell": {"range": grid(sid, 0, 1, 11, 13),
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                        "fields": "userEnteredFormat.textFormat.bold"}},
        number_format(sid, 0, 1, 12, "NUMBER", "0.00"),
        write(sid, first, 11, formulas),
    ]
    for col, kind, pattern in [
        (2, "PERCENT", "0.00%"), (3, "NUMBER", "0.00"), (4, "DATE_TIME", "ddd d mmm hh:mm"),
        (5, "NUMBER", "0.00"), (6, "NUMBER", "0.00"), (7, "PERCENT", "0.00%"),
        (9, "DATE", "ddd d mmm"), (11, "NUMBER", "0.00"), (12, "NUMBER", "0.00"),
        (13, "PERCENT", "0.00%"),
    ]:
        reqs.append(number_format(sid, first, last, col, kind, pattern))
    for i, (flag, colour) in enumerate(
        [("STOP TRIGGERED", RED), ("WATCH", AMBER), ("OK", GREEN), ("NEW", BLUE)]
    ):
        reqs.append(colour_when(sid, first, last, 1, flag, colour, i, bold=flag == "STOP TRIGGERED"))
    reqs += widths(sid, [70, 120, 70, 70, 120, 70, 70, 60, 50, 90, 160, 80, 80, 70, 200, 90])
    return reqs


def scorecard() -> list[dict[str, Any]]:
    layout, sid, reqs = agent_tab("Scorecard")
    reqs.append({"repeatCell": {
        "range": grid(sid, layout.first_data_row - 1, layout.last_data_row, 0, 1),
        "cell": {"userEnteredFormat": {"textFormat": {"fontFamily": "Roboto Mono"},
                                       "wrapStrategy": "OVERFLOW_CELL"}},
        "fields": "userEnteredFormat.textFormat.fontFamily,userEnteredFormat.wrapStrategy",
    }})
    reqs += widths(sid, [1000, 90])
    return reqs


def log() -> list[dict[str, Any]]:
    layout, sid, reqs = agent_tab("Log")
    first, last = layout.first_data_row - 1, layout.last_data_row
    reqs.append(number_format(sid, first, last, 0, "DATE_TIME", "ddd d mmm hh:mm"))
    for i, (level, colour) in enumerate([("critical", RED), ("error", RED), ("warning", AMBER)]):
        reqs.append(colour_when(sid, first, last, 2, level, colour, i, bold=level == "critical"))
    reqs += widths(sid, [120, 80, 70, 170, 500, 90])
    return reqs


def calendar() -> list[dict[str, Any]]:
    layout, sid, reqs = agent_tab("Calendar")
    first, last = layout.first_data_row - 1, layout.last_data_row
    reqs += [
        number_format(sid, first, last, 1, "DATE", "ddd d mmm yyyy"),
        number_format(sid, first, last, 2, "NUMBER", "0"),
    ]
    reqs += widths(sid, [70, 130, 50, 120, 90])
    return reqs


def candidates() -> list[dict[str, Any]]:
    layout, sid, reqs = agent_tab("Candidates")
    first, last = layout.first_data_row - 1, layout.last_data_row
    # Template v2 (candidates-additions t04): Revenue 1y, Revenue 3y/yr, Growth, Dividend and Div
    # yield, L to P, in place of Revenue 5y; the columns after them four to the right.
    for col, kind, pattern in [
        (3, "NUMBER", '$#,##0,,"M"'), (4, "NUMBER", "0.0"), (5, "NUMBER", "0.0"),
        (6, "PERCENT", "0.0%"), (7, "PERCENT", "0.0%"), (8, "PERCENT", "0.0%"),
        (9, "NUMBER", "0.0"), (11, "PERCENT", "0.0%"), (12, "PERCENT", "0.0%"),
        (15, "PERCENT", "0.0%"), (18, "DATE", "ddd d mmm yyyy"), (22, "DATE", "d mmm yyyy"),
    ]:
        reqs.append(number_format(sid, first, last, col, kind, pattern))
    reqs += [
        colour_when(sid, first, last, 16, "⚠ new warning sign", AMBER, 0, bold=True),
        colour_when(sid, first, last, 19, "over", AMBER, 1, test="TEXT_CONTAINS"),
        colour_when(sid, first, last, 20, "new", BLUE, 2),
    ]
    reqs += widths(sid, [70, 180, 220, 90, 55, 55, 70, 60, 70, 80, 60, 70, 80, 80, 200, 70,
                         200, 130, 110, 330, 45, 220, 90, 400, 300, 90])
    return reqs


def findings() -> list[dict[str, Any]]:
    layout, sid, reqs = agent_tab("Findings")
    first, last = layout.first_data_row - 1, layout.last_data_row
    reqs += [
        number_format(sid, first, last, 4, "DATE", "d mmm yyyy"),
        number_format(sid, first, last, 5, "DATE_TIME", "ddd d mmm hh:mm"),
        colour_when(sid, first, last, 1, "warning sign", AMBER, 0),
    ]
    reqs += widths(sid, [70, 100, 360, 260, 90, 120, 360, 90])
    return reqs


def rules() -> list[dict[str, Any]]:
    # The owner's tab, like Mine: the agent reads the cell beside each label and never writes it.
    sid = TAB_IDS["Rules"]
    rows = [[RULE_LABELS[rule], None, meaning] for rule, meaning in RULES_MEANING.items()]
    return [
        write(sid, 0, 0, [list(RULES_HEADER)]),
        bold_header(sid, 0, len(RULES_HEADER)),
        frozen(sid, 1),
        write(sid, 1, 0, rows),
        # The percent keeps the automatic format, never a percentage: a cell formatted as one is
        # read as a fraction, which the agent refuses with the same words as on Mine.
        {"setDataValidation": {"range": grid(sid, 1, 1 + len(rows), 1, 2), "rule": {
            "condition": {"type": "NUMBER_BETWEEN",
                          "values": [{"userEnteredValue": f"{MIN_RULE_PCT:g}"},
                                     {"userEnteredValue": f"{MAX_RULE_PCT:g}"}]},
            "inputMessage": "A plain number: 10 for 10%. Empty for no limit.",
            "strict": True, "showCustomUi": True,
        }}},
        {"repeatCell": {"range": grid(sid, 1, 1 + len(rows), 2, 3),
                        "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP"}},
                        "fields": "userEnteredFormat.wrapStrategy"}},
        *widths(sid, [150, 70, 420]),
    ]


def mine() -> list[dict[str, Any]]:
    # The owner's columns only: Positions computes each symbol's key itself (mine_row), so nothing
    # on Mine is the template's to break.
    sid = TAB_IDS["Mine"]
    return [
        write(sid, 0, 0, [list(MINE_HEADER)]),
        bold_header(sid, 0, len(MINE_HEADER)),
        frozen(sid, 1, 1),
        number_format(sid, 1, MINE_ROWS, 1, "NUMBER", "0.00"),
        # Trail % keeps the automatic format, never a percentage: a cell formatted as one is read
        # as a fraction (sad §6), and "12%" typed into it is 0.12, which the validation refuses.
        {"setDataValidation": {"range": grid(sid, 1, MINE_ROWS, 2, 3), "rule": {
            "condition": {"type": "NUMBER_BETWEEN",
                          "values": [{"userEnteredValue": f"{MINE_MIN_PCT:g}"},
                                     {"userEnteredValue": f"{MINE_MAX_PCT:g}"}]},
            "inputMessage": "The stock's own trailing percent, a plain number: 12 for 12%. "
                            "Empty for the default.",
            "strict": True, "showCustomUi": True,
        }}},
        *widths(sid, [80, 80, 70, 300, 70]),
    ]


def sold() -> list[dict[str, Any]]:
    """Sold as the contract lays it out (§ Sold): the formats of B to N; the agent writes A to O."""
    layout, sid, reqs = agent_tab("Sold")
    first, last = layout.first_data_row - 1, layout.last_data_row
    for col, kind, pattern in [
        (1, "DATE", "d mmm yyyy"), (2, "NUMBER", "0.00"), (3, "NUMBER", "0.00"),
        (4, "NUMBER", "0.00"), (5, "NUMBER", "0.00"), (6, "DATE", "d mmm yyyy"),
        (7, "NUMBER", "0.00"), (8, "PERCENT", "0.00%"), (9, "NUMBER", "0.00"),
        (10, "DATE_TIME", "ddd d mmm hh:mm"), (11, "PERCENT", "0.0%"), (12, "NUMBER", "0.00"),
        (13, "NUMBER", "0.00"),
    ]:
        reqs.append(number_format(sid, first, last, col, kind, pattern))
    reqs.append(colour_when(sid, first, last, 14, "level reached", GREEN, 0, test="TEXT_CONTAINS"))
    reqs += widths(sid, [70, 90, 70, 70, 80, 70, 90, 70, 75, 70, 120, 60, 70, 70, 260, 90])
    return reqs


PROGRESS_CHART_ROOM = 12  # columns past the version cell, where the two charts stand


def progress() -> list[dict[str, Any]]:
    """Progress as the contract lays it out (§ Progress): three tables under one header row, and the
    template's two charts beside them, a gap where a session has no point ("Plot null values" off)."""
    layout, sid, reqs = agent_tab("Progress")
    first, last = layout.first_data_row - 1, layout.last_data_row
    for col, kind, pattern in [
        (1, "NUMBER", "0.00"), (2, "NUMBER", "0.00"), (3, "NUMBER", "0.00"),
        (5, "DATE", "d mmm yyyy"), (7, "NUMBER", "0.####"), (8, "NUMBER", "0.00"),
        (10, "NUMBER", "0.00"), (11, "NUMBER", "0.00"), (14, "DATE", "d mmm yyyy"),
        (15, "NUMBER", "0.00"), (16, "NUMBER", "0.00"), (17, "NUMBER", "0.00"),
        (18, "PERCENT", "0.0%"), (19, "PERCENT", "0.0%"),
    ]:
        reqs.append(number_format(sid, first, last, col, kind, pattern))
    reqs += widths(sid, [70, 80, 80, 80, 20, 90, 70, 60, 70, 110, 100, 80, 220, 20, 90, 80, 80,
                         80, 70, 70, 90])
    header = layout.header_row - 1  # the charts read from the header row, its names their legend

    def column(col: int) -> dict[str, Any]:
        return {"sourceRange": {"sources": [grid(sid, header, last, col, col + 1)]}}

    def chart(title: str, series: list[int], row: int) -> dict[str, Any]:
        return {"addChart": {"chart": {
            "spec": {"title": title, "basicChart": {
                "chartType": "LINE", "legendPosition": "BOTTOM_LEGEND", "headerCount": 1,
                "interpolateNulls": False,
                "domains": [{"domain": column(14)}],
                "series": [{"series": column(c), "targetAxis": "LEFT_AXIS"} for c in series],
            }},
            "position": {"overlayPosition": {
                "anchorCell": {"sheetId": sid, "rowIndex": row, "columnIndex": len(layout.header)},
                "widthPixels": 600, "heightPixels": 320,
            }},
        }}}

    reqs += [chart("Profit by session", [15], header),
             chart("Return beside the S&P 500", [18, 19], header + 17)]
    return reqs


GRID = {  # rows, columns of each tab: the agent's range and no more, so the phone shows no void
    **{title: (LAYOUTS[tab].last_data_row, len(LAYOUTS[tab].header))
       for title, tab in LAYOUT_OF.items()},
    "Mine": (MINE_ROWS, MINE_COLUMNS),
    "Rules": (RULES_ROWS, len(RULES_HEADER)),
}
GRID["Progress"] = (GRID["Progress"][0], GRID["Progress"][1] + PROGRESS_CHART_ROOM)

# The proof's holdings on Mine: `brk.b` found as `BRK B`; `key`, the stock KeyCorp, whose symbol a
# header named Key would shadow; KO, a second row the proof inserts beside them.
PROOF_MINE = [["brk.b", 100, 12, "held since 2019"], ["key", 15, None, "bank"]]
PROOF_OWN = {"brk.b", "100", "12", "held since 2019", "key", "15", "bank", "KO", "second", "50"}


def guard(sh: gspread.Spreadsheet) -> list[dict[str, Any]]:
    """The spreadsheet's tabs, after refusing one whose Mine holds the owner's own stocks."""
    meta = sh.fetch_sheet_metadata()
    titles = {s["properties"]["sheetId"]: s["properties"]["title"] for s in meta["sheets"]}
    if TAB_IDS["Mine"] in titles:
        rows = values(sh, f"'{titles[TAB_IDS['Mine']]}'")[1:]  # the whole tab, but its header
        found = {str(v) for row in rows for v in row if v != ""}
        if found - PROOF_OWN:
            raise SystemExit(f"refused: Mine holds {len(found - PROOF_OWN)} values of the owner's "
                             "own — this is not a development spreadsheet")
    return list(meta["sheets"])


def build(sh: gspread.Spreadsheet, *, proof: bool = False) -> None:
    meta = {"sheets": guard(sh)}
    old = [s["properties"]["sheetId"] for s in meta["sheets"]]
    reqs: list[dict[str, Any]] = [
        # The sheet must keep a tab at every step: a scratch one stands in while the rest go.
        {"addSheet": {"properties": {"sheetId": BUILD_ID, "title": "_build"}}},
        *({"deleteSheet": {"sheetId": sid}} for sid in old),
        {"updateSpreadsheetProperties": {"properties": {"timeZone": "Europe/Kyiv"},
                                         "fields": "timeZone"}},
    ]
    for index, (title, sid) in enumerate(TAB_IDS.items()):
        rows, cols = GRID[title]
        reqs.append({"addSheet": {"properties": {
            "sheetId": sid, "title": title, "index": index,
            "gridProperties": {"rowCount": rows, "columnCount": cols},
        }}})
    reqs.append({"deleteSheet": {"sheetId": BUILD_ID}})
    reqs += positions(cost_formula=proof) + mine() + calendar() + scorecard() + log()
    reqs += candidates() + findings() + rules() + sold() + progress()
    sh.batch_update({"requests": reqs})
    built = sh.fetch_sheet_metadata()
    print("built:", built["properties"]["timeZone"],
          [(s["properties"]["sheetId"], s["properties"]["title"]) for s in built["sheets"]])
    ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in built["sheets"]}
    print("\nPut these under `sheets:` in config/settings.yaml:")
    for title, setting in SETTING_OF.items():
        print(f"  {setting}: {ids[title]}")


# ----------------------------------------------------------------------------- the proofs
def values(sh: gspread.Spreadsheet, a1: str, render: str = "UNFORMATTED_VALUE") -> list[list[Any]]:
    got = sh.values_get(a1, params={"valueRenderOption": render})
    return list(got.get("values", []))


def prove(sh: gspread.Spreadsheet) -> bool:
    build(sh, proof=True)  # as laid out now, with the cost formula t01's proof of Mine needs
    try:
        results = proofs(sh)
    finally:
        print("rebuilding the template, to leave it clean")
        build(sh)
    print(json.dumps(results, indent=2, default=str))
    return all(r["passed"] for r in results.values())


def proofs(sh: gspread.Spreadsheet) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    sh.batch_update({"requests": [{"addSheet": {"properties": {"sheetId": PROOF_ID,
                                                               "title": "_proof"}}}]})

    # A string beginning with `=` written as a string value stays text (AC-15).
    sh.batch_update({"requests": [{"updateCells": {
        "start": {"sheetId": PROOF_ID, "rowIndex": 0, "columnIndex": 0},
        "rows": [{"values": [{"userEnteredValue": {"stringValue": "=1+1"}}]}],
        "fields": "userEnteredValue",
    }}]})
    got = sh.fetch_sheet_metadata({"ranges": "_proof!A1", "includeGridData": "true",
                                   "fields": "sheets.data.rowData.values(userEnteredValue,"
                                             "effectiveValue,formattedValue)"})
    a1 = got["sheets"][0]["data"][0]["rowData"][0]["values"][0]
    results["equals_stays_text"] = {"cell": a1, "passed": a1.get("effectiveValue") == {"stringValue": "=1+1"}
                                    and "formulaValue" not in a1.get("userEnteredValue", {})}

    # One batchUpdate naming a missing tab id applies nothing at all (research §2) — refused for
    # that reason, not for a rate limit or an outage that happened to leave A2 empty.
    try:
        sh.batch_update({"requests": [
            write(PROOF_ID, 1, 0, [["applied?"]]),
            write(2_000_000_000, 0, 0, [["nowhere"]]),
        ]})
        status, message = 0, ""
    except APIError as exc:
        status, message = exc.response.status_code, exc.response.json()["error"]["message"]
    a2 = values(sh, "_proof!A2")
    results["missing_tab_applies_nothing"] = {
        "refused": f"{status}: {message}", "a2_after": a2,
        "passed": status == 400 and "No grid with id: 2000000000" in message and a2 == []}

    # A percentage reads back as a fraction (sad §6): typed as 12% in a plain cell, and typed as
    # 12 in a cell formatted as a percentage.
    sh.batch_update({"requests": [number_format(PROOF_ID, 2, 3, 1, "PERCENT", "0%")]})
    sh.values_update("_proof!A3", params={"valueInputOption": "USER_ENTERED"},
                     body={"values": [["12%", "12"]]})
    a3 = values(sh, "_proof!A3:B3")
    results["percent_reads_as_fraction"] = {"typed_12%_plain": a3[0][0], "typed_12_in_percent": a3[0][1],
                                            "passed": a3[0] == [0.12, 12]}

    # The template's KEY() is the agent's normalize_symbol, spaces from a pasted web page included.
    raw = ["brk.b", " BRK/B ", "brk-b", "BRK B", "BRK B ", "BRK B", "BRK B",
           "BRK\tB", "BRK　B", "  brk  .  b ", "BRK B", "Key", "KEY", "x\u0085y\u000bz"]
    sh.batch_update({"requests": [
        write(PROOF_ID, 9, 0, [[r] for r in raw]),
        write(PROOF_ID, 9, 1, [[f"=ARRAYFORMULA({key(f'A10:A{9 + len(raw)}')})"]]),
    ]})
    keyed = [row[1] if len(row) > 1 else "" for row in values(sh, f"_proof!A10:B{9 + len(raw)}")]
    wanted = [normalize_symbol(r) for r in raw]
    results["key_is_the_agents_rule"] = {
        "differ": [(r, k, w) for r, k, w in zip(raw, keyed, wanted, strict=True) if k != w],
        "passed": keyed == wanted}

    # Tab ids survive a rename.
    sh.batch_update({"requests": [{"updateSheetProperties": {
        "properties": {"sheetId": TAB_IDS["Mine"], "title": "Mine renamed"}, "fields": "title"}}]})
    ids = {s["properties"]["title"]: s["properties"]["sheetId"]
           for s in sh.fetch_sheet_metadata()["sheets"]}
    sh.batch_update({"requests": [{"updateSheetProperties": {
        "properties": {"sheetId": TAB_IDS["Mine"], "title": "Mine"}, "fields": "title"}}]})
    results["ids_survive_rename"] = {"renamed": ids.get("Mine renamed"),
                                     "passed": ids.get("Mine renamed") == TAB_IDS["Mine"]}

    # Positions finds a holding on Mine by KEY() — `BRK B` at the broker, `brk.b` typed by the
    # owner — and keeps finding it when the owner inserts a column before Mine's, or moves one, or
    # inserts rows. KEY, the stock KeyCorp, finds its own row and never the header; SYMBOL, not on
    # Mine, finds nothing, the header named Symbol included.
    pos, mine_id = TAB_IDS["Positions"], TAB_IDS["Mine"]
    sh.batch_update({"requests": [
        write(pos, 3, 0, [["BRK B", "OK", None, 110, None, None, None, None, 2],
                          ["KEY", "OK", None, 18, None, None, None, None, 1],
                          ["SYMBOL", "OK", None, 10, None, None, None, None, 1]]),
        write(mine_id, 1, 0, PROOF_MINE),
    ]})

    def derived() -> list[list[Any]]:
        return values(sh, "Positions!L4:O6")

    seen = {"as_built": derived()}
    sh.batch_update({"requests": [{"insertDimension": {"range": {
        "sheetId": mine_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
        "inheritFromBefore": False}}]})
    seen["column_inserted_before_A"] = derived()
    formulas = values(sh, "Positions!L4:O4", "FORMULA")[0]
    # Move Avg Cost (now column C) to the end of the owner's columns.
    sh.batch_update({"requests": [{"moveDimension": {"source": {
        "sheetId": mine_id, "dimension": "COLUMNS", "startIndex": 2, "endIndex": 3},
        "destinationIndex": 6}}]})
    seen["avg_cost_moved_to_the_end"] = derived()
    sh.batch_update({"requests": [{"insertDimension": {"range": {
        "sheetId": mine_id, "dimension": "ROWS", "startIndex": 1, "endIndex": 2},
        "inheritFromBefore": False}}]})
    seen["row_inserted_under_the_header"] = derived()
    # Mine is now: A empty (inserted), B Symbol, C Trail %, D Note, E empty, F Avg Cost (moved).
    sh.batch_update({"requests": [write(mine_id, 1, 1, [["KO", None, "second"]]),
                                  write(mine_id, 1, 5, [[50]])]})
    sh.batch_update({"requests": [{"insertDimension": {"range": {
        "sheetId": mine_id, "dimension": "ROWS", "startIndex": 2, "endIndex": 3},
        "inheritFromBefore": False}}]})
    seen["row_inserted_between_two_holdings"] = derived()
    expected = [[100, 20, 0.1, "held since 2019"], [15, 3, 0.2, "bank"], ["no cost on Mine"]]
    results["mine_references_follow"] = {
        **seen, "formulas_after_column_insert": formulas,
        "mine_after": values(sh, "Mine!A1:I4"),
        "passed": all(v == expected for v in seen.values()),
    }
    return results


def compare(sh: gspread.Spreadsheet, copy: gspread.Spreadsheet) -> bool:
    """Every tab of the two, by id: its properties, conditional formats, protected ranges, column
    widths, and every cell's value or formula, format, validation and note; and the time zone."""
    fields = ("properties.timeZone,sheets(properties,conditionalFormats,protectedRanges,"
              "data(columnMetadata.pixelSize,rowData.values(userEnteredValue,userEnteredFormat,"
              "dataValidation,note)))")
    # Who may edit a range, and its id, are the copy's own: the rest is what the build set.
    own = ("protectedRangeId", "editors", "requestingUserCanEdit")

    def shape(s: gspread.Spreadsheet) -> tuple[str, dict[int, Any]]:
        meta = s.fetch_sheet_metadata({"includeGridData": "true", "fields": fields})
        tabs = {}
        for t in meta["sheets"]:
            for r in t.get("protectedRanges", []):
                for k in own:
                    r.pop(k, None)
            tabs[t["properties"]["sheetId"]] = t
        return meta["properties"]["timeZone"], tabs

    (zone_a, a), (zone_b, b) = shape(sh), shape(copy)
    same_all = zone_a == zone_b
    print(f"time zone  {zone_a} vs {zone_b}")
    for sid in sorted(set(a) | set(b)):
        title = (a.get(sid) or b[sid])["properties"]["title"]
        if sid not in b:
            verdict = "MISSING from the copy"
        elif sid not in a:
            verdict = "ONLY in the copy"
        else:
            diff = [k for k in sorted(set(a[sid]) | set(b[sid])) if a[sid].get(k) != b[sid].get(k)]
            verdict = "same" if not diff else f"DIFFERENT in {', '.join(diff)}"
        same_all = same_all and verdict == "same"
        print(f"{sid:<4} {title:<10} {verdict}")
    return same_all


def main(argv: list[str]) -> int:
    arity = {"build": 3, "prove": 3, "compare": 4}
    if not argv or arity.get(argv[0]) != len(argv):
        print(__doc__)
        return 2
    gc = gspread.service_account(filename=str(Path(argv[-1]).expanduser()), scopes=SCOPES)
    sh = gc.open_by_key(argv[1])
    if argv[0] == "build":
        build(sh)
        return 0
    if argv[0] == "prove":
        return 0 if prove(sh) else 1
    return 0 if compare(sh, gc.open_by_key(argv[2])) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
