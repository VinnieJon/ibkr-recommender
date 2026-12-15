"""Alpha Vantage's earnings history for one ticker (candidates-additions t07; PRD AC-06, AC-11,
AC-16; sad.md §6; ADR 0025).

`EARNINGS` answers with JSON: a ticker's annual and quarterly earnings per share, each quarter with
the figure reported — on the "adjusted" basis analysts estimate on, not a filing's — and the
analysts' estimate. Like the calendar it answers HTTP 200 when it will not: its limit note or
another refusal under "Note", "Information" or "Error Message"; and an empty object for a ticker it
does not know. They are told apart, because a conclusion reads them differently (AC-11):

- ``ANSWERED`` — the quarters it gave, some perhaps without an estimate;
- ``NO_QUARTERS`` — the source knows no quarters for the ticker: "no estimate";
- ``LIMIT`` — its daily limit, or the fetcher's own pacing of it: "estimate pending", asked again;
- ``REFUSED`` — any other refusal, the source switched off or without its key: "estimate pending";
- ``FAILED`` — no usable answer: the network, or an answer that is none of the above.

Only the ticker is sent; the key is the fetcher's to add and mask, and a reason quoted from an answer
has long tokens masked as well, as the calendar's are (AC-16). Nothing here retries or counts the
day's requests: the store keeps that count (sad.md §4).

    python -m trading_agent.earnings.history RUNE

asks once for one ticker and logs what came back — whether quarters with estimates did, never the
key — for the owner's check on the host before drop 2 (PRD §8). Exit 0 with estimates, 1 without,
2 for a wrong call, 3 when the command itself broke.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections.abc import Callable
from collections.abc import Sequence
from datetime import date
from typing import Final, Literal, Self
from urllib.parse import quote

import structlog
from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.earnings.models import masked
from trading_agent.fetch import (
    Fetcher,
    FetchError,
    LimitReached,
    NotAllowed,
    RateRefused,
    Refused,
    Unreachable,
)

log = structlog.get_logger(__name__)

URL: Final = "https://www.alphavantage.co/query?function=EARNINGS"

Outcome = Literal["ANSWERED", "NO_QUARTERS", "LIMIT", "REFUSED", "FAILED"]

# The notes a refusal comes under, in place of the quarters.
_NOTES: Final = ("Note", "Information", "Error Message")
# The limit's notes, in their wordings so far: "Our standard API rate limit is 25 requests per
# day", the older "Our standard API call frequency is 5 calls per minute and 500 calls per day",
# and "Burst pattern detected … (1 request per second)". Matched on the whole note, before it is
# masked and cut for the reason.
_LIMIT: Final = re.compile(
    r"rate limit|call frequency|burst|requests? per (?:day|minute|second)", re.I
)
# The one refusal that means the source does not cover the ticker, as an empty answer does.
_NOT_COVERED: Final = re.compile(r"invalid api call", re.I)
# Exit codes of the owner's check.
EXIT_ESTIMATES: Final = 0
EXIT_NONE: Final = 1  # an answer without estimates, or no answer
EXIT_USAGE: Final = 2
EXIT_FAILED: Final = 3  # the command itself broke


class QuarterEps(BaseModel):
    """One fiscal quarter as the source gives it. None where it gives "None" or nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fiscal_end: date  # the source's fiscal period end, which may round a 52/53-week quarter's
    reported_on: date | None
    reported_eps: float | None
    estimated_eps: float | None


class EarningsHistory(BaseModel):
    """What one request for a ticker came to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticker: str
    outcome: Outcome
    quarters: tuple[QuarterEps, ...] = ()  # newest first; one per fiscal end
    reason: str | None = None  # why there are no quarters: for anything but ANSWERED, and only then

    @model_validator(mode="after")
    def _quarters_only_when_answered(self) -> Self:
        answered = self.outcome == "ANSWERED"
        if answered != bool(self.quarters):
            raise ValueError(f"{self.ticker}: quarters come with an answer, and only with one")
        if answered == bool(self.reason):
            raise ValueError(f"{self.ticker}: {self.outcome} says why, and only it")
        ends = [q.fiscal_end for q in self.quarters]
        if ends != sorted(set(ends), reverse=True):
            raise ValueError(f"{self.ticker}: quarters newest first, one per fiscal end")
        return self

    def quarter(self, fiscal_end: date) -> QuarterEps | None:
        """The quarter the source dates exactly so, if it gave one."""
        return next((q for q in self.quarters if q.fiscal_end == fiscal_end), None)


def _masked(text: str) -> str:
    return masked(text, 160)


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _number(value: object) -> float | None:
    """A figure as the source writes it, a string; "None", "" or anything else not a finite
    number is None — never 0."""
    try:
        number = float(str(value))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def parse(ticker: str, text: str) -> EarningsHistory:
    """An answer read: quarters, or the outcome and its reason."""
    try:
        body = json.loads(text)
    except ValueError:
        return _failed(ticker, f"not an earnings history: {_masked(text)}")
    if not isinstance(body, dict):
        return _failed(ticker, f"not an earnings history: {_masked(text)}")
    if not body:
        return EarningsHistory(
            ticker=ticker, outcome="NO_QUARTERS", reason="the source knows no quarters for it"
        )
    rows = body.get("quarterlyEarnings")
    if rows is None:
        for key in _NOTES:
            if key in body:
                note = str(body[key])
                outcome: Outcome = "REFUSED"
                if _LIMIT.search(note):
                    outcome = "LIMIT"
                elif key == "Error Message" and _NOT_COVERED.search(note):
                    outcome = "NO_QUARTERS"  # a ticker the source does not cover: "no estimate"
                return EarningsHistory(
                    ticker=ticker, outcome=outcome, reason=f"{key}: {_masked(note)}"
                )
        return _failed(ticker, f"no quarterly earnings in the answer: {_masked(text)}")
    if not isinstance(rows, list):
        return _failed(ticker, "the quarterly earnings are not a list")
    quarters: list[QuarterEps] = []
    seen: set[date] = set()
    for row in rows:
        end = _day(row.get("fiscalDateEnding")) if isinstance(row, dict) else None
        if end is None or end in seen:
            continue
        seen.add(end)
        quarters.append(
            QuarterEps(
                fiscal_end=end,
                reported_on=_day(row.get("reportedDate")),
                reported_eps=_number(row.get("reportedEPS")),
                estimated_eps=_number(row.get("estimatedEPS")),
            )
        )
    if not quarters:
        if rows:
            return _failed(ticker, "no quarter in the answer has a fiscal period end")
        return EarningsHistory(
            ticker=ticker, outcome="NO_QUARTERS", reason="the source lists no quarters for it"
        )
    # Newest first whatever order the source gives; of two rows for one quarter, its first stands.
    quarters.sort(key=lambda q: q.fiscal_end, reverse=True)
    return EarningsHistory(ticker=ticker, outcome="ANSWERED", quarters=tuple(quarters))


def _failed(ticker: str, reason: str) -> EarningsHistory:
    return EarningsHistory(ticker=ticker, outcome="FAILED", reason=reason)


def read_history(fetcher: Fetcher, ticker: str) -> EarningsHistory:
    """One request for ``ticker``. A fetch that fails is an outcome here, not an exception: the
    caller records every request, whatever it came to (PRD N3)."""
    url = f"{URL}&symbol={quote(ticker, safe='')}"
    try:
        fetched = fetcher.get(url)
    except LimitReached as exc:  # the fetcher's own pacing of the 25 a day
        return EarningsHistory(ticker=ticker, outcome="LIMIT", reason=exc.reason)
    except NotAllowed as exc:  # switched off, or no key
        return EarningsHistory(ticker=ticker, outcome="REFUSED", reason=exc.reason)
    except RateRefused as exc:
        return EarningsHistory(ticker=ticker, outcome="LIMIT", reason=exc.reason)
    except Refused as exc:
        return EarningsHistory(ticker=ticker, outcome="REFUSED", reason=exc.reason)
    except (Unreachable, FetchError) as exc:  # no answer, or one the client could not use
        return _failed(ticker, exc.reason)
    return parse(ticker, fetched.text())


def check(argv: Sequence[str], fetcher: Fetcher) -> int:
    """The owner's check on the host (PRD §8): one ticker asked once, what came back logged."""
    if len(argv) != 1 or not argv[0].strip():
        log.warning("earnings_history_refused", reason="usage", expected="TICKER")
        return EXIT_USAGE
    # The source's symbols are capitals: "rune" would spend a request on an empty answer.
    history = read_history(fetcher, argv[0].strip().upper())
    with_estimates = sum(q.estimated_eps is not None for q in history.quarters)
    log.info(
        "earnings_history_checked",
        ticker=history.ticker,
        outcome=history.outcome,
        quarters=len(history.quarters),
        with_estimates=with_estimates,
        latest=str(history.quarters[0].fiscal_end) if history.quarters else None,
        reason=history.reason,
    )
    return EXIT_ESTIMATES if history.outcome == "ANSWERED" and with_estimates else EXIT_NONE


def main(make_fetcher: Callable[..., Fetcher] = Fetcher) -> int:
    from trading_agent.config import load_settings, log_retired_keys
    from trading_agent.logging_setup import operator_level, setup_logging

    settings = load_settings()
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "earnings")
    log_retired_keys(settings)
    try:
        with make_fetcher(settings) as fetcher:
            return check(sys.argv[1:], fetcher)
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
