"""What an earnings date is, apart from how it is fetched: the store reads it without the HTTP client."""

from __future__ import annotations

import re
from datetime import date
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

TimeOfDay = Literal["pre-market", "post-market"]

# A key, a token, an id: any long run of letters and digits. Masked in whatever of an answer is
# quoted, since a refusal may name the key it refused — "your API key as …" — and the reason goes to
# a check, the log and the dashboard (Iter 6 PRD AC-21; the review of PR #83). One rule for every
# answer of the source, the calendar's and the earnings history's (the review of PR #157).
_TOKEN: Final = re.compile(r"[A-Za-z0-9]{12,}")


def masked(text: str, limit: int) -> str:
    """``text`` on one line, long tokens masked, cut to ``limit`` characters."""
    return _TOKEN.sub("***", " ".join(text.split()))[:limit] or "an empty answer"


class EarningsDate(BaseModel):
    """One company's next expected report, as the source lists it — expected, never confirmed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str  # the source's spelling: BRK.B, where the broker says BRK B
    report_date: date
    # Before the open or after the close; None where the source gives no time, as it mostly does
    # for dates beyond the next month, or a word this code does not know yet.
    time_of_day: TimeOfDay | None
    fiscal_date_ending: date | None
