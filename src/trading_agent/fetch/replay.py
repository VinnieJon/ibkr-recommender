"""Recorded answers in place of the network, so a source's tests never import the HTTP library."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass

import httpx

from trading_agent.fetch.models import Recorded
from trading_agent.logging_setup import redact


@dataclass(frozen=True)
class SeenRequest:
    """A request as it reached the replay: after pacing, with the headers the client set."""

    method: str
    url: str  # masked, as a log would show it, and as fixtures are recorded under
    headers: Mapping[str, str]
    at: float
    # As sent, a key included: only so a test can tell that the right key went, not just one.
    sent_url: str = ""
    # The seconds the request would have waited for an answer: a budget's cut-off (Iter 7 t06).
    read_timeout: float | None = None
    # The body as sent, for a POST.
    content: bytes = b""


class Replay:
    """Answers each URL with its recorded answers in order, the last one repeating; an unrecorded
    URL is an error.

    Pass it to :class:`~trading_agent.fetch.Fetcher` as ``replay``. ``seen`` lists every request
    that reached it, timed by the clock the fetcher was given.
    """

    def __init__(self, routes: Mapping[str, Recorded | Sequence[Recorded]]) -> None:
        self._routes: dict[str, list[Recorded]] = {
            url: [answers] if isinstance(answers, Recorded) else list(answers)
            for url, answers in routes.items()
        }
        self.seen: list[SeenRequest] = []

    def transport(self, clock: Callable[[], float]) -> httpx.MockTransport:
        # The clock belongs to the transport, so two fetchers sharing a replay each keep their own.
        return httpx.MockTransport(lambda request: self._answer(request, clock))

    def _answer(self, request: httpx.Request, clock: Callable[[], float]) -> httpx.Response:
        # Recorded and looked up as the log would show it, so a fixture never holds a real key.
        sent = str(request.url)
        url = redact(sent)
        timeout = request.extensions.get("timeout")
        read = timeout.get("read") if isinstance(timeout, dict) else None
        self.seen.append(
            SeenRequest(
                request.method,
                url,
                dict(request.headers.items()),
                clock(),
                sent,
                read_timeout=float(read) if isinstance(read, (int, float)) else None,
                content=request.read(),
            )
        )
        answers = self._routes.get(url)
        if not answers:
            # Not a network failure: the test asked for something it did not record.
            raise LookupError(f"no recorded answer for {url}")
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if answer.fails == "timeout":
            raise httpx.ConnectTimeout("recorded timeout", request=request)
        if answer.fails == "network":
            raise httpx.ConnectError("recorded network failure", request=request)
        if answer.chunks is None and answer.fails is None:
            return httpx.Response(answer.status, content=answer.body, headers=answer.headers)
        # A body the client reads as it arrives: the chunks are made only as they are read.
        return httpx.Response(
            answer.status, content=_streamed(answer, request), headers=answer.headers
        )


def _streamed(answer: Recorded, request: httpx.Request) -> Iterator[bytes]:
    """The answer's body chunk by chunk, then, when it was recorded so, the connection lost."""
    yield from answer.chunks() if answer.chunks is not None else (answer.body,)
    if answer.fails == "dropped":
        # What the HTTP library raises for a body cut short by the server or the network.
        raise httpx.RemoteProtocolError("recorded drop before the answer's end", request=request)
