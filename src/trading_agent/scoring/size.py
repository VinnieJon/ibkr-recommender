"""A company's size class at the time of a purchase (CONTEXT.md: size class; sad.md §8, method v1).

Market value is the shares outstanding the company last reported to the SEC before the purchase,
times its close as traded on the session before the purchase — raw, never adjusted, because a
later split restates an adjusted close and would move the company across the boundary
(data-model.md rule R-2).

"Reported before" means *filed* before the purchase date (the owner's decision, 2026-10-12, O9). A
10-Q's cover date (``as_of``) comes days before its filing, and a purchase in between must not use
a count the SEC did not have yet. Of the reports filed in time, the latest cover date counts, and
for that date the latest filing: a correction public by then replaces the count it corrects.

A known limit of method version 1, open as O8: a split between the cover date and the purchase puts
the count and the close on different bases — a 10-for-1 split divides the market value by ten.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from trading_agent.scoring.method import SIZE_BOUNDARY_USD
from trading_agent.scoring.sessions import SessionCalendar

# SizeClass is the store's: a CHECK fixes its two values, and the store cannot import this module.
from trading_agent.state.disclosure_store import DailyBar, SharesOutstanding, SizeClass


def size_class(
    issuer_cik: str,
    reports: Sequence[SharesOutstanding],
    bars: Sequence[DailyBar],
    calendar: SessionCalendar,
    purchased_on: date,
) -> SizeClass | None:
    """The size class of ``issuer_cik`` on ``purchased_on``, or ``None`` when there is none.

    None — no shares reported before the purchase, or no close as traded on the session before
    it — means the purchase is excluded and counted (sad.md §8). A calendar that does not reach the
    purchase is refused rather than answered with None, which would exclude it for good: size a
    purchase once its entry session is known, and the calendar always reaches it.
    """
    others = {r.issuer_cik for r in reports} | {b.instrument for b in bars}
    others.discard(issuer_cik)
    if others:
        raise ValueError(f"rows of {sorted(others)} passed to size {issuer_cik}")
    previous = calendar.previous_session(purchased_on)
    if previous is None:
        raise ValueError(f"the calendar ends {calendar.last}, before the purchase on {purchased_on}")
    reported = [r for r in reports if r.filed_date < purchased_on]
    if not reported:
        return None
    as_of, filed = max((r.as_of, r.filed_date) for r in reported)
    counts = {r.shares for r in reported if (r.as_of, r.filed_date) == (as_of, filed)}
    if len(counts) > 1:
        raise ValueError(
            f"{len(counts)} share counts for {issuer_cik} as of {as_of}, filed {filed}"
        )
    shares = counts.pop()
    closes = [b.raw_close for b in bars if b.session == previous]
    if len(closes) > 1:
        raise ValueError(f"{len(closes)} bars for {issuer_cik} on {previous}")
    if not closes or closes[0] is None:
        return None
    return "LARGE" if shares * closes[0] >= SIZE_BOUNDARY_USD else "SMALL"
