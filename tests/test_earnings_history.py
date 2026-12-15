"""Alpha Vantage's earnings history (candidates-additions t07; PRD AC-06, AC-11, AC-16): quarters,
or an outcome that says how a conclusion reads the answer. A made-up ticker in the demo's shape."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from trading_agent.earnings import history as command
from trading_agent.earnings.history import EarningsHistory, check, parse, read_history
from trading_agent.fetch import (
    FetchError,
    LimitReached,
    NotAllowed,
    RateRefused,
    Refused,
    Unreachable,
)

FIXTURES = Path(__file__).parent / "fixtures" / "alphavantage"
ANSWER = (FIXTURES / "earnings_tsta.json").read_text(encoding="utf-8")
KEY = "ABCDEFGHIJKLMNOP"


def test_a_recorded_answer_reads_as_quarters_newest_first() -> None:
    history = parse("TSTA", ANSWER)
    assert history.outcome == "ANSWERED" and history.reason is None
    assert [q.fiscal_end for q in history.quarters] == [
        date(2026, 9, 30), date(2026, 6, 30), date(2026, 3, 31), date(2025, 12, 31),
    ]  # fmt: skip
    latest = history.quarters[0]
    assert (latest.reported_on, latest.reported_eps, latest.estimated_eps) == (
        date(2026, 10, 21), 2.95, 2.88,
    )  # fmt: skip
    assert history.quarter(date(2026, 6, 30)) == history.quarters[1]
    assert history.quarter(date(2026, 7, 1)) is None


def test_none_is_none_never_zero() -> None:
    history = parse("TSTA", ANSWER)
    no_estimate, not_reported = history.quarters[2], history.quarters[3]
    # A quarter the source lists without an estimate: "no estimate", not an estimate of 0.
    assert (no_estimate.reported_eps, no_estimate.estimated_eps) == (-0.12, None)
    assert (not_reported.reported_eps, not_reported.estimated_eps) == (None, 3.10)


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        (
            {"Information": "Thank you for using Alpha Vantage! Our standard API rate limit is 25 "
             "requests per day. Please subscribe to any of the premium plans."},
            "LIMIT",
        ),
        (
            {"Note": "Thank you for using Alpha Vantage! Our standard API call frequency is 5 "
             "calls per minute and 500 calls per day."},
            "LIMIT",
        ),
        (
            {"Information": "Burst pattern detected: Please consider spreading out your free API "
             "requests more sparingly (1 request per second)."},
            "LIMIT",
        ),
        # The limit's words past the reason's 160 characters still say it is the limit.
        ({"Information": "Thank you for using Alpha Vantage! " + "x " * 100 + "rate limit"}, "LIMIT"),
        ({"Information": "Thank you for using Alpha Vantage! This is a premium endpoint."}, "REFUSED"),
        ({"Error Message": "the parameter apikey is invalid or missing."}, "REFUSED"),
        # A ticker the source does not cover: no estimate will come, so none is waited for.
        ({"Error Message": "Invalid API call. Please retry or visit the documentation."},
         "NO_QUARTERS"),
    ],
)  # fmt: skip
def test_a_refusal_sent_as_a_success_is_told_by_its_note(
    body: dict[str, str], outcome: str
) -> None:
    history = parse("TSTA", json.dumps(body))
    assert history.outcome == outcome and history.quarters == ()
    assert history.reason is not None and history.reason.startswith(next(iter(body)) + ": ")


def test_a_key_quoted_in_a_note_never_reaches_the_reason() -> None:
    history = parse("TSTA", json.dumps({"Error Message": f"the API key {KEY} is not valid"}))
    assert history.reason is not None and KEY not in history.reason and "***" in history.reason


@pytest.mark.parametrize(
    "text",
    ["{}", json.dumps({"symbol": "TSTA", "annualEarnings": [], "quarterlyEarnings": []})],
)
def test_no_quarters_known_is_no_estimate_not_a_failure(text: str) -> None:
    history = parse("ZZZZ", text)
    assert history.outcome == "NO_QUARTERS" and history.reason


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<html>Service Unavailable</html>",
        "[1, 2]",
        json.dumps({"symbol": "TSTA"}),  # neither quarters nor a note
        json.dumps({"quarterlyEarnings": {"2026-09-30": "2.95"}}),
        json.dumps({"quarterlyEarnings": [{"reportedEPS": "2.95"}, "x"]}),  # no period end
    ],
)
def test_anything_else_is_a_failure_with_its_reason(text: str) -> None:
    history = parse("TSTA", text)
    assert history.outcome == "FAILED" and history.reason


def test_a_quarter_given_twice_is_kept_once_and_a_row_without_an_end_is_let_go() -> None:
    rows = [
        {"fiscalDateEnding": "2026-09-30", "reportedEPS": "2.95", "estimatedEPS": "2.88"},
        {"fiscalDateEnding": "2026-09-30", "reportedEPS": "9.99", "estimatedEPS": "9.99"},
        {"reportedEPS": "1.00"},
        {"fiscalDateEnding": "2026-06-30", "reportedEPS": "nan", "estimatedEPS": "inf"},
    ]
    history = parse("TSTA", json.dumps({"quarterlyEarnings": rows}))
    assert [(q.fiscal_end, q.reported_eps, q.estimated_eps) for q in history.quarters] == [
        (date(2026, 9, 30), 2.95, 2.88), (date(2026, 6, 30), None, None),
    ]  # fmt: skip


def test_quarters_given_oldest_first_are_read_newest_first() -> None:
    rows = [
        {"fiscalDateEnding": "2026-03-31", "reportedEPS": "1.0", "estimatedEPS": "1.0"},
        {"fiscalDateEnding": "2026-09-30", "reportedEPS": "3.0", "estimatedEPS": "3.0"},
        {"fiscalDateEnding": "2026-06-30", "reportedEPS": "2.0", "estimatedEPS": "2.0"},
    ]
    history = parse("TSTA", json.dumps({"quarterlyEarnings": rows}))
    assert [q.reported_eps for q in history.quarters] == [3.0, 2.0, 1.0]


def test_an_answer_and_its_quarters_go_together() -> None:
    quarter = parse("TSTA", ANSWER).quarters[0]
    with pytest.raises(ValidationError, match="quarters come with an answer"):
        EarningsHistory(ticker="TSTA", outcome="ANSWERED")
    with pytest.raises(ValidationError, match="LIMIT says why"):
        EarningsHistory(ticker="TSTA", outcome="LIMIT")
    with pytest.raises(ValidationError, match="ANSWERED says why, and only it"):
        EarningsHistory(ticker="TSTA", outcome="ANSWERED", quarters=(quarter,), reason="odd")
    older = parse("TSTA", ANSWER).quarters[1]
    with pytest.raises(ValidationError, match="newest first"):
        EarningsHistory(ticker="TSTA", outcome="ANSWERED", quarters=(older, quarter))


# ----------------------------------------------------------------------------- one request
class _Answered:
    def __init__(self, text: str) -> None:
        self._text = text

    def text(self) -> str:
        return self._text


class _Fetcher:
    def __init__(self, answer: str | Exception) -> None:
        self.answer = answer
        self.urls: list[str] = []

    def get(self, url: str) -> _Answered:
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return _Answered(self.answer)


URL = "https://www.alphavantage.co/query?function=EARNINGS&symbol=TSTA"


def test_only_the_ticker_is_asked_for() -> None:
    fetcher = _Fetcher(ANSWER)
    history = read_history(fetcher, "BRK-B")  # type: ignore[arg-type]
    assert fetcher.urls == ["https://www.alphavantage.co/query?function=EARNINGS&symbol=BRK-B"]
    assert history.ticker == "BRK-B" and history.outcome == "ANSWERED"
    read_history(fetcher, "A&B")  # type: ignore[arg-type]
    assert fetcher.urls[-1].endswith("symbol=A%26B")  # nothing more rides along


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (LimitReached("earnings", URL, "past 25 a day"), "LIMIT"),
        (NotAllowed("earnings", URL, "no ALPHAVANTAGE_API_KEY in the secrets"), "REFUSED"),
        (RateRefused("earnings", URL, 429), "LIMIT"),
        (Refused("earnings", URL, 503), "REFUSED"),
        (Unreachable("earnings", URL, 3, "timed out"), "FAILED"),
        (FetchError("earnings", URL, "TooManyRedirects"), "FAILED"),  # the client's own failure
    ],
)
def test_a_request_that_fails_is_an_outcome_not_an_exception(
    error: Exception, outcome: str
) -> None:
    history = read_history(_Fetcher(error), "TSTA")  # type: ignore[arg-type]
    assert history.outcome == outcome and history.reason


# ------------------------------------------------------------- the owner's check (PRD §8)
def test_the_check_logs_what_came_back_and_passes_with_estimates() -> None:
    with capture_logs() as logs:
        assert check(["TSTA"], _Fetcher(ANSWER)) == 0  # type: ignore[arg-type]
    (seen,) = [e for e in logs if e["event"] == "earnings_history_checked"]
    assert (seen["outcome"], seen["quarters"], seen["with_estimates"], seen["latest"]) == (
        "ANSWERED", 4, 3, "2026-09-30",
    )  # fmt: skip


def test_the_check_fails_without_estimates_and_says_why() -> None:
    limit = json.dumps({"Information": "Our standard API rate limit is 25 requests per day."})
    with capture_logs() as logs:
        assert check(["TSTA"], _Fetcher(limit)) == 1  # type: ignore[arg-type]
    (seen,) = [e for e in logs if e["event"] == "earnings_history_checked"]
    assert seen["outcome"] == "LIMIT" and seen["with_estimates"] == 0 and seen["latest"] is None


@pytest.mark.parametrize("argv", [[], ["TSTA", "X"], ["  "]])
def test_the_check_takes_one_ticker(argv: list[str]) -> None:
    with capture_logs() as logs:
        assert check(argv, _Fetcher(ANSWER)) == 2  # type: ignore[arg-type]
    assert logs[0]["event"] == "earnings_history_refused"


def test_the_check_asks_in_the_sources_capitals() -> None:
    fetcher = _Fetcher(ANSWER)
    check([" rune "], fetcher)  # type: ignore[arg-type]
    assert fetcher.urls == ["https://www.alphavantage.co/query?function=EARNINGS&symbol=RUNE"]


# ---------------------------------------------------------------------- the process wrapper
@pytest.fixture
def wrapped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, valid_yaml: Path, env_file: Path
) -> None:
    import trading_agent.config as config

    built = config.build_settings(valid_yaml, env_file)
    settings = built.model_copy(
        update={"paths": built.paths.model_copy(update={"logs_dir": tmp_path / "logs"})}
    )
    monkeypatch.setattr(config, "load_settings", lambda: settings)
    monkeypatch.setattr("sys.argv", ["history", "TSTA"])


class _Opened(_Fetcher):
    def __init__(self, settings: object) -> None:
        super().__init__(ANSWER)

    def __enter__(self) -> _Opened:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


@pytest.mark.usefixtures("wrapped")
def test_the_command_runs_the_check_on_a_fetcher_of_its_own() -> None:
    assert command.main(_Opened) == command.EXIT_ESTIMATES  # type: ignore[arg-type]


@pytest.mark.usefixtures("wrapped")
def test_the_command_logs_a_crash_with_its_own_exit() -> None:
    def _broken(settings: object) -> _Opened:
        raise OSError("disk full")

    with capture_logs() as logs:
        assert command.main(_broken) == command.EXIT_FAILED  # type: ignore[arg-type]
    assert [e["error"] for e in logs if e["event"] == "fatal"] == ["OSError: disk full"]
