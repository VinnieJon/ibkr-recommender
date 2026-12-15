"""structlog configuration: JSON to a rotating file per process, human-readable to console."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Final, Literal
from urllib.parse import quote

import structlog

_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
_BACKUP_COUNT = 5
# Client libraries kept at WARNING above DEBUG; see setup_logging.
_QUIETED: Final = ("httpx", "ib_async")

# One file per process (Iter 6 t06, PRD N7). The standard rotating handler is not safe across
# processes: with the cycle and the collection on one file, a rotation by one would leave the other
# writing to the renamed file (ARCHITECTURE.md §11 R11, added by Iter 4 t24). A name per process,
# so no two processes of different kinds share one. Two copies of one kind — `make run` by hand
# while the timer's cycle runs — still share a file; under systemd the journal keeps every line
# regardless, and such a collision is rare and short (Iter 6 t06, Findings).
Process = Literal[
    "cycle",
    "collect",
    "select",
    "repair",
    "set-line",
    "scorecard",
    "backup",
    "unblock",
    "earnings",  # the owner's one-ticker check of the earnings history (candidates-additions t07)
    "rekey",  # the switch's one-time move of every row to the live account (ADR 0026)
    "statement",  # the broker's activity statement, imported once (ADR 0027)
]


# Query parameters whose values are secrets (Iter 6 t12, PRD AC-21). Alpha Vantage takes its key as
# `?apikey=…`; a source whose key travels in its URL names its parameter here, and the fetcher
# refuses to add a key under any other name. Here rather than in `fetch`, so that setting up the log
# does not load the HTTP client, and `fetch` may import it without a cycle.
SECRET_QUERY_PARAMS = frozenset({"apikey"})

_MASK = "***"
# A value runs to the next delimiter a URL can stand among: `&` or `#`, a space or a quote, or the
# closing bracket, comma or semicolon of the text around it. `*` is a value character, so masking
# twice changes nothing.
_SECRET_IN_QUERY = re.compile(
    r"([?&](?:"
    + "|".join(sorted(map(re.escape, SECRET_QUERY_PARAMS)))
    + r")=)"
    + r"[^&#\s\"'<>()\[\],;]*",
    re.IGNORECASE,
)
# Secrets some sources take in the address's path rather than its query (Iter 7 t06, ADR 0021, PRD
# AC-16), masked by their shape wherever they stand. A bot token is `<digits>:<letters>` after `bot`
# in any path — `/bot<token>/sendMessage`, `/file/bot<token>/…`. A check's own address,
# `hc-ping.com/<uuid>`, is as good as a key to whoever holds it. A bare slug,
# `hc-ping.com/trading-cycle/fail`, is no secret and stays.
_BOT_TOKEN = re.compile(r"(/bot)\d+:[A-Za-z0-9_-]+", re.IGNORECASE)
_PING_UUID = re.compile(
    r"(hc-ping\.com/)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)
# And every secret by its value, wherever it appears — a path, a query, an exception's text: the
# settings register their keys when they load, and the fetcher the ones it adds (Iter 7 t06). The
# watcher's ping key has no shape of its own to tell it from a slug, so this is how it is masked.
# Shorter values are not registered: masking every "12345" in a log would hide more than it guards.
_MIN_SECRET_CHARS = 8
_secrets: set[str] = set()


def register_secret(value: str) -> None:
    """Mask ``value``, and its form escaped in an address, in everything :func:`redact` sees."""
    if len(value) < _MIN_SECRET_CHARS:
        return
    _secrets.add(value)
    _secrets.add(quote(value, safe=""))


def redact(text: str) -> str:
    """``text`` with every secret it may carry replaced by ``***``: the value of a secret query
    parameter, a bot token or a check's id in an address, and every registered secret's value.
    Masking twice changes nothing."""
    for pattern in (_SECRET_IN_QUERY, _BOT_TOKEN, _PING_UUID):
        text = pattern.sub(r"\g<1>" + _MASK, text)
    # The longest first, so a value inside another is not masked half-way.
    for value in sorted(_secrets, key=len, reverse=True):
        text = text.replace(value, _MASK)
    return text


def _redact_line(_logger: object, _method: str, rendered: structlog.types.EventDict) -> str:
    """The rendered line, masked: whatever shape a URL reached the event in — a keyword, a
    positional argument, a list, an exception, a library's own message — it is text by now. Placed
    after the renderer, so what structlog hands it is the line, typed as the event it was."""
    return redact(str(rendered))


# Shared processors that run before the final per-renderer formatter.
_PRE_CHAIN: list[structlog.types.Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
    structlog.processors.StackInfoRenderer(),
    structlog.processors.format_exc_info,
]


def operator_level(level: str) -> str:
    """The level for a command run by hand whose answers are log lines — the repair, set-line: at
    least INFO whatever the agent's own level, since a refusal or a decline that prints nothing is
    a command that seems to have done nothing."""
    return "INFO" if level.upper() in {"WARNING", "ERROR", "CRITICAL"} else level


def log_file(logs_dir: Path, process: Process) -> Path:
    """The file a process writes its JSON lines to: ``<logs_dir>/<process>.log``."""
    return logs_dir / f"{process}.log"


def setup_logging(logs_dir: Path, level: str, process: Process) -> None:
    """Configure structlog + stdlib logging.

    JSON lines are written to ``<logs_dir>/<process>.log`` (rotating), while the
    console receives a human-readable rendering. ``level`` is a name such as
    ``"INFO"`` or ``"DEBUG"``.
    """
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_level = getattr(logging, level.upper(), logging.INFO)

    structlog.configure(
        processors=[
            *_PRE_CHAIN,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    file_formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_PRE_CHAIN,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
            _redact_line,
        ],
    )
    console_formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_PRE_CHAIN,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.dev.ConsoleRenderer(colors=False),
            _redact_line,
        ],
    )

    file_handler = RotatingFileHandler(
        log_file(logs_dir, process),
        maxBytes=_MAX_BYTES,
        backupCount=_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(file_formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(console_formatter)

    root = logging.getLogger()
    for old in root.handlers:
        old.close()  # a second setup in one process must not leave the first file open
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    root.setLevel(log_level)
    # Two client libraries are quieted above DEBUG. httpx logs every request at INFO: a line per
    # filing, thousands in a collection, which buries the agent's own events. ib_async logs each
    # position at INFO with the account's id in it (Iter 6 t09's hand run), which the
    # agent's own events never carry. DEBUG shows them again; above it, neither is more talkative
    # than the rest — at ERROR their warnings are dropped like everyone else's.
    quiet = log_level if log_level <= logging.DEBUG else max(log_level, logging.WARNING)
    for library in _QUIETED:
        logging.getLogger(library).setLevel(quiet)
