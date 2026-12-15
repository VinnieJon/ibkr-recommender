"""Tests for the client's two writes: the chat and the outside watcher (Iter 7 t06; ADR 0021;
sad §8; PRD AC-16, N3, N5).

Every test runs on recorded answers and a fake clock: no network, no real waiting.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest
from pydantic import SecretStr
from structlog.testing import capture_logs

from tests.test_fetch import FakeClock
from trading_agent.config import Settings, SourceSwitch, build_settings
from trading_agent.fetch import (
    Budget,
    Fetched,
    Fetcher,
    NotAllowed,
    OverBudget,
    RateRefused,
    Recorded,
    Refused,
    Replay,
    Unreachable,
)
from trading_agent.logging_setup import redact, register_secret

TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
CHAT = "424242"
PING_KEY = "pk_0123456789abcdefABCD"
API_KEY = "hcw_0123456789abcdef0123456789ab"

SEND = "https://api.telegram.org/sendMessage"  # as a caller names it: no token
SEND_LOGGED = "https://api.telegram.org/bot***/sendMessage"
SEND_SENT = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
PING = "https://hc-ping.com/trading-cycle"
PING_LOGGED = "https://hc-ping.com/***/trading-cycle"
PING_SENT = f"https://hc-ping.com/{PING_KEY}/trading-cycle"
CHECKS = "https://healthchecks.io/api/v3/checks/?slug=trading-cycle"
SEC_INDEX = "https://www.sec.gov/Archives/edgar/daily-index/2026/QTR4/form.20261009.idx"
TIINGO = "https://api.tiingo.com/tiingo/daily/bbbyq/prices"
OK = Recorded(
    body=b'{"ok":true,"result":{"message_id":7}}', headers={"content-type": "application/json"}
)


def _writing(settings: Settings, **leave_out: bool) -> Settings:
    """``settings`` with the bot's and the watcher's secrets, less any named in ``leave_out``."""
    given = {
        "telegram_bot_token": SecretStr(TOKEN),
        "telegram_chat_id": SecretStr(CHAT),
        "healthchecks_ping_key": SecretStr(PING_KEY),
        "healthchecks_api_key": SecretStr(API_KEY),
    }
    for name in leave_out:
        given[name] = None  # type: ignore[assignment]
    return settings.model_copy(update={"secrets": settings.secrets.model_copy(update=given)})


@pytest.fixture
def settings(valid_yaml: Path, env_file: Path) -> Settings:
    return _writing(build_settings(valid_yaml, env_file))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def fetcher_for(settings: Settings, clock: FakeClock) -> Callable[..., tuple[Fetcher, Replay]]:
    def _make(
        routes: dict[str, Recorded | Sequence[Recorded]], use: Settings | None = None
    ) -> tuple[Fetcher, Replay]:
        replay = Replay(routes)
        return Fetcher(use or settings, replay=replay, clock=clock, sleep=clock.sleep), replay

    return _make


# --- what is sent, and where the keys go ----------------------------------------------------------


def test_a_message_goes_to_the_chat_with_the_token_in_its_path(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK})
    answer = fetcher.post(SEND, {"chat_id": CHAT, "text": "NUKO → STOP TRIGGERED"})
    (seen,) = replay.seen
    assert (seen.method, seen.url, seen.sent_url) == ("POST", SEND_LOGGED, SEND_SENT)
    assert json.loads(seen.content) == {"chat_id": CHAT, "text": "NUKO → STOP TRIGGERED"}
    assert seen.headers["content-type"] == "application/json"
    # What the caller gets back: the service's answer, never the token.
    assert answer.source == "telegram" and answer.url == SEND_LOGGED
    assert answer.parsed() == {"ok": True, "result": {"message_id": 7}}


def test_a_report_carries_the_ping_key_before_the_checks_slug(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({PING_LOGGED: Recorded(body=b"OK")})
    fetcher.post(PING)
    assert [(s.method, s.sent_url) for s in replay.seen] == [("POST", PING_SENT)]


def test_the_api_key_travels_in_a_header_to_the_watchers_api_only(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for(
        {CHECKS: Recorded(body=b'{"checks": []}'), SEND_LOGGED: OK, PING_LOGGED: Recorded()}
    )
    fetcher.get(CHECKS)
    fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    fetcher.post(PING)
    api, chat, ping = replay.seen
    assert api.headers["x-api-key"] == API_KEY
    assert "x-api-key" not in chat.headers and "x-api-key" not in ping.headers
    # The watcher's API answers at its own address: no key in the path, none added.
    assert api.sent_url == CHECKS


def test_a_key_already_in_the_path_is_not_added_again(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK})
    fetcher.post(SEND_SENT, {"chat_id": CHAT, "text": "x"})  # as a redirect within the source would
    assert replay.seen[0].sent_url == SEND_SENT


# --- only the chat and the watcher are written to (ADR 0021) ------------------------------------


@pytest.mark.parametrize("url", [SEC_INDEX, TIINGO])
def test_a_read_source_is_never_posted_to(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], url: str
) -> None:
    fetcher, replay = fetcher_for({url: Recorded()})
    with pytest.raises(NotAllowed, match="only read"):
        fetcher.post(url, {"x": 1})
    assert replay.seen == []


@pytest.mark.parametrize(
    "url", ["https://example.com/sendMessage", "http://api.telegram.org/sendMessage", "not a url"]
)
def test_a_post_no_source_owns_is_never_sent(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], url: str
) -> None:
    fetcher, replay = fetcher_for({})
    with pytest.raises(NotAllowed):
        fetcher.post(url, {"x": 1})
    assert replay.seen == []


def test_without_the_bots_secrets_nothing_goes_to_the_chat(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK}, _writing(settings, telegram_bot_token=True))
    with pytest.raises(NotAllowed, match="switched off"):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert replay.seen == []


@pytest.mark.parametrize(
    "missing", ["healthchecks_ping_key", "healthchecks_api_key", "telegram_chat_id"]
)
def test_without_the_watchers_secrets_nothing_is_reported(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings, missing: str
) -> None:
    # No chat id means notifications off, and so reports off too (sad §8).
    fetcher, replay = fetcher_for(
        {PING_LOGGED: Recorded(), CHECKS: Recorded()}, _writing(settings, **{missing: True})
    )
    with pytest.raises(NotAllowed, match="switched off"):
        fetcher.post(PING)
    with pytest.raises(NotAllowed, match="switched off"):
        fetcher.get(CHECKS)
    assert replay.seen == []


# --- tried once, within the budget (PRD N3) -------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "last"),
    [(Recorded(status=503), "HTTP 503"), (Recorded(fails="timeout"), "ConnectTimeout")],
)
def test_a_write_is_tried_once(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    clock: FakeClock,
    answer: Recorded,
    last: str,
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: answer})
    with capture_logs() as logs, pytest.raises(Unreachable) as failed:
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert failed.value.attempts == 1 and last in str(failed.value)
    assert len(replay.seen) == 1 and clock.slept == []  # no retry, no backoff: the next run is it
    assert not [e for e in logs if e["event"] == "fetch_retried"]


def test_a_read_source_still_tries_five_times(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded(status=503)})
    with pytest.raises(Unreachable) as failed:
        fetcher.get(SEC_INDEX)
    assert failed.value.attempts == 5 and len(replay.seen) == 5


def test_every_write_is_cut_off_at_the_settings_budget(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK, SEC_INDEX: Recorded()})
    fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    fetcher.get(SEC_INDEX)
    chat, sec = replay.seen
    assert chat.read_timeout == 15.0  # the settings' notify.budget_seconds, never the 30 s timeout
    assert sec.read_timeout == 30.0  # a read source keeps its own


def test_a_shared_budget_cuts_each_request_at_what_is_left(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK, PING_LOGGED: Recorded()})
    budget = fetcher.budget()
    fetcher.post(SEND, {"chat_id": CHAT, "text": "x"}, budget=budget)
    clock.now += 11.0  # the service took its time
    fetcher.post(PING, budget=budget)
    assert [seen.read_timeout for seen in replay.seen] == [15.0, 4.0]


def test_once_the_budget_is_spent_nothing_more_is_sent(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK})
    budget = fetcher.budget()
    clock.now += 15.0
    with pytest.raises(OverBudget, match="15 s"):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"}, budget=budget)
    assert replay.seen == []


def test_the_chats_pace_waits_within_the_budget(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK})
    budget = fetcher.budget()
    for _ in range(3):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"}, budget=budget)
    times = [seen.at for seen in replay.seen]
    assert [b - a for a, b in zip(times, times[1:])] == [1.0, 1.0]  # one message a second (N5)
    assert [seen.read_timeout for seen in replay.seen] == [15.0, 14.0, 13.0]


def test_a_pace_longer_than_the_budget_left_is_not_waited_for(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK})
    budget = fetcher.budget(0.5)
    fetcher.post(SEND, {"chat_id": CHAT, "text": "x"}, budget=budget)
    with pytest.raises(OverBudget, match="are spent"):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "y"}, budget=budget)
    assert len(replay.seen) == 1 and clock.slept == []


def test_a_request_the_budget_cannot_carry_takes_no_place_in_the_pace(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    # The pace would spend exactly what is left: refused before it waits or counts a slot, so the
    # next run's message waits only for the first one's second, not for a phantom.
    fetcher, replay = fetcher_for({SEND_LOGGED: OK})
    budget = fetcher.budget(1.0)
    fetcher.post(SEND, {"chat_id": CHAT, "text": "x"}, budget=budget)
    with pytest.raises(OverBudget, match="the 1 s given to the chat and the watcher are spent"):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "y"}, budget=budget)
    assert len(replay.seen) == 1 and clock.slept == []
    fetcher.post(SEND, {"chat_id": CHAT, "text": "y"}, budget=fetcher.budget())
    assert len(replay.seen) == 2 and clock.slept == [1.0]


def test_every_write_of_a_run_shares_one_budget(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    # Three messages and a report, no budget passed: together they never get more than 15 s.
    fetcher, replay = fetcher_for({SEND_LOGGED: OK, PING_LOGGED: Recorded(body=b"OK")})
    for text in ("a", "b", "c"):
        fetcher.post(SEND, {"chat_id": CHAT, "text": text})
        clock.now += 4.0  # each answer took its time
    fetcher.post(PING)
    clock.now += 4.0
    with pytest.raises(OverBudget):
        fetcher.post(PING)
    assert [seen.read_timeout for seen in replay.seen] == [15.0, 11.0, 7.0, 3.0]


def test_an_answer_that_drips_is_cut_off_at_the_budget(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    # Each chunk well inside the read timeout, the whole answer past the budget.
    def drip() -> Iterator[bytes]:
        for part in (b'{"ok":', b"true,", b'"result":{}}'):
            clock.now += 6.0
            yield part

    fetcher, replay = fetcher_for({SEND_LOGGED: Recorded(chunks=drip)})
    with pytest.raises(Unreachable, match="did not finish within the budget"):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert len(replay.seen) == 1 and clock.now - 1000.0 <= 18.0


def test_an_answer_that_finishes_in_time_is_read_whole(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    def drip() -> Iterator[bytes]:
        for part in (b'{"ok":', b"true}"):
            clock.now += 2.0
            yield part

    fetcher, _ = fetcher_for({SEND_LOGGED: Recorded(chunks=drip)})
    assert fetcher.post(SEND, {"chat_id": CHAT, "text": "x"}).parsed() == {"ok": True}


def test_a_write_is_never_redirected(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    moved = Recorded(status=302, headers={"Location": "https://api.telegram.org/elsewhere"})
    fetcher, replay = fetcher_for({SEND_LOGGED: moved})
    with pytest.raises(Refused, match="a write is never redirected") as refused:
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert refused.value.status == 302 and len(replay.seen) == 1


def test_a_write_source_is_never_downloaded_from(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], tmp_path: Path
) -> None:
    fetcher, replay = fetcher_for({SEND_LOGGED: OK, CHECKS: Recorded()})
    for url in (SEND, CHECKS, PING):
        with pytest.raises(NotAllowed, match="never downloaded"):
            fetcher.download(url, tmp_path / "answer", max_bytes=1024)
    assert replay.seen == [] and not (tmp_path / "answer").exists()


def test_a_refusal_for_rate_from_the_pings_never_closes_the_api(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for(
        {PING_LOGGED: Recorded(status=429), CHECKS: Recorded(body=b'{"checks": []}')}
    )
    with pytest.raises(RateRefused):
        fetcher.post(PING)
    assert fetcher.get(CHECKS).source == "watcher_api"
    with pytest.raises(RateRefused):
        fetcher.post(PING)  # the pings stay closed this run
    assert fetcher.sent()["watcher"] == 1 and fetcher.sent()["watcher_api"] == 1
    assert len(replay.seen) == 2


def test_a_budget_is_a_positive_number_of_seconds(clock: FakeClock) -> None:
    with pytest.raises(ValueError):
        Budget(0, clock)
    budget = Budget(15, clock)
    clock.now += 20
    assert budget.remaining() == 0.0


# --- refusals ---------------------------------------------------------------------------------


def test_a_refusal_carries_the_services_own_words(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    said = b'{"ok":false,"error_code":400,"description":"Bad Request: chat not found"}'
    fetcher, _ = fetcher_for({SEND_LOGGED: Recorded(status=400, body=said)})
    with pytest.raises(Refused) as refused:
        fetcher.post(SEND, {"chat_id": "1", "text": "x"})
    assert refused.value.status == 400
    assert refused.value.reason == "refused with HTTP 400: Bad Request: chat not found"


def test_a_refusal_for_rate_carries_the_wait_asked_for_and_closes_the_chat(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    said = (
        b'{"ok":false,"error_code":429,"description":"Too Many Requests",'
        b'"parameters":{"retry_after":7}}'
    )
    fetcher, replay = fetcher_for({SEND_LOGGED: Recorded(status=429, body=said)})
    with pytest.raises(RateRefused) as refused:
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert refused.value.retry_after == 7.0 and "Too Many Requests" in refused.value.reason
    with pytest.raises(RateRefused):
        fetcher.post(SEND, {"chat_id": CHAT, "text": "y"})  # not asked again this run
    assert len(replay.seen) == 1


def test_the_watchers_wait_comes_from_its_header(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    refusal = Recorded(
        status=429, body=b'{"error": "rate limited"}', headers={"Retry-After": "30"}
    )
    fetcher, _ = fetcher_for({CHECKS: refusal})
    with pytest.raises(RateRefused) as refused:
        fetcher.get(CHECKS)
    assert refused.value.retry_after == 30.0
    assert refused.value.reason == "refused for rate with HTTP 429: rate limited"


@pytest.mark.parametrize("header", ["-1", "nan", "inf", "soon"])
def test_a_wait_that_cannot_be_one_is_not_reported(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], header: str
) -> None:
    fetcher, _ = fetcher_for({CHECKS: Recorded(status=429, headers={"Retry-After": header})})
    with pytest.raises(RateRefused) as refused:
        fetcher.get(CHECKS)
    assert refused.value.retry_after is None


@pytest.mark.parametrize("wait", ["-1", "1e999", "null", '"7"'])
def test_a_wait_in_the_body_that_cannot_be_one_is_not_reported(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], wait: str
) -> None:
    body = b'{"ok":false,"description":"Too Many Requests","parameters":{"retry_after":%s}}' % (
        wait.encode()
    )
    fetcher, _ = fetcher_for({SEND_LOGGED: Recorded(status=429, body=body)})
    with pytest.raises(RateRefused) as refused:
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert refused.value.retry_after is None


def test_a_null_description_gives_way_to_the_error(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    body = b'{"description": null, "error": "check not found"}'
    fetcher, _ = fetcher_for({CHECKS: Recorded(status=404, body=body)})
    with pytest.raises(Refused) as refused:
        fetcher.get(CHECKS)
    assert refused.value.reason == "refused with HTTP 404: check not found"


@pytest.mark.parametrize("body", [b"", b"<html>no</html>", b'{"ok": false}', b"[1, 2]"])
def test_a_refusal_without_words_keeps_the_plain_reason(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], body: bytes
) -> None:
    fetcher, _ = fetcher_for({SEND_LOGGED: Recorded(status=403, body=body)})
    with pytest.raises(Refused) as refused:
        fetcher.post(SEND, {"chat_id": CHAT, "text": "x"})
    assert refused.value.reason == "refused with HTTP 403"


def test_a_read_sources_refusal_keeps_its_plain_reason(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, _ = fetcher_for({SEC_INDEX: Recorded(status=404, body=b'{"error": "gone"}')})
    with pytest.raises(Refused) as refused:
        fetcher.get(SEC_INDEX)
    assert refused.value.reason == "refused with HTTP 404"


def test_an_answer_that_is_not_json_says_so() -> None:
    answer = Fetched(source="watcher", url=PING_LOGGED, status=200, body=b"OK")
    with pytest.raises(ValueError):
        answer.parsed()


# --- the keys stay out of every line and every failure (PRD AC-16) -------------------------------


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        (SEND_SENT, SEND_LOGGED),
        (f"https://API.telegram.org/bot{TOKEN}/getMe", "https://API.telegram.org/bot***/getMe"),
        (
            f"Client error '400 Bad Request' for url '{SEND_SENT}'",
            f"Client error '400 Bad Request' for url '{SEND_LOGGED}'",
        ),
        (PING_SENT, PING_LOGGED),
        (PING_SENT + "/fail", PING_LOGGED + "/fail"),
        (
            "https://hc-ping.com/00000000-0000-4000-8000-000000000000",
            "https://hc-ping.com/***",
        ),
        (
            f"https://api.telegram.org/file/bot{TOKEN}/photos/1.jpg",
            "https://api.telegram.org/file/bot***/photos/1.jpg",
        ),
        (PING, PING),  # a bare slug, as a caller names it, is no secret
        (PING + "/fail", PING + "/fail"),
        (PING + "/start", PING + "/start"),
        (SEND_LOGGED, SEND_LOGGED),  # masking twice changes nothing
        (PING_LOGGED, PING_LOGGED),
        (CHECKS, CHECKS),
        (f"refused: key {PING_KEY} unknown", "refused: key *** unknown"),  # by value, anywhere
        (f"X-Api-Key: {API_KEY}", "X-Api-Key: ***"),
    ],
)
def test_redact_masks_a_key_in_an_address(text: str, masked: str) -> None:
    register_secret(PING_KEY)
    register_secret(API_KEY)
    assert redact(text) == masked


def test_a_value_too_short_to_be_a_key_is_never_registered() -> None:
    register_secret("12345")
    assert redact("cycle 12345 done") == "cycle 12345 done"


def test_the_loaded_settings_register_their_keys(
    valid_yaml: Path, tmp_path: Path
) -> None:
    env = tmp_path / "keys.env"
    env.write_text(
        "IBKR_ACCOUNT_ID=DU1000001\nHEALTHCHECKS_PING_KEY=pk_LOADEDPING0123456789\n"
        "HEALTHCHECKS_API_KEY=hcw_LOADEDAPI0123456789abcd\n",
        encoding="utf-8",
    )
    build_settings(valid_yaml, env)
    text = "hc-ping.com/pk_LOADEDPING0123456789/x and key hcw_LOADEDAPI0123456789abcd"
    assert redact(text) == "hc-ping.com/***/x and key ***"


@pytest.mark.parametrize(
    ("url", "logged", "secret"),
    [(SEND, SEND_LOGGED, TOKEN), (PING, PING_LOGGED, PING_KEY)],
)
def test_a_key_never_reaches_a_log_line_or_a_failure(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], url: str, logged: str, secret: str
) -> None:
    fetcher, _ = fetcher_for({logged: Recorded(status=502)})
    with capture_logs() as logs, pytest.raises(Unreachable) as failed:
        fetcher.post(url, {"chat_id": CHAT, "text": "x"})
    assert all(secret not in str(event) for event in logs)
    assert secret not in str(failed.value) and secret not in failed.value.url


def test_the_api_key_never_reaches_a_failure(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, _ = fetcher_for({CHECKS: Recorded(status=401, body=b'{"error": "wrong api key"}')})
    with capture_logs() as logs, pytest.raises(Refused) as refused:
        fetcher.get(CHECKS)
    assert API_KEY not in str(refused.value) and all(API_KEY not in str(e) for e in logs)


@pytest.mark.parametrize("pair", [("path_key", ("bot", "")), ("header_key", ("X-Api-Key", ""))])
def test_a_key_in_a_path_or_a_header_is_never_empty(pair: tuple[str, tuple[str, str]]) -> None:
    from trading_agent.fetch import client

    field, (name, value) = pair
    with pytest.raises(ValueError, match="is empty"):
        client._Policy(  # noqa: SLF001 -- the policy table is the unit under test
            "telegram",
            ("api.telegram.org",),
            client._Pacer(((1, 1.0),)),  # noqa: SLF001
            SourceSwitch(),
            **{field: (name, SecretStr(value))},  # type: ignore[arg-type]
        )
