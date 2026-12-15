"""How the SEC's ticker map spells a share class: the root, a dash and one letter (Candidates t20).

`BRK-B` is Berkshire Hathaway's class B. The map spells a preferred, a unit, a warrant, a right and
a when-issued share the same way — `XYZ-P`, `XYZ-U` — and none of those is a class of common stock.
The universe (Candidates t05) and the broker's request (:mod:`trading_agent.ibkr`, which spells a
class `BRK B`) both read the one rule here, so they cannot disagree on which suffix is a class.
"""

from __future__ import annotations

from typing import Final, NamedTuple

# A one-letter dash suffix that is no share class: preferred, unit, warrant, right, when issued.
NOT_A_CLASS: Final = frozenset("PUWRV")


class ShareClass(NamedTuple):
    """A ticker spelled as a share class: ``BRK-B`` is root ``BRK``, letter ``B``."""

    root: str
    letter: str


def share_class(ticker: str) -> ShareClass | None:
    """``ticker``'s root and class letter when the map spells it as a share class, else None.

    One letter after the first dash, not one of :data:`NOT_A_CLASS`; the root is whatever comes
    before it, digits and dots included. More than one letter after the dash (`CDR-PB`, a
    preferred; `XYZ-WS`, a warrant) is no class, and neither is a dash with nothing before it.
    """
    root, dash, suffix = ticker.partition("-")
    if not dash or not root:
        return None
    if len(suffix) == 1 and suffix.isalpha() and suffix not in NOT_A_CLASS:
        return ShareClass(root, suffix)
    return None
