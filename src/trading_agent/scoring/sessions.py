"""Sessions, and the entry and exit sessions of a signal (sad.md §8, method version 1).

A session is a day on which the size-class index traded (CONTEXT.md: session), so the index fund's
own history is the calendar and holidays need no list of their own. Past its last session the
calendar knows only that a weekend is never a session (CONTEXT.md): a question whose answer lies
beyond that is answered with ``None`` — not yet — and never with a guess, because the next weekday
may be a holiday.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta

from trading_agent.scoring.method import NEW_YORK, SESSION_OPEN, WINDOW_DAYS
from trading_agent.state.disclosure_store import DailyBar


class SessionCalendar:
    """The sessions one index fund's history shows, from its first bar to its last."""

    def __init__(self, sessions: Iterable[date]) -> None:
        self._sessions: tuple[date, ...] = tuple(sorted(set(sessions)))
        if not self._sessions:
            raise ValueError("a session calendar needs at least one session")
        # The last day the calendar can vouch for: its last session, and the weekend after it.
        known = self._sessions[-1]
        while (known + timedelta(days=1)).weekday() >= 5:
            known += timedelta(days=1)
        self._known_through = known

    @classmethod
    def from_bars(cls, bars: Sequence[DailyBar]) -> SessionCalendar:
        """The calendar from one index fund's bars. A company's bars, or two instruments', are
        refused: a day a company did not trade — a halt, a gap in a fetch — is not a holiday."""
        instruments = {b.instrument for b in bars}
        if len(instruments) > 1 or any(i.isdigit() for i in instruments):
            raise ValueError(f"a session calendar comes from one index fund, got {sorted(instruments)}")
        return cls(b.session for b in bars)

    @property
    def first(self) -> date:
        return self._sessions[0]

    @property
    def last(self) -> date:
        return self._sessions[-1]

    def entry_session(self, accepted_at: datetime) -> date | None:
        """The first session that opens after the filing was accepted (PRD AC-03).

        Strictly after: a filing accepted at 09:30:00 could not have informed that open, so it
        enters at the next one. ``None`` while that session is past the calendar's end.
        """
        if accepted_at.utcoffset() is None:
            raise ValueError("an acceptance time must carry its timezone")
        local = accepted_at.astimezone(NEW_YORK)
        day = local.date()
        if day < self.first:
            raise ValueError(f"accepted {day}, before the calendar's first session {self.first}")
        i = bisect_left(self._sessions, day)
        if i < len(self._sessions) and self._sessions[i] == day and local.time() >= SESSION_OPEN:
            i += 1
        return self._sessions[i] if i < len(self._sessions) else None

    def exit_session(self, entry: date) -> date | None:
        """The last session on or before ``WINDOW_DAYS`` calendar days after the entry.

        ``None`` while that day is past the calendar's end: a later session may still fall before it.
        """
        i = bisect_left(self._sessions, entry)
        if i == len(self._sessions) or self._sessions[i] != entry:
            raise ValueError(f"{entry} is not a session")
        last_day = entry + timedelta(days=WINDOW_DAYS)
        if last_day > self._known_through:
            return None
        return self._sessions[bisect_right(self._sessions, last_day) - 1]

    def is_session(self, day: date) -> bool | None:
        """Whether ``day`` was a session. ``None`` past what the calendar can vouch for; a day
        before its first session is refused, because it means the history was fetched too short."""
        if day < self.first:
            raise ValueError(f"{day} is before the calendar's first session {self.first}")
        if day > self._known_through:
            return None
        i = bisect_left(self._sessions, day)
        return i < len(self._sessions) and self._sessions[i] == day

    def previous_session(self, day: date) -> date | None:
        """The last session before ``day``. ``None`` while the day before it is past the
        calendar's end."""
        if day - timedelta(days=1) > self._known_through:
            return None
        i = bisect_left(self._sessions, day) - 1
        if i < 0:
            raise ValueError(f"no session before {day}: the calendar starts {self.first}")
        return self._sessions[i]
