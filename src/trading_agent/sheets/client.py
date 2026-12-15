"""One cycle's conversation with the spreadsheet (Iter 6 t08): find the tabs, check their header
rows, read `Mine`'s two columns and `Rules`' two cells, write each tab whole.

Per cycle that is one request for the tabs' ids, titles and sizes, one for every header row with
`Mine`'s first row and `Rules`' column of labels and the header over its values, one for `Mine`'s
symbol and percent columns with the two cells beside `Rules`' labels (candidates t14), and one per
tab written — seven for Iter 6's four tabs, nine with Candidates and Findings, retries aside (PRD
N6); the client counts every request it sends, retries included, for the run's record. A tab is
written as one ``batchUpdate`` of values only: a request names one tab, so a tab that is gone fails
alone (t01's Findings 3), and the request is all or nothing, so a tab is never left half written
(AC-12). Nothing here raises for Google's sake: a tab not written, or `Mine` or `Rules` not read,
comes back with its reason, for the cycle to record.

What the agent may touch is the template contract's (contracts/sheets-template.md, ADR 0016): values
in its own ranges of its tabs; of `Mine` its first row and the two columns found there (AC-14); of
`Rules` its column A, where the two labels are found, the header `B1` over the values, and the
cell beside each label (candidates AC-19).
Neither of the user's tabs is ever written.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from typing import Any, Final, Literal, Protocol

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from trading_agent.candidates.rules import RULE_LABELS, RULES, RuleCell, RulesRead
from trading_agent.config import SheetsConfig
from trading_agent.dashboard.cells import Cell
from trading_agent.dashboard.content import TabContent
from trading_agent.dashboard.layout import LAYOUTS, TabLayout
from trading_agent.reentry import SoldCells
from trading_agent.sheets.api import GoogleError, GoogleRefused, GoogleUnreachable, SpreadsheetApi
from trading_agent.state.store import Rule, Tab, TabOutcome
from trading_agent.trailing import MineRow
from trading_agent.trailing.percent import CellValue

log = structlog.get_logger(__name__)

# Two more attempts after the first, after these waits, never a tight loop (sad.md §8).
RETRY_WAITS_S: Final = (2.0, 8.0)
# `Mine`'s two columns the agent reads, found by these headers in its first row (ADR 0016).
MINE_SYMBOL: Final = "Symbol"
MINE_PERCENT: Final = "Trail %"
# One more, for a stock sold and watched (ADR 0024): `Sold at`, a price typed when the broker's record
# showed no sale, or `no` (ADR 0027). Without it no price is typed and no watch is switched off, and
# the rest reads as before. `Avg Cost` is no longer read: the cost is the broker's.
MINE_SOLD_AT: Final = "Sold at"
# `Rules`' labels stand in this column and each value in the next, under this header
# (contracts/sheets-template.md § Rules — the user's).
RULES_LABEL_COLUMN: Final = 1
RULES_VALUES_HEADER: Final = "Percent"
_NOT_AS_EXPECTED: Final = "Google's answer was not in the form expected"

Owner = Tab | Literal["mine", "rules"]


class MineRead(BaseModel):
    """`Mine`'s rows as read — the symbol cell's and the percent cell's values — or why not; and,
    for the post-sale watch, every row's symbol, cost and sale price cells, or why not (ADR 0024)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[MineRow, ...] | None
    reason: str | None = None
    # None: not read — `Mine` itself was not, or it has no `Sold at` column — and every watch stays
    # as it was; ``sold_reason`` says why when there is one to say.
    sold: tuple[SoldCells, ...] | None = None
    sold_reason: str | None = None

    @model_validator(mode="after")
    def _rows_or_why_not(self) -> MineRead:
        if (self.rows is None) == (self.reason is None):
            raise ValueError("Mine is read, or not read with a reason")
        if self.rows is None and self.sold is not None:
            raise ValueError("Mine's sale prices are read only with Mine")
        if self.sold is not None and self.sold_reason is not None:
            raise ValueError("Mine's sale prices are read, or not read with a reason")
        return self


class _Grid(BaseModel):
    # A tab that is not a grid — a chart on a tab of its own — has none: no rows, no columns.
    rowCount: int = 0  # noqa: N815 -- Google's own names
    columnCount: int = 0  # noqa: N815


class _Properties(BaseModel):
    sheetId: int  # noqa: N815
    title: str
    gridProperties: _Grid = _Grid()  # noqa: N815


class _Sheet(BaseModel):
    properties: _Properties


class _Metadata(BaseModel):
    sheets: list[_Sheet]


class _ValueRange(BaseModel):
    # A range Google holds nothing in comes back without values at all.
    values: list[list[CellValue]] = []


class _ValueRanges(BaseModel):
    valueRanges: list[_ValueRange] = []  # noqa: N815


class _Place(BaseModel):
    """A tab as the spreadsheet has it now."""

    model_config = ConfigDict(frozen=True)

    tab_id: int
    title: str
    rows: int
    columns: int


class _MineColumns(BaseModel):
    model_config = ConfigDict(frozen=True)

    place: _Place
    symbol: int  # 1-based column numbers
    percent: int
    # The post-sale watch's `Sold at` (ADR 0024, 0027), or why it is not read.
    sold_at: int | None = None
    sold_unread: str | None = None


class _RulesCells(BaseModel):
    model_config = ConfigDict(frozen=True)

    place: _Place
    rows: dict[Rule, int | str]  # each label's 1-based row, or why it cannot be found


class Spreadsheet(Protocol):
    """What the cycle asks of the spreadsheet: :class:`Sheets`, or :class:`NoSpreadsheet`."""

    @property
    def requests_sent(self) -> int: ...

    def read_mine(self) -> MineRead: ...

    def read_rules(self) -> RulesRead: ...

    def write(self, content: TabContent) -> TabOutcome: ...


class NoSpreadsheet:
    """No spreadsheet this cycle — none in the secrets, or its key refused: `Mine` is not read and
    no tab is written, each with the reason, and nothing is asked of Google."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    @property
    def requests_sent(self) -> int:
        return 0

    def read_mine(self) -> MineRead:
        return MineRead(rows=None, reason=self.reason)

    def read_rules(self) -> RulesRead:
        return RulesRead.not_read(self.reason)

    def write(self, content: TabContent) -> TabOutcome:
        return TabOutcome(tab=content.tab, written=False, reason=self.reason)


class Sheets:
    """The spreadsheet for one cycle. Tabs are found by their ids in ``tabs`` (sad.md §8)."""

    def __init__(
        self,
        api: SpreadsheetApi,
        tabs: SheetsConfig,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api = api
        self._tabs = tabs
        self._sleep = sleep
        self._sent = 0
        # Set when a request failed after every attempt: Google is down for this cycle, and the
        # requests left are not sent, so a dead Google costs one request's waits, not six.
        self._down: str | None = None
        # Filled once, by the survey: each tab's place, or why it is not written; `Mine`'s columns,
        # or why it is not read.
        self._places: dict[Tab, _Place | str] | None = None
        self._mine: _MineColumns | str = ""
        self._rules: _RulesCells | str = ""
        # `Mine`'s rows and `Rules`' cells, read once, in one request.
        self._user: tuple[MineRead, RulesRead] | None = None

    @property
    def requests_sent(self) -> int:
        """Requests sent to Google so far, retries included (PRD N6). A request google-auth sends
        again by itself, after a token expired on the way, is not seen here."""
        return self._sent

    def read_mine(self) -> MineRead:
        """`Mine`'s symbol and percent columns, from row 2 down, as unformatted values (AC-06)."""
        return self._read_user_tabs()[0]

    def read_rules(self) -> RulesRead:
        """The cell beside each of `Rules`' two labels, as an unformatted value, or why it was not
        read (candidates AC-19). Read with `Mine`'s columns, in the same request."""
        return self._read_user_tabs()[1]

    def _read_user_tabs(self) -> tuple[MineRead, RulesRead]:
        if self._user is None:
            self._user = self._user_tabs()
        return self._user

    def _user_tabs(self) -> tuple[MineRead, RulesRead]:
        """`Mine`'s two columns and `Rules`' two cells, in one ``values:batchGet`` — or none, when
        there is nothing of either to ask."""
        self._survey()
        mine_ranges: list[str] = []
        mine: MineRead | None = None
        if isinstance(self._mine, str):
            mine = MineRead(rows=None, reason=self._mine)
        elif self._mine.place.rows < 2:
            # Nothing under the header: no row, so every default holds and nothing is watched.
            watched = self._mine.sold_at is not None
            mine = MineRead(
                rows=(), sold=() if watched else None, sold_reason=self._mine.sold_unread
            )
        else:
            columns = [self._mine.symbol, self._mine.percent]
            if self._mine.sold_at is not None:
                columns.append(self._mine.sold_at)
            title = self._mine.place.title
            mine_ranges = [_a1(title, f"{_column(c)}2:{_column(c)}") for c in columns]

        rules: dict[Rule, RuleCell] = {}
        rule_ranges: list[tuple[Rule, str]] = []
        if isinstance(self._rules, str):
            rules = {rule: RuleCell(rule=rule, unread=self._rules) for rule in RULES}
        else:
            value = _column(RULES_LABEL_COLUMN + 1)
            for rule, row in self._rules.rows.items():
                if isinstance(row, str):
                    rules[rule] = RuleCell(rule=rule, unread=row)
                else:
                    rule_ranges.append((rule, _a1(self._rules.place.title, f"{value}{row}")))

        ranges = mine_ranges + [r for _, r in rule_ranges]
        if ranges:
            try:
                answer = self._values("Mine and Rules", ranges, by_column=True)
            except GoogleError as exc:
                if mine is None:
                    mine = MineRead(rows=None, reason=exc.reason)
                for rule, _ in rule_ranges:
                    rules[rule] = RuleCell(rule=rule, unread=exc.reason)
            else:
                if mine_ranges:
                    assert isinstance(self._mine, _MineColumns)
                    mine = _mine_read(answer[: len(mine_ranges)], self._mine)
                for (rule, _), cell in zip(rule_ranges, answer[len(mine_ranges) :], strict=True):
                    rules[rule] = RuleCell(rule=rule, value=_at(_first(cell), 0))
        assert mine is not None
        return mine, RulesRead(cells=tuple(rules[rule] for rule in RULES))

    def write(self, content: TabContent) -> TabOutcome:
        """``content`` written whole in one request, the rest of the tab's ranges cleared — or why
        it was not: its id, its layout, its content, or Google (AC-12, AC-23)."""
        self._survey()
        assert self._places is not None
        tab = content.tab
        place = self._places[tab]
        if isinstance(place, str):
            return TabOutcome(tab=tab, written=False, reason=place)
        layout = LAYOUTS[tab]
        # A data row the user deleted leaves the tab shorter than the template's; it is written while
        # the rows still fit, so the stops never wait for a row put back.
        room = min(place.rows, layout.last_data_row) - layout.header_row
        if len(content.rows) > room:
            return TabOutcome(
                tab=tab,
                written=False,
                reason=f"layout changed: room for {room} rows under the header, "
                f"{len(content.rows)} to write; the template has {layout.max_rows}",
            )
        try:
            body = write_request(place.tab_id, content, rows=room)
            self._ask(f"write {tab}", self._api.batch_update, body)
        except ValueError as exc:  # a number that is not finite: this tab's content, not Google
            return TabOutcome(tab=tab, written=False, reason=f"not written: {exc}")
        except GoogleError as exc:
            return TabOutcome(tab=tab, written=False, reason=exc.reason)
        return TabOutcome(tab=tab, written=True)

    # ---------------------------------------------------------------------- the survey
    def _survey(self) -> None:
        if self._places is None:
            self._places, self._mine, self._rules = self._surveyed()

    def _surveyed(
        self,
    ) -> tuple[dict[Tab, _Place | str], _MineColumns | str, _RulesCells | str]:
        """Every tab's place, `Mine`'s columns and `Rules`' rows, or why not: the tabs' ids, titles
        and sizes, then every header row, `Mine`'s first row and `Rules`' labels in one request."""
        try:
            metadata = _Metadata.model_validate(self._ask("tabs", self._api.metadata))
        except GoogleError as exc:
            return dict.fromkeys(LAYOUTS, exc.reason), exc.reason, exc.reason
        except ValidationError:
            return dict.fromkeys(LAYOUTS, _NOT_AS_EXPECTED), _NOT_AS_EXPECTED, _NOT_AS_EXPECTED
        found = {
            s.properties.sheetId: _Place(
                tab_id=s.properties.sheetId,
                title=s.properties.title,
                rows=s.properties.gridProperties.rowCount,
                columns=s.properties.gridProperties.columnCount,
            )
            for s in metadata.sheets
        }

        places: dict[Tab, _Place | str] = {}
        wanted: list[tuple[Owner | Literal["rules_header"], str]] = []
        for tab, layout in LAYOUTS.items():
            place = self._find(tab, found)
            if isinstance(place, _Place):
                # A range past the tab's edge would fail the whole request, every tab with it.
                short = _too_small(layout, place)
                if short is None:
                    row = layout.header_row
                    wanted.append(
                        (tab, _a1(place.title, f"A{row}:{_column(len(layout.header))}{row}"))
                    )
                place = place if short is None else short
            places[tab] = place
        mine_place = self._find("mine", found)
        mine: _MineColumns | str = mine_place if isinstance(mine_place, str) else ""
        if isinstance(mine_place, _Place):
            wanted.append(("mine", _a1(mine_place.title, "1:1")))
        rules_place = self._find("rules", found)
        if isinstance(rules_place, _Place):
            # A range past the tab's edge would fail the whole request, every tab with it.
            rules_place = _rules_too_small(rules_place) or rules_place
        rules: _RulesCells | str = rules_place if isinstance(rules_place, str) else ""
        if isinstance(rules_place, _Place):
            # The labels' column, and the header over the values beside them: a column inserted
            # between the two shows there, and the values are never read from the wrong column.
            labels = _column(RULES_LABEL_COLUMN)
            wanted.append(("rules", _a1(rules_place.title, f"{labels}:{labels}")))
            values_header = f"{_column(RULES_LABEL_COLUMN + 1)}1"
            wanted.append(("rules_header", _a1(rules_place.title, values_header)))
        if not wanted:
            return places, mine, rules

        try:
            answer = self._values("header rows", [r for _, r in wanted], by_column=False)
        except GoogleError as exc:
            for owner, _ in wanted:
                if owner == "mine":
                    mine = exc.reason
                elif owner == "rules" or owner == "rules_header":
                    rules = exc.reason
                else:
                    places[owner] = exc.reason
            return places, mine, rules
        rules_header: list[CellValue] = []
        for (owner, _), values in zip(wanted, answer, strict=True):
            if owner == "mine":
                assert isinstance(mine_place, _Place)
                mine = _mine_columns(mine_place, _first(values))
            elif owner == "rules":
                assert isinstance(rules_place, _Place)
                rules = _rules_cells(rules_place, values)
            elif owner == "rules_header":
                rules_header = _first(values)
            else:
                changed = _layout_changed(LAYOUTS[owner], _first(values))
                if changed is not None:
                    places[owner] = changed
        if isinstance(rules, _RulesCells):
            rules = _rules_moved(rules.place, rules_header) or rules
        return places, mine, rules

    def _find(self, owner: Owner, found: dict[int, _Place]) -> _Place | str:
        """The tab by its id, or why it cannot be found (AC-12)."""
        tab_id: int | None = getattr(self._tabs, f"{owner}_tab_id")
        if tab_id is None:
            return f"no tab id in the settings: sheets.{owner}_tab_id"
        return found.get(tab_id, f"no tab with id {tab_id} in the spreadsheet")

    # ---------------------------------------------------------------------- requests
    def _values(self, what: str, ranges: list[str], *, by_column: bool) -> list[_ValueRange]:
        """One ``values:batchGet``: a range each, in the order asked."""
        answer = self._ask(what, self._api.values, ranges, by_column=by_column)
        try:
            got = _ValueRanges.model_validate(answer).valueRanges
        except ValidationError as exc:
            raise GoogleError(_NOT_AS_EXPECTED) from exc
        if len(got) != len(ranges):
            raise GoogleError(_NOT_AS_EXPECTED)
        return got

    def _ask(self, what: str, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """``call``, asked again after each of :data:`RETRY_WAITS_S` while its failure may pass."""
        if self._down is not None:
            raise GoogleError(f"not asked, since an earlier request failed: {self._down}")
        attempt = 1
        while True:
            self._sent += 1
            try:
                return call(*args, **kwargs)
            except (GoogleRefused, GoogleUnreachable) as exc:
                passes = isinstance(exc, GoogleUnreachable) or exc.may_pass
                if not passes:
                    raise
                if attempt > len(RETRY_WAITS_S):
                    self._down = f"{exc.reason} ({attempt} attempts)"
                    raise GoogleError(self._down) from exc
                wait = RETRY_WAITS_S[attempt - 1]
                attempt += 1
                log.warning(
                    "sheets_request_retried",
                    request=what,
                    attempt=attempt,
                    wait_s=wait,
                    why=exc.reason,
                )
                self._sleep(wait)
            except GoogleError as exc:  # the key refused: no request after it can pass either
                self._down = exc.reason
                raise


def write_request(tab_id: int, content: TabContent, *, rows: int | None = None) -> dict[str, Any]:
    """The ``batchUpdate`` body that writes ``content``: the lines above the table down column A,
    then the rows from the first data row through ``rows`` of them — the template's limit unless
    the tab has fewer. Whatever those ranges hold beyond ``content`` is cleared, since a range the
    request's rows do not cover is cleared of the fields it names (t08's recording)."""
    layout = LAYOUTS[content.tab]
    room = layout.max_rows if rows is None else rows
    return {
        "requests": [
            _update_cells(tab_id, 0, layout.top_lines, 1, [(line,) for line in content.lines]),
            _update_cells(
                tab_id,
                layout.header_row,
                layout.header_row + room,
                layout.agent_columns,
                content.rows,
            ),
        ]
    }


def _update_cells(
    tab_id: int, first_row: int, end_row: int, columns: int, rows: Sequence[Sequence[Cell]]
) -> dict[str, Any]:
    """Values only, never a format (AC-14). Rows are 0-based, the end excluded, as Google counts."""
    return {
        "updateCells": {
            "range": {
                "sheetId": tab_id,
                "startRowIndex": first_row,
                "endRowIndex": end_row,
                "startColumnIndex": 0,
                "endColumnIndex": columns,
            },
            "rows": [{"values": [_cell(value) for value in row]} for row in rows],
            "fields": "userEnteredValue",
        }
    }


def _cell(value: Cell) -> dict[str, Any]:
    """A string as a string value, never input to be parsed: `=…` stays text (AC-15). An empty
    string clears the cell, as nothing does."""
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        return {"userEnteredValue": {"stringValue": value}}
    if not math.isfinite(value):
        raise ValueError(f"a cell's number is finite, not {value}")
    return {"userEnteredValue": {"numberValue": value}}


def _too_small(layout: TabLayout, place: _Place) -> str | None:
    """Why the tab cannot hold its header row where the template has it — a column or a row above
    the header deleted — or None."""
    if place.columns < len(layout.header):
        return (
            f"layout changed: {place.columns} columns where the template has {len(layout.header)}"
        )
    if place.rows < layout.header_row:
        return f"layout changed: {place.rows} rows, and the header is row {layout.header_row}"
    return None


def _layout_changed(layout: TabLayout, row: list[CellValue]) -> str | None:
    """None when the header row reads as the contract has it, character for character; else the
    first cell that differs (AC-23)."""
    got = [_text(v) for v in row] + [""] * (len(layout.header) - len(row))
    for number, (have, want) in enumerate(zip(got, layout.header, strict=False), start=1):
        if have != want:
            cell = f"{_column(number)}{layout.header_row}"
            reads = f'reads "{have}"' if have else "is empty"
            return f'layout changed: {cell} {reads} where the template has "{want}"'
    return None


def _mine_columns(place: _Place, row: list[CellValue]) -> _MineColumns | str:
    """Where `Mine`'s two columns stand, by their headers, or why they cannot be found (AC-23); and
    the post-sale watch's `Sold at`, or why it is not read (ADR 0024, 0027) — which leaves the two
    alone."""
    headers = [_text(v).strip() for v in row]
    for header in (MINE_SYMBOL, MINE_PERCENT):
        count = headers.count(header)
        if count == 0:
            return f'no column headed "{header}" in row 1 of {place.title}'
        if count > 1:
            return f'{count} columns headed "{header}" in row 1 of {place.title}'
    found = _MineColumns(
        place=place,
        symbol=headers.index(MINE_SYMBOL) + 1,
        percent=headers.index(MINE_PERCENT) + 1,
    )
    count = headers.count(MINE_SOLD_AT)
    if count == 0:
        return found  # no column for it: nothing typed, nothing to say
    if count > 1:
        return found.model_copy(
            update={
                "sold_unread": f'{count} columns headed "{MINE_SOLD_AT}" in row 1 of {place.title}'
            }
        )
    return found.model_copy(update={"sold_at": headers.index(MINE_SOLD_AT) + 1})


def _mine_read(answer: Sequence[_ValueRange], columns: _MineColumns) -> MineRead:
    """`Mine`'s rows from the columns read: two, or three with the post-sale watch's `Sold at`."""
    cells = [_first(r) for r in answer]
    count = max(len(c) for c in cells)
    rows = tuple(MineRow(symbol=_at(cells[0], i), value=_at(cells[1], i)) for i in range(count))
    if len(cells) < 3:
        return MineRead(rows=rows, sold_reason=columns.sold_unread)
    sold = tuple(SoldCells(symbol=_at(cells[0], i), sold_at=_at(cells[2], i)) for i in range(count))
    return MineRead(rows=rows, sold=sold)


def _rules_too_small(place: _Place) -> str | None:
    """Why `Rules` cannot hold a label and the value beside it — a column deleted, a tab of its own
    for a chart — or None."""
    if place.columns < RULES_LABEL_COLUMN + 1 or place.rows < 1:
        return (
            f"{place.title} has {place.columns} columns and {place.rows} rows: a label and the "
            "value beside it need two columns"
        )
    return None


def _rules_moved(place: _Place, header: list[CellValue]) -> str | None:
    """Why `Rules`' values cannot be read beside its labels — the header over them is not the
    template's, so a column was inserted or moved — or None (AC-19, as AC-23 for `Mine`)."""
    have = _text(header[0]).strip() if header else ""
    if have == RULES_VALUES_HEADER:
        return None
    cell = f"{_column(RULES_LABEL_COLUMN + 1)}1"
    reads = f'reads "{have}"' if have else "is empty"
    return (
        f'layout changed: {cell} of {place.title} {reads} where the template has '
        f'"{RULES_VALUES_HEADER}"'
    )


def _rules_cells(place: _Place, column: _ValueRange) -> _RulesCells:
    """The row of each of `Rules`' labels in its column, or why it cannot be found (AC-19)."""
    labels = [_text(row[0]).strip() if row else "" for row in column.values]
    where = f"column {_column(RULES_LABEL_COLUMN)} of {place.title}"
    rows: dict[Rule, int | str] = {}
    for rule, label in RULE_LABELS.items():
        count = labels.count(label)
        if count == 0:
            rows[rule] = f'no cell labelled "{label}" in {where}'
        elif count > 1:
            rows[rule] = f'{count} cells labelled "{label}" in {where}'
        else:
            rows[rule] = labels.index(label) + 1
    return _RulesCells(place=place, rows=rows)


def _first(values: _ValueRange) -> list[CellValue]:
    """A one-row (or one-column) range's cells; Google leaves the trailing empty ones out."""
    return values.values[0] if values.values else []


def _at(cells: list[CellValue], i: int) -> CellValue:
    return cells[i] if i < len(cells) else None


def _text(value: CellValue) -> str:
    return "" if value is None else str(value)


def _a1(title: str, cells: str) -> str:
    """A range on a tab by its title, quoted as Google requires: `'It''s'!A1:B2`."""
    return "'" + title.replace("'", "''") + "'!" + cells


def _column(number: int) -> str:
    """A 1-based column number as its letters: 1 is A, 27 is AA."""
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters
