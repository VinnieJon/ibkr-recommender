"""The words a tab and a message share (Iter 6; Iter 7 t08), so the Log tab, Positions, the
Calendar and the phone say one thing in one way.

A leaf: it loads no store, so `notify.messages`, which the collection and the selection import too,
never brings the position state with it (iter7-notifications PRD N7).
"""

from __future__ import annotations

from typing import Final

from trading_agent.earnings.models import TimeOfDay
from trading_agent.trailing.gate import Refused

# Why a holding shows no new price this cycle (Iter 6 AC-07), by the gate's reason; a test holds the
# keys to the gate's refusals.
PRICE_NOTES: Final[dict[Refused, str]] = {
    "not_positive": "the broker's price was not positive",
    "implausible_move": "a move too large to take until the next reading confirms it",
    "position_closed": "the position is recorded as closed",
}
# A price taken with no time of the broker's for it: shown, never dated by when it was read (AC-09).
NO_PRICE_TIME: Final = "the broker gave no time for this price"
# A reading that listed no positions, not yet confirmed by the next (ADR 0023): the Log tab and the
# message say it once.
KEPT_DETAIL: Final = (
    "the broker listed no positions: every position, its peak and its percent are kept until the "
    "next reading confirms it (ADR 0023)"
)
# The reading after a kept one lists positions again (ADR 0023): the empty one closed nothing.
LISTED_AGAIN_DETAIL: Final = (
    "the broker lists the positions again: the empty reading before closed nothing (ADR 0023)"
)
# Why a tab was not written when the cycle stopped after storing its reading, before the error that
# stopped it: the run's record and each tab left say it so, and a message says the error once.
CYCLE_STOPPED: Final = "not written: the cycle stopped — "
# A report's time in words, on the Calendar tab and in Iter 7's messages alike.
TIME_WORDS: Final[dict[TimeOfDay, str]] = {
    "pre-market": "before the open",
    "post-market": "after the close",
}


def closed_detail(closed: int) -> str:
    """An empty reading that confirmed the one before (ADR 0023): the open peaks it closed for good.
    With none open — the positions kept had only their percents — it says the positions are gone."""
    if closed == 0:
        return (
            "the broker listed no positions a second time: the positions kept are gone, with their "
            "percents; no open peak was left to close (ADR 0023)"
        )
    peaks = "peak" if closed == 1 else "peaks"
    return (
        f"the broker listed no positions a second time: {closed} open {peaks} closed for good; "
        "a position held again starts a new one (ADR 0023)"
    )
