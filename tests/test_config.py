"""Tests for config loading and validation."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from datetime import time
from pathlib import Path
from typing import get_args

import pytest
import yaml
from structlog.testing import capture_logs

from trading_agent import config
from trading_agent.config import ConfigError, build_settings, load_settings

EXAMPLE_YAML = config.PROJECT_ROOT / "config" / "settings.yaml.example"
EXAMPLE_CONTACT = "you@example.com"

_VALID_ENV = {"IBKR_ACCOUNT_ID": "DU1000001"}

_BASE_YAML = """
trailing:
  default_pct: {default_pct}
  per_ticker_overrides: {overrides}
cycle:
  timezone: "America/New_York"
  market_open: "09:30"
  market_close: "16:00"
  interval_minutes: 60
  weekdays_only: true
{sec}
sheets:
  positions_sheet_name: "Positions"
  ct_signals_sheet_name: "CT_Signals"
  log_sheet_name: "Log"
  calendar_sheet_name: "Calendar"
paths:
  state_db: "data/state.db"
  disclosures_db: "data/disclosures.db"
  logs_dir: "logs"
"""

_SEC = 'sec:\n  contact_email: "owner@example.org"\n'
# The example as it stood before congressional trades were retired, which the host's file was made
# from (fixtures/settings/README.md).
_EXAMPLE_BEFORE_RETIREMENT = (
    Path(__file__).parent / "fixtures" / "settings" / "example-before-adr-0019.yaml"
)
_RETIRED = (
    "congress", "sources.house", "sources.senate", "sheets.congress_tab_id", "paths.archive_dir"
)


def _yaml(*, default_pct: float = 8.0, overrides: str = "{}", sec: str = _SEC) -> str:
    return _BASE_YAML.format(default_pct=default_pct, overrides=overrides, sec=sec)


def _env(tmp_path: Path, text: str) -> Path:
    env = tmp_path / "secrets.env"
    env.write_text(text, encoding="utf-8")
    return env


def test_example_yaml_loads(valid_yaml: Path, env_file: Path) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.trailing.default_pct == 8.0
    assert settings.secrets.ibkr_account_id == "DU1000001"
    assert settings.paths.state_db.is_absolute()


def test_the_example_as_shipped_is_refused_until_its_contact_is_replaced(
    tmp_path: Path, env_file: Path
) -> None:
    # Copying the example without editing it would declare to the SEC an address nobody reads.
    unedited = tmp_path / "unedited.yaml"
    unedited.write_text(EXAMPLE_YAML.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        build_settings(unedited, env_file)
    assert "sec.contact_email is still the example's placeholder" in str(exc.value)
    assert EXAMPLE_CONTACT not in str(exc.value)


def test_example_yaml_sets_up_the_collection(valid_yaml: Path, env_file: Path) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.sec.max_requests_per_s == 5
    assert settings.sec.contact_email
    assert (
        settings.prices.plan,
        settings.prices.max_requests_per_hour,
        settings.prices.max_requests_per_day,
        settings.prices.max_symbols_per_month,
    ) == ("starter", 50, 1000, 500)
    switches = settings.sources
    for switch in (switches.sec, switches.broker, switches.prices):
        assert switch.enabled
    # The example holds none of the keys retired with congressional trades (ADR 0019).
    assert settings.retired_keys == ()
    assert set(config.SourcesConfig.model_fields) == {"sec", "broker", "prices", "earnings"}
    assert settings.paths.disclosures_db.is_absolute()
    assert settings.paths.disclosures_db != settings.paths.state_db
    assert settings.secrets.ibkr_collection_client_id != settings.secrets.ibkr_client_id
    assert settings.secrets.tiingo_api_key is None


EXAMPLE_ENV = config.PROJECT_ROOT / ".env.example"
EXAMPLE_ACCOUNT = "DU1234567"


def test_the_example_env_file_loads_once_its_account_is_replaced(
    valid_yaml: Path, tmp_path: Path
) -> None:
    # .env.example is the secrets contract, as settings.yaml.example is the settings one.
    edited = tmp_path / ".env"
    edited.write_text(
        EXAMPLE_ENV.read_text(encoding="utf-8").replace(EXAMPLE_ACCOUNT, "DU1000001"),
        encoding="utf-8",
    )
    settings = build_settings(valid_yaml, edited)
    assert settings.secrets.ibkr_collection_client_id == 43
    assert settings.secrets.selection_client_id == 44  # its own, as the collection's + 1 would be
    # `TIINGO_API_KEY=` with nothing after it means no key yet.
    assert settings.secrets.tiingo_api_key is None


def test_the_example_env_as_shipped_is_refused_until_its_account_is_replaced(
    valid_yaml: Path,
) -> None:
    # Iter 3 t11: an unedited copy connected, and only then was it refused as the wrong account,
    # with no variable named. The loader says which variable it is; the gateway is never asked.
    with pytest.raises(ConfigError) as exc:
        build_settings(valid_yaml, EXAMPLE_ENV)
    assert "IBKR_ACCOUNT_ID is still the example's placeholder" in str(exc.value)
    assert EXAMPLE_ACCOUNT not in str(exc.value)


def test_the_placeholder_is_read_from_the_example_not_written_in_code() -> None:
    # CLAUDE.md forbids account ids in code, a placeholder included.
    assert config._example_account() == EXAMPLE_ACCOUNT
    assert EXAMPLE_ACCOUNT not in Path(config.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize("content", [None, "LOG_LEVEL=INFO\n", "IBKR_ACCOUNT_ID=\n"])
def test_without_an_example_account_nothing_is_refused_on_that_ground(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    example = tmp_path / ".env.example"
    if content is not None:
        example.write_text(content, encoding="utf-8")
    monkeypatch.setattr(config, "_ENV_EXAMPLE", example)
    assert config._example_account() is None


def test_optional_sections_default_to_the_free_plan_and_every_source_on(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    settings = build_settings(write_yaml(_yaml()), env_file)
    assert settings.prices.plan == "starter"
    assert settings.prices.max_symbols_per_month == 500
    assert settings.sources.sec.enabled and settings.sources.broker.enabled
    assert settings.sources.prices.enabled


def test_a_settings_file_still_holding_capitol_trades_is_refused_by_name(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    path = write_yaml(
        _yaml() + 'capitol_trades:\n  base_url: "https://www.capitoltrades.com"\n'
    )
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert "'capitol_trades'" in str(exc.value)
    assert "delete it" in str(exc.value)
    # No pointer to the section it once moved to: that one is retired too (ADR 0019).
    assert "under 'congress'" not in str(exc.value)


# ------------------------------------------------- the keys retired with congressional trades


def test_the_example_from_before_the_retirement_still_loads_and_names_its_retired_keys(
    tmp_path: Path, env_file: Path
) -> None:
    # The host's file was made from this example and still holds every key retired on 2026-10-24
    # (ADR 0019): a deploy must not stop the cycle or the collection for want of an edit.
    old = tmp_path / "settings.yaml"
    old.write_text(
        _EXAMPLE_BEFORE_RETIREMENT.read_text(encoding="utf-8").replace(
            EXAMPLE_CONTACT, "owner@example.org"
        ),
        encoding="utf-8",
    )
    settings = build_settings(old, env_file)
    assert settings.retired_keys == _RETIRED
    assert not hasattr(settings, "congress")
    assert not hasattr(settings.sources, "house") and not hasattr(settings.sources, "senate")
    assert not hasattr(settings.sheets, "congress_tab_id")
    assert not hasattr(settings.paths, "archive_dir")
    # What else the sections hold is read as before.
    assert settings.sources.sec.enabled and settings.sources.prices.enabled
    assert settings.sheets.positions_tab_id is None
    assert settings.paths.disclosures_db.name == "disclosures.db"


def test_the_retired_keys_are_dropped_unread_whatever_they_hold(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # Values the old models refused — tiers out of order, a switch on with a misspelt key, a tab id
    # shared with another tab — stop nothing now: nothing reads them.
    text = _with_sheets("  positions_tab_id: 102\n  congress_tab_id: 102\n").replace(
        "paths:\n",
        "congress:\n  freshness_a_max_days: 30\n  freshness_b_max_days: yes\n"
        "sources:\n  house: {enabeld: true}\n  senate: {enabled: true}\n"
        "  prices: {enabled: false, reason: \"owner's pause\"}\n"
        "paths:\n  archive_dir: 7\n",
    )
    settings = build_settings(write_yaml(text), env_file)
    assert settings.retired_keys == _RETIRED
    assert settings.sheets.positions_tab_id == 102
    assert settings.sources.prices.reason == "owner's pause"


def test_retired_keys_cannot_be_set_from_the_file(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # Set by the loader alone: a file naming it is refused, as any unknown key is (the review of
    # PR #104).
    with pytest.raises(ConfigError, match="retired_keys"):
        build_settings(write_yaml(_yaml() + "retired_keys: [congress]\n"), env_file)
    settings = build_settings(write_yaml(_yaml() + "congress: {}\n"), env_file)
    # A copy keeps what the loader found.
    assert settings.model_copy().retired_keys == ("congress",)


@pytest.mark.parametrize(
    "text",
    [
        "congres:\n  freshness_a_max_days: 14\n",
        "sources:\n  hous: {enabled: true}\n",
        "sheets_:\n  congress_tab_id: 102\n",
    ],
    ids=["section", "switch", "sheets-section"],
)
def test_a_misspelt_retired_key_is_still_refused(
    write_yaml: Callable[[str], Path], env_file: Path, text: str
) -> None:
    # Only the retired names themselves are let through: a typo is still an unknown key.
    with pytest.raises(ConfigError):
        build_settings(write_yaml(_yaml() + text), env_file)


def test_a_misspelt_tab_id_beside_the_retired_one_is_still_refused(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    with pytest.raises(ConfigError, match="congres_tab_id"):
        build_settings(write_yaml(_with_sheets("  congres_tab_id: 102\n")), env_file)


def test_the_retired_keys_are_named_in_the_log_once_it_is_set_up(
    tmp_path: Path, env_file: Path
) -> None:
    old = tmp_path / "settings.yaml"
    old.write_text(
        _EXAMPLE_BEFORE_RETIREMENT.read_text(encoding="utf-8").replace(
            EXAMPLE_CONTACT, "owner@example.org"
        ),
        encoding="utf-8",
    )
    with capture_logs() as logs:
        settings = build_settings(old, env_file)
        assert logs == []  # loading logs nothing: the log is not set up yet
        config.log_retired_keys(settings)
    assert logs == [
        {"event": "settings_keys_retired", "log_level": "warning", "keys": list(_RETIRED),
         "adr": "0019"}
    ]


def test_a_file_without_retired_keys_logs_nothing(valid_yaml: Path, env_file: Path) -> None:
    with capture_logs() as logs:
        config.log_retired_keys(build_settings(valid_yaml, env_file))
    assert logs == []


def test_every_process_names_the_retired_keys_once_its_log_is_set_up() -> None:
    # Each entry point sets up its own log, so each must name the retired keys after it — a command
    # added later included (the review of PR #104).
    src = config.PROJECT_ROOT / "src" / "trading_agent"
    entry_points = []
    for path in sorted(src.rglob("*.py")):
        for fn in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(fn, ast.FunctionDef):
                continue
            calls = {
                n.func.id: n.lineno
                for n in ast.walk(fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            }
            if "setup_logging" in calls:
                entry_points.append(path.stem)
                assert calls.get("log_retired_keys", 0) > calls["setup_logging"], path.name
    assert {"main", "collect", "scorecard", "set_line", "repair", "backup"} <= set(entry_points)


@pytest.mark.parametrize("rate", ["10.5", "11", "100", "0", "-1", ".inf", ".nan", "yes", "true"])
def test_an_sec_rate_outside_the_fair_access_limit_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path, rate: str
) -> None:
    sec = _SEC + f"  max_requests_per_s: {rate}\n"
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml(sec=sec)), env_file)
    assert "sec.max_requests_per_s" in str(exc.value)


def test_the_sec_rate_may_be_the_limit_itself_or_slower(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    for rate in ("10", "0.5"):
        sec = _SEC + f"  max_requests_per_s: {rate}\n"
        assert build_settings(write_yaml(_yaml(sec=sec)), env_file).sec.max_requests_per_s == float(
            rate
        )


@pytest.mark.parametrize(
    "sec",
    [
        "",  # no sec section at all
        "sec:\n  max_requests_per_s: 5\n",  # a section without the address
    ],
    ids=["no-section", "no-address"],
)
def test_a_missing_contact_address_is_refused(
    write_yaml: Callable[[str], Path], tmp_path: Path, sec: str
) -> None:
    env = _env(tmp_path, "IBKR_ACCOUNT_ID=DU7654321\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml(sec=sec)), env)
    message = str(exc.value)
    assert {"sec", "sec.contact_email"} & {line.strip() for line in message.splitlines()}
    # A missing section is reported against the whole input, which carries the secrets.
    assert "DU7654321" not in message


@pytest.mark.parametrize(
    "address",
    ["", "   ", "owner", "owner@", "@example.org", "owner@localhost", "owner@@example.org",
     "own er@example.org", "owner@example..org", "owner@-example.org", "owner@example-.org",
     "owner@example.org.", "owner@example.o"],
)
def test_a_contact_that_is_not_an_address_is_refused_without_echoing_it(
    write_yaml: Callable[[str], Path], env_file: Path, address: str
) -> None:
    sec = f'sec:\n  contact_email: "{address}"\n'
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml(sec=sec)), env_file)
    assert "sec.contact_email" in str(exc.value)
    if address.strip():
        assert address not in str(exc.value)


def test_the_contact_address_is_kept_without_surrounding_spaces(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    sec = 'sec:\n  contact_email: "  owner@example.org "\n'
    assert build_settings(write_yaml(_yaml(sec=sec)), env_file).sec.contact_email == (
        "owner@example.org"
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_requests_per_hour", 51),
        ("max_requests_per_day", 1001),
        ("max_symbols_per_month", 501),
        ("max_symbols_per_month", 0),
        ("max_requests_per_hour", "yes"),  # YAML's true, which lax parsing reads as 1
        ("max_requests_per_day", 99.5),
    ],
)
def test_price_source_limits_beyond_the_free_plan_are_refused(
    write_yaml: Callable[[str], Path], env_file: Path, key: str, value: object
) -> None:
    path = write_yaml(_yaml() + f"prices:\n  {key}: {value}\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert f"prices.{key}" in str(exc.value)


def test_stricter_price_source_limits_load(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    path = write_yaml(_yaml() + "prices:\n  max_requests_per_hour: 20\n")
    assert build_settings(path, env_file).prices.max_requests_per_hour == 20


def test_the_paid_plan_brings_its_own_limits(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    prices = build_settings(write_yaml(_yaml() + "prices:\n  plan: power\n"), env_file).prices
    assert (
        prices.max_requests_per_hour,
        prices.max_requests_per_day,
        prices.max_symbols_per_month,
    ) == (10_000, 100_000, 110_328)


def test_a_limit_set_beside_the_paid_plan_is_kept_when_stricter(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # A file that still carries the free plan's lines keeps their pace: the plan raises only the
    # limits left out (t25).
    yaml_text = _yaml() + "prices:\n  plan: power\n  max_requests_per_hour: 50\n"
    prices = build_settings(write_yaml(yaml_text), env_file).prices
    assert (prices.max_requests_per_hour, prices.max_symbols_per_month) == (50, 110_328)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_requests_per_hour", 10_001),
        ("max_requests_per_day", 100_001),
        ("max_symbols_per_month", 110_329),
    ],
)
def test_limits_beyond_the_paid_plan_are_refused(
    write_yaml: Callable[[str], Path], env_file: Path, key: str, value: int
) -> None:
    path = write_yaml(_yaml() + f"prices:\n  plan: power\n  {key}: {value}\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert f"prices.{key}" in str(exc.value)
    assert "on the power plan" in str(exc.value)


def test_a_plan_written_in_place_of_the_section_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml() + "prices: power\n"), env_file)
    assert "prices" in str(exc.value)
    assert "valid dictionary" in str(exc.value)


@pytest.mark.parametrize("key", ["plans", "Plan", "max_request_per_hour"])
def test_a_misspelt_price_key_is_refused_not_dropped(
    write_yaml: Callable[[str], Path], env_file: Path, key: str
) -> None:
    # Dropped, `plans: power` would leave the free plan in force through a paid month (t25).
    path = write_yaml(_yaml() + f"prices:\n  {key}: power\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert f"prices.{key}" in str(exc.value)


def test_a_price_section_with_every_line_commented_out_is_the_free_plan(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    path = write_yaml(_yaml() + "prices:\n  # plan: power\n")
    prices = build_settings(path, env_file).prices
    assert (prices.plan, prices.max_requests_per_hour) == ("starter", 50)


def test_every_plan_the_settings_name_has_its_limits() -> None:
    plan = config.PricesConfig.model_fields["plan"].annotation
    assert set(get_args(plan)) == set(config._PRICE_PLANS)


@pytest.mark.parametrize("plan", ["business", "Power", "[power]", "1"])
def test_an_unknown_plan_is_refused_by_name(
    write_yaml: Callable[[str], Path], env_file: Path, plan: str
) -> None:
    path = write_yaml(_yaml() + f"prices:\n  plan: {plan}\n  max_requests_per_hour: 20\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert "prices.plan" in str(exc.value)
    # Only the plan's own error: a limit is not judged against a plan that was refused.
    assert "prices.max_requests_per_hour" not in str(exc.value)


@pytest.mark.parametrize("source", ["sec", "broker", "prices", "earnings"])
@pytest.mark.parametrize("reason", [None, '""', '"   "'], ids=["absent", "empty", "blank"])
def test_a_source_switched_off_without_a_reason_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path, source: str, reason: str | None
) -> None:
    switch = "{enabled: false}" if reason is None else f"{{enabled: false, reason: {reason}}}"
    path = write_yaml(_yaml() + f"sources:\n  {source}: {switch}\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert f"sources.{source}" in str(exc.value)
    assert "needs a reason" in str(exc.value)


def test_a_source_switched_off_with_a_reason_loads(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    path = write_yaml(
        _yaml() + 'sources:\n  prices: {enabled: false, reason: "the paid month is over"}\n'
    )
    sources = build_settings(path, env_file).sources
    assert not sources.prices.enabled
    assert sources.prices.reason == "the paid month is over"
    assert sources.sec.enabled


@pytest.mark.parametrize(
    "sources",
    [
        "sources:\n  prics: {enabled: false, reason: typo}\n",
        "sources:\n  prices: {enabeld: false, reason: typo}\n",
    ],
    ids=["source", "field"],
)
def test_a_misspelt_source_switch_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path, sources: str
) -> None:
    # Ignoring it would leave the source on while the file says off.
    with pytest.raises(ConfigError):
        build_settings(write_yaml(_yaml() + sources), env_file)


def test_a_misspelt_section_is_refused_with_a_pointer_to_the_example(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # `source:` for `sources:` would otherwise be dropped, and the free source read after all.
    path = write_yaml(
        _yaml() + 'source:\n  prices: {enabled: false, reason: "the paid month is over"}\n'
    )
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    message = str(exc.value)
    assert "source\n" in message
    assert "config/settings.yaml.example" in message


def test_a_missing_section_points_to_the_example(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml(sec="")), env_file)
    assert "config/settings.yaml.example" in str(exc.value)


def test_a_wrong_value_does_not_point_to_the_example(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml(default_pct=100.0)), env_file)
    assert "settings.yaml.example" not in str(exc.value)


def test_a_missing_secret_does_not_point_to_the_settings_example(
    write_yaml: Callable[[str], Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("IBKR_ACCOUNT_ID", raising=False)
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), _env(tmp_path, "LOG_LEVEL=INFO\n"))
    assert "settings.yaml.example" not in str(exc.value)


def test_the_two_databases_must_be_different_files(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # Each has its own migration chain and version (ADR 0013).
    text = _yaml().replace('disclosures_db: "data/disclosures.db"', 'disclosures_db: "data/state.db"')
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env_file)
    assert "paths.state_db and paths.disclosures_db must be different files" in str(exc.value)


def test_the_collection_client_id_must_differ_from_the_cycles(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    env = _env(
        tmp_path, "IBKR_ACCOUNT_ID=DU1000001\nIBKR_CLIENT_ID=7701\nIBKR_COLLECTION_CLIENT_ID=7701\n"
    )
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "ibkr_collection_client_id must differ" in str(exc.value)
    assert "7701" not in str(exc.value)


def test_the_selection_has_a_client_id_of_its_own_by_default(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    # Candidates t11: optional, the collection's + 1 when the secrets name none.
    env = _env(tmp_path, "IBKR_ACCOUNT_ID=DU1000001\nIBKR_COLLECTION_CLIENT_ID=7710\n")
    secrets = build_settings(write_yaml(_yaml()), env).secrets
    assert secrets.ibkr_selection_client_id is None
    assert secrets.selection_client_id == 7711
    env = _env(tmp_path, "IBKR_ACCOUNT_ID=DU1000001\nIBKR_SELECTION_CLIENT_ID=7790\n")
    assert build_settings(write_yaml(_yaml()), env).secrets.selection_client_id == 7790


@pytest.mark.parametrize(
    ("ids", "unset"),
    [
        ("IBKR_CLIENT_ID=7701\nIBKR_SELECTION_CLIENT_ID=7701\n", False),
        ("IBKR_COLLECTION_CLIENT_ID=7702\nIBKR_SELECTION_CLIENT_ID=7702\n", False),
        # Unset, it is the collection's + 1: here the cycle's, with no line in the file saying so.
        ("IBKR_CLIENT_ID=7704\nIBKR_COLLECTION_CLIENT_ID=7703\n", True),
    ],
    ids=["the-cycles", "the-collections", "the-default-is-the-cycles"],
)
def test_the_selection_client_id_must_differ_from_the_other_two(
    write_yaml: Callable[[str], Path], tmp_path: Path, ids: str, unset: bool
) -> None:
    env = _env(tmp_path, "IBKR_ACCOUNT_ID=DU1000001\n" + ids)
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    message = str(exc.value)
    assert "ibkr_selection_client_id" in message and "must differ" in message
    assert ("unset, so ibkr_collection_client_id + 1" in message) is unset
    for value in ("7701", "7702", "7703", "7704"):
        assert value not in message


@pytest.mark.parametrize("client_id", ["0", "-7703"])
def test_selection_client_id_zero_is_refused(
    write_yaml: Callable[[str], Path], tmp_path: Path, client_id: str
) -> None:
    env = _env(tmp_path, f"IBKR_ACCOUNT_ID=DU1000001\nIBKR_SELECTION_CLIENT_ID={client_id}\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "ibkr_selection_client_id" in str(exc.value)
    assert "-7703" not in str(exc.value)


@pytest.mark.parametrize("client_id", ["0", "-7703"])
def test_collection_client_id_zero_is_refused(
    write_yaml: Callable[[str], Path], tmp_path: Path, client_id: str
) -> None:
    env = _env(tmp_path, f"IBKR_ACCOUNT_ID=DU1000001\nIBKR_COLLECTION_CLIENT_ID={client_id}\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "ibkr_collection_client_id" in str(exc.value)
    assert "-7703" not in str(exc.value)


def test_the_price_source_key_loads_and_stays_hidden(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    env = _env(tmp_path, "IBKR_ACCOUNT_ID=DU1000001\nTIINGO_API_KEY=tk-0123456789abcdef\n")
    settings = build_settings(write_yaml(_yaml()), env)
    key = settings.secrets.tiingo_api_key
    assert key is not None
    assert key.get_secret_value() == "tk-0123456789abcdef"
    # Settings may be logged or printed whole; the key must not come with them.
    assert "tk-0123456789abcdef" not in repr(settings)
    assert "tk-0123456789abcdef" not in str(settings)


@pytest.mark.parametrize(
    ("env_extra", "yaml_text"),
    [
        # a secrets error elsewhere in the same file
        ("IBKR_CLIENT_ID=7705\nIBKR_COLLECTION_CLIENT_ID=7705\n", None),
        ("IBKR_COLLECTION_CLIENT_ID=-7705\n", None),
        # a settings error, with the secrets loaded fine
        ("IBKR_COLLECTION_CLIENT_ID=7705\n", "default_pct=100"),
    ],
    ids=["same-client-ids", "bad-collection-id", "settings-error"],
)
def test_the_key_and_the_collection_client_id_never_reach_an_error_message(
    write_yaml: Callable[[str], Path],
    tmp_path: Path,
    env_extra: str,
    yaml_text: str | None,
) -> None:
    env = _env(tmp_path, "IBKR_ACCOUNT_ID=DU1000001\nTIINGO_API_KEY=tk-0123456789abcdef\n" + env_extra)
    text = _yaml(default_pct=100.0) if yaml_text else _yaml()
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env)
    message = str(exc.value)
    assert "tk-0123456789abcdef" not in message
    assert "7705" not in message


def test_missing_file_raises_with_path(tmp_path: Path, env_file: Path) -> None:
    missing = tmp_path / "nope.yaml"
    with pytest.raises(ConfigError) as exc:
        build_settings(missing, env_file)
    assert str(missing) in str(exc.value)


def test_invalid_yaml_raises(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    bad = write_yaml("trailing: [unbalanced\n")
    with pytest.raises(ConfigError):
        build_settings(bad, env_file)


def test_default_pct_out_of_range(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    path = write_yaml(_yaml(default_pct=100.0))
    with pytest.raises(ConfigError):
        build_settings(path, env_file)


def test_a_settings_file_from_before_the_seed_list_was_retired_still_loads(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # Retired 2026-10-11: a local settings.yaml that still has the key keeps loading, unread.
    path = write_yaml(_yaml() + "seed_positions:\n  - symbol: RUNE\n    qty: 0.5\n")
    settings = build_settings(path, env_file)
    assert not hasattr(settings, "seed_positions")


def test_missing_account_id_raises(
    write_yaml: Callable[[str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("IBKR_ACCOUNT_ID", raising=False)
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("LOG_LEVEL=INFO\n", encoding="utf-8")
    path = write_yaml(_yaml())
    with pytest.raises(ConfigError):
        build_settings(path, empty_env)


def test_broker_timeouts_from_example(valid_yaml: Path, env_file: Path) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.broker.connect_timeout_s == 30
    assert settings.broker.read_timeout_s == 60


def test_broker_section_optional(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # A settings.yaml written before Iter 3 has no broker section and must still load.
    path = write_yaml(_yaml())
    settings = build_settings(path, env_file)
    assert settings.broker.connect_timeout_s == 30
    assert settings.broker.read_timeout_s == 60


@pytest.mark.parametrize("key", ["connect_timeout_s", "read_timeout_s"])
@pytest.mark.parametrize("value", ["0", "-5", ".inf", ".nan"])
def test_broker_timeout_must_be_positive_and_finite(
    write_yaml: Callable[[str], Path], env_file: Path, key: str, value: str
) -> None:
    path = write_yaml(_yaml() + f"broker:\n  {key}: {value}\n")
    with pytest.raises(ConfigError) as exc:
        build_settings(path, env_file)
    assert f"broker.{key}" in str(exc.value)


def test_load_settings_is_cached(
    valid_yaml: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "_SETTINGS_YAML", valid_yaml)
    for key, value in _VALID_ENV.items():
        monkeypatch.setenv(key, value)
    load_settings.cache_clear()
    first = load_settings()
    second = load_settings()
    assert first is second
    load_settings.cache_clear()


@pytest.mark.parametrize(
    "account", ["F1234567", "du1234567", "u1234567", "DUX", "DURX1", "DUr123", "U12x", "XDU1"]
)
def test_only_a_live_or_a_paper_account_is_accepted(
    write_yaml: Callable[[str], Path], tmp_path: Path, account: str
) -> None:
    env = tmp_path / "other.env"
    env.write_text(f"IBKR_ACCOUNT_ID={account}\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "the live account (U...) or the paper account (DU...)" in str(exc.value)
    # A secret is never echoed into the error, which reaches the console and the log.
    assert account not in str(exc.value)


@pytest.mark.parametrize("account", ["DU7654321", "DUR765432"])
def test_a_paper_account_is_read_on_the_paper_port(
    write_yaml: Callable[[str], Path], tmp_path: Path, account: str
) -> None:
    # The way back (ADR 0026): the paper account, its id with or without a letter after the DU.
    env = tmp_path / "paper.env"
    env.write_text(f"IBKR_ACCOUNT_ID={account}\n", encoding="utf-8")
    settings = build_settings(write_yaml(_yaml()), env)
    assert settings.secrets.ibkr_account_id == account
    assert settings.secrets.ibkr_gateway_port == 4002


def test_a_live_account_is_read_on_the_live_port(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    # ADR 0026: the live account through its own user, on the gateway's live port.
    env = tmp_path / "live.env"
    env.write_text("IBKR_ACCOUNT_ID=U7654321\nIBKR_GATEWAY_PORT=4001\n", encoding="utf-8")
    settings = build_settings(write_yaml(_yaml()), env)
    assert settings.secrets.ibkr_account_id == "U7654321"
    assert settings.secrets.ibkr_gateway_port == 4001


@pytest.mark.parametrize(
    ("account", "port", "own", "other"),
    [
        ("U7654321", None, 4001, "paper"),  # the live account left on the paper default
        ("U7654321", 4002, 4001, "paper"),
        ("DU7654321", 4001, 4002, "live"),  # the paper account on the live port
        ("DUR765432", 4001, 4002, "live"),
    ],
)
def test_an_account_on_the_other_accounts_port_is_refused(
    write_yaml: Callable[[str], Path],
    tmp_path: Path,
    account: str,
    port: int | None,
    own: int,
    other: str,
) -> None:
    # A switch done by half fails at settings-check, not at the first cycle (ADR 0026).
    env = tmp_path / "half.env"
    lines = f"IBKR_ACCOUNT_ID={account}\n" + ("" if port is None else f"IBKR_GATEWAY_PORT={port}\n")
    env.write_text(lines, encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert f"where the gateway serves the {other} account" in str(exc.value)
    assert f"IBKR_GATEWAY_PORT={own}" in str(exc.value)
    assert account not in str(exc.value)


def test_a_tunnel_on_another_port_is_the_connectors_to_check(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    # A live gateway forwarded to another local port loads; the connector checks the account served.
    env = tmp_path / "tunnel.env"
    env.write_text("IBKR_ACCOUNT_ID=U7654321\nIBKR_GATEWAY_PORT=14001\n", encoding="utf-8")
    assert build_settings(write_yaml(_yaml()), env).secrets.ibkr_gateway_port == 14001


@pytest.mark.parametrize("client_id", [0, -1])
def test_client_id_zero_is_refused(
    write_yaml: Callable[[str], Path], tmp_path: Path, client_id: int
) -> None:
    env = tmp_path / "zero.env"
    env.write_text(f"IBKR_ACCOUNT_ID=DU1000001\nIBKR_CLIENT_ID={client_id}\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "ibkr_client_id" in str(exc.value)


# ------------------------------------------------------------- Iter 6 t02: the dashboard's settings

TIMER = config.PROJECT_ROOT / "deploy" / "systemd" / "trading-cycle.timer"
_ON_CALENDAR = re.compile(
    r"OnCalendar=Mon\.\.Fri \*-\*-\* (\d\d)(?:\.\.(\d\d))?:(\d\d):00 America/New_York"
)


def test_a_file_written_before_iter6_still_loads(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # _BASE_YAML is shaped as the host's file is today: a `cycle` section, the sheet titles, an
    # empty per_ticker_overrides — and the keys retired with congressional trades, tested with the
    # old example above. A deploy must not stop the collection for want of an edit.
    settings = build_settings(write_yaml(_yaml()), env_file)
    assert not hasattr(settings, "cycle")
    assert settings.sheets.positions_tab_id is None
    assert settings.trailing.per_ticker_overrides == {}


def test_a_stocks_own_percent_left_in_the_settings_still_loads(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # Unused since Iter 6 (ADR 0016) — the cycle says so in its log (t09) — but never a reason for
    # the collection to stop.
    settings = build_settings(write_yaml(_yaml(overrides="{NUKO: 12.0}")), env_file)
    assert settings.trailing.per_ticker_overrides == {"NUKO": 12.0}


def test_the_timer_runs_the_cycle_at_the_times_the_code_shows_as_due() -> None:
    times: list[time] = []
    for line in TIMER.read_text(encoding="utf-8").splitlines():
        if line.startswith("OnCalendar="):
            match = _ON_CALENDAR.fullmatch(line)
            assert match, f"an OnCalendar line this test cannot read: {line}"
            first, last, minute = match.groups()
            times += [time(h, int(minute)) for h in range(int(first), int(last or first) + 1)]
    assert sorted(times) == list(config.CYCLE_TIMES_ET)
    assert len(config.CYCLE_TIMES_ET) == 8 and config.CYCLE_ZONE == "America/New_York"


def test_the_cycle_times_ascend() -> None:
    # Iter 7's day summary goes with the latest of them (notify/schedule.py); kept in order anyway.
    times = config.CYCLE_TIMES_ET
    assert all(a < b for a, b in zip(times, times[1:], strict=False))


def _with_sheets(body: str) -> str:
    return _yaml().replace('sheets:\n  positions_sheet_name: "Positions"\n', "sheets:\n" + body)


def test_tab_ids_load_zero_is_a_tab_and_the_old_titles_are_dropped(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    text = _with_sheets("  positions_tab_id: 0\n  mine_tab_id: 1234567\n")
    assert "log_sheet_name" in text  # the titles from before stay in the file, unread
    settings = build_settings(write_yaml(text), env_file)
    assert settings.sheets.positions_tab_id == 0
    assert settings.sheets.mine_tab_id == 1234567


@pytest.mark.parametrize(
    "body",
    [
        "  positions_tab_id: -1\n",
        "  positions_tab_id: 5\n  log_tab_id: 5\n",
        '  positions_tab_id: "5"\n',
        "  positons_tab_id: 5\n",  # misspelt: never read as "not set"
    ],
)
def test_tab_ids_that_cannot_be_tabs_are_refused(
    write_yaml: Callable[[str], Path], env_file: Path, body: str
) -> None:
    with pytest.raises(ConfigError):
        build_settings(write_yaml(_with_sheets(body)), env_file)


def _secrets(tmp_path: Path, key: str = "") -> Path:
    return _env(tmp_path, f"IBKR_ACCOUNT_ID=DU1000001\nALPHAVANTAGE_API_KEY={key}\n")


@pytest.mark.parametrize("named", ["", "sources:\n  earnings: {enabled: true}\n"])
def test_without_its_key_the_earnings_source_is_off_whatever_the_file_says(
    write_yaml: Callable[[str], Path], tmp_path: Path, named: str
) -> None:
    settings = build_settings(write_yaml(_yaml() + named), _secrets(tmp_path))
    assert not settings.sources.earnings.enabled
    assert settings.sources.earnings.reason == config.EARNINGS_NO_KEY_REASON


def test_with_its_key_the_earnings_source_is_on_unless_the_file_turns_it_off(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    secrets = _secrets(tmp_path, "AV-SECRET")
    on = build_settings(write_yaml(_yaml()), secrets)
    assert on.sources.earnings.enabled
    assert on.secrets.alphavantage_api_key is not None
    assert "AV-SECRET" not in repr(on)
    off = _yaml() + 'sources:\n  earnings: {enabled: false, reason: "not yet"}\n'
    settings = build_settings(write_yaml(off), secrets)
    assert not settings.sources.earnings.enabled and settings.sources.earnings.reason == "not yet"


def test_the_earnings_key_never_appears_in_an_error_about_the_secrets(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    # The refusal comes from the secrets themselves, which hold the key.
    env = _env(
        tmp_path,
        "IBKR_ACCOUNT_ID=DU1000001\nIBKR_CLIENT_ID=0\nALPHAVANTAGE_API_KEY=AV-SECRET-123\n",
    )
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "ibkr_client_id" in str(exc.value)
    assert "AV-SECRET-123" not in str(exc.value)


# ----------------------------------------------------------- Iter 5 t01: the candidates settings

# PRD §8 T1–T9, approved as drafted (owner, 2026-10-23) — the hour of T9 is the timer's since t11 —
# and the selection's cap on the free price source (t11).
APPROVED: dict[str, int | float] = {
    "min_revenue_usd": 100_000_000,
    "min_market_value_usd": 300_000_000,
    "min_traded_per_day_usd": 1_000_000,
    "traded_sessions": 20,
    "min_return_on_capital": 0.10,
    "tax_rate": 0.21,
    "max_margin_drop_points": 2.0,
    "max_net_debt_to_ebitda": 2.0,
    "min_fcf_positive_years": 4,
    "fcf_years": 5,
    "revenue_years": 5,
    "max_share_growth": 0.10,
    "rows": 20,
    "selection_weekday": 5,  # Saturday
    "max_free_symbols": 100,
    # candidates-additions, how a row reads (owner, 2026-11-17)
    "growing_min_cagr": 0.10,
    "dividend_jump_ratio": 1.5,
    "dividend_cut_ratio": 0.5,
    # the report conclusion, drop 2 (owner, 2026-11-17)
    "eps_unchanged_within": 0.02,
    "revenue_unchanged_within": 0.01,
    "margin_unchanged_within_points": 0.5,
    "report_news_days": 7,
    "report_retry_days": 5,
    "max_estimate_requests": 22,
}


def _with_candidates(body: str) -> str:
    return _yaml() + "candidates:\n" + body


def test_a_file_written_before_iter5_loads_with_the_approved_thresholds(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # _BASE_YAML has no candidates section and no candidates_db, as the host's file has today.
    settings = build_settings(write_yaml(_yaml()), env_file)
    assert settings.candidates.model_dump() == APPROVED
    assert settings.paths.candidates_db == config.PROJECT_ROOT / "data" / "candidates.db"


def test_the_example_sets_every_threshold_at_its_approved_value(
    valid_yaml: Path, env_file: Path
) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.candidates.model_dump() == APPROVED
    # Every key is in the example, so the owner sees each one he can change (review checklist).
    shipped = yaml.safe_load(EXAMPLE_YAML.read_text(encoding="utf-8"))
    assert set(shipped["candidates"]) == set(config.CandidatesConfig.model_fields)
    assert shipped["paths"]["candidates_db"] == "data/candidates.db"
    assert settings.paths.candidates_db == config.PROJECT_ROOT / "data" / "candidates.db"


def test_a_candidates_section_with_every_line_commented_out_is_the_defaults(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    settings = build_settings(write_yaml(_with_candidates("  # rows: 30\n")), env_file)
    assert settings.candidates.model_dump() == APPROVED


def test_a_threshold_can_be_changed_after_the_first_selections(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # PRD §8: they live in the settings so that they can change once the funnel is seen.
    body = "  rows: 30\n  min_fcf_positive_years: 3\n  min_return_on_capital: 0.08\n"
    candidates = build_settings(write_yaml(_with_candidates(body)), env_file).candidates
    assert (candidates.rows, candidates.min_fcf_positive_years, candidates.fcf_years) == (30, 3, 5)
    assert candidates.min_return_on_capital == 0.08
    assert candidates.tax_rate == 0.21  # the rest stay at their defaults


# (key, a value outside its bounds or of the wrong kind). Each key has at least one, as a test below
# holds.
REFUSED_THRESHOLDS: list[tuple[str, str]] = [
    ("min_revenue_usd", "-1"),
    ("min_revenue_usd", "1.0e+8"),  # a float: dollars are written whole
    ("min_revenue_usd", "1e8"),  # YAML reads it as text
    ("min_revenue_usd", "yes"),
    ("min_market_value_usd", "1_000_000_000_001"),
    ("min_traded_per_day_usd", "-1_000_000"),
    ("traded_sessions", "0"),
    ("traded_sessions", "61"),
    ("min_return_on_capital", "10"),  # a percent where a fraction belongs
    ("min_return_on_capital", "-0.1"),
    ("min_return_on_capital", ".nan"),
    ("tax_rate", "21"),
    ("tax_rate", "true"),
    ("max_margin_drop_points", "-1"),
    ("max_margin_drop_points", "101"),
    ("max_margin_drop_points", ".inf"),
    ("max_net_debt_to_ebitda", "-0.5"),
    ("max_net_debt_to_ebitda", "11"),
    ("min_fcf_positive_years", "0"),
    ("fcf_years", "11"),
    ("fcf_years", "4.5"),
    ("revenue_years", "0"),
    ("max_share_growth", "1.5"),
    ("rows", "0"),
    ("rows", "101"),
    ("rows", "20.5"),
    ("rows", '"20"'),
    ("selection_weekday", "7"),
    ("selection_weekday", "-1"),
    ("max_free_symbols", "-1"),
    ("max_free_symbols", "501"),  # more than the free plan's whole month
    ("max_free_symbols", "yes"),
    ("growing_min_cagr", "10"),  # a percent where a fraction belongs
    ("growing_min_cagr", "-0.1"),
    ("dividend_jump_ratio", "1"),  # no jump at all
    ("dividend_jump_ratio", "11"),
    ("dividend_jump_ratio", ".inf"),
    ("dividend_cut_ratio", "0"),
    ("dividend_cut_ratio", "1"),  # no cut at all
    ("dividend_cut_ratio", "yes"),
    ("eps_unchanged_within", "2"),  # a percent where a fraction belongs
    ("eps_unchanged_within", "-0.01"),
    ("revenue_unchanged_within", "1.5"),
    ("revenue_unchanged_within", ".nan"),
    ("margin_unchanged_within_points", "-0.5"),
    ("margin_unchanged_within_points", "101"),
    ("report_news_days", "-1"),
    ("report_news_days", "32"),
    ("report_news_days", "7.5"),
    ("report_retry_days", "0"),  # a pending fact would settle before it is ever tried again
    ("report_retry_days", "31"),
    ("max_estimate_requests", "-1"),
    ("max_estimate_requests", "25"),  # the calendar's one would go unasked
    ("max_estimate_requests", "yes"),
]


@pytest.mark.parametrize(("key", "value"), REFUSED_THRESHOLDS)
def test_a_threshold_outside_its_bounds_is_refused_by_name(
    write_yaml: Callable[[str], Path], env_file: Path, key: str, value: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_with_candidates(f"  {key}: {value}\n")), env_file)
    assert f"candidates.{key}" in str(exc.value)


def test_every_threshold_has_a_bound_that_is_tested() -> None:
    assert {key for key, _ in REFUSED_THRESHOLDS} == set(config.CandidatesConfig.model_fields)


@pytest.mark.parametrize(
    "body",
    [
        "  min_revenue_usd: 0\n  min_market_value_usd: 1_000_000_000_000\n",
        "  traded_sessions: 1\n  rows: 1\n",
        "  traded_sessions: 60\n  rows: 100\n",
        "  min_return_on_capital: 0\n  tax_rate: 1\n  max_share_growth: 0\n",
        "  min_return_on_capital: 1\n  tax_rate: 0\n  max_share_growth: 1\n",
        "  max_margin_drop_points: 0\n  max_net_debt_to_ebitda: 0\n",
        "  max_margin_drop_points: 100\n  max_net_debt_to_ebitda: 10\n",
        "  min_fcf_positive_years: 1\n  fcf_years: 1\n  revenue_years: 1\n",
        "  min_fcf_positive_years: 10\n  fcf_years: 10\n  revenue_years: 10\n",
        "  selection_weekday: 0\n  max_free_symbols: 0\n",
        "  selection_weekday: 6\n  max_free_symbols: 500\n",
        "  growing_min_cagr: 0\n  dividend_jump_ratio: 1.01\n  dividend_cut_ratio: 0.01\n",
        "  growing_min_cagr: 1\n  dividend_jump_ratio: 10\n  dividend_cut_ratio: 0.99\n",
        "  eps_unchanged_within: 0\n  revenue_unchanged_within: 0\n"
        "  margin_unchanged_within_points: 0\n  report_news_days: 0\n  report_retry_days: 1\n"
        "  max_estimate_requests: 0\n",
        "  eps_unchanged_within: 1\n  revenue_unchanged_within: 1\n"
        "  margin_unchanged_within_points: 100\n  report_news_days: 31\n  report_retry_days: 30\n"
        "  max_estimate_requests: 24\n",
    ],
)
def test_the_bounds_themselves_load(
    write_yaml: Callable[[str], Path], env_file: Path, body: str
) -> None:
    build_settings(write_yaml(_with_candidates(body)), env_file)


def test_more_years_with_free_cash_flow_than_years_counted_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    body = "  min_fcf_positive_years: 5\n  fcf_years: 4\n"
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_with_candidates(body)), env_file)
    assert "candidates.min_fcf_positive_years must be at most candidates.fcf_years" in str(exc.value)


@pytest.mark.parametrize("key", ["row", "Rows", "min_revenue", "max_debt_to_ebitda"])
def test_a_misspelt_threshold_is_refused_not_dropped(
    write_yaml: Callable[[str], Path], env_file: Path, key: str
) -> None:
    # Dropped, `row: 30` would leave 20 rows on the tab with nothing said.
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_with_candidates(f"  {key}: 30\n")), env_file)
    assert f"candidates.{key}" in str(exc.value)


def test_the_method_a_selection_records_is_t1_to_t8() -> None:
    method = config.CandidatesConfig().method()
    display = {
        "growing_min_cagr",
        "dividend_jump_ratio",
        "dividend_cut_ratio",
        "eps_unchanged_within",
        "revenue_unchanged_within",
        "margin_unchanged_within_points",
        "report_news_days",
    }
    limits = {"max_free_symbols", "report_retry_days", "max_estimate_requests"}
    left_out = {"selection_weekday"} | limits | display
    assert method == {k: v for k, v in APPROVED.items() if k not in left_out}
    assert config.CandidatesConfig.SCHEDULE == {"selection_weekday"}
    assert config.CandidatesConfig.LIMITS == limits
    # How a row reads chooses no company: a selection's method is the same with or without them.
    assert config.CandidatesConfig.DISPLAY == display


def test_the_hour_of_the_selection_is_the_timers_not_a_setting(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # t11: the timer starts the command every day at its hour, so an hour in the settings would be
    # one the command could never be started at. Never deployed, so no host file holds it.
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_with_candidates("  selection_hour_kyiv: 10\n")), env_file)
    assert "candidates.selection_hour_kyiv" in str(exc.value)


@pytest.mark.parametrize(
    ("other", "message"),
    [
        ("state", "paths.state_db and paths.candidates_db must be different files"),
        ("disclosures", "paths.disclosures_db and paths.candidates_db must be different files"),
    ],
)
def test_the_candidates_file_is_neither_of_the_others(
    write_yaml: Callable[[str], Path], env_file: Path, other: str, message: str
) -> None:
    # Its own chain of versions and its own writer, the selection (sad §4, as ADR 0013 reasons).
    line = f'{other}_db: "data/{other}.db"'
    text = _yaml().replace(line, f'{line}\n  candidates_db: "data/{other}.db"')
    assert "candidates_db" in text
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env_file)
    assert message in str(exc.value)


# ------------------------------------------------------ Iter 7 t02: notifications and the watcher

_COLLECT_TIMER = config.PROJECT_ROOT / "deploy" / "systemd" / "trading-collect.timer"
_TOKEN = "123456:TOKEN-SECRET"
_PING = "PING-KEY-SECRET"
_API = "API-KEY-SECRET"


def _notify_env(
    tmp_path: Path, *, token: str = "", chat: str = "", ping: str = "", api: str = ""
) -> Path:
    return _env(
        tmp_path,
        "IBKR_ACCOUNT_ID=DU1000001\n"
        f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_CHAT_ID={chat}\n"
        f"HEALTHCHECKS_PING_KEY={ping}\nHEALTHCHECKS_API_KEY={api}\n",
    )


def test_a_file_written_before_iter7_loads_with_the_notify_defaults(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # _BASE_YAML is the host's file today: no notify section, no notifications_db.
    settings = build_settings(write_yaml(_yaml()), env_file)
    notify = settings.notify
    assert notify.mark == "" and notify.budget_seconds == 15
    assert (notify.usual_minutes.cycle, notify.usual_minutes.collection) == (5, 120)
    assert notify.usual_minutes.of("selection") == 120
    assert (notify.grace_minutes.of("cycle"), notify.grace_minutes.of("collection")) == (75, 15)
    assert notify.checks.of("collection") == "trading-collect"
    assert settings.paths.notifications_db == config.PROJECT_ROOT / "data" / "notifications.db"


def _unit_limit_minutes(unit: str) -> int:
    """The unit's `TimeoutStartSec`, in minutes: `20h`, `2h`, `10min` are the forms the units use."""
    path = config.PROJECT_ROOT / "deploy" / "systemd" / unit
    lines = path.read_text(encoding="utf-8").splitlines()
    (value,) = [ln.removeprefix("TimeoutStartSec=") for ln in lines if ln.startswith("TimeoutStartSec=")]
    match = re.fullmatch(r"(\d+)(h|min)", value)
    assert match is not None, f"{unit}: TimeoutStartSec={value} is not a form this test reads"
    return int(match[1]) * (60 if match[2] == "h" else 1)


def test_the_daily_runs_usual_minutes_stay_within_their_units_time_limits() -> None:
    # Two hours spares an ordinary night (26 October's collection took 74 minutes against a usual
    # 60) and still tells a collection that never started the same morning; never past the time
    # systemd would stop the run (t14, after the review of PR #134).
    usual = config.NotifyConfig().usual_minutes
    assert usual.of("collection") == 120 <= _unit_limit_minutes("trading-collect.service") == 1200
    assert usual.of("selection") == 120 == _unit_limit_minutes("trading-select.service")
    # The cycle keeps its own usual 5 minutes: its next run is an hour away, not a day.
    assert usual.of("cycle") == 5 < _unit_limit_minutes("trading-cycle.service")


def test_the_two_later_files_go_beside_state_db_when_unnamed(
    write_yaml: Callable[[str], Path], env_file: Path, tmp_path: Path
) -> None:
    # The host's file names state_db absolutely, under /opt/trading-agent/data, and neither of the
    # two later files: they belong beside it, the one directory the units may write, never under
    # the code (t14, the review of PR #134).
    data = tmp_path / "srv" / "data"
    absolute = f'state_db: "{(data / "state.db").as_posix()}"'
    text = _yaml().replace('state_db: "data/state.db"', absolute)
    assert absolute in text and "candidates_db" not in text and "notifications_db" not in text
    paths = build_settings(write_yaml(text), env_file).paths
    assert paths.candidates_db == data / "candidates.db"
    assert paths.notifications_db == data / "notifications.db"
    # A file that names one keeps it where it says.
    elsewhere = tmp_path / "elsewhere" / "n.db"
    named = text.replace(
        'logs_dir: "logs"', f'notifications_db: "{elsewhere.as_posix()}"\n  logs_dir: "logs"'
    )
    assert build_settings(write_yaml(named), env_file).paths.notifications_db == elsewhere
    # Named empty is unnamed.
    empty = text.replace('logs_dir: "logs"', 'candidates_db:\n  logs_dir: "logs"')
    assert build_settings(write_yaml(empty), env_file).paths.candidates_db == data / "candidates.db"
    # With no state_db there is nothing to sit beside: the file is refused for the missing key.
    with pytest.raises(ConfigError, match="state_db"):
        build_settings(write_yaml(text.replace(absolute, "")), env_file)


def test_the_example_names_the_notify_section_and_the_file_as_the_defaults(
    valid_yaml: Path, env_file: Path
) -> None:
    shipped = yaml.safe_load(valid_yaml.read_text(encoding="utf-8"))
    settings = build_settings(valid_yaml, env_file)
    assert settings.notify == config.NotifyConfig()
    assert shipped["paths"]["notifications_db"] == "data/notifications.db"
    assert shipped["notify"]["checks"] == {
        "cycle": "trading-cycle",
        "collection": "trading-collect",
        "selection": "trading-select",
    }


def test_an_empty_notify_section_is_the_defaults(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    settings = build_settings(write_yaml(_yaml() + "notify:\n"), env_file)
    assert settings.notify == config.NotifyConfig()


def test_the_macs_settings_mark_its_messages_and_name_no_check(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    # One bot for the host and the Mac (PRD N6, amended): the Mac's messages carry its mark, and its
    # runs never report, whatever keys its secrets hold.
    mac = _yaml() + (
        'notify:\n  mark: "  DEV "\n'
        "  checks: {cycle: null, collection: null, selection: null}\n"
    )
    env = _notify_env(tmp_path, token=_TOKEN, chat="123456789", ping=_PING, api=_API)
    settings = build_settings(write_yaml(mac), env)
    assert settings.notify.mark == "DEV"
    assert settings.notifications.enabled
    assert not settings.reports.enabled
    assert settings.reports.reason == config.REPORTS_NO_CHECKS_REASON
    assert [settings.watcher_check(p) for p in get_args(config.NotifyProcess)] == [None] * 3


def test_naming_some_runs_keeps_the_defaults_for_the_rest(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # As `checks` does: `grace_minutes: {cycle: 90}` changes the cycle's grace only.
    body = "notify:\n  grace_minutes: {cycle: 90}\n  usual_minutes: {collection: 120}\n"
    notify = build_settings(write_yaml(_yaml() + body), env_file).notify
    assert notify.grace_minutes == config._PerProcessMinutes(cycle=90, collection=15, selection=15)
    assert notify.usual_minutes == config._PerProcessMinutes(cycle=5, collection=120, selection=120)
    empty = build_settings(write_yaml(_yaml() + "notify:\n  usual_minutes:\n"), env_file).notify
    assert empty.usual_minutes == config.NotifyConfig().usual_minutes


def test_the_marks_limit_is_counted_without_its_spaces(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    padded = '  mark: "  ' + "X" * 20 + '  "\n'
    settings = build_settings(write_yaml(_yaml() + "notify:\n" + padded), env_file)
    assert settings.notify.mark == "X" * 20


@pytest.mark.parametrize(
    ("body", "named"),
    [
        ("  usual_minutes: {cycle: 0, collection: 60, selection: 30}\n", "cycle"),
        ("  grace_minutes: {cycle: 75, collection: 1441, selection: 15}\n", "collection"),
        ("  usual_minutes: {cycle: 5, collect: 9}\n", "collect"),
        ("  grace_minutes: {cycle: '75'}\n", "cycle"),
        ("  budget_seconds: 16\n", "budget_seconds"),
        ("  budget_seconds: 0\n", "budget_seconds"),
        ("  mark: " + "X" * 21 + "\n", "at most 20"),
        ('  mark: "DEV\\nprod"\n', "one line"),
        ('  mark: "DEV\\rprod"\n', "one line"),
        ('  mark: "DEV\\vprod"\n', "one line"),
        ('  mark: "DEV\\fprod"\n', "one line"),
        ('  mark: "DEV\\Nprod"\n', "one line"),
        ('  mark: "DEV\\Lprod"\n', "one line"),
        ("  checks: {cycle: Trading Cycle}\n", "notify.checks.cycle"),
        ("  check: {cycle: trading-cycle}\n", "check"),
    ],
)
def test_a_notify_value_that_cannot_be_right_is_refused_by_name(
    write_yaml: Callable[[str], Path], env_file: Path, body: str, named: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml() + "notify:\n" + body), env_file)
    assert named in str(exc.value)


@pytest.mark.parametrize(
    ("token", "chat", "reason"),
    [
        ("", "123456789", config.NOTIFY_NO_TOKEN_REASON),
        ("   ", "123456789", config.NOTIFY_NO_TOKEN_REASON),
        (_TOKEN, "", config.NOTIFY_NO_CHAT_REASON),
        ("", "", config.NOTIFY_NO_TOKEN_REASON),
    ],
)
def test_without_the_token_or_the_chat_notifications_are_off_and_say_why(
    write_yaml: Callable[[str], Path], tmp_path: Path, token: str, chat: str, reason: str
) -> None:
    # AC-19: the runs go on, and the Log tab says why nothing is sent.
    env = _notify_env(tmp_path, token=token, chat=chat, ping=_PING, api=_API)
    settings = build_settings(write_yaml(_yaml()), env)
    assert not settings.notifications.enabled
    assert settings.notifications.reason == reason
    # Nothing reported either: a run that cannot tell the user has not told them (sad §8).
    assert not settings.reports.enabled
    assert settings.reports.reason == config.REPORTS_NO_NOTIFICATIONS_REASON
    assert settings.watcher_check("cycle") is None


@pytest.mark.parametrize(
    ("ping", "api", "reason"),
    [
        ("", _API, config.REPORTS_NO_PING_KEY_REASON),
        (_PING, "", config.REPORTS_NO_API_KEY_REASON),
    ],
)
def test_without_the_watchers_keys_messages_go_and_reports_do_not(
    write_yaml: Callable[[str], Path], tmp_path: Path, ping: str, api: str, reason: str
) -> None:
    env = _notify_env(tmp_path, token=_TOKEN, chat="123456789", ping=ping, api=api)
    settings = build_settings(write_yaml(_yaml()), env)
    assert settings.notifications.enabled
    assert not settings.reports.enabled and settings.reports.reason == reason
    assert settings.watcher_check("selection") is None


def test_with_every_secret_each_process_reports_to_its_own_check(
    write_yaml: Callable[[str], Path], tmp_path: Path
) -> None:
    env = _notify_env(tmp_path, token=_TOKEN, chat="-1001234567890", ping=_PING, api=_API)
    one_off = _yaml() + "notify:\n  checks: {selection: null}\n"
    settings = build_settings(write_yaml(one_off), env)
    assert settings.notifications.enabled and settings.reports.enabled
    assert settings.watcher_check("cycle") == "trading-cycle"
    assert settings.watcher_check("collection") == "trading-collect"
    assert settings.watcher_check("selection") is None
    secrets = settings.secrets
    assert secrets.telegram_bot_token is not None and secrets.telegram_chat_id is not None
    assert secrets.telegram_bot_token.get_secret_value() == _TOKEN
    assert secrets.telegram_chat_id.get_secret_value() == "-1001234567890"
    # AC-16: none of the four in the settings' text.
    shown = repr(settings) + str(settings)
    for secret in (_TOKEN, "-1001234567890", _PING, _API):
        assert secret not in shown


@pytest.mark.parametrize(
    "chat",
    [
        "123456789",
        "-1001234567890",
        "@trading_alerts",
        " 42 ",
        str(2**52),
        str(-(2**52)),
        "@Abcde",
    ],
)
def test_a_chat_is_a_number_or_a_channels_name(
    write_yaml: Callable[[str], Path], tmp_path: Path, chat: str
) -> None:
    env = _notify_env(tmp_path, token=_TOKEN, chat=chat)
    settings = build_settings(write_yaml(_yaml()), env)
    assert settings.secrets.telegram_chat_id is not None
    assert settings.secrets.telegram_chat_id.get_secret_value() == chat.strip()


@pytest.mark.parametrize(
    "chat",
    [
        "my chat",
        "12ab",
        "@abc",
        "https://t.me/someone",
        "0",
        "-0",
        "000",
        str(2**52 + 1),
        str(-(2**52) - 1),
        "9" * 20,
        "@1channel",
        "@_channel",
        "@" + "a" * 33,
    ],
)
def test_a_chat_that_cannot_be_one_is_refused_without_echoing_it(
    write_yaml: Callable[[str], Path], tmp_path: Path, chat: str
) -> None:
    env = _notify_env(tmp_path, token=_TOKEN, chat=chat)
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml()), env)
    assert "telegram_chat_id" in str(exc.value)
    assert chat not in str(exc.value) and _TOKEN not in str(exc.value)


@pytest.mark.parametrize("other", ["state", "disclosures"])
def test_the_notifications_file_is_none_of_the_others(
    write_yaml: Callable[[str], Path], env_file: Path, other: str
) -> None:
    # Its own chain of versions, written by three processes (ADR 0022).
    line = f'{other}_db: "data/{other}.db"'
    text = _yaml().replace(line, f'{line}\n  notifications_db: "data/{other}.db"')
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env_file)
    assert f"paths.{other}_db and paths.notifications_db must be different files" in str(exc.value)


def test_the_notifications_file_is_not_the_candidates_file(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    text = _yaml().replace(
        'logs_dir: "logs"', 'notifications_db: "data/candidates.db"\n  logs_dir: "logs"'
    )
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env_file)
    assert "paths.candidates_db and paths.notifications_db must be different files" in str(
        exc.value
    )


@pytest.mark.parametrize("step", ["./", "../data/"])
def test_one_store_written_two_ways_is_still_one_store(
    write_yaml: Callable[[str], Path], env_file: Path, step: str
) -> None:
    # An absolute path beside the relative one the file gives: `./` pathlib folds by itself, `../`
    # only resolving does.
    same = f"{config.PROJECT_ROOT.as_posix()}/data/{step}state.db"
    text = _yaml().replace('logs_dir: "logs"', f'notifications_db: "{same}"\n  logs_dir: "logs"')
    assert f"/data/{step}state.db" in text
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env_file)
    assert "paths.state_db and paths.notifications_db must be different files" in str(exc.value)


def test_a_link_to_a_store_is_that_store(
    write_yaml: Callable[[str], Path], env_file: Path, tmp_path: Path
) -> None:
    real = tmp_path / "state.db"
    real.write_bytes(b"")
    link = tmp_path / "notifications.db"
    link.symlink_to(real)
    text = _yaml().replace('state_db: "data/state.db"', f'state_db: "{real.as_posix()}"')
    text = text.replace(
        'logs_dir: "logs"', f'notifications_db: "{link.as_posix()}"\n  logs_dir: "logs"'
    )
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(text), env_file)
    assert "paths.state_db and paths.notifications_db must be different files" in str(exc.value)


def test_the_timer_runs_the_collection_at_the_hour_the_code_shows_as_due() -> None:
    lines = [
        line.removeprefix("OnCalendar=")
        for line in _COLLECT_TIMER.read_text(encoding="utf-8").splitlines()
        if line.startswith("OnCalendar=")
    ]
    at = config.COLLECTION_TIME
    assert lines == [f"*-*-* {at.hour:02d}:{at.minute:02d}:00 {config.COLLECTION_ZONE}"]


# ----------------------------------------------------------- the post-sale watch t01: its settings
SOLD_DEFAULTS = {
    "profit_floor_pct": 4.0,
    "typo_pct": 20.0,
    "split_tolerance_pct": 10.0,
    "max_watches": 20,
    "pricing_budget_s": 60.0,
}


def test_a_file_without_a_sold_section_loads_the_defaults(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # The host's file has no `sold:` section and no `sold_tab_id`: both default, the tab passed over.
    settings = build_settings(write_yaml(_yaml()), env_file)
    assert settings.sold.model_dump() == SOLD_DEFAULTS
    assert settings.sheets.sold_tab_id is None


def test_the_example_sets_every_sold_limit_at_its_default(
    valid_yaml: Path, env_file: Path
) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.sold.model_dump() == SOLD_DEFAULTS
    shipped = yaml.safe_load(EXAMPLE_YAML.read_text(encoding="utf-8"))
    assert set(shipped["sold"]) == set(config.SoldConfig.model_fields)
    assert "sold_tab_id" in shipped["sheets"]


def test_a_sold_section_with_every_line_commented_out_is_the_defaults(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    settings = build_settings(write_yaml(_yaml() + "sold:\n  # max_watches: 5\n"), env_file)
    assert settings.sold.model_dump() == SOLD_DEFAULTS


def test_the_sold_tab_id_loads(write_yaml: Callable[[str], Path], env_file: Path) -> None:
    settings = build_settings(write_yaml(_with_sheets("  sold_tab_id: 108\n")), env_file)
    assert settings.sheets.sold_tab_id == 108


@pytest.mark.parametrize(
    "line",
    [
        "profit_floor_pct: 0",
        "profit_floor_pct: 51",
        "typo_pct: 0",
        "split_tolerance_pct: 60",
        "max_watches: 0",
        "max_watches: 51",
        "pricing_budget_s: 0",
        "max_wacthes: 5",  # misspelt: refused, never left at its default unnoticed
    ],
)
def test_a_sold_limit_out_of_bounds_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path, line: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml() + f"sold:\n  {line}\n"), env_file)
    assert "sold." in str(exc.value)


# ---------------------------------------------------------------- portfolio progress (ADR 0027)
PROGRESS_DEFAULTS = {
    "verdict_sessions": 20,
    "stop_sale_within_pct": 1.0,
    "benchmark_symbol": "SPY",
    "benchmark_exchange": "ARCA",
    "benchmark_instrument_id": None,  # SPY's own, 756733, used when left out (market-or-stock t04)
}


def test_a_file_without_a_progress_section_loads_the_defaults(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # The host's file has neither: the owner's values of 2026-12-05, and the tab passed over.
    settings = build_settings(write_yaml(_yaml()), env_file)
    assert settings.progress.model_dump() == PROGRESS_DEFAULTS
    assert settings.sheets.progress_tab_id is None


def test_the_example_sets_every_progress_setting_at_its_default(
    valid_yaml: Path, env_file: Path
) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.progress.model_dump() == PROGRESS_DEFAULTS
    shipped = yaml.safe_load(EXAMPLE_YAML.read_text(encoding="utf-8"))
    assert set(shipped["progress"]) == set(config.ProgressConfig.model_fields)
    assert "progress_tab_id" in shipped["sheets"]


def test_the_progress_tab_id_loads_and_shares_no_id(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    settings = build_settings(write_yaml(_with_sheets("  progress_tab_id: 111\n")), env_file)
    assert settings.sheets.progress_tab_id == 111
    with pytest.raises(ConfigError, match="share an id"):
        build_settings(
            write_yaml(_with_sheets("  progress_tab_id: 111\n  sold_tab_id: 111\n")), env_file
        )


@pytest.mark.parametrize(
    "line",
    [
        "verdict_sessions: 0",
        "verdict_sessions: 251",
        "verdict_sessions: 20.5",
        "stop_sale_within_pct: -1",
        "stop_sale_within_pct: 11",
        "benchmark_symbol: spy",
        "benchmark_symbol: ''",
        "benchmark_exchange: A",
        "verdict_sesions: 20",  # misspelt: refused, never left at its default unnoticed
    ],
)
def test_a_progress_setting_out_of_bounds_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path, line: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml() + f"progress:\n  {line}\n"), env_file)
    assert "progress." in str(exc.value)


# ---------------------------------------------------------------- market reading (market-or-stock)
MARKET_DEFAULTS = {"fall_pct": 1.0, "times": 3.0}


def test_a_file_without_a_market_section_loads_the_owners_rule(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # The host's file has none: the owner's rule of 2026-12-13, "1% and 3x".
    settings = build_settings(write_yaml(_yaml()), env_file)
    assert settings.market.model_dump() == MARKET_DEFAULTS


def test_the_example_sets_every_market_setting_at_its_default(
    valid_yaml: Path, env_file: Path
) -> None:
    settings = build_settings(valid_yaml, env_file)
    assert settings.market.model_dump() == MARKET_DEFAULTS
    shipped = yaml.safe_load(EXAMPLE_YAML.read_text(encoding="utf-8"))
    assert set(shipped["market"]) == set(config.MarketConfig.model_fields)


@pytest.mark.parametrize(
    "line",
    [
        "fall_pct: 0",
        "fall_pct: 11",
        "fall_pct: 1.05",  # finer than the line prints: a rule the user cannot check by eye
        "times: 0.5",
        "times: 21",
        "times: 2.95",
        "fall: 1.0",  # misspelt: refused, never left at its default unnoticed
    ],
)
def test_a_market_setting_out_of_bounds_is_refused(
    write_yaml: Callable[[str], Path], env_file: Path, line: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        build_settings(write_yaml(_yaml() + f"market:\n  {line}\n"), env_file)
    assert "market." in str(exc.value)


def test_the_funds_broker_id_is_spys_unless_another_fund_names_its_own(
    write_yaml: Callable[[str], Path], env_file: Path
) -> None:
    # market-or-stock t04: the fund's quote is asked by its broker id every cycle.
    assert build_settings(write_yaml(_yaml()), env_file).progress.benchmark_id == 756733
    other = _yaml() + "progress:\n  benchmark_symbol: QQQ\n  benchmark_exchange: NASDAQ\n"
    with pytest.raises(ConfigError, match="benchmark_instrument_id"):
        build_settings(write_yaml(other), env_file)
    named = build_settings(write_yaml(other + "  benchmark_instrument_id: 320227571\n"), env_file)
    assert named.progress.benchmark_id == 320227571
    # SPY with another fund's id: the label and the numbers would name two funds (review of #213).
    mixed = _yaml() + "progress:\n  benchmark_instrument_id: 320227571\n"
    with pytest.raises(ConfigError, match="SPY's broker id is 756733"):
        build_settings(write_yaml(mixed), env_file)
