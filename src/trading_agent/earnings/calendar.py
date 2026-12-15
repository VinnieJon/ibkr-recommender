"""Alpha Vantage's earnings calendar, as one daily request (Iter 6 PRD AC-19, AC-20; research §1).

`EARNINGS_CALENDAR` answers with a CSV of every US company expected to report in the next three
months. It also answers with HTTP 200 when it refuses — a missing key, its limit — in the same CSV
shape: the header, then a row of single letters (`E,r,r,o,r, ,M`). So an answer is a calendar only
when its header is exactly the documented one and its rows are companies' dates — a few rows that
are not are let go and counted, more than one in a hundred, or none readable, refuse it; anything
else is refused with the line that gave it away, long tokens masked, and the collection keeps the
calendar it had (AC-20). The key is the
fetcher's to add (t12): nothing here holds it.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from typing import Final, get_args

from pydantic import BaseModel, ConfigDict

from trading_agent.earnings.models import EarningsDate, TimeOfDay, masked
from trading_agent.fetch import Fetcher

URL: Final = "https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=3month"
_TIMES: Final[dict[str, TimeOfDay]] = {word: word for word in get_args(TimeOfDay)}
HEADER: Final = (
    "symbol",
    "name",
    "reportDate",
    "fiscalDateEnding",
    "estimate",
    "currency",
    "timeOfTheDay",
)


class CalendarUnreadable(Exception):
    """The answer is not a calendar; its first line says what it is instead."""


class Calendar(BaseModel):
    """A calendar as read: its rows, one per symbol and date, and what was set aside."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[EarningsDate, ...]
    duplicates: int  # a second row for one symbol and date: the first is kept
    unknown_times: int  # a time-of-day word not known here: kept as None
    unreadable: int = 0  # rows that are not a company's date, a few of which are let go


def read_calendar(fetcher: Fetcher) -> Calendar:
    """The calendar from the source, or :class:`CalendarUnreadable` / a fetch error."""
    return parse(fetcher.get(URL).text())


# A few rows that are not a company's date are let go and counted; more than this share, or none
# readable at all — a refusal's one row of single letters — and the answer is no calendar.
_BAD_ROWS_ALLOWED = 0.01


def _quote(line: str) -> str:
    return masked(line, 120)


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse(text: str) -> Calendar:
    """The rows of a calendar answer; :class:`CalendarUnreadable` for anything that is not one."""
    try:
        return _parse(text)
    except csv.Error as exc:  # bare carriage returns, a field past the module's limit
        raise CalendarUnreadable(f"not an earnings calendar: {exc}") from exc


def _parse(text: str) -> Calendar:
    reader = csv.reader(io.StringIO(text))
    header = tuple(next(reader, ()))
    if header != HEADER:
        first = text.strip().splitlines()[0] if text.strip() else ""
        raise CalendarUnreadable(f"not an earnings calendar: {_quote(first)}")
    rows: list[EarningsDate] = []
    seen: set[tuple[str, date]] = set()
    duplicates = unknown_times = 0
    bad: list[str] = []
    for fields in reader:
        if not fields:
            continue
        reported = _date(fields[2]) if len(fields) == len(HEADER) else None
        if reported is None or not fields[0].strip():
            bad.append(",".join(fields))
            continue
        symbol = fields[0].strip()
        if (symbol, reported) in seen:
            duplicates += 1
            continue
        seen.add((symbol, reported))
        word = fields[6].strip()
        if word and word not in _TIMES:
            unknown_times += 1
        rows.append(
            EarningsDate(
                symbol=symbol,
                report_date=reported,
                time_of_day=_TIMES.get(word),
                fiscal_date_ending=_date(fields[3]),
            )
        )
    if not rows:
        what = _quote(bad[0]) if bad else "no companies"
        raise CalendarUnreadable(f"not an earnings calendar: {what}")
    if len(bad) > max(1, int(_BAD_ROWS_ALLOWED * (len(rows) + len(bad)))):
        raise CalendarUnreadable(
            f"{len(bad)} of {len(rows) + len(bad)} rows are not a company's date: {_quote(bad[0])}"
        )
    return Calendar(
        rows=tuple(rows), duplicates=duplicates, unknown_times=unknown_times, unreadable=len(bad)
    )
