"""The measurement method's version and its rules (sad.md §8, ADR 0014).

None of these is a setting. A change to any of them is a reviewed change that raises
:data:`METHOD_VERSION`, so every verdict names the rules it was formed with (CONTEXT.md: method
version), and version 2 is stored beside version 1, never over it.

Derived rows — labels, exclusions, signals — are keyed by the version whose rules derived them,
:data:`SIGNALS_OF` of the method version. A change to a rule they are derived by — the entry, the
window, the benchmark, the size boundary, the labels, the exclusions — derives them afresh: the new
version maps to itself. A change only to how the verdict is judged maps to the version it reads, as
version 2 does (ADR 0018). The mapping only grows, so a stored verdict's version still names the
signals it read.
"""

from __future__ import annotations

from datetime import time
from typing import Final, Literal
from zoneinfo import ZoneInfo

METHOD_VERSION: Final = 2
# Each method version's labels, exclusions and signals: the version whose rules derived them.
# Version 2 changed only how the verdict is judged — by the opportunistic signals' lead over
# routine ones of the same month and size class (ADR 0018) — so it reads version 1's as they are:
# none is derived or priced again, and the version 1 verdicts stay beside the new ones.
SIGNALS_OF: Final[dict[int, int]] = {1: 1, 2: 1}
SIGNALS_VERSION: Final = SIGNALS_OF[METHOD_VERSION]

# Entry: the open of the first session that begins after the acceptance time (PRD AC-03). Every US
# session opens at 09:30 New York time, half days included; only the close moves.
NEW_YORK: Final = ZoneInfo("America/New_York")
SESSION_OPEN: Final = time(9, 30)

# Exit: the close of the last session on or before this many calendar days after the entry.
WINDOW_DAYS: Final = 30

# Size class: market value against this boundary; exactly this much is large.
SIZE_BOUNDARY_USD: Final = 5_000_000_000.0

# Benchmark: the index fund a signal's outcome is measured against, by its size class — the
# large-company fund for a large company, the small-company fund for a small one.
LARGE_INDEX: Final = "SPY"
SMALL_INDEX: Final = "IWM"

# Prices as traded from the broker's split-restated bars (data-model.md R-2, the owner's route of
# 2026-10-12): a split since a day divides its whole range by its ratio, and the smallest common
# ratio is 5-for-4. So a filed price inside a day's range whose high is under this many times its
# low means no split since that day; a wider day could hide one, and goes to the free source.
SPLIT_GUARD: Final = 1.25

# Margin: a 95% interval around the average, in which each calendar month of entry sessions counts as
# one observation — the spread between the months' own averages, each weighed by its share of the
# signals, with Student's t on one degree of freedom fewer than the months (`margin.py`). Fewer than
# two months give no interval at all: the margin is unbounded, which reaches both sides of any line
# and so reads "cannot tell yet" (tracker O10). From version 2 the verdict is judged on the lead —
# opportunistic less routine within each month and size class, each such cell weighed by its
# thinner side — whose margin is the same interval on the months' differences (ADR 0018).
MARGIN_LEVEL: Final = 0.95

# Labels: an insider's label for a calendar year comes from this many calendar years before it
# (CONTEXT.md: opportunistic / routine / unclassified insider).
LABEL_YEARS: Final = 3

# Footnote words that describe a purchase in the company's own offering, whose price the company
# set rather than the market (PRD AC-04, research.md §4). Matched as whole words, ignoring case.
# Units and warrants count only as the offering's bundle — units made of shares and warrants, or
# warrants bought with the shares — because footnotes name them for other reasons too: restricted
# stock units granted, a partnership's common units, warrants already held. Those describe no
# offering, and AC-04 excludes a purchase only for notes that do.
OFFERING_WORDS: Final = (
    r"private[\s-]+placements?",
    r"registered[\s-]+direct",
    r"public[\s-]+offerings?",
    r"units?(?:\W+\w+){0,6}?\W+(?:consist\w*|compris\w*|composed)\s+of",
    r"(?:together|along)\s+with(?:\W+\w+){0,4}?\W+warrants?",
    r"accompanying\s+warrants?",
)

PlanKind = Literal["employee", "director", "dividend reinvestment"]

# Footnote words that name a company stock plan, by kind: the plan sets the price or the calendar —
# an employee or a director stock purchase plan, a director's fees spent through a plan, a dividend
# reinvested automatically — so the purchase says nothing about the insider's judgement of the
# market (the owner's decisions, 2026-10-12: tracker O15 for employee plans, O17 for the other
# two). A dividend reinvested through a broker's programme rather than the company's counts too:
# the reinvestment is just as automatic. Matched as whole words, ignoring case. Not counted: a
# mention negated shortly before it in its sentence ("not under the ESPP"), and a dividend
# reinvestment plan's mention in a footnote about optional or voluntary cash — a purchase the
# insider chose to make, through the plan, rather than a dividend reinvested. Measured on the full
# 2026Q3 data set: see tracker O17. A mixed line ("Includes 1,137 shares acquired through dividend
# reinvestment", in a larger purchase) is excluded whole. A 401(k) plan, a direct stock purchase
# plan and a management buying programme in the open market are no plan of these kinds, and are
# scored.
COMPANY_PLAN_WORDS: Final[dict[PlanKind, tuple[str, ...]]] = {
    "employee": (
        r"(?:employee|associate)s?'?\s+(?:stock|share)[\s-]+purchase\s+(?:plans?|programs?)",
        r"ESPPs?",
    ),
    "director": (
        r"(?:non-employee\s+)?directors?'?\s+(?:stock|share)[\s-]+purchase\s+(?:plans?|programs?)",
        r"directors?'?\s+(?:compensation|fees?|retainers?)\s+to\s+(?:purchase|buy|acquire)",
    ),
    "dividend reinvestment": (
        r"dividends?[\s-]+reinvest\w*",
        r"reinvest\w*\s+of\s+(?:the\s+)?(?:cash\s+)?dividends?",
        r"DRIPs?",
        r"DRSPPs?",
    ),
}
# A footnote with these words describes cash the insider chose to invest through a dividend
# reinvestment plan, not a dividend reinvested.
OPTIONAL_CASH_WORDS: Final = (r"optional\s+cash", r"voluntary\s+cash")
# Words that negate a plan's mention when they come shortly before it — within
# NEGATION_REACH words — in the same sentence: "not pursuant to the ESPP", "following the
# withdrawal from the dividend reinvestment plan".
NEGATING_WORDS: Final = (
    r"not",
    r"other\s+than",
    r"outside",
    r"exclud\w*",
    r"never",
    r"rather\s+than",
    r"withdr[ae]w\w*",
    r"terminat\w*",
    r"discontinu\w*",
    r"ceas\w*",
    r"disabl\w*",
    r"opt(?:s|ed|ing)?\s+out",
)
NEGATION_REACH: Final = 6
