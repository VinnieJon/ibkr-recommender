"""The trailing percent in force for each holding (Iter 6 PRD AC-04 - AC-06, ADR 0016, ADR 0017).

The user may set a stock's percent in a column of their own tab, `Mine`; the default lives in the
settings on the host. Each cycle the value read from `Mine` is checked and, if it can be right,
takes effect at once — down as well as up (ADR 0017). A value that cannot be right is refused and
the percent in force stays. Nothing here reads the spreadsheet or the store: the cycle hands in what
was read and what was in force, and records what comes back.

`Mine`'s bounds are 1-50, narrower than the settings' 0.5-50: a cell formatted as a percentage is
read as a fraction — 12% as 0.12, 50% as 0.5 — so anything below 1 is far more likely a formatted
cell than a stop half a percent below the peak (sad.md §6).

When `Mine` says nothing usable about a symbol — it could not be read, or its value was refused —
a percent set there stays, and a holding on the default follows the default, which `Mine` does not
decide (PRD AC-05, AC-06).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from trading_agent.config import MAX_TRAIL_PCT

MINE_MIN_PCT = 1.0
MINE_MAX_PCT = MAX_TRAIL_PCT

Source = Literal["DEFAULT", "MINE"]
RefusalReason = Literal["not_a_number", "below_minimum", "above_maximum", "not_held", "listed_twice"]

# A cell's value as the spreadsheet hands it back unformatted: a number, text, a tick box, or
# nothing for a blank cell.
CellValue = float | int | str | bool | None

# A percent typed as text: digits, and at most two decimals after a point or a comma. "1,000" and
# "1_2" are not percents, though Python's float() would read the second as 12.
_TYPED_PERCENT = re.compile(r"\d+(?:[.,]\d{1,2})?")

# Why a percent below 1 is refused, on `Mine` and on `Rules` alike (candidates AC-19).
PERCENT_FORMAT_HINT = "a cell formatted as a percentage reads 12% as 0.12: type 12 for 12%"

_MESSAGES: dict[RefusalReason, str] = {
    "not_a_number": "not a number",
    "below_minimum": f"below {MINE_MIN_PCT:g} — {PERCENT_FORMAT_HINT}",
    "above_maximum": f"above {MINE_MAX_PCT:g}",
    "not_held": "not held in the account",
    "listed_twice": "listed more than once on Mine",
}


class InForce(BaseModel):
    """The percent a holding's stop is computed with, and where it came from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pct: float
    source: Source


class Change(BaseModel):
    """The percent in force, or where it comes from, moved from one cycle to the next."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    old: InForce
    new: InForce


class Refusal(BaseModel):
    """A value on `Mine` that cannot be right; the percent in force stays."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    value: str  # as typed, for the Log tab
    reason: RefusalReason

    @property
    def message(self) -> str:
        """Why, in words, for the Log tab (AC-05)."""
        return _MESSAGES[self.reason]


class Resolution(BaseModel):
    """One held symbol's percent for this cycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    in_force: InForce
    change: Change | None = None
    refusal: Refusal | None = None


class MineRow(BaseModel):
    """One row of `Mine` as read: the symbol cell's and the percent cell's values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: CellValue
    value: CellValue


class Outcome(BaseModel):
    """What the cycle records: a resolution per held symbol, and refusals of rows for no holding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    held: tuple[Resolution, ...]
    unheld_refusals: tuple[Refusal, ...]
    # Whether `Mine` was read at all: when not, nothing is known of its refusals, so the store
    # keeps the ones it has (AC-06). Carried here so it cannot disagree with what was resolved.
    mine_read: bool = True


def normalize_symbol(raw: str) -> str:
    """Upper-case, with `.`, `/` and `-` read as a space: `brk.b`, `BRK/B`, `BRK-B` all find `BRK B`."""
    return re.sub(r"\s+", " ", re.sub(r"[./-]", " ", raw)).strip().upper()


def _as_text(value: CellValue) -> str:
    return "" if value is None else str(value)


def _blank(value: CellValue) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def parse_percent(value: CellValue) -> float | None:
    """A number, or None when the cell holds anything else. A decimal comma is read as a point.
    `Mine`'s percent and the two cells of `Rules` are read by it alike."""
    if isinstance(value, bool):  # a tick box: bool is an int to Python, never a percent
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not _TYPED_PERCENT.fullmatch(text):
            return None
        number = float(text.replace(",", "."))
    else:  # pragma: no cover -- CellValue admits nothing else
        return None
    return number if math.isfinite(number) else None


def check_value(symbol: str, value: CellValue) -> float | Refusal:
    """The percent a non-blank `Mine` cell sets, or why it cannot be right."""
    number = parse_percent(value)
    if number is None:
        return Refusal(symbol=symbol, value=_as_text(value), reason="not_a_number")
    if number < MINE_MIN_PCT:
        return Refusal(symbol=symbol, value=_as_text(value), reason="below_minimum")
    if number > MINE_MAX_PCT:
        return Refusal(symbol=symbol, value=_as_text(value), reason="above_maximum")
    return number


def resolve(
    held: Sequence[str],
    mine: Sequence[MineRow] | None,
    in_force: Mapping[str, InForce],
    default_pct: float,
) -> Outcome:
    """Each held symbol's percent for this cycle.

    ``mine`` is ``None`` when `Mine` could not be read (AC-06). A blank cell, or no row, means the
    default; rows with a blank percent are ignored, so a stray empty row never makes a symbol
    "listed twice". A row whose symbol is not held, or two values for one symbol, are refused
    (AC-05). Symbols — held, in force and on `Mine` — are compared normalized. A holding seen for the
    first time has no previous percent, so taking one is not a change; a change of the percent or of
    where it comes from is.
    """
    default = InForce(pct=default_pct, source="DEFAULT")
    force = {normalize_symbol(symbol): pct for symbol, pct in in_force.items()}
    rows: dict[str, list[MineRow]] = {}
    for row in mine or ():
        if _blank(row.symbol) or _blank(row.value):
            continue
        rows.setdefault(normalize_symbol(_as_text(row.symbol)), []).append(row)

    held_keys = {normalize_symbol(s) for s in held}
    resolutions = []
    for symbol in held:
        key = normalize_symbol(symbol)
        previous = force.get(key)
        # What stands when Mine says nothing usable: a percent set there stays; the default is not
        # Mine's to decide, so a holding on it follows it.
        fallback = previous if previous is not None and previous.source == "MINE" else default
        refusal: Refusal | None = None
        found = rows.get(key, [])
        if mine is None:
            now = fallback
        elif len(found) > 1:
            refusal = Refusal(symbol=symbol, value=_together(found), reason="listed_twice")
            now = fallback
        elif not found:
            now = default
        else:
            checked = check_value(symbol, found[0].value)
            if isinstance(checked, Refusal):
                refusal = checked
                now = fallback
            else:
                now = InForce(pct=checked, source="MINE")
        change = Change(old=previous, new=now) if previous is not None and previous != now else None
        resolutions.append(Resolution(symbol=symbol, in_force=now, change=change, refusal=refusal))

    # One refusal per symbol not held, its values together — as `listed_twice` does for a held one —
    # so the store keeps one per symbol and none is lost (the review of PR #82).
    unheld = tuple(
        Refusal(symbol=_as_text(found[0].symbol).strip(), value=_together(found), reason="not_held")
        for key, found in rows.items()
        if key not in held_keys
    )
    return Outcome(held=tuple(resolutions), unheld_refusals=unheld, mine_read=mine is not None)


def _together(rows: Sequence[MineRow]) -> str:
    """One symbol's values on `Mine`, in one order whatever the rows' order: the store keeps a
    refusal while its value stays, so sorting the tab is not a new refusal (Iter 7 t10's review)."""
    return ", ".join(sorted(_as_text(row.value) for row in rows))
