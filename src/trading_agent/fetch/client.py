"""The only HTTP client (Iter 4 sad.md §5, §8; Iter 7 ADR 0021).

Every outbound request goes through :class:`Fetcher`, which knows each source's hosts and limits.
So a source module cannot ask the SEC faster than the settings allow, forget the declared contact,
or reach a host no source owns: it has no other way to make a request. Nothing from the HTTP
library crosses out of this package — callers see :class:`Fetched`, :class:`Downloaded` and the
errors below.

Two sources are written to, and only they (ADR 0021): the chat the user reads and the outside
watcher. A write is tried once, within a :class:`Budget` of the run's time, and the next run is its
retry (Iter 7 PRD N3); every other source is only read.
"""

from __future__ import annotations

import json
import math
import time
from collections import deque
from pathlib import Path
from typing import TypeVar
from urllib.parse import quote
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from types import TracebackType

import httpx
import structlog
from pydantic import SecretStr

from trading_agent import __version__
from trading_agent.config import Settings, SourceSwitch
from trading_agent.fetch.models import Downloaded, Fetched, Source
from trading_agent.logging_setup import SECRET_QUERY_PARAMS, redact, register_secret
from trading_agent.fetch.replay import Replay

# Attempts per request when the network fails or the server answers with an error of its own, and
# the wait before the second attempt, four times longer after each: 2, 8, 32 and 128 seconds, under
# three minutes in all. Three attempts two and four seconds apart were too short for the SEC's 503s,
# which failed a whole day's step on 25 October and a bulk file's download the day before. Bounded,
# so a source that is down costs the collection minutes, not hours.
_ATTEMPTS = 5
_FIRST_BACKOFF_S = 2.0
_BACKOFF_FACTOR = 4
_RETRIED_STATUSES = frozenset({500, 502, 503, 504})
# Failures that may pass: a timeout, a dropped connection, a server that hung up mid-answer. The
# others — a malformed redirect, an unsupported scheme — fail the same way every time.
_RETRIED_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
# The SEC refuses a host that asks too fast with a 403 page saying so, rather than a 429.
_SEC_RATE_PAGE = b"Request Rate Threshold Exceeded"
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_MAX_REDIRECTS = 5
# The longest a request waits for its pace. A second-by-second pace never comes near it; the price
# source's hourly and daily limits do, and a collection that sat silent for an hour would look hung.
_MAX_WAIT_S = 60.0
_USER_AGENT = f"trading-agent/{__version__}"
_HOUR_S = 3600.0
_DAY_S = 86400.0
# Alpha Vantage's free plan answers a second request within a second with its "burst pattern" note
# (1 request per second), which ends a day's asking; two seconds apart keeps clear of it.
_AV_GAP_S = 2.0
# The source a request was made for, carried by httpx onto every redirect hop.
_ASKED = "trading_agent.source"
# The budget a request is held to, carried the same way (Iter 7 t06).
_BUDGET = "trading_agent.budget"
# As much of a service's own words about a refusal as a reason keeps.
_DETAIL_CHARS = 200
# The longest a write waits to connect, inside its budget.
_BUDGET_CONNECT_S = 10.0
# As much of a write's answer as is read: the chat service's confirmation and the watcher's are a
# few hundred bytes. Read chunk by chunk, so a slow drip is cut off at the budget.
_WRITE_ANSWER_BYTES = 64 * 1024
# A line in the log every so many requests to one source: the steps that report only at their end
# — 20,000 acceptance times in a backfill, about 70 minutes — would otherwise be silent throughout.
_PROGRESS_EVERY = 1000
# A download is written beside its file under this suffix, and takes the file's place only once
# whole (Candidates t03): the file is never half-written, and a failure leaves only this to delete.
_PARTIAL_SUFFIX = ".partial"
# As much of a refused download's body as is read: enough for the SEC's rate page, which is short,
# and never a large body held in memory to find out.
_REFUSAL_HEAD_BYTES = 64 * 1024

_T = TypeVar("_T")

log = structlog.get_logger(__name__)


class FetchError(Exception):
    """A request that produced no usable answer. Its text is the reason a check records."""

    def __init__(self, source: str, url: str, reason: str) -> None:
        # A key carried in the query never reaches a reason, a check or a log line (PRD AC-21).
        url, reason = redact(url), redact(reason)
        super().__init__(f"{source}: {reason} ({url})")
        self.source = source
        self.url = url
        self.reason = reason


class NotAllowed(FetchError):
    """Never sent: plain HTTP, a host no source owns, a redirect out of the source, a source
    switched off, or a missing key."""


class LimitReached(NotAllowed):
    """Never sent: keeping the source's limit would mean waiting longer than a request should."""


class OverBudget(NotAllowed):
    """Never sent: the time given for the chat and the watcher is spent (Iter 7 N3). The next run
    sends it."""


class Refused(FetchError):
    """The source answered with a refusal. Not asked again for this request."""

    def __init__(self, source: str, url: str, status: int, reason: str | None = None) -> None:
        super().__init__(source, url, reason or f"refused with HTTP {status}")
        self.status = status


class RateRefused(Refused):
    """Refused for asking too fast. Nothing more goes to that source from this fetcher.
    ``retry_after`` is the wait the source asked for, in seconds, when it said one."""

    def __init__(
        self,
        source: str,
        url: str,
        status: int,
        reason: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(source, url, status, reason)
        self.retry_after = retry_after


class Unreachable(FetchError):
    """No usable answer after every attempt: the network failed, or the server kept failing."""

    def __init__(self, source: str, url: str, attempts: int, last: str) -> None:
        super().__init__(source, url, f"no answer after {attempts} attempts, the last: {last}")
        self.attempts = attempts


class _ServerFailed(Exception):
    """An answer with an error of the server's own, which the next attempt may not get. Never
    leaves this module: the attempts end in an answer or in :class:`Unreachable`."""


@dataclass
class Budget:
    """The time a run may spend on the chat and the watcher together (Iter 7 PRD N3, sad §8).

    Every request given it is cut off when it is spent, and none is sent once it is: a service that
    is slow or down costs the run at most ``seconds``, never the 30-second timeout over attempts.
    Made by :meth:`Fetcher.budget`, on the fetcher's own clock.
    """

    seconds: float
    clock: Callable[[], float]
    started: float = field(init=False)

    def __post_init__(self) -> None:
        if self.seconds <= 0:
            raise ValueError(f"a budget is a positive number of seconds, not {self.seconds}")
        self.started = self.clock()

    def remaining(self) -> float:
        """The seconds left, never below zero."""
        return max(0.0, self.started + self.seconds - self.clock())


@dataclass
class _Pacer:
    """At most ``count`` requests in any ``window_s`` seconds, for every (count, window_s) limit."""

    limits: tuple[tuple[int, float], ...]
    sent: deque[float] = field(default_factory=deque)

    def delay(self, now: float) -> float:
        """How long one more request would wait at ``now`` to keep every limit; counts nothing."""
        # The count-th most recent request opens the window this one must fall outside.
        ready = max(
            (
                self.sent[-count] + window_s
                for count, window_s in self.limits
                if len(self.sent) >= count
            ),
            default=now,
        )
        return max(0.0, ready - now)

    def wait(self, clock: Callable[[], float], sleep: Callable[[float], None]) -> float | None:
        """Sleep until one more request keeps every limit, and count it as sent now.

        Returns the wait instead, without sleeping or counting, when it would exceed
        ``_MAX_WAIT_S``.
        """
        while True:
            now = clock()
            wait = self.delay(now)
            if wait <= 0:
                break
            if wait > _MAX_WAIT_S:
                return wait
            sleep(wait)
        self.sent.append(now)
        while len(self.sent) > max(count for count, _ in self.limits):
            self.sent.popleft()
        return None


@dataclass
class _Policy:
    source: Source
    suffixes: tuple[str, ...]
    pacer: _Pacer
    switch: SourceSwitch
    user_agent: str = _USER_AGENT
    key: SecretStr | None = None
    # A key the source takes in the URL's query, as (parameter, value): added to every request here,
    # so a source module never holds it, and masked wherever a URL is written (`redact`).
    query_key: tuple[str, SecretStr] | None = None
    # A key the source takes as the path's first segment, after a prefix, as (prefix, value): the
    # chat service's bot token after `bot`, the watcher's ping key before a check's slug. Added here
    # too, and masked the same way (Iter 7 t06).
    path_key: tuple[str, SecretStr] | None = None
    # A key the source takes in a header, as (name, value): the watcher's API key. Never logged.
    header_key: tuple[str, SecretStr] | None = None
    unusable: str | None = None
    # Written to, not only read: the chat and the watcher, and nothing else (ADR 0021). A write is
    # tried once, held to the run's budget, never redirected and never downloaded (Iter 7 N3).
    writes: bool = False

    @property
    def attempts(self) -> int:
        return 1 if self.writes else _ATTEMPTS

    def __post_init__(self) -> None:
        for kind, pair in (("path", self.path_key), ("header", self.header_key)):
            if pair is not None and not pair[1].get_secret_value():
                raise ValueError(f"a key in the {kind} is empty")
        if self.query_key is not None:
            name, value = self.query_key
            if name.lower() not in SECRET_QUERY_PARAMS:
                raise ValueError(
                    f"a key in the query is masked only as {sorted(SECRET_QUERY_PARAMS)}: {name!r}"
                )
            if not value.get_secret_value():
                raise ValueError("a key in the query is empty")

    def owns(self, host: str) -> bool:
        return any(host == suffix or host.endswith("." + suffix) for suffix in self.suffixes)


def _with_path_key(url: httpx.URL, prefix: str, value: SecretStr) -> httpx.URL:
    """``url`` with ``/<prefix><value>`` before its path — `/bot<token>/sendMessage`,
    `/<ping key>/trading-cycle` — unless it is there already, as on a redirect within the source."""
    segment = f"/{prefix}{quote(value.get_secret_value(), safe=':')}"
    path = url.path if url.path.startswith("/") else "/" + url.path
    if path == segment or path.startswith(segment + "/"):
        return url
    return url.copy_with(path=segment + path)


def _with_query_key(url: httpx.URL, name: str, value: SecretStr) -> httpx.URL:
    """``url`` with ``name=value`` appended to its query as written — the other parameters keep
    their own encoding, which re-serialising the query would change (`,` to `%2C`) — and any value
    already there under that name, in any case, dropped, so the source never gets two keys."""
    kept = [
        part
        for part in url.query.split(b"&")
        if part and part.split(b"=", 1)[0].decode("ascii", "replace").lower() != name.lower()
    ]
    pair = f"{name}={quote(value.get_secret_value(), safe='')}".encode("ascii")
    return url.copy_with(query=b"&".join([*kept, pair]))


class Fetcher:
    """Outbound HTTP for one run: paced per source, declared, retried a bounded number of times —
    a write never — and refused before sending anything a source does not allow.

    Make one per run: a source that refused for rate stays closed for the fetcher's life, and the
    counts in :meth:`sent` are the run's. ``clock`` and ``sleep`` are injectable so
    that tests run the pacing on a fake clock; ``replay`` answers from recorded responses instead
    of the network.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        replay: Replay | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        switches = settings.sources
        prices = settings.prices
        key = settings.secrets.tiingo_api_key
        av_key = settings.secrets.alphavantage_api_key
        token = settings.secrets.telegram_bot_token
        ping_key = settings.secrets.healthchecks_ping_key
        api_key = settings.secrets.healthchecks_api_key
        # The keys this fetcher puts into requests are masked by their value from now on, however
        # its settings were made — loaded, or copied with keys in, as tests do.
        for secret in (token, ping_key, api_key):
            if secret is not None:
                register_secret(secret.get_secret_value())
        self._budget_s = float(settings.notify.budget_seconds)
        # The run's budget for every write, made at the first one (review 2): one fetcher per run.
        self._write_budget: Budget | None = None
        self._policies = (
            _Policy(
                "sec",
                ("sec.gov",),
                _Pacer(((1, 1.0 / settings.sec.max_requests_per_s),)),
                switches.sec,
                # The SEC's fair-access rules ask every request to name a real contact. It goes to
                # the SEC only (sad.md §8).
                user_agent=f"{_USER_AGENT} {settings.sec.contact_email}",
            ),
            _Policy(
                "prices",
                ("tiingo.com",),
                _Pacer(
                    (
                        (prices.max_requests_per_hour, _HOUR_S),
                        (prices.max_requests_per_day, _DAY_S),
                    )
                ),
                switches.prices,
                key=key,
                unusable=None if key is not None else "no TIINGO_API_KEY in the secrets",
            ),
            _Policy(
                "earnings",
                ("alphavantage.co",),
                # The free plan's 25 requests a day; the collection makes one (Iter 6 research §1).
                # And one at a time: the selection's watch asks for several estimates in a row.
                _Pacer(((1, _AV_GAP_S), (25, _DAY_S))),
                switches.earnings,
                # Alpha Vantage takes its key in the query: added here, masked everywhere (t12).
                query_key=("apikey", av_key) if av_key is not None else None,
                unusable=None if av_key is not None else "no ALPHAVANTAGE_API_KEY in the secrets",
            ),
            # The chat the user reads, through the bot (ADR 0021): one message a second (PRD N5).
            _Policy(
                "telegram",
                ("api.telegram.org",),
                _Pacer(((1, 1.0),)),
                settings.notifications,
                path_key=("bot", token) if token is not None else None,
                unusable=None if token is not None else "no TELEGRAM_BOT_TOKEN in the secrets",
                writes=True,
            ),
            # The outside watcher's pings, `hc-ping.com/<ping key>/<slug>`: at most 5 a minute to a
            # check (its documentation); a run sends one.
            _Policy(
                "watcher",
                ("hc-ping.com",),
                _Pacer(((5, 60.0),)),
                settings.reports,
                path_key=("", ping_key) if ping_key is not None else None,
                unusable=(
                    None if ping_key is not None else "no HEALTHCHECKS_PING_KEY in the secrets"
                ),
                writes=True,
            ),
            # The watcher's API, which sets a check's next deadline: under 100 requests a minute. A
            # source of its own, so a refusal for rate from one host never closes the other.
            _Policy(
                "watcher_api",
                ("healthchecks.io",),
                _Pacer(((100, 60.0),)),
                settings.reports,
                header_key=("X-Api-Key", api_key) if api_key is not None else None,
                unusable=None if api_key is not None else "no HEALTHCHECKS_API_KEY in the secrets",
                writes=True,
            ),
        )
        self._closed: dict[Source, int] = {}
        # Called after every request that leaves: the collection marks itself alive (Iter 6 t13).
        self._on_send: list[Callable[[], None]] = []
        self._sent: dict[Source, int] = {policy.source: 0 for policy in self._policies}
        self._client = httpx.Client(
            transport=replay.transport(clock) if replay is not None else None,
            timeout=_TIMEOUT,
            follow_redirects=True,
            max_redirects=_MAX_REDIRECTS,
            event_hooks={"request": [self._before_send]},
        )

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def on_send(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` after every request that leaves, retries and redirects included."""
        self._on_send.append(listener)

    def sent(self) -> dict[Source, int]:
        """Requests sent to each source by this fetcher, answered or not, retries and redirect
        hops included — what counts against the source's limits."""
        return dict(self._sent)

    def budget(self, seconds: float | None = None) -> Budget:
        """A budget of ``seconds`` — by default the settings' ``notify.budget_seconds`` — starting
        now on this fetcher's clock. A caller may hold its own; without one, every write of this
        fetcher shares the run's, made at the first write (Iter 7 N3)."""
        return Budget(self._budget_s if seconds is None else seconds, self._clock)

    def get(self, url: str, *, budget: Budget | None = None) -> Fetched:
        """GET one URL. Raises a :class:`FetchError` subclass for anything but a 2xx answer.

        A source written to — the watcher's API — is read as :meth:`post` writes: once, within the
        budget, never redirected."""
        policy = self._owner(url)  # refused here, nothing is sent
        self._check_open(policy, url)
        if policy.writes:
            return self._write(policy, "GET", url, None, budget)

        def attempt() -> Fetched:
            response = self._client.get(url, extensions={_ASKED: policy.source})
            _raise_if_server_failed(response)
            return self._accept(policy, response)

        return self._attempts(policy, url, attempt)

    def post(
        self,
        url: str,
        body: Mapping[str, object] | None = None,
        *,
        budget: Budget | None = None,
    ) -> Fetched:
        """POST one URL, with ``body`` as JSON when given: only to a source written to — the chat
        and the watcher (ADR 0021) — tried once, within the budget, as :meth:`get` explains. Any
        other source is refused before anything is sent. Raises as :meth:`get` does; a refusal
        carries the service's own words, and one for rate the wait it asked for."""
        policy = self._owner(url)  # refused here, nothing is sent
        if not policy.writes:
            raise NotAllowed(policy.source, url, "only read: nothing is written to this source")
        self._check_open(policy, url)
        return self._write(policy, "POST", url, body, budget)

    def _write(
        self,
        policy: _Policy,
        method: str,
        url: str,
        body: Mapping[str, object] | None,
        budget: Budget | None,
    ) -> Fetched:
        """One request to a source written to, held to one deadline from its first byte to its
        last: never redirected, its answer read chunk by chunk and cut off when the budget is
        spent, tried once."""
        if budget is None:
            if self._write_budget is None:
                self._write_budget = self.budget()
            budget = self._write_budget
        held = budget

        def attempt() -> Fetched:
            with self._client.stream(
                method,
                url,
                json=body,
                follow_redirects=False,
                extensions={_ASKED: policy.source, _BUDGET: held},
            ) as response:
                _raise_if_server_failed(response)
                head = _read_within(response, held, policy.source, url)
                if 300 <= response.status_code < 400:
                    raise Refused(
                        policy.source,
                        url,
                        response.status_code,
                        f"redirected with HTTP {response.status_code}: a write is never redirected",
                    )
                if not 200 <= response.status_code < 300:
                    raise self._refusal(policy, response, head)
                return Fetched(
                    source=policy.source,
                    url=redact(str(response.url)),
                    status=response.status_code,
                    content_type=response.headers.get("content-type"),
                    encoding=response.charset_encoding,
                    body=head,
                )

        return self._attempts(policy, url, attempt)

    def download(self, url: str, path: Path, *, max_bytes: int) -> Downloaded:
        """GET one URL into the file ``path``, by :meth:`get`'s rules: the source's pace, contact
        and key, the same retries and the same errors (Candidates t03).

        The body is never held in memory: it goes to a file beside ``path`` chunk by chunk, as it
        arrives, and that file takes ``path``'s place only once whole. So ``path`` is never
        half-written, and a file already there stays as it was until then. A download that fails,
        or whose body passes ``max_bytes``, leaves no file of its own behind.

        A body past ``max_bytes`` raises a plain :class:`FetchError` and is not tried again; an
        error of the disk's own (it is full, the directory is missing) is raised as the
        :class:`OSError` it is. A dropped connection or a 5xx is tried again from the first byte.
        """
        policy = self._owner(url)  # refused here, nothing is sent
        if policy.writes:
            raise NotAllowed(policy.source, url, "written to, never downloaded from")
        self._check_open(policy, url)
        partial = path.with_name(path.name + _PARTIAL_SUFFIX)

        def attempt() -> Downloaded:
            with self._client.stream("GET", url, extensions={_ASKED: policy.source}) as response:
                _raise_if_server_failed(response)
                if not 200 <= response.status_code < 300:
                    head = next(response.iter_bytes(_REFUSAL_HEAD_BYTES), b"")
                    raise self._refusal(policy, response, head)
                size = _write(response.iter_bytes(), partial, max_bytes, policy.source, url)
                final = redact(str(response.url))  # the source module never sees a key
            partial.replace(path)
            return Downloaded(source=policy.source, url=final, path=path, size=size)

        try:
            return self._attempts(policy, url, attempt)
        finally:
            # Nothing is there after the rename; after a failure, what had come of the body.
            partial.unlink(missing_ok=True)

    def _attempts(self, policy: _Policy, url: str, attempt: Callable[[], _T]) -> _T:
        """``attempt`` until it gives an answer, at most the source's attempts — five, or one for a
        write: again, after a wait, when it failed in a way that may pass; never when it would fail
        the same way again."""
        last = ""
        for number in range(1, policy.attempts + 1):
            if number > 1:
                # The only trace of an answer that a retry then made good: without it, a source
                # failing every other request just makes the collection slow, and nothing says why.
                log.warning(
                    "fetch_retried", source=policy.source, url=redact(url), attempt=number, why=last
                )
                self._sleep(_FIRST_BACKOFF_S * _BACKOFF_FACTOR ** (number - 2))
            try:
                return attempt()
            except _RETRIED_ERRORS as exc:
                last = type(exc).__name__
            except _ServerFailed as exc:
                last = str(exc)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                # A malformed redirect, too many of them, an undecodable body: the same next time.
                raise FetchError(policy.source, url, type(exc).__name__) from exc
        raise Unreachable(policy.source, url, policy.attempts, last)

    def _owner(self, url: str) -> _Policy:
        """The source whose host this is; refused for plain HTTP or a host no source owns."""
        try:
            parsed = httpx.URL(url)
        except httpx.InvalidURL as exc:
            raise NotAllowed("none", url, "not a URL") from exc
        if parsed.scheme != "https":
            raise NotAllowed("none", url, "only HTTPS is allowed")
        host = parsed.host.lower()
        policy = next((p for p in self._policies if p.owns(host)), None)
        if policy is None:
            raise NotAllowed("none", url, f"no source owns the host {host!r}")
        return policy

    def _check_open(self, policy: _Policy, url: str) -> None:
        """Refuses a source that is switched off, lacks its key, or was refused for rate."""
        if not policy.switch.enabled:
            raise NotAllowed(policy.source, url, f"switched off: {policy.switch.reason}")
        if policy.unusable is not None:
            raise NotAllowed(policy.source, url, policy.unusable)
        if policy.source in self._closed:
            raise RateRefused(
                policy.source,
                url,
                self._closed[policy.source],
                "refused for rate earlier in this collection, so not asked again",
            )

    def _before_send(self, request: httpx.Request) -> None:
        # Runs for every request that leaves, redirects and retries included, so each one is
        # admitted, paced and declared on its own.
        url = str(request.url)
        asked = str(request.extensions.get(_ASKED))
        try:
            policy = self._owner(url)
        except NotAllowed as exc:
            # A redirect to a host no source owns: the failure is the asked source's.
            raise NotAllowed(asked, url, exc.reason) from exc
        if policy.source != asked:
            # Another source's host would be paced, declared and closed as that source, on a
            # request made for this one.
            raise NotAllowed(asked, url, f"redirected to {policy.source}'s host")
        self._check_open(policy, url)
        budget = request.extensions.get(_BUDGET)
        held = budget if isinstance(budget, Budget) else None
        if held is not None:
            # Checked once, here, before the pace counts this request: a request the budget cannot
            # carry takes no place in the source's window.
            left = held.remaining()
            if left <= 0 or policy.pacer.delay(self._clock()) >= left:
                raise OverBudget(
                    policy.source,
                    url,
                    f"the {held.seconds:g} s given to the chat and the watcher are spent",
                )
        waited = policy.pacer.wait(self._clock, self._sleep)
        if waited is not None:
            raise LimitReached(
                policy.source, url, f"its limit allows the next request in {waited:.0f} s"
            )
        if held is not None:
            # Paced first, then cut off at what is left: connecting and reading both end with it,
            # and the answer's reading is checked against the same deadline (_read_within).
            left = held.remaining()
            request.extensions["timeout"] = httpx.Timeout(
                left, connect=min(left, _BUDGET_CONNECT_S)
            ).as_dict()
        request.headers["User-Agent"] = policy.user_agent
        request.headers.pop("Authorization", None)
        request.headers.pop("X-Api-Key", None)  # the watcher's key never goes to another host
        if policy.key is not None:
            request.headers["Authorization"] = f"Token {policy.key.get_secret_value()}"
        if policy.header_key is not None:
            name, value = policy.header_key
            request.headers[name] = value.get_secret_value()
        if policy.query_key is not None:
            request.url = _with_query_key(request.url, *policy.query_key)
        if policy.path_key is not None:
            request.url = _with_path_key(request.url, *policy.path_key)
        self._sent[policy.source] += 1
        if self._sent[policy.source] % _PROGRESS_EVERY == 0:
            log.info("requests_sent", source=policy.source, sent=self._sent[policy.source])
        for listener in self._on_send:
            listener()

    def _accept(self, policy: _Policy, response: httpx.Response) -> Fetched:
        status = response.status_code
        if not 200 <= status < 300:
            raise self._refusal(policy, response, response.content)
        return Fetched(
            source=policy.source,
            url=redact(str(response.url)),  # the source module never sees a key it did not send
            status=status,
            content_type=response.headers.get("content-type"),
            encoding=response.charset_encoding,
            body=response.content,
        )

    def _refusal(self, policy: _Policy, response: httpx.Response, head: bytes) -> Refused:
        """The refusal an answer that is neither a 2xx nor a server's error stands for, from the
        start of its body, ``head``; a refusal for rate closes the source for this fetcher."""
        url = redact(str(response.url))
        status = response.status_code
        sec_rate_page = policy.source == "sec" and status == 403 and _SEC_RATE_PAGE in head
        # The chat service and the watcher say why in their body; the read sources keep their plain
        # reasons, which checks have recorded since Iter 4.
        said, retry_after = _service_says(head, response.headers) if policy.writes else (None, None)
        if status == 429 or sec_rate_page:
            self._closed[policy.source] = status
            reason = f"refused for rate with HTTP {status}" + (f": {said}" if said else "")
            return RateRefused(policy.source, url, status, reason, retry_after)
        return Refused(
            policy.source, url, status, f"refused with HTTP {status}: {said}" if said else None
        )


def _service_says(body: bytes, headers: httpx.Headers) -> tuple[str | None, float | None]:
    """A refusal in the service's own words, and the wait it asked for: the chat service's
    `description` and `parameters.retry_after`, the watcher's `error`, a `Retry-After` header."""
    said: str | None = None
    retry_after: float | None = None
    try:
        parsed = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        for name in ("description", "error"):
            words = parsed.get(name)
            if isinstance(words, str) and words.strip():
                said = " ".join(words.split())[:_DETAIL_CHARS]
                break
        parameters = parsed.get("parameters")
        wait = parameters.get("retry_after") if isinstance(parameters, dict) else None
        if isinstance(wait, (int, float)) and not isinstance(wait, bool):
            retry_after = _a_wait(float(wait))
    if retry_after is None:
        try:
            retry_after = _a_wait(float(headers.get("Retry-After", "")))
        except ValueError:
            pass
    return said, retry_after


def _a_wait(seconds: float) -> float | None:
    """``seconds`` as a wait, or None when it cannot be one: negative, NaN or infinite."""
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _read_within(response: httpx.Response, budget: Budget, source: Source, url: str) -> bytes:
    """A write's answer, read chunk by chunk and cut off when ``budget`` is spent, so an answer that
    drips cannot run past it; at most ``_WRITE_ANSWER_BYTES`` of it is kept."""
    head = bytearray()
    for chunk in response.iter_bytes():
        if budget.remaining() <= 0:
            raise Unreachable(source, url, 1, "the answer did not finish within the budget")
        head += chunk[: _WRITE_ANSWER_BYTES - len(head)]
    return bytes(head)


def _raise_if_server_failed(response: httpx.Response) -> None:
    if response.status_code in _RETRIED_STATUSES:
        raise _ServerFailed(f"HTTP {response.status_code}")


def _write(chunks: Iterator[bytes], to: Path, max_bytes: int, source: Source, url: str) -> int:
    """Write ``chunks`` to the file ``to`` as they come, truncating it first, and return how many
    bytes went. Refused once past ``max_bytes``, before the chunk that passes it is written."""
    size = 0
    with to.open("wb") as out:
        for chunk in chunks:
            size += len(chunk)
            if size > max_bytes:
                raise FetchError(source, url, f"larger than the {max_bytes:,} bytes allowed")
            out.write(chunk)
    return size
