"""A stop by systemd as an exception, for the commands systemd runs: the hourly cycle and the daily
collection.

Python's default for SIGTERM ends the process where it stands, so a run or a collection would stay
``RUNNING`` for ever. Raised as ``SystemExit`` instead, it reaches the command's own handler, which
records it as failed; the process then exits ``128 + the signal``, 143, as a killed one would.
"""

from __future__ import annotations

import signal
from types import FrameType


def _stop(signum: int, _frame: FrameType | None) -> None:
    raise SystemExit(128 + signum)


def stop_on_sigterm() -> None:
    """Turn SIGTERM — ``systemctl stop``, or a unit's time limit — into ``SystemExit``."""
    signal.signal(signal.SIGTERM, _stop)
