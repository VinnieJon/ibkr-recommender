"""What crosses out of the HTTP client: an answer, a download, and for tests, an answer recorded
beforehand."""

from __future__ import annotations

import codecs
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Every source the client may reach. The first three are named as in the settings' `sources`
# section; the House and the Senate are no longer among them (ADR 0019): a request to either is
# refused as a host no source owns. The last three are the only ones written to (Iter 7, ADR 0021):
# the chat the user reads, and the outside watcher's pings and its API — two sources, so a refusal
# for rate from one host never closes the other — switched by `Settings.notifications` and
# `Settings.reports`.
Source = Literal["sec", "prices", "earnings", "telegram", "watcher", "watcher_api"]


class Fetched(BaseModel):
    """A successful answer (2xx) from one source, after any redirects within it."""

    model_config = ConfigDict(frozen=True)

    source: Source
    url: str = Field(description="The final URL, after redirects")
    status: int
    content_type: str | None = None
    encoding: str | None = Field(default=None, description="As the answer declared it")
    body: bytes

    def text(self) -> str:
        """The body as text, in the encoding the answer declared, or UTF-8 when it declared none
        or one Python does not know."""
        encoding = self.encoding or "utf-8"
        try:
            codecs.lookup(encoding)
        except LookupError:
            encoding = "utf-8"
        return self.body.decode(encoding, errors="replace")

    def parsed(self) -> object:
        """The body read as JSON, as the chat service and the watcher answer (Iter 7 t06). Raises
        :class:`ValueError` for a body that is not JSON."""
        return json.loads(self.text())


class Downloaded(BaseModel):
    """A successful answer (2xx) from one source, written whole to a file (Candidates t03)."""

    model_config = ConfigDict(frozen=True)

    source: Source
    url: str = Field(description="The final URL, after redirects")
    path: Path
    size: int = Field(description="The bytes written: the body as decoded")


class Recorded(BaseModel):
    """One answer replayed in place of the network: a response, or a failure to get one."""

    model_config = ConfigDict(frozen=True)

    status: int = 200
    body: bytes = b""
    # In place of ``body``, a body too large to record: its chunks, made afresh each time the answer
    # is replayed and made only as the client reads them, so that a test can stream gigabytes.
    chunks: Callable[[], Iterator[bytes]] | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    # In place of a response: the connection timed out, or the network failed. Or after one:
    # "dropped", the connection lost once the body was sent and before the answer's end.
    fails: Literal["timeout", "network", "dropped"] | None = None
