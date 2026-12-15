"""The exchange's sessions, counted (portfolio progress t14). Synthetic dates."""

from __future__ import annotations

from datetime import date

import pytest

from trading_agent.progress.sessions import (
    nth_session_after,
    previous_session,
    sessions_between,
    sessions_from,
)


def test_the_session_before_passes_over_weekends_and_holidays() -> None:
    assert previous_session(date(2026, 12, 8)) == date(2026, 12, 7)
    assert previous_session(date(2026, 12, 7)) == date(2026, 12, 4)  # Monday: the Friday
    assert previous_session(date(2026, 12, 28)) == date(2026, 12, 24)  # Christmas, a weekend


def test_the_20th_session_after_a_sale_counts_only_days_the_exchange_opens() -> None:
    assert nth_session_after(date(2026, 12, 3), 1) == date(2026, 12, 4)
    # 3 December 2026: Christmas and New Year's Day fall in the 20.
    assert nth_session_after(date(2026, 12, 3), 20) == date(2027, 1, 4)
    with pytest.raises(ValueError, match="from 1"):
        nth_session_after(date(2026, 12, 3), 0)


def test_sessions_between_and_from() -> None:
    assert sessions_between(date(2026, 12, 3), date(2026, 12, 3)) == 0
    assert sessions_between(date(2026, 12, 3), date(2026, 12, 7)) == 2
    assert sessions_from(date(2026, 12, 24), date(2026, 12, 28)) == [
        date(2026, 12, 24),
        date(2026, 12, 28),
    ]
