"""Tests for structlog setup."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog

from trading_agent.logging_setup import log_file, setup_logging


def _read_log(logs_dir: Path) -> list[dict[str, object]]:
    lines = log_file(logs_dir, "cycle").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_log_file_created_with_fields(tmp_path: Path) -> None:
    setup_logging(tmp_path, "INFO", "cycle")
    log = structlog.get_logger("test")
    log.info("hwm_updated", symbol="RUNE", old=160.0, new=162.4)

    assert log_file(tmp_path, "cycle").exists()
    entries = _read_log(tmp_path)
    assert entries
    entry = entries[-1]
    assert entry["event"] == "hwm_updated"
    assert entry["symbol"] == "RUNE"
    assert entry["new"] == 162.4
    assert entry["level"] == "info"
    assert "timestamp" in entry


def test_level_filters_debug(tmp_path: Path) -> None:
    setup_logging(tmp_path, "WARNING", "cycle")
    log = structlog.get_logger("test")
    log.info("should_be_filtered")
    log.warning("should_appear")

    events = {e["event"] for e in _read_log(tmp_path)}
    assert "should_appear" in events
    assert "should_be_filtered" not in events


@pytest.fixture
def httpx_level() -> Iterator[None]:
    """setup_logging sets the process-wide library loggers; later tests must not inherit them."""
    saved = {name: logging.getLogger(name).level for name in ("httpx", "ib_async")}
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


@pytest.mark.usefixtures("httpx_level")
@pytest.mark.parametrize(
    ("level", "requests_shown", "warnings_shown"),
    [("DEBUG", True, True), ("INFO", False, True), ("WARNING", False, True), ("ERROR", False, False)],
)
def test_the_http_librarys_request_lines_only_at_debug(
    tmp_path: Path, level: str, requests_shown: bool, warnings_shown: bool
) -> None:
    # httpx's own line for every request, thousands in a collection, would bury the agent's events.
    # Above DEBUG it is never more talkative than any other logger: at ERROR its warnings go too.
    setup_logging(tmp_path, level, "cycle")
    httpx_log = logging.getLogger("httpx")
    httpx_log.info('HTTP Request: GET https://www.sec.gov/ "HTTP/1.1 200 OK"')
    httpx_log.warning("the library warns")
    logging.getLogger("another").warning("another warns")
    structlog.get_logger("test").error("agent_event")

    events = [str(e["event"]) for e in _read_log(tmp_path)]
    assert "agent_event" in events
    assert any(e.startswith("HTTP Request") for e in events) is requests_shown
    assert ("the library warns" in events) is warnings_shown is ("another warns" in events)



@pytest.mark.usefixtures("httpx_level")
@pytest.mark.parametrize(("level", "shown"), [("DEBUG", True), ("INFO", False)])
def test_the_broker_librarys_position_lines_only_at_debug(
    tmp_path: Path, level: str, shown: bool
) -> None:
    # ib_async logs each position at INFO with the paper account's id (t09's hand run, 2026-10-23).
    setup_logging(tmp_path, level, "cycle")
    logging.getLogger("ib_async.wrapper").info("position: Position(account='DU0000000')")
    logging.getLogger("ib_async.client").warning("the broker library warns")

    events = [str(e["event"]) for e in _read_log(tmp_path)]
    assert any("DU0000000" in e for e in events) is shown
    assert "the broker library warns" in events

_CHILD = """
import sys, structlog
from pathlib import Path
from trading_agent.logging_setup import setup_logging
setup_logging(Path(sys.argv[1]), "INFO", sys.argv[2])
log = structlog.get_logger("child")
for i in range(200):
    log.info("line", process=sys.argv[2], n=i)
"""


@pytest.mark.usefixtures("httpx_level")
def test_two_processes_at_once_each_write_only_their_own_file(tmp_path: Path) -> None:
    # The cycle and the collection run at the same time on the host; a rotating file shared by two
    # processes loses or misplaces lines at rotation (ARCHITECTURE.md §11 R11, PRD N7). Two real
    # processes, started together, and every line found in its own process's file.
    assert log_file(tmp_path, "collect") == tmp_path / "collect.log"
    children = [
        subprocess.Popen([sys.executable, "-c", _CHILD, str(tmp_path), name])
        for name in ("cycle", "collect")
    ]
    assert [c.wait(timeout=60) for c in children] == [0, 0]
    for name in ("cycle", "collect"):
        entries = [
            json.loads(line)
            for line in log_file(tmp_path, name).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert [e["n"] for e in entries] == list(range(200))
        assert {e["process"] for e in entries} == {name}
    assert not (tmp_path / "agent.log").exists()


@pytest.mark.usefixtures("httpx_level")
def test_a_key_in_a_url_never_reaches_the_log_whatever_shape_it_comes_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A keyword, a positional argument, a list, a dict, an exception, a library's own line: by the
    # time a line is written it is text, and the text is masked (PRD AC-21). The journal gets the
    # console's copy, so both are checked.
    setup_logging(tmp_path, "DEBUG", "collect")
    url = "https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&apikey=REALKEY"
    logging.getLogger("httpx").info('HTTP Request: %s %s "%s"', "GET", url, "HTTP/1.1 200 OK")
    log = structlog.get_logger("test")
    log.warning("fetch_retried", url=url)
    log.warning("positional %s", url)
    log.warning("nested", urls=[url], by={"u": url})
    try:
        raise RuntimeError(url)
    except RuntimeError:
        log.exception("failed")
    text = log_file(tmp_path, "collect").read_text(encoding="utf-8")
    console = capsys.readouterr().err
    assert "REALKEY" not in text and "REALKEY" not in console
    assert text.count("apikey=***") >= 6


def test_a_malformed_line_from_a_library_never_raises_into_it(tmp_path: Path) -> None:
    # Logging reports such a line and goes on; masking must not turn it into an exception.
    setup_logging(tmp_path, "INFO", "collect")
    logging.getLogger("some.library").warning("x %s %s", 1)


@pytest.mark.usefixtures("httpx_level")
def test_a_real_request_at_debug_writes_httpx_own_line_masked(
    tmp_path: Path, valid_yaml: Path, env_file: Path
) -> None:
    # The line httpx itself writes for each request, from the URL as the fetcher sent it, key added.
    import dataclasses

    from pydantic import SecretStr

    from trading_agent.config import build_settings
    from trading_agent.fetch import Fetcher, Recorded, Replay

    asked = "https://api.tiingo.com/query?function=EARNINGS_CALENDAR"
    setup_logging(tmp_path, "DEBUG", "collect")
    # Uncached, as in test_main: the fetch module's logger must not keep this configuration.
    structlog.configure(cache_logger_on_first_use=False)
    try:
        replay = Replay({asked + "&apikey=***": Recorded(body=b"x")})
        with Fetcher(build_settings(valid_yaml, env_file), replay=replay) as fetcher:
            fetcher._policies = tuple(  # noqa: SLF001 -- the Alpha Vantage policy arrives with t13
                dataclasses.replace(
                    p, key=None, unusable=None, query_key=("apikey", SecretStr("REALKEY"))
                )
                if p.source == "prices"
                else p
                for p in fetcher._policies  # noqa: SLF001
            )
            fetcher.get(asked)
        assert replay.seen[0].sent_url.endswith("apikey=REALKEY")
        text = log_file(tmp_path, "collect").read_text(encoding="utf-8")
        assert "HTTP Request" in text and "apikey=***" in text
        assert "REALKEY" not in text
    finally:
        structlog.reset_defaults()


@pytest.mark.usefixtures("httpx_level")
def test_the_bots_token_and_the_ping_key_never_reach_the_log(
    tmp_path: Path, valid_yaml: Path, env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Both travel in the address's path, which httpx writes whole at DEBUG (Iter 7 t06, AC-16).
    from pydantic import SecretStr

    from trading_agent.config import build_settings
    from trading_agent.fetch import Fetcher, Recorded, Replay

    token, ping_key = "123456789:REALTOKEN-abc_def", "REALPINGKEY0123456789"
    settings = build_settings(valid_yaml, env_file)
    secrets = settings.secrets.model_copy(
        update={
            "telegram_bot_token": SecretStr(token),
            "telegram_chat_id": SecretStr("424242"),
            "healthchecks_ping_key": SecretStr(ping_key),
            "healthchecks_api_key": SecretStr("REALAPIKEY"),
        }
    )
    setup_logging(tmp_path, "DEBUG", "cycle")
    structlog.configure(cache_logger_on_first_use=False)
    try:
        replay = Replay(
            {
                "https://api.telegram.org/bot***/sendMessage": Recorded(body=b'{"ok":true}'),
                "https://hc-ping.com/***/trading-cycle": Recorded(body=b"OK"),
            }
        )
        with Fetcher(settings.model_copy(update={"secrets": secrets}), replay=replay) as fetcher:
            fetcher.post("https://api.telegram.org/sendMessage", {"chat_id": "424242", "text": "x"})
            fetcher.post("https://hc-ping.com/trading-cycle")
        assert token in replay.seen[0].sent_url and ping_key in replay.seen[1].sent_url
        text = log_file(tmp_path, "cycle").read_text(encoding="utf-8")
        console = capsys.readouterr().err
        assert text.count("HTTP Request") == 2
        assert "bot***/sendMessage" in text and "hc-ping.com/***/trading-cycle" in text
        for secret in (token, ping_key, "REALAPIKEY"):
            assert secret not in text and secret not in console
    finally:
        structlog.reset_defaults()
