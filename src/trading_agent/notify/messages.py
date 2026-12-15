"""The catalogue: every kind of notification as the plain text the user reads (PRD AC-01, AC-04,
AC-05, AC-07 - AC-14, AC-17; iter7-notifications sad §8).

Each builder takes what changed, as a model, and the moment and settings it is written at, and
returns the message: plain text, never markup — sent without a parse mode, so a company's name or a
source's reason is shown as it is — at most 4,096 characters, the development mark first when the
settings set one, and the promise last ("next by …", AC-05).

Outside text — a symbol, a source's reason, a value typed on `Mine` — goes through :func:`plain`
first: the chat turns a bare address, a domain or an `@name` into a link even in plain text, so each
is broken with a character that looks the same (sad §8; AC-17).

Every time carries its day, `Mon 26 Oct 21:30 Kyiv`: the text is stored as written and may reach the
phone a day later (AC-03), when a bare `21:30 Kyiv` would read as that day's.

The numbers are the dashboard's, formatted as its template shows them (`dashboard.cells.two_places`,
`percent`), so a stop on the phone and the stop on Positions read alike (AC-04). The words never tell
the user to trade: a `STOP TRIGGERED` is a prompt to look (`CONTEXT.md` *Flag*; AC-17).

Each kind's mark, so the phone's list tells them apart at a glance:

| Kind | Mark |
|---|---|
| a Flag that becomes `STOP TRIGGERED` | 🔴 |
| `WATCH` | 🟡 |
| back to `OK` | 🟢 |
| `NEW` | 🆕 |
| holdings new or gone | 📋 |
| a value the user typed, applied | ✏️ |
| earnings ahead | 📅 |
| the month's selection | 🗂 |
| a failure, a refusal, an empty reading | ⚠️ |
| a run back, a day with every cycle done | ✅ |
| a sold stock's re-entry level reached (ADR 0024) | 📈 |
| a sold stock's watch begun or waiting | 👁 |

Pure: no network, no database, no clock — the moment is handed in.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from trading_agent.candidates.schedule import next_due
from trading_agent.config import NotifyConfig, NotifyProcess
from trading_agent.dashboard.cells import (
    KYIV,
    day_in_words,
    in_kyiv,
    month_in_words,
    percent,
    two_places,
)
from trading_agent.dashboard.view import PositionView
from trading_agent.dashboard.words import (
    KEPT_DETAIL,
    LISTED_AGAIN_DETAIL,
    NO_PRICE_TIME,
    PRICE_NOTES,
    TIME_WORDS,
    closed_detail,
)
from trading_agent.earnings.models import TimeOfDay
from trading_agent.market.holdings import READ_FLAGS
from trading_agent.logging_setup import redact
from trading_agent.notify.kinds import MAX_LENGTH, MessageKind, length
from trading_agent.notify.schedule import next_start, promise
from trading_agent.trailing import Flag, Refusal
from trading_agent.trailing.gate import Refused

# The most symbols a list in one message names; the rest are counted, so a long list cannot push a
# message past the limit.
MAX_NAMED: Final = 60
DELAYED: Final = "15 minutes delayed"  # ADR 0010
_FLAG_MARKS: Final[dict[Flag, str]] = {
    "STOP TRIGGERED": "🔴",
    "WATCH": "🟡",
    "OK": "🟢",
    "NEW": "🆕",
}
_PROCESS_WORDS: Final[dict[NotifyProcess, str]] = {
    "cycle": "cycle",
    "collection": "nightly collection",
    "selection": "selection",
}


# What the chat would turn into a link, a mention or a command, and what breaks each: a character
# that looks the same and is not the one its parser looks for.
_SURROGATE: Final = re.compile("[\ud800-\udfff]")  # half a pair, alone: no character at all
_SCHEME: Final = "://"
_DOT: Final = re.compile(r"(?<=\w)\.(?=\w)")  # in a domain, `www.` included
_LEADING: Final = re.compile(r"(?<!\w)[@/](?=\w)")  # `@name`, `/command`
_NOT_A_LINK: Final = {"/": "\u2215", "@": "\uff20", ".": "\u2024"}  # ∕ ＠ ․


def plain(text: str) -> str:
    """Outside text as the chat will show it: never a secret, a link, a mention or a command (sad
    §8; AC-16, AC-17).

    A secret — a key in an address, a registered secret's value, which an error's text can carry —
    is masked first, as in a log line (``logging_setup.redact``): reasons reach the chat and
    `notifications.db` from every run, the cycle's included. Then ``https://evil.example`` becomes
    ``https:∕∕evil․example``, ``@name`` becomes ``＠name`` and ``/start`` becomes ``∕start`` — the
    same to the eye, nothing the chat's parser finds. Half a surrogate pair, which an OS error can
    carry, becomes U+FFFD, so the message can still be stored and sent.
    """
    text = redact(_SURROGATE.sub("\ufffd", text))
    text = text.replace(_SCHEME, ":" + _NOT_A_LINK["/"] * 2)
    text = _DOT.sub(_NOT_A_LINK["."], text)
    return _LEADING.sub(lambda found: _NOT_A_LINK[found.group()], text)


class Message(BaseModel):
    """One notification, ready to queue: its kind and its text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: MessageKind
    text: str = Field(min_length=1)

    @model_validator(mode="after")
    def _within_the_limit(self) -> Message:
        if length(self.text) > MAX_LENGTH:
            raise ValueError(f"a message is at most {MAX_LENGTH} UTF-16 code units")
        return self


class Written(BaseModel):
    """When a message is written and the settings it is written with: the promise and the mark
    come from them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime  # with its zone: every time a message prints is placed in Kyiv from it
    notify: NotifyConfig


class TrailShift(BaseModel):
    """The user's own percent, changed on `Mine` — when it turned a Flag (AC-11). ``to_default``:
    the cell was cleared, and the holding is back on the settings' default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    old_pct: float  # in percent: 8.0
    new_pct: float
    to_default: bool = False


class FlagChange(BaseModel):
    """A holding's Flag, changed since the one delivered (AC-01). ``view`` is the holding's row on
    Positions this cycle, so the message's numbers are the tab's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    old: Flag | None
    view: PositionView
    because: TrailShift | None = None
    # The market reading's line (market-or-stock AC-01 - AC-08), the message's second; None when
    # it was left out (AC-09) — the message says nothing of it then.
    market_line: str | None = None


class NewHolding(BaseModel):
    """A holding seen for the first time (AC-12)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    qty: float = Field(allow_inf_nan=False)
    stop: float | None  # its first stop; None while it has no price


class GoneSale(BaseModel):
    """A holding gone that the broker's record shows sold in full: its price net of commission and
    realized profit, both the broker's, and whether a watch follows it (portfolio progress AC-18)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    net_price: float = Field(gt=0, allow_inf_nan=False)
    realized: float = Field(allow_inf_nan=False)
    # Whether a watch follows it: False while `no` stands in its `Sold at` on `Mine` (AC-08); None
    # when the plan began none for another reason, which its own message tells, or was not made.
    watched: bool | None = True


class HoldingsChange(BaseModel):
    """Holdings new and gone in one cycle (AC-12); of those gone, the ones the broker's record shows
    sold, and the ones with no sale found and no price on `Mine`, which the message tells how to
    watch after the sale (portfolio progress AC-06, AC-18)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    new: tuple[NewHolding, ...] = ()
    gone: tuple[str, ...] = ()
    sold: tuple[GoneSale, ...] = ()
    unwatched: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _something_changed(self) -> HoldingsChange:
        if not (self.new or self.gone):
            raise ValueError("a holdings message tells of a holding new or gone")
        return self


class HoldingsStart(BaseModel):
    """The holdings when notifications start: nothing told before, so none is new to the user —
    each is listed with its stop as it is now (AC-12)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    held: tuple[NewHolding, ...] = Field(min_length=1)


class ListedAgain(BaseModel):
    """The reading after a kept empty one lists positions again: the empty one closed nothing
    (ADR 0023)."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class EmptyReading(BaseModel):
    """A reading that listed no positions (AC-12; ADR 0023). ``closed`` is None for the first, which
    kept every position; for the next, which confirmed it, the open peaks it closed — 0 when the
    positions kept had only their percents."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    closed: int | None = Field(default=None, ge=0)


class PriceRefusal(BaseModel):
    """A price the gates refused this cycle (AC-10)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    refused: float
    last_accepted: float | None
    reason: Refused


class MineRefusal(BaseModel):
    """A trailing percent on `Mine` that cannot be right; the percent in force stays (AC-11)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refusal: Refusal
    in_force: float | None  # in percent; None when the holding has none yet


class TrailChange(BaseModel):
    """The user's percent applied, and the stop it moved (AC-11). ``to_default``: the cell was
    cleared, and the new percent is the settings' default, not the user's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    old_pct: float  # in percent
    new_pct: float
    old_stop: float | None
    new_stop: float | None
    to_default: bool = False


class EarningsAhead(BaseModel):
    """A held company's next expected report, two trading days (NYSE, by rule) ahead (AC-13)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    report_date: date
    time_of_day: TimeOfDay | None


class RunFailure(BaseModel):
    """A run's first failure in a row, or one within the row of a class not told in it yet (AC-07,
    AC-08; the owner, 2026-10-26). When it is next tried is the module's, from the timer's
    schedule."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    process: NotifyProcess
    at: AwareDatetime  # when the failed run started
    reason: str  # in plain words, as the run recorded it
    # What still holds: "the stops shown are as of Mon 26 Oct 17:45 Kyiv" — a time in it written by
    # `dashboard.cells.in_kyiv`, with its day, as every time here is.
    holds: str | None = None
    # Within a row of failures, the first failed run's start: this one brings a class not told yet.
    # None for the first failure in a row.
    still_since: AwareDatetime | None = None


class RunReturn(BaseModel):
    """The first good run after failures (AC-07, AC-08): what `notifications.db` keeps of them — the
    first failure's time and how many failed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    process: NotifyProcess
    at: AwareDatetime  # when the good run started
    failing_since: AwareDatetime  # the first failed run's start
    failed_runs: int = Field(ge=1)


class SelectionReady(BaseModel):
    """The month's selection finished (AC-14); ``failed_tries``, the month's attempts that failed
    before it, so the success says it recovered (AC-08)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    month: date  # any day of the month it is the selection of
    shown: int = Field(ge=0)
    failed_tries: int = Field(default=0, ge=0)


class SelectionFailed(BaseModel):
    """The month's selection failed (AC-14, AC-08). When it is tried again is the module's, by the
    selection's own rule; ``weekday`` is the settings' `candidates.selection_weekday`.
    ``succeeded``: the month's selection was made before this try — a hand run's — so the next is
    the next month's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    month: date
    reason: str
    weekday: int = Field(ge=0, le=6)
    succeeded: bool = False


class DayFailure(BaseModel):
    """The day's cycles that failed for one reason: when each started, and the reason as the runs
    recorded it (AC-09). A row of failures tells each class once (AC-07; the owner, 2026-10-26); the
    summary names every failed cycle with its own reason, the same evening (the review of PR #133)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    started: tuple[AwareDatetime, ...] = Field(min_length=1)
    reason: str


class DaySummary(BaseModel):
    """The day after its last cycle (AC-09)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date  # the New York trading day
    cycles_ok: int = Field(ge=0)
    cycles_scheduled: int = Field(ge=1)
    stop: tuple[str, ...] = ()
    watch: tuple[str, ...] = ()
    unpriced: tuple[str, ...] = ()  # holdings still `NEW`: no price taken yet
    collection: str  # the last collection's outcome, as the dashboard words it
    failed: tuple[DayFailure, ...] = ()  # the day's failed cycles, by reason, in order
    watched: tuple[WatchedStock, ...] = ()  # stocks watched after a sale (post-sale watch AC-12)
    # The candidates' report conclusions told since the last day summary, each "ITW 2 of 3
    # improved (estimate came)" (candidates-additions AC-10).
    reported: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _within_the_day(self) -> DaySummary:
        if self.cycles_ok > self.cycles_scheduled:
            raise ValueError("no more cycles succeed than were scheduled")
        return self


class ReentrySignal(BaseModel):
    """A sold stock's re-entry level reached (post-sale watch AC-02 - AC-04; ADR 0024): the numbers
    worked out by ``reentry``, at the level."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    low: float
    level: float
    price: float
    price_at: datetime | None
    profit: float  # per share
    # On the current basis, as ``profit`` is: the sale's result and the move since it (owner,
    # 2026-12-12).
    sale_price: float = Field(gt=0, allow_inf_nan=False)
    avg_cost: float = Field(gt=0, allow_inf_nan=False)
    kind: Literal["LIMITED", "CAPPED", "TOO_SMALL", "NO_PROFIT"]
    pct: float  # the suggested trailing percent, in percent
    stop: float
    risk: float  # per share, for a re-buy at the level
    own: float  # of the risk, the user's own money
    before_watch: bool = False

    @model_validator(mode="after")
    def _one_profit(self) -> ReentrySignal:
        # The message gives the sale's result and "the profit the sale earned" in two lines: one
        # number, or the two would disagree.
        if not math.isclose(self.profit, self.sale_price - self.avg_cost, rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError("the profit is the sale price less the cost")
        return self


class WatchNote(BaseModel):
    """What is told once of a watch after a sale besides its signal (AC-01, AC-07b, AC-08, AC-13)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    what: Literal["begun", "waiting", "split", "unpriced"]
    sale_price: float | None = None
    avg_cost: float | None = None  # a watch begun: what the shares sold cost
    low: float | None = None
    level: float | None = None
    ratio: float | None = None
    since: datetime | None = None

    @model_validator(mode="after")
    def _begun_with_its_numbers(self) -> WatchNote:
        # A watch begun says what the sale made (post-sale watch AC-01, amended 2026-12-12).
        if self.what == "begun" and not (
            self.sale_price and self.sale_price > 0 and self.avg_cost and self.avg_cost > 0
        ):
            raise ValueError("a watch begun gives its sale price and its cost")
        return self


class SoldRefusal(BaseModel):
    """A sale price on `Mine` refused, or not used beside the broker's own, once until the cell
    changes (post-sale watch AC-07; portfolio progress AC-07)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    column: Literal["Sold at"] = "Sold at"
    value: str
    why: str
    # The broker's own sale price, used in place of the one typed: the watch follows it.
    used: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # The broker's sale itself not watched, nothing typed: ``value`` is its price (AC-02).
    sale: bool = False


class WatchedStock(BaseModel):
    """A stock watched after a sale, as the day summary lists it (AC-12)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    level: float
    # How far the last price is below the level, as a fraction; at or below 0 once reached; None
    # before its first price.
    to_level: float | None


# ---- the builders -------------------------------------------------------------------------------


def flag_message(change: FlagChange, written: Written) -> Message:
    """A Flag changed (AC-01); `STOP TRIGGERED` with its proof (AC-04). Each says what the holding
    cost and what it has earned or lost at its last price, as Positions' `P&L $` and `P&L %` do; a
    `WATCH` or an `OK` also what it would at its stop (AC-01, AC-04 amended by the owner on
    2026-12-12)."""
    v = change.view
    symbol = plain(v.symbol)
    was = change.old if change.old is not None else "none"
    # The market reading, second, so a phone's lock screen shows it with the headline (AC-08).
    reading = [change.market_line] if change.market_line and v.flag in READ_FLAGS else []
    if v.flag == "STOP TRIGGERED":
        lines = [
            f"🔴 STOP TRIGGERED {symbol} {_price(v.last)} ≤ stop {_price(v.stop)}",
            *reading,
            f"was {was} · {_when(v.last_as_of)}",
            f"stop {_price(v.stop)} = peak {_price(v.peak)} × (1 − {_pct(v.pct)})",
            _cost(v),
            f"A prompt to look at {symbol} at the broker, not an order.",
        ]
    else:
        lines = [f"{_FLAG_MARKS[v.flag]} {symbol}: {was} → {v.flag}", *reading]
        if v.last is None:
            lines.append("no price yet")
        else:
            above = f" · {percent(v.dist)} above it" if v.dist is not None else ""
            peak = f" · peak {_price(v.peak)}" if v.peak is not None else ""
            lines.append(f"last {_price(v.last)} · {_when(v.last_as_of)}")
            lines.append(f"stop {_price(v.stop)}{above}{peak}")
        lines.append(_cost(v))
        cost = _known_cost(v)
        if cost is not None and v.stop is not None and v.flag in ("WATCH", "OK"):
            lines.append(f"at the stop: {_gain(v.stop, cost, v.qty)}")
    if change.because is not None:
        shift = change.because
        if shift.to_default:
            lines.append(
                f"turned by your trailing percent on Mine, cleared: {_pct(shift.old_pct)} → "
                f"{_pct(shift.new_pct)} (the default)"
            )
        else:
            lines.append(
                f"turned by your trailing percent on Mine: {_pct(shift.old_pct)} → "
                f"{_pct(shift.new_pct)}"
            )
    return _finish("FLAG", lines, written)


def holdings_message(
    change: HoldingsChange | HoldingsStart | EmptyReading | ListedAgain, written: Written
) -> Message:
    """Holdings new and gone, the holdings when notifications start, or a reading that listed none
    and the one that lists them again (AC-12; ADR 0023)."""
    if isinstance(change, EmptyReading):
        said = KEPT_DETAIL if change.closed is None else closed_detail(change.closed)
        lines = [f"⚠️ {_sentence(said)}"]
    elif isinstance(change, ListedAgain):
        lines = [f"✅ {_sentence(LISTED_AGAIN_DETAIL)}"]
    elif isinstance(change, HoldingsStart):
        count = len(change.held)
        noun = "position" if count == 1 else "positions"
        lines = [f"📋 Notifications start: you hold {count} {noun} —"]
        for h in change.held[:MAX_NAMED]:
            now = f"stop now {_price(h.stop)}" if h.stop is not None else "no price yet"
            lines.append(f"{plain(h.symbol)} {_qty(h.qty)}, {now}")
        if count > MAX_NAMED:
            lines.append(f"and {count - MAX_NAMED} more")
    else:
        lines = ["📋 Holdings changed"]
        for h in change.new[:MAX_NAMED]:
            first = f"first stop {_price(h.stop)}" if h.stop is not None else "no price yet"
            lines.append(f"new: {plain(h.symbol)} {_qty(h.qty)}, {first}")
        if len(change.new) > MAX_NAMED:
            lines.append(f"new: {len(change.new) - MAX_NAMED} more")
        if change.gone:
            lines.append(f"gone: {_names(change.gone)}")
        for s in change.sold[:MAX_NAMED]:
            symbol = plain(s.symbol)
            lines.append(
                f"{symbol} sold at {_price(s.net_price)} a share net of commission · realized "
                f"{_signed(two_places(s.realized))} $, the broker's"
            )
            if s.watched is True:
                lines.append(
                    f"{symbol} watched after the sale from the next cycle; no in its Sold at on "
                    "Mine stops it"
                )
            elif s.watched is False:
                lines.append(f"{symbol} not watched: no stands in its Sold at on Mine")
        if change.unwatched:
            lines.append(
                f"No sale of {_names(change.unwatched)} found in the broker's record yet: to watch "
                "it after the sale, type its sale price in Sold at on Mine."
            )
    return _finish("HOLDINGS", lines, written)


def price_refused_message(refusal: PriceRefusal, written: Written) -> Message:
    """A refused price: its stop and Flag not recomputed (AC-10)."""
    why = PRICE_NOTES[refusal.reason]
    last = (
        f"last accepted {_price(refusal.last_accepted)}"
        if refusal.last_accepted is not None
        else "no price accepted before"
    )
    lines = [
        f"⚠️ {plain(refusal.symbol)}: the broker's price {_price(refusal.refused)} was not taken "
        f"— {why}",
        f"{last} · its stop and Flag were not recomputed",
        "Check the price at the broker.",
    ]
    return _finish("PRICE_REFUSED", lines, written)


def mine_refused_message(note: MineRefusal, written: Written) -> Message:
    """A value on `Mine` refused, once until the cell changes (AC-11)."""
    r = note.refusal
    stays = (
        f"the percent in force stays {_pct(note.in_force)}"
        if note.in_force is not None
        else "no percent of its own is in force"
    )
    lines = [f'⚠️ Mine: {plain(r.symbol)} "{plain(r.value)}" not taken — {r.message}', stays]
    return _finish("MINE_REFUSED", lines, written)


def trail_changed_message(change: TrailChange, written: Written) -> Message:
    """The user's percent applied, with the stop it moved (AC-11); a cell cleared names the new
    percent as the default's, never the user's."""
    stop = (
        f" · stop {_price(change.old_stop)} → {_price(change.new_stop)}"
        if change.old_stop is not None or change.new_stop is not None
        else ""
    )
    if change.to_default:
        said = f"trailing percent {_pct(change.old_pct)} → {_pct(change.new_pct)} (the default)"
    else:
        said = f"your trailing percent {_pct(change.old_pct)} → {_pct(change.new_pct)}"
    lines = [f"✏️ {plain(change.symbol)}: {said}{stop}"]
    return _finish("TRAIL_CHANGED", lines, written)


def earnings_message(ahead: EarningsAhead, written: Written) -> Message:
    """A held company reports soon: the date, before or after the session, expected (AC-13)."""
    when = TIME_WORDS.get(ahead.time_of_day) if ahead.time_of_day is not None else None
    at = f", {when}" if when else ", time not given"
    lines = [
        f"📅 {plain(ahead.symbol)} reports {day_in_words(ahead.report_date)}{at}",
        "expected, not confirmed by the company",
    ]
    return _finish("EARNINGS", lines, written)


def run_failed_message(failure: RunFailure, written: Written) -> Message:
    """A run's first failure in a row, or one within the row of a class not told yet with since when
    it fails, and when its timer next starts it (AC-07, AC-08; the owner, 2026-10-26)."""
    name = _PROCESS_WORDS[failure.process]
    if failure.still_since is None:
        lines = [f"⚠️ The {name} of {in_kyiv(failure.at)} failed: {plain(failure.reason)}"]
    else:
        lines = [
            f"⚠️ The {name} of {in_kyiv(failure.at)} failed for another reason: "
            f"{plain(failure.reason)}",
            f"failing since {in_kyiv(failure.still_since)}",
        ]
    if failure.holds:
        lines.append(plain(failure.holds))
    lines.append(f"next try {in_kyiv(next_start(failure.process, written.now))}")
    return _finish("RUN_FAILED", lines, written)


def stops_shown_as_of(positions_written: datetime) -> str:
    """What still holds while cycles fail (AC-07) — a :attr:`RunFailure.holds`: Positions shows the
    stops of the last cycle that wrote it. ``positions_written`` is that cycle's moment: the failed
    cycle's own when it wrote Positions before it failed — a cycle that ends ``PARTIAL`` for a tab
    after it — else the last one that did."""
    return f"the stops shown are as of {in_kyiv(positions_written)}"


def run_back_message(back: RunReturn, written: Written) -> Message:
    """The first good run after failures, and how many were lost since when (AC-07, AC-08)."""
    name = _PROCESS_WORDS[back.process]
    runs = "run" if back.failed_runs == 1 else "runs"
    lines = [
        f"✅ The {name} is back after {back.failed_runs} failed {runs} since "
        f"{in_kyiv(back.failing_since)}",
        f"this run started {in_kyiv(back.at)}",
    ]
    return _finish("RUN_BACK", lines, written)


def selection_ready_message(ready: SelectionReady, written: Written) -> Message:
    """The month's selection made, with how many tries failed before it (AC-14, AC-08)."""
    if ready.shown == 0:
        shown = "no company passed the checks"
    else:
        noun = "candidate" if ready.shown == 1 else "candidates"
        shown = f"{ready.shown} {noun} on the Candidates tab"
    lines = [f"🗂 The {month_in_words(ready.month)} selection is ready: {shown}"]
    if ready.failed_tries:
        tries = "try" if ready.failed_tries == 1 else "tries"
        lines.append(f"after {ready.failed_tries} failed {tries}")
    return _finish("SELECTION", lines, written)


def selection_failed_message(failed: SelectionFailed, written: Written) -> Message:
    """One failed try of the month's selection: why, and when it is tried again, or that its
    retries are spent (AC-14, AC-08)."""
    month = month_in_words(failed.month)
    lines = [f"⚠️ The {month} selection failed: {plain(failed.reason)}"]
    made = f"{failed.month:%Y-%m}" if failed.succeeded else None
    due = next_due(written.now, weekday=failed.weekday, succeeded_month=made)
    local = due.astimezone(KYIV)
    if (local.year, local.month) == (failed.month.year, failed.month.month):
        lines.append(f"tried again {in_kyiv(due)}")
    else:
        why_not = "the month's selection was made before it" if made else "its retries are spent"
        lines.append(
            f"not tried again: {why_not}; the {month_in_words(local.date())} "
            f"selection {in_kyiv(due)}"
        )
    return _finish("SELECTION", lines, written)


def day_summary_message(summary: DaySummary, written: Written) -> Message:
    """The day after its last cycle; on a quiet day, the only message (AC-09, N4)."""
    done = summary.cycles_ok == summary.cycles_scheduled
    lines = [
        f"{'✅' if done else '⚠️'} {day_in_words(summary.day)}: {summary.cycles_ok} of "
        f"{summary.cycles_scheduled} cycles",
        f"STOP TRIGGERED: {_names(summary.stop)}",
        f"WATCH: {_names(summary.watch)}",
    ]
    if summary.unpriced:
        lines.append(f"not priced yet: {_names(summary.unpriced)}")
    if summary.watched:
        lines.append(f"watched after a sale: {_watched(summary.watched)}")
    if summary.reported:
        # One line, no message of its own (candidates-additions AC-10); never buy or sell (AC-08).
        named = " · ".join(plain(r) for r in summary.reported[:MAX_NAMED])
        more = len(summary.reported) - MAX_NAMED
        if more > 0:
            named += f" · and {more} more on Findings"
        lines.append(f"Candidates reported: {named} · not a recommendation")
    for failure in summary.failed:
        times = ", ".join(in_kyiv(t, with_day=False) for t in failure.started)
        lines.append(f"failed {times}: {plain(failure.reason)}")
    lines.append(f"collection: {plain(summary.collection)}")
    return _finish("DAY_SUMMARY", lines, written)


def reentry_message(signal: ReentrySignal, written: Written) -> Message:
    """A sold stock's re-entry level reached, with the percent to type on `Mine` if the user buys
    (AC-02 - AC-04). Never "buy", never a number of shares, never "no risk" (AC-11; ADR 0024). It
    gives the sale's result and the price's move since the sale, a share each (owner, 2026-12-12)."""
    s = signal
    symbol = plain(s.symbol)
    if s.before_watch:
        head = f"📈 {symbol} is already above its re-entry level {_price(s.level)}: {_price(s.price)}"
    else:
        head = (
            f"📈 {symbol} up from its low {_price(s.low)} to {_price(s.price)}: re-entry level "
            f"{_price(s.level)} reached"
        )
    lines = [
        head,
        _when(s.price_at),
        f"bought at {_price(s.avg_cost)} · sold at {_price(s.sale_price)} · the sale: "
        f"{_change(s.profit, s.avg_cost, each=' a share')}",
        f"since the sale: {_gain(s.price, s.sale_price, each=' a share')}",
    ]
    stop = f"Trail % {two_places(s.pct)} on Mine puts the stop at {_price(s.stop)}"
    if s.kind in ("LIMITED", "CAPPED"):
        lines.append(
            f"If you buy near {_price(s.level)}: {stop}, risking {_price(s.risk)} a share of the "
            f"{_price(s.profit)} the sale earned."
        )
    elif s.kind == "TOO_SMALL":
        lines.append(
            f"The sale earned {_price(s.profit)} a share: too little for a protective stop. "
            f"If you buy near {_price(s.level)}: {stop}, risking {_price(s.risk)} a share — "
            f"{_price(s.profit)} earned and {_price(s.own)} your own money."
        )
    else:
        lines.append(
            f"The sale earned nothing to risk. If you buy near {_price(s.level)}: {stop}, risking "
            f"{_price(s.risk)} a share of your own money."
        )
    lines.append(
        "The limit holds per share, near the level, for no more shares than were sold; a gap "
        "past the stop can take more. A suggestion, not an order."
    )
    return _finish("REENTRY", lines, written)


def watch_note_message(note: WatchNote, written: Written) -> Message:
    """A watch begun, a sale price waiting for the account's sale, a split allowed for, a stock unpriced
    for five sessions (AC-01, AC-07b, AC-08, AC-13)."""
    symbol = plain(note.symbol)
    if note.what == "begun":
        assert note.sale_price is not None and note.avg_cost is not None  # its validator's
        lines = [
            f"👁 {symbol}: watched after the sale at {_price(note.sale_price)}",
            f"bought at {_price(note.avg_cost)} · the sale: "
            f"{_gain(note.sale_price, note.avg_cost, each=' a share')}",
            f"low so far {_price(note.low)} · re-entry at {_price(note.level)} · priced from the "
            "next cycle",
        ]
    elif note.what == "waiting":
        lines = [
            f"👁 {symbol}: Sold at {_price(note.sale_price)} waits — the account still holds {symbol}",
            "The watch begins once the account no longer holds it.",
        ]
    elif note.what == "split":
        ratio = note.ratio or 1.0
        words = f"{ratio:g}-for-1" if ratio >= 1 else f"1-for-{1 / ratio:g}"
        lines = [
            f"⚠️ {symbol}: a {words} split found in the broker's history",
            f"the sale price, cost and low are divided by {ratio:g}; Mine stays as you typed it",
        ]
    else:
        since = in_kyiv(note.since) if note.since is not None else "a while"
        lines = [
            f"⚠️ {symbol}: no price since {since}",
            "It may have changed its symbol or stopped trading. Type no in its Sold at on Mine to "
            "stop watching.",
        ]
    return _finish("SOLD_WATCH", lines, written)


def sold_refused_message(refusal: SoldRefusal, written: Written) -> Message:
    """A sale price on `Mine` refused, or not used beside the broker's own, once until the cell
    changes (AC-07)."""
    r = refusal
    if r.sale:
        lines = [
            # The broker's price, as the agent wrote it: no text of the user's to make plain.
            f"⚠️ {plain(r.symbol)}: not watched after the sale at {_price(float(r.value))} — "
            f"{r.why}",
            "no in the Sold at of a stock watched on Mine ends its watch and makes room",
        ]
    elif r.used is not None:
        lines = [
            f'⚠️ Mine: {plain(r.symbol)} {r.column} "{plain(r.value)}" not used — the broker\'s own '
            f"sale price {_price(r.used)} is",
            "the watch follows the broker's sale",
        ]
    else:
        lines = [
            f'⚠️ Mine: {plain(r.symbol)} {r.column} "{plain(r.value)}" not taken — {r.why}',
            "no watch begins or changes",
        ]
    return _finish("MINE_REFUSED", lines, written)


# ---- the parts ----------------------------------------------------------------------------------


def _finish(kind: MessageKind, lines: list[str], written: Written) -> Message:
    """The mark first, the promise last, and never past the chat's limit."""
    mark = written.notify.mark
    if mark:
        lines = [f"{mark} {lines[0]}", *lines[1:]]
    tail = promise(written.now, written.notify)
    body = "\n".join(lines)
    room = MAX_LENGTH - length(tail) - 1
    if length(body) > room:  # the lists are capped; this guards what the caller's text can add
        body = _cut(body, room - 1) + "…"
    return Message(kind=kind, text=f"{body}\n{tail}")


def _cut(text: str, units: int) -> str:
    """The longest start of ``text`` within ``units`` UTF-16 code units, never splitting a
    character."""
    used = 0
    for i, char in enumerate(text):
        used += length(char)
        if used > units:
            return text[:i].rstrip()
    return text  # pragma: no cover — called only on a text past the limit


def _price(value: float | None) -> str:
    return two_places(value) if value is not None else "—"


def _known_cost(v: PositionView) -> float | None:
    """The holding's cost per share, when the broker gave one a gain can be measured against."""
    cost = v.avg_cost
    return cost if cost is not None and math.isfinite(cost) and cost > 0 else None


def _cost(v: PositionView) -> str:
    """`bought at 45.30 · P&L now +6.20 (+13.69%) on 1 share`: what the holding cost, and its gain
    or loss at the last price — Positions' `Avg Cost`, `P&L $` and `P&L %`."""
    cost = _known_cost(v)
    if cost is None:
        return "purchase price not given by the broker"
    if v.last is None:
        return f"bought at {_price(cost)}"
    shares = "share" if v.qty == 1 else "shares"
    return f"bought at {_price(cost)} · P&L now {_gain(v.last, cost, v.qty)} on {_qty(v.qty)} {shares}"


def _gain(price: float, base: float, qty: float = 1.0, each: str = "") -> str:
    """`-32.90 (-4.12%)`: the gain or loss at ``price`` against ``base``, by the template's formulas
    — `(Last - Avg Cost) × Qty` and `(Last - Avg Cost) / Avg Cost`; ``each`` names the unit after
    the dollars, `-23.72 a share (-13.14%)`."""
    return _change(price - base, base, qty, each)


def _change(gain: float, base: float, qty: float = 1.0, each: str = "") -> str:
    """:func:`_gain` from the gain itself, when it is a number of its own: the watch's profit."""
    return f"{_signed(two_places(gain * qty))}{each} ({_signed(percent(gain / base))})"


def _signed(shown: str) -> str:
    """A shown number with its sign: `+6.20`, `-32.90`, and `0.00` for none either way."""
    if shown.lstrip("-").rstrip("%") == "0.00":
        return shown.lstrip("-")
    return shown if shown.startswith("-") else f"+{shown}"


def _pct(value: float) -> str:
    """A percent the settings and `Mine` hold in percent (8.0), as the tab's `0.00%` shows it."""
    return f"{two_places(value)}%"


def _qty(qty: float) -> str:
    """A quantity as Positions shows it: whole when it is, else its decimal as given — never
    rounded to six digits or written with an exponent."""
    return str(int(qty)) if qty == int(qty) else format(Decimal(repr(qty)), "f")


def _names(symbols: Sequence[str]) -> str:
    if not symbols:
        return "none"
    named = ", ".join(plain(symbol) for symbol in symbols[:MAX_NAMED])
    more = len(symbols) - MAX_NAMED
    return f"{named} and {more} more" if more > 0 else named


def _watched(stocks: Sequence[WatchedStock]) -> str:
    """`RUNE 3.90% to 226.80, NUKO reached 151.20`: each with how far it is from its level."""
    said = []
    for w in stocks[:MAX_NAMED]:
        if w.to_level is None:
            said.append(f"{plain(w.symbol)} not priced yet")
        elif w.to_level <= 0:
            said.append(f"{plain(w.symbol)} reached {_price(w.level)}")
        else:
            said.append(f"{plain(w.symbol)} {percent(w.to_level)} to {_price(w.level)}")
    more = len(stocks) - MAX_NAMED
    return ", ".join(said) + (f" and {more} more" if more > 0 else "")


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _when(as_of: datetime | None) -> str:
    """The price's own time, with its day and its delay (AC-04; ADR 0010)."""
    if as_of is None:
        return NO_PRICE_TIME
    return f"price at {in_kyiv(as_of)}, {DELAYED}"
