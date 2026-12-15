"""Tests for the only HTTP client (Iter 4 t06; sad.md §5, §8; PRD N3).

Every test runs on recorded answers and a fake clock: no network, no real waiting.
"""

from __future__ import annotations

import ast
import dataclasses
import io
import itertools
import tracemalloc
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest
from pydantic import SecretStr
from structlog.testing import capture_logs

from trading_agent.config import Settings, SourceSwitch, build_settings
from trading_agent.logging_setup import redact
from trading_agent.fetch import (
    Downloaded,
    Fetched,
    Fetcher,
    FetchError,
    LimitReached,
    NotAllowed,
    RateRefused,
    Recorded,
    Refused,
    Replay,
    Unreachable,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "trading_agent"
CONTACT = "owner@example.org"  # the conftest's valid_yaml fills this in
KEY = "tk-0123456789abcdef"
SEC_INDEX = "https://www.sec.gov/Archives/edgar/daily-index/2026/QTR4/form.20261009.idx"
SEC_DATA = "https://data.sec.gov/submissions/CIK0000320193.json"
TIINGO = "https://api.tiingo.com/tiingo/daily/bbbyq/prices"
EARNINGS = "https://www.alphavantage.co/query?function=EARNINGS&symbol=TSTA"
# The two chambers, sources until congressional trades were retired (ADR 0019): no source owns them.
HOUSE = "https://disclosures-clerk.house.gov/public_disc/financial-pdfs/2026FD.zip"
SENATE = "https://efdsearch.senate.gov/search/"
OLD_EXAMPLE = Path(__file__).parent / "fixtures" / "settings" / "example-before-adr-0019.yaml"


class FakeClock:
    """Monotonic time that moves only when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def settings(valid_yaml: Path, env_file: Path) -> Settings:
    # As shipped: no key, so the price source is refused until a test gives it one (_with_key).
    return build_settings(valid_yaml, env_file)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def fetcher_for(
    settings: Settings, clock: FakeClock
) -> Callable[..., tuple[Fetcher, Replay]]:
    def _make(
        routes: dict[str, Recorded | Sequence[Recorded]], use: Settings | None = None
    ) -> tuple[Fetcher, Replay]:
        replay = Replay(routes)
        return Fetcher(use or settings, replay=replay, clock=clock, sleep=clock.sleep), replay

    return _make


def _with(settings: Settings, **updates: object) -> Settings:
    return settings.model_copy(update=updates)


def _with_key(settings: Settings) -> Settings:
    secrets = settings.secrets.model_copy(update={"tiingo_api_key": SecretStr(KEY)})
    return _with(settings, secrets=secrets)


def _max_in_any_window(times: list[float], window_s: float) -> int:
    """The most requests that fell into any half-open window [t, t + window_s)."""
    return max(sum(1 for u in times if t <= u < t + window_s) for t in times)


# --- pacing ------------------------------------------------------------------------------------


def test_at_most_five_requests_a_second_reach_the_sec(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded(body=b"index")})
    for _ in range(23):
        fetcher.get(SEC_INDEX)
    times = [seen.at for seen in replay.seen]
    assert len(times) == 23
    assert _max_in_any_window(times, 1.0) == 5


def test_the_sec_pace_follows_the_settings(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    slower = _with(settings, sec=settings.sec.model_copy(update={"max_requests_per_s": 2.0}))
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded()}, slower)
    for _ in range(9):
        fetcher.get(SEC_INDEX)
    assert _max_in_any_window([seen.at for seen in replay.seen], 1.0) == 2


def test_every_sec_host_shares_one_pace(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    # The SEC's limit is per requester, not per host: www and data count together.
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded(), SEC_DATA: Recorded()})
    for _ in range(8):
        fetcher.get(SEC_INDEX)
        fetcher.get(SEC_DATA)
    assert _max_in_any_window([seen.at for seen in replay.seen], 1.0) == 5


def test_the_sources_are_paced_apart(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded(), TIINGO: Recorded()}, _with_key(settings))
    for _ in range(6):
        fetcher.get(SEC_INDEX)
        fetcher.get(TIINGO)
    sec = [seen.at for seen in replay.seen if seen.url == SEC_INDEX]
    assert _max_in_any_window(sec, 1.0) == 5
    # Two sites, two paces: the SEC's five a second do not hold back the price source's requests.
    assert _max_in_any_window([seen.at for seen in replay.seen], 1.0) == 10


def test_the_price_source_keeps_its_hourly_limit_without_sitting_out_the_hour(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings, clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for({TIINGO: Recorded()}, _with_key(settings))
    for _ in range(50):
        fetcher.get(TIINGO)
    with pytest.raises(LimitReached) as exc:
        fetcher.get(TIINGO)
    assert exc.value.source == "prices"
    assert len(replay.seen) == 50
    assert clock.slept == []  # refused, not waited for
    assert fetcher.sent()["prices"] == 50
    # Once the first request has left the hour, the next one goes.
    clock.now += 3600.0
    fetcher.get(TIINGO)
    assert _max_in_any_window([seen.at for seen in replay.seen], 3600.0) == 50


def test_the_price_source_keeps_its_daily_limit(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings, clock: FakeClock
) -> None:
    tight = _with_key(settings)
    tight = _with(
        tight,
        prices=tight.prices.model_copy(
            update={"max_requests_per_hour": 50, "max_requests_per_day": 60}
        ),
    )
    fetcher, replay = fetcher_for({TIINGO: Recorded()}, tight)
    sent = 0
    while sent < 60:
        try:
            fetcher.get(TIINGO)
            sent += 1
        except LimitReached:
            clock.now += 3600.0  # the hour's 50 are spent: the next hour
    with pytest.raises(LimitReached):
        fetcher.get(TIINGO)
    clock.now += 86400.0
    fetcher.get(TIINGO)
    assert _max_in_any_window([seen.at for seen in replay.seen], 86400.0) == 60


def test_alpha_vantage_is_asked_one_at_a_time_and_at_most_25_a_day(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings, clock: FakeClock
) -> None:
    # Two requests inside a second draw the free plan's "burst pattern" note, which ends a day's
    # asking: on the host from 19 Nov 2026 the watch got one estimate a day of its 22 (t13).
    secrets = settings.secrets.model_copy(update={"alphavantage_api_key": SecretStr(KEY)})
    keyed = _with(settings, secrets=secrets, sources=settings.sources.model_copy(
        update={"earnings": SourceSwitch()}
    ))
    fetcher, replay = fetcher_for({EARNINGS + "&apikey=***": Recorded(body=b"{}")}, keyed)
    for _ in range(25):
        fetcher.get(EARNINGS)
    times = [seen.at for seen in replay.seen]
    assert len(times) == 25
    assert min(later - earlier for earlier, later in itertools.pairwise(times)) == 2.0
    assert clock.slept == [2.0] * 24  # slept through, not refused
    # The day's 25 still hold: the 26th is refused, not waited a day for.
    with pytest.raises(LimitReached) as exc:
        fetcher.get(EARNINGS)
    assert exc.value.source == "earnings"
    assert fetcher.sent()["earnings"] == 25


def test_a_short_wait_for_the_pace_is_slept_through(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings, clock: FakeClock
) -> None:
    slow = _with(settings, sec=settings.sec.model_copy(update={"max_requests_per_s": 0.05}))
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded()}, slow)
    fetcher.get(SEC_INDEX)
    fetcher.get(SEC_INDEX)  # 20 s later: under the minute a request may wait
    assert clock.slept == [20.0]
    assert len(replay.seen) == 2


def test_the_counts_say_how_many_requests_reached_each_source(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, _ = fetcher_for(
        {SEC_INDEX: [Recorded(status=503), Recorded()], TIINGO: Recorded()}, _with_key(settings)
    )
    fetcher.get(SEC_INDEX)
    fetcher.get(TIINGO)
    assert fetcher.sent() == {
        "sec": 2,
        "prices": 1,
        "earnings": 0,
        "telegram": 0,
        "watcher": 0,
        "watcher_api": 0,
    }


# --- the declared contact -----------------------------------------------------------------------


def test_every_sec_request_names_the_contact(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded(), SEC_DATA: Recorded()})
    fetcher.get(SEC_INDEX)
    fetcher.get(SEC_DATA)
    assert len(replay.seen) == 2
    for seen in replay.seen:
        assert seen.headers["user-agent"].endswith(f" {CONTACT}")
        assert seen.headers["user-agent"].startswith("trading-agent/")


def test_the_contact_goes_to_the_sec_only(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, replay = fetcher_for({TIINGO: Recorded()}, _with_key(settings))
    fetcher.get(TIINGO)
    assert len(replay.seen) == 1
    for seen in replay.seen:
        assert CONTACT not in " ".join(seen.headers.values())


def test_a_redirect_is_declared_and_paced_as_its_own_request(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    moved = Recorded(status=301, headers={"Location": SEC_DATA})
    fetcher, replay = fetcher_for({SEC_INDEX: moved, SEC_DATA: Recorded(body=b"{}")})
    for _ in range(4):
        answer = fetcher.get(SEC_INDEX)
    assert answer.url == SEC_DATA
    assert len(replay.seen) == 8
    assert all(seen.headers["user-agent"].endswith(CONTACT) for seen in replay.seen)
    assert _max_in_any_window([seen.at for seen in replay.seen], 1.0) == 5


def test_a_redirect_to_a_host_no_source_owns_is_not_followed(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    away = Recorded(status=302, headers={"Location": "https://elsewhere.example.net/x"})
    fetcher, replay = fetcher_for({TIINGO: away}, _with_key(settings))
    with pytest.raises(NotAllowed) as exc:
        fetcher.get(TIINGO)
    assert exc.value.source == "prices"  # the check that failed is the price source's
    assert [seen.url for seen in replay.seen] == [TIINGO]


def test_a_redirect_into_another_sources_host_is_not_followed(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    # Followed, it would be paced, keyed and maybe closed for rate as the price source, on a
    # request made for the SEC.
    across = Recorded(status=302, headers={"Location": TIINGO})
    fetcher, replay = fetcher_for({SEC_INDEX: across, TIINGO: Recorded()}, _with_key(settings))
    with pytest.raises(NotAllowed) as exc:
        fetcher.get(SEC_INDEX)
    assert exc.value.source == "sec"
    assert "prices" in str(exc.value)
    assert [seen.url for seen in replay.seen] == [SEC_INDEX]
    assert fetcher.sent()["prices"] == 0


def test_a_malformed_redirect_is_a_typed_failure_and_not_retried(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    broken = Recorded(status=302, headers={"Location": "https://exa mple.org:99999/"})
    fetcher, replay = fetcher_for({SEC_INDEX: broken})
    with pytest.raises(FetchError) as exc:
        fetcher.get(SEC_INDEX)
    assert exc.value.source == "sec"
    assert len(replay.seen) == 1
    assert clock.slept == []


# --- the price source's key ---------------------------------------------------------------------


def test_the_price_source_gets_its_key_in_a_header_and_no_one_else_does(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, replay = fetcher_for({TIINGO: Recorded(), SEC_INDEX: Recorded()}, _with_key(settings))
    fetcher.get(TIINGO)
    fetcher.get(SEC_INDEX)
    by_url = {seen.url: seen for seen in replay.seen}
    assert by_url[TIINGO].headers["authorization"] == f"Token {KEY}"
    assert KEY not in by_url[TIINGO].url
    assert "authorization" not in by_url[SEC_INDEX].headers


def test_the_key_stays_out_of_a_refusal(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, _ = fetcher_for({TIINGO: Recorded(status=401, body=b"bad token")}, _with_key(settings))
    with pytest.raises(Refused) as exc:
        fetcher.get(TIINGO)
    assert KEY not in str(exc.value)
    assert KEY not in repr(fetcher.__dict__)


def test_without_a_key_the_price_source_is_not_asked(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    fetcher, replay = fetcher_for({TIINGO: Recorded()})
    with pytest.raises(NotAllowed) as exc:
        fetcher.get(TIINGO)
    assert "TIINGO_API_KEY" in str(exc.value)
    assert replay.seen == []


# --- refusals and failures ----------------------------------------------------------------------


def test_a_refusal_for_rate_is_typed_and_never_retried(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: Recorded(status=429)})
    with pytest.raises(RateRefused) as exc:
        fetcher.get(SEC_INDEX)
    assert exc.value.status == 429
    assert exc.value.source == "sec"
    assert len(replay.seen) == 1
    assert clock.slept == []


def test_the_secs_rate_page_counts_as_a_refusal_for_rate(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    page = b"<html><h1>Request Rate Threshold Exceeded</h1></html>"
    fetcher, _ = fetcher_for({SEC_INDEX: Recorded(status=403, body=page)})
    with pytest.raises(RateRefused):
        fetcher.get(SEC_INDEX)


def test_after_a_refusal_for_rate_the_source_is_not_asked_again_this_run(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, replay = fetcher_for(
        {SEC_INDEX: Recorded(status=429), SEC_DATA: Recorded(), TIINGO: Recorded()},
        _with_key(settings),
    )
    with pytest.raises(RateRefused):
        fetcher.get(SEC_INDEX)
    with pytest.raises(RateRefused) as exc:
        fetcher.get(SEC_DATA)
    assert "not asked again" in str(exc.value)
    assert fetcher.get(TIINGO).status == 200  # the other sources carry on
    assert [seen.url for seen in replay.seen] == [SEC_INDEX, TIINGO]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_any_other_refusal_is_typed_and_not_retried(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], status: int
) -> None:
    fetcher, replay = fetcher_for(
        {SEC_INDEX: Recorded(status=status, body=b"no"), SEC_DATA: Recorded()}
    )
    with pytest.raises(Refused) as exc:
        fetcher.get(SEC_INDEX)
    assert not isinstance(exc.value, RateRefused)
    assert exc.value.status == status
    assert len(replay.seen) == 1
    # The source stays open: a missing document says nothing about the pace.
    assert fetcher.get(SEC_DATA).status == 200


def test_a_server_error_is_retried_with_a_growing_wait(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings, clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for(
        {TIINGO: [Recorded(status=503), Recorded(status=502), Recorded(body=b"[]")]},
        _with_key(settings),
    )
    with capture_logs() as logs:
        answer = fetcher.get(TIINGO)
    assert answer.body == b"[]"
    assert len(replay.seen) == 3
    assert clock.slept[:2] == [2.0, 8.0]  # four times longer each time
    # Each retry is logged, since a retry made good leaves no other trace.
    retried = [e for e in logs if e["event"] == "fetch_retried"]
    assert [(e["source"], e["attempt"], e["why"]) for e in retried] == [
        ("prices", 2, "HTTP 503"),
        ("prices", 3, "HTTP 502"),
    ]


def test_every_thousandth_request_to_a_source_is_logged(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    fetcher, _ = fetcher_for(
        {SEC_INDEX: Recorded(body=b"ok"), TIINGO: Recorded(body=b"[]")}, _with_key(settings)
    )
    with capture_logs() as logs:
        for _ in range(2000):
            fetcher.get(SEC_INDEX)
        fetcher.get(TIINGO)
    progress = [(e["source"], e["sent"]) for e in logs if e["event"] == "requests_sent"]
    assert progress == [("sec", 1000), ("sec", 2000)]


@pytest.mark.parametrize(
    "failure", [Recorded(fails="timeout"), Recorded(fails="network")], ids=["timeout", "network"]
)
def test_a_transport_failure_is_retried(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], failure: Recorded
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: [failure, Recorded(body=b"ok")]})
    assert fetcher.get(SEC_INDEX).body == b"ok"
    assert len(replay.seen) == 2


@pytest.mark.parametrize(
    ("answer", "last"),
    [(Recorded(status=500), "HTTP 500"), (Recorded(fails="timeout"), "ConnectTimeout")],
)
def test_retries_are_bounded(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], answer: Recorded, last: str
) -> None:
    fetcher, replay = fetcher_for({SEC_INDEX: answer})
    with pytest.raises(Unreachable) as exc:
        fetcher.get(SEC_INDEX)
    assert exc.value.attempts == 5
    assert last in str(exc.value)
    assert len(replay.seen) == 5


def test_a_redirect_loop_is_a_typed_failure(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    fetcher, _ = fetcher_for({SEC_INDEX: Recorded(status=302, headers={"Location": SEC_INDEX})})
    with pytest.raises(FetchError) as exc:
        fetcher.get(SEC_INDEX)
    assert "TooManyRedirects" in str(exc.value)


# --- what is never sent -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://www.sec.gov/Archives/edgar/daily-index/",  # plain HTTP
        "https://www.example.com/",  # no source owns it
        "https://notsec.gov/",  # a suffix, not a subdomain
        "https://[::1/",  # not a URL
        HOUSE,  # a source until congressional trades were retired (ADR 0019)
        SENATE,
    ],
)
def test_what_no_source_owns_is_never_sent(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], url: str
) -> None:
    fetcher, replay = fetcher_for({})
    with pytest.raises(NotAllowed):
        fetcher.get(url)
    assert replay.seen == []


@pytest.mark.parametrize("url", [HOUSE, SENATE], ids=["house", "senate"])
def test_an_old_file_switching_a_chamber_on_sends_nothing_to_it(
    tmp_path: Path, env_file: Path, clock: FakeClock, url: str
) -> None:
    # The example from before ADR 0019 switches the House on: the switch is dropped unread, and
    # the chamber's host is no source's any more.
    old = tmp_path / "settings.yaml"
    old.write_text(OLD_EXAMPLE.read_text("utf-8").replace("you@example.com", CONTACT), "utf-8")
    settings = build_settings(old, env_file)
    assert "sources.house" in settings.retired_keys
    replay = Replay({url: Recorded()})
    fetcher = Fetcher(settings, replay=replay, clock=clock, sleep=clock.sleep)
    with pytest.raises(NotAllowed, match="no source owns the host"):
        fetcher.get(url)
    assert replay.seen == []


def test_a_source_switched_off_is_never_sent_to(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    off = SourceSwitch(enabled=False, reason="the paid month is over")
    quiet = _with_key(settings)
    quiet = _with(quiet, sources=quiet.sources.model_copy(update={"prices": off}))
    fetcher, replay = fetcher_for({TIINGO: Recorded(), SEC_INDEX: Recorded()}, quiet)
    with pytest.raises(NotAllowed) as exc:
        fetcher.get(TIINGO)
    assert "the paid month is over" in str(exc.value)
    assert fetcher.get(SEC_INDEX).status == 200
    assert [seen.url for seen in replay.seen] == [SEC_INDEX]


# --- the answer ---------------------------------------------------------------------------------


def test_an_answer_carries_its_source_body_and_declared_encoding(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], settings: Settings
) -> None:
    body = "Börse".encode("latin-1")
    fetcher, _ = fetcher_for(
        {TIINGO: Recorded(body=body, headers={"Content-Type": "text/html; charset=latin-1"})},
        _with_key(settings),
    )
    answer = fetcher.get(TIINGO)
    assert isinstance(answer, Fetched)
    assert (answer.source, answer.status, answer.body) == ("prices", 200, body)
    assert answer.content_type == "text/html; charset=latin-1"
    assert answer.text() == "Börse"


def test_an_answer_without_a_charset_reads_as_utf8(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    fetcher, _ = fetcher_for({SEC_DATA: Recorded(body="naïve".encode())})
    assert fetcher.get(SEC_DATA).text() == "naïve"


def test_an_answer_declaring_an_unknown_charset_reads_as_utf8(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    odd = {"Content-Type": "text/html; charset=x-no-such-codec"}
    fetcher, _ = fetcher_for({SEC_INDEX: Recorded(body="naïve".encode(), headers=odd)})
    assert fetcher.get(SEC_INDEX).text() == "naïve"


def test_two_fetchers_sharing_a_replay_keep_their_own_clocks(settings: Settings) -> None:
    replay = Replay({SEC_INDEX: Recorded()})
    early, late = FakeClock(), FakeClock()
    late.now = 5000.0
    first = Fetcher(settings, replay=replay, clock=early, sleep=early.sleep)
    Fetcher(settings, replay=replay, clock=late, sleep=late.sleep)
    first.get(SEC_INDEX)
    assert replay.seen[0].at == early.now


def test_an_unrecorded_url_fails_the_test_rather_than_passing_for_the_network(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    fetcher, _ = fetcher_for({})
    with pytest.raises(LookupError):
        fetcher.get(SEC_INDEX)


def test_the_fetcher_closes_as_a_context_manager(
    settings: Settings, clock: FakeClock
) -> None:
    replay = Replay({SEC_INDEX: Recorded()})
    with Fetcher(settings, replay=replay, clock=clock, sleep=clock.sleep) as fetcher:
        fetcher.get(SEC_INDEX)
    with pytest.raises(RuntimeError):
        fetcher.get(SEC_INDEX)


# --- the boundary -------------------------------------------------------------------------------


def _imports_httpx(path: Path) -> bool:
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[0] == "httpx" for alias in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "httpx":
            return True
    return False


def test_httpx_is_imported_nowhere_but_the_fetch_package() -> None:
    importers = {
        str(path.relative_to(SRC)) for path in SRC.rglob("*.py") if _imports_httpx(path)
    }
    assert importers, "the scan found nothing: it would pass whatever the code did"
    assert all(name.startswith("fetch/") for name in importers), sorted(importers)


# ------------------------------------------------- a key in the query (Iter 6 t12, PRD AC-21)

AV = "https://api.tiingo.com/query?function=EARNINGS_CALENDAR&horizon=3month"
AV_SENT = AV + "&apikey=***"
AV_KEY = "AVKEY0123456789"


def _with_query_key(fetcher: Fetcher) -> Fetcher:
    # The source that takes its key in the query arrives with t13; the mechanism is the fetcher's,
    # so it is tried here on the price source's host, its header key swapped for one in the query.
    fetcher._policies = tuple(  # noqa: SLF001 -- the policy table is the unit under test
        dataclasses.replace(
            p, key=None, unusable=None, query_key=("apikey", SecretStr(AV_KEY))
        )
        if p.source == "prices"
        else p
        for p in fetcher._policies  # noqa: SLF001
    )
    return fetcher


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("https://x/q?function=A&apikey=SECRET&b=1", "https://x/q?function=A&apikey=***&b=1"),
        ("https://x/q?APIKEY=SECRET", "https://x/q?APIKEY=***"),
        ('GET https://x/q?apikey=SECRET "HTTP/1.1 200"', 'GET https://x/q?apikey=*** "HTTP/1.1 200"'),
        ("failed (https://x/q?apikey=SECRET)", "failed (https://x/q?apikey=***)"),
        ("[https://x/q?apikey=SECRET, more]", "[https://x/q?apikey=***, more]"),
        ("https://x/q?apikey=***)", "https://x/q?apikey=***)"),  # masking twice changes nothing
        ("https://x/q?notapikey=1&apikeys=2", "https://x/q?notapikey=1&apikeys=2"),
    ],
)
def test_redact_masks_every_secret_query_value(text: str, masked: str) -> None:
    assert redact(text) == masked


def test_the_fetcher_adds_the_key_and_the_source_never_sees_it(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({AV_SENT: Recorded(body=b"symbol,name\n")})
    answer = _with_query_key(fetcher).get(AV)
    assert [seen.url for seen in replay.seen] == [AV_SENT]
    assert [seen.sent_url for seen in replay.seen] == [AV + "&apikey=" + AV_KEY]  # the right key
    assert AV_KEY not in answer.url and answer.url == AV_SENT


def test_adding_the_key_leaves_the_rest_of_the_query_as_written(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    asked = "https://api.tiingo.com/query?symbols=A,B&t=10:00&s=a%20b&f=x/y"
    fetcher, replay = fetcher_for({asked + "&apikey=***": Recorded(body=b"x")})
    _with_query_key(fetcher).get(asked)
    assert replay.seen[0].sent_url == asked + "&apikey=" + AV_KEY


def test_a_key_already_in_the_url_in_any_case_is_replaced_not_doubled(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, replay = fetcher_for({AV_SENT: Recorded(body=b"x")})
    _with_query_key(fetcher).get(AV + "&APIKEY=old")
    assert replay.seen[0].sent_url == AV + "&apikey=" + AV_KEY


def test_the_key_stays_out_of_a_retry_line_and_a_failure(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
) -> None:
    fetcher, _ = fetcher_for({AV_SENT: Recorded(status=503)})
    with capture_logs() as logs, pytest.raises(Unreachable) as failed:
        _with_query_key(fetcher).get(AV + "&apikey=" + AV_KEY)  # a caller's mistake, masked too
    assert all(AV_KEY not in str(event) for event in logs)
    assert [e["url"] for e in logs if e["event"] == "fetch_retried"] == [AV_SENT] * 4
    assert AV_KEY not in str(failed.value) and AV_KEY not in failed.value.url


@pytest.mark.parametrize("query_key", [("token", AV_KEY), ("apikey", "")])
def test_a_key_is_added_only_under_a_masked_name_and_never_empty(
    query_key: tuple[str, str],
) -> None:
    from trading_agent.fetch import client

    name, value = query_key
    with pytest.raises(ValueError):
        client._Policy(  # noqa: SLF001
            "prices",
            ("tiingo.com",),
            client._Pacer(((1, 1.0),)),  # noqa: SLF001
            SourceSwitch(),
            query_key=(name, SecretStr(value)),
        )


# --------------------------------------------------- a download to a file (Candidates t03, sad §4)

BULK = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
BULK_MOVED = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/companyfacts.zip"
MIB = 1024 * 1024



@pytest.fixture
def downloads(tmp_path: Path) -> Path:
    # A directory of its own: the settings the fetcher is made from sit in tmp_path.
    folder = tmp_path / "downloads"
    folder.mkdir()
    return folder


def _chunks(*parts: bytes) -> Callable[[], Iterator[bytes]]:
    return lambda: iter(parts)


def test_a_download_is_written_whole_then_renamed_into_place(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    target = downloads / "companyfacts.zip"
    parts = (b"PK\x03\x04", b"x" * 5000, b"the end")

    def arriving() -> Iterator[bytes]:
        for part in parts:
            assert not target.exists()  # the file takes its place only once whole
            yield part

    fetcher, replay = fetcher_for({BULK: Recorded(chunks=arriving)})
    got = fetcher.download(BULK, target, max_bytes=10_000)
    assert got == Downloaded(source="sec", url=BULK, path=target, size=5011)
    assert target.read_bytes() == b"".join(parts)
    assert list(downloads.iterdir()) == [target]  # the part written beside it is gone
    assert len(replay.seen) == 1


def test_a_download_names_the_final_url_after_a_redirect(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    moved = Recorded(status=301, headers={"Location": BULK_MOVED})
    fetcher, _ = fetcher_for({BULK: moved, BULK_MOVED: Recorded(body=b"PK")})
    got = fetcher.download(BULK, downloads / "facts.zip", max_bytes=100)
    assert got.url == BULK_MOVED


def test_a_download_names_the_contact(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, replay = fetcher_for({BULK: Recorded(chunks=_chunks(b"PK", b"..."))})
    fetcher.download(BULK, downloads / "facts.zip", max_bytes=100)
    (seen,) = replay.seen
    assert seen.headers["user-agent"].startswith("trading-agent/")
    assert seen.headers["user-agent"].endswith(f" {CONTACT}")


def test_a_download_is_paced_with_the_sources_other_requests(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, replay = fetcher_for({BULK: Recorded(body=b"PK"), SEC_DATA: Recorded()})
    for n in range(4):
        fetcher.get(SEC_DATA)
        fetcher.download(BULK, downloads / f"facts-{n}.zip", max_bytes=100)
    assert _max_in_any_window([seen.at for seen in replay.seen], 1.0) == 5


def test_a_download_counts_as_one_request_however_many_chunks_it_has(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, _ = fetcher_for({BULK: Recorded(chunks=lambda: (b"x" * 100 for _ in range(500)))})
    calls: list[None] = []
    fetcher.on_send(lambda: calls.append(None))
    assert fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB).size == 50_000
    assert len(calls) == 1
    assert fetcher.sent()["sec"] == 1


def test_a_download_holds_no_more_than_a_chunk_in_memory(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    # 512 MiB through the fetcher: held whole, the peak would be at least that. Each chunk must be
    # on disk before the next is asked for, so what is held never grows with the body; and the
    # memory traced while it streams stays under one chunk, which is made before tracing starts.
    count, chunk = 512, b"\0" * MIB
    target = downloads / "companyfacts.zip"

    def arriving() -> Iterator[bytes]:
        for n in range(count):
            on_disk = sum(path.stat().st_size for path in downloads.iterdir())
            assert on_disk >= n * MIB - io.DEFAULT_BUFFER_SIZE
            yield chunk

    fetcher, _ = fetcher_for({BULK: Recorded(chunks=arriving)})
    tracemalloc.start()
    try:
        got = fetcher.download(BULK, target, max_bytes=count * MIB)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    try:
        assert got.size == target.stat().st_size == count * MIB
        assert peak < MIB, f"{peak:,} bytes held at the peak"
    finally:
        target.unlink()  # half a gigabyte is not left in pytest's kept temporary directories


def test_an_interrupted_download_leaves_no_file(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    cut = Recorded(chunks=_chunks(b"PK" * 100, b"y" * 100), fails="dropped")
    fetcher, replay = fetcher_for({BULK: cut})
    with pytest.raises(Unreachable) as exc:
        fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB)
    assert "RemoteProtocolError" in str(exc.value)
    assert len(replay.seen) == 5  # a dropped connection is tried again, as for get
    assert list(downloads.iterdir()) == []


def test_a_failed_download_leaves_the_file_already_there_as_it_was(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    target = downloads / "facts.zip"
    target.write_bytes(b"last month's")
    fetcher, _ = fetcher_for({BULK: Recorded(body=b"half of this month's", fails="dropped")})
    with pytest.raises(Unreachable):
        fetcher.download(BULK, target, max_bytes=MIB)
    assert list(downloads.iterdir()) == [target]
    assert target.read_bytes() == b"last month's"


def test_a_dropped_download_is_tried_again_from_its_first_byte(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path, clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for(
        {BULK: [Recorded(body=b"the first half", fails="dropped"), Recorded(body=b"the whole")]}
    )
    with capture_logs() as logs:
        got = fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB)
    assert got.path.read_bytes() == b"the whole"  # not appended to what the first attempt wrote
    assert len(replay.seen) == 2
    assert clock.slept == [2.0]
    assert [e["why"] for e in logs if e["event"] == "fetch_retried"] == ["RemoteProtocolError"]


def test_a_server_error_is_retried_and_the_download_then_succeeds(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path, clock: FakeClock
) -> None:
    fetcher, replay = fetcher_for(
        {BULK: [Recorded(status=503, body=b"busy"), Recorded(chunks=_chunks(b"PK", b"!"))]}
    )
    with capture_logs() as logs:
        got = fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB)
    assert got.path.read_bytes() == b"PK!"
    assert len(replay.seen) == 2
    assert clock.slept == [2.0]
    retried = [(e["source"], e["attempt"], e["why"]) for e in logs if e["event"] == "fetch_retried"]
    assert retried == [("sec", 2, "HTTP 503")]
    assert list(downloads.iterdir()) == [got.path]


def test_a_download_that_keeps_failing_is_unreachable_and_leaves_no_file(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, replay = fetcher_for({BULK: Recorded(status=500)})
    with pytest.raises(Unreachable) as exc:
        fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB)
    assert exc.value.attempts == 5 and "HTTP 500" in str(exc.value)
    assert len(replay.seen) == 5
    assert list(downloads.iterdir()) == []


def test_a_body_past_the_limit_is_refused_and_leaves_no_file(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    written: list[int] = []

    def arriving() -> Iterator[bytes]:
        for part in (b"a" * 60, b"b" * 60, b"c" * 60):
            written.extend(path.stat().st_size for path in downloads.iterdir())
            yield part

    fetcher, replay = fetcher_for({BULK: Recorded(chunks=arriving)})
    with pytest.raises(FetchError) as exc:
        fetcher.download(BULK, downloads / "facts.zip", max_bytes=100)
    assert not isinstance(exc.value, (Refused, Unreachable))
    assert "larger than the 100 bytes allowed" in str(exc.value)
    assert len(replay.seen) == 1  # the same size next time: not asked again
    assert max(written) <= 100  # stopped before the chunk that passed the limit was written
    assert list(downloads.iterdir()) == []


def test_a_body_of_exactly_the_limit_is_kept(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, _ = fetcher_for({BULK: Recorded(chunks=_chunks(b"a" * 60, b"b" * 40))})
    assert fetcher.download(BULK, downloads / "facts.zip", max_bytes=100).size == 100


@pytest.mark.parametrize(
    ("answer", "refusal"),
    [
        (Recorded(status=404, body=b"Not Found"), Refused),
        (Recorded(status=429), RateRefused),
        (
            Recorded(status=403, body=b"<h1>Request Rate Threshold Exceeded</h1>" + b" " * MIB),
            RateRefused,
        ),
    ],
    ids=["not-found", "rate", "sec-rate-page"],
)
def test_a_refused_download_raises_the_refusal_and_leaves_no_file(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]],
    downloads: Path,
    answer: Recorded,
    refusal: type[Refused],
) -> None:
    fetcher, replay = fetcher_for({BULK: answer})
    with pytest.raises(Refused) as exc:
        fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB)
    assert type(exc.value) is refusal
    assert exc.value.status == answer.status
    assert len(replay.seen) == 1
    assert list(downloads.iterdir()) == []


def test_after_a_download_refused_for_rate_the_source_is_not_asked_again(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, replay = fetcher_for({BULK: Recorded(status=429), SEC_DATA: Recorded()})
    with pytest.raises(RateRefused):
        fetcher.download(BULK, downloads / "facts.zip", max_bytes=MIB)
    with pytest.raises(RateRefused):
        fetcher.get(SEC_DATA)
    assert [seen.url for seen in replay.seen] == [BULK]


@pytest.mark.parametrize(
    "url", ["http://www.sec.gov/Archives/edgar/daily-index/", "https://www.example.com/x.zip"]
)
def test_a_download_no_source_owns_is_never_sent(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path, url: str
) -> None:
    fetcher, replay = fetcher_for({})
    with pytest.raises(NotAllowed):
        fetcher.download(url, downloads / "x.zip", max_bytes=MIB)
    assert replay.seen == []
    assert list(downloads.iterdir()) == []


def test_a_download_never_shows_the_key_in_the_query(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]], downloads: Path
) -> None:
    fetcher, replay = fetcher_for({AV_SENT: Recorded(chunks=_chunks(b"symbol,", b"name\n"))})
    got = _with_query_key(fetcher).download(AV, downloads / "calendar.csv", max_bytes=MIB)
    assert [seen.sent_url for seen in replay.seen] == [AV + "&apikey=" + AV_KEY]
    assert got.url == AV_SENT
    assert got.path.read_bytes() == b"symbol,name\n"


def test_a_generated_body_reads_whole_through_get_too(
    fetcher_for: Callable[..., tuple[Fetcher, Replay]]
) -> None:
    # The replay's generated body is a body like any other: get reads it whole.
    fetcher, _ = fetcher_for({SEC_DATA: Recorded(chunks=_chunks(b'{"cik":', b" 320193}"))})
    assert fetcher.get(SEC_DATA).body == b'{"cik": 320193}'
