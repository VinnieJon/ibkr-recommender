"""The only HTTP client (Iter 4 sad.md §5).

The only module allowed to import the HTTP library. It owns per-source pacing, the contact
declared to the SEC, timeouts and bounded retries, and since Iter 7 the only two writes — to the
chat and to the watcher — each tried once within a :class:`Budget`; callers see :class:`Fetched`,
:class:`Downloaded` and the errors.
"""

from trading_agent.fetch.client import (
    Budget,
    Fetcher,
    FetchError,
    LimitReached,
    NotAllowed,
    OverBudget,
    RateRefused,
    Refused,
    Unreachable,
)
from trading_agent.fetch.models import Downloaded, Fetched, Recorded, Source
from trading_agent.fetch.replay import Replay, SeenRequest

__all__ = [
    "Budget",
    "Downloaded",
    "FetchError",
    "Fetched",
    "Fetcher",
    "LimitReached",
    "NotAllowed",
    "OverBudget",
    "RateRefused",
    "Recorded",
    "Refused",
    "Replay",
    "SeenRequest",
    "Source",
    "Unreachable",
]
