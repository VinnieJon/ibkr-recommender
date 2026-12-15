"""A cell's value as the agent writes it: a number, text, or nothing — never text to be parsed.

Dates and times go in as the spreadsheet's serial numbers — days since 30 December 1899, the time
as a fraction — in Kyiv time, the spreadsheet's own zone (contracts/sheets-template.md); the
template's formats show them. A string stays a string, so `=…` in a member's name is never a formula
(PRD AC-15): the client sends it as a string value.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Final
from zoneinfo import ZoneInfo

Cell = float | int | str | None

KYIV: Final = ZoneInfo("Europe/Kyiv")
_EPOCH: Final = datetime(1899, 12, 30)

# A holding the calendar lists no report for, and a calendar not collected at all: told apart, on
# Positions and Calendar alike (AC-19).
NO_DATE: Final = "no date"
NO_CALENDAR: Final = "no calendar yet"


def serial(moment: datetime) -> float:
    """A moment as the spreadsheet's serial number, in Kyiv time."""
    local = aware(moment).astimezone(KYIV).replace(tzinfo=None)
    return (local - _EPOCH).total_seconds() / 86400


def serial_date(day: date) -> int:
    """A date as the spreadsheet's serial number."""
    return (day - _EPOCH.date()).days


_DAYS: Final = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS: Final = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def aware(moment: datetime) -> datetime:
    """``moment``, refused if it does not say its zone: a naive one would be read in the host's."""
    if moment.tzinfo is None:
        raise ValueError(f"a moment carries its time zone: {moment!r}")
    return moment


def in_kyiv(moment: datetime, *, with_day: bool = True) -> str:
    """`Mon 5 Oct 17:46 Kyiv`, or `17:46 Kyiv` — English whatever the host's locale, the zone in
    words, as everywhere the user reads."""
    local = aware(moment).astimezone(KYIV)
    clock = f"{local:%H:%M} Kyiv"
    if not with_day:
        return clock
    return f"{_DAYS[local.weekday()]} {local.day} {_MONTHS[local.month - 1]} {clock}"


def in_words(day: date) -> str:
    """`12 Oct 2026`: a date that may lie months back, so with its year."""
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def dated_in_kyiv(moment: datetime, *, with_time: bool = True) -> str:
    """`12 Oct 2026 06:40 Kyiv`, or `12 Oct 2026` — a moment that may lie months back."""
    local = aware(moment).astimezone(KYIV)
    day = in_words(local.date())
    return f"{day} {local:%H:%M} Kyiv" if with_time else day


def day_in_words(day: date) -> str:
    """`Thu 19 Nov 2026`: a date with its weekday, English whatever the host's locale."""
    return f"{_DAYS[day.weekday()]} {in_words(day)}"


def month_in_words(day: date) -> str:
    """`Nov 2026`: the month a date falls in."""
    return f"{_MONTHS[day.month - 1]} {day.year}"


_CENT: Final = Decimal("0.01")


_SUFFIX: Final = {1: "st", 2: "nd", 3: "rd"}


def ordinal(n: int) -> str:
    """`1st`, `2nd`, `3rd`, `11th`, `20th`, `21st`."""
    suffix = "th" if n % 100 in (11, 12, 13) else _SUFFIX.get(n % 10, "th")
    return f"{n}{suffix}"


def two_places(value: float) -> str:
    """`118.20`: a number as the template's `0.00` shows it — rounded half away from zero on the
    number's shortest decimal form, as a spreadsheet rounds, so a message and a tab agree."""
    return _in_cents(Decimal(repr(value)))


def percent(fraction: float) -> str:
    """`1.85%`: a fraction as the template's `0.00%` shows it — the fraction's shortest decimal form
    times 100, exactly. Multiplying the float first would round some half-way values the other way:
    0.00035 × 100 is 0.034999… in binary, `0.03%`, where the tab shows `0.04%`."""
    return f"{_in_cents(Decimal(repr(fraction)) * 100)}%"


def _in_cents(value: Decimal) -> str:
    return str(value.quantize(_CENT, rounding=ROUND_HALF_UP))

