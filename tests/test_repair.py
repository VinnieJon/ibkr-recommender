"""Tests for the repair command (contracts/repair-command.md, ADR 0007)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from trading_agent import repair
from trading_agent.config import PathsConfig, Settings, build_settings
from trading_agent.repair import EXIT_DONE, EXIT_REFUSED, EXIT_USAGE, run
from trading_agent.state.migrations import apply_migrations
from trading_agent.state.store import RepairRefused, StateStore

ACCT = "DU1000001"


@pytest.fixture
def settings(valid_yaml: Path, env_file: Path, tmp_path: Path) -> Settings:
    base = build_settings(valid_yaml, env_file)
    paths = PathsConfig(
        state_db=tmp_path / "state.db",
        disclosures_db=tmp_path / "disclosures.db",
        logs_dir=tmp_path / "logs",
    )
    return base.model_copy(update={"paths": paths})


@pytest.fixture
def held_at_950(settings: Settings) -> Settings:
    # WEBO held, with a peak and a last accepted price both at a glitched 950.
    apply_migrations(settings.paths.state_db)
    with StateStore(settings.paths.state_db) as s:
        s.offer_price(ACCT, "WEBO", 950.0, previous_price=None)
    return settings


def _answer(text: str) -> Callable[[str], str]:
    return lambda _prompt: text


def _peak(settings: Settings) -> tuple[float, str, float]:
    with StateStore(settings.paths.state_db) as s:
        row = s.conn.execute(
            "SELECT hwm_price, hwm_origin, last_accepted_price FROM hwm "
            "WHERE account_id = ? AND symbol = 'WEBO'",
            (ACCT,),
        ).fetchone()
    return float(row[0]), str(row[1]), float(row[2])


def _repairs(settings: Settings) -> list[tuple[object, ...]]:
    with StateStore(settings.paths.state_db) as s:
        rows = s.conn.execute(
            "SELECT symbol, old_price, new_price, repaired_by FROM hwm_repairs"
        ).fetchall()
    return [tuple(r) for r in rows]


def test_a_confirmed_repair_lowers_the_peak_and_is_recorded(held_at_950: Settings) -> None:
    with capture_logs() as logs:
        code = run(["webo", "100.5"], settings=held_at_950, ask=_answer("yes"), user="owner")
    assert code == EXIT_DONE
    # The peak, its origin, and the last accepted price that would otherwise go on judging.
    assert _peak(held_at_950) == (100.5, "REPAIRED", 100.5)
    assert _repairs(held_at_950) == [("WEBO", 950.0, 100.5, "owner")]
    repaired = [e for e in logs if e["event"] == "hwm_repaired"]
    assert len(repaired) == 1 and repaired[0]["log_level"] == "critical"
    assert ACCT not in repr(logs)


def test_the_operator_sees_both_values_before_anything_changes(held_at_950: Settings) -> None:
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        assert _peak(held_at_950)[0] == 950.0  # nothing written yet
        return "yes"

    run(["WEBO", "100.5"], settings=held_at_950, ask=ask, user="owner")
    assert len(asked) == 1 and "950.0" in asked[0] and "100.5" in asked[0]


@pytest.mark.parametrize("answer", ["", "no", "y", "YES please"])
def test_declining_exits_0_and_changes_nothing(held_at_950: Settings, answer: str) -> None:
    with capture_logs() as logs:
        code = run(["WEBO", "100.5"], settings=held_at_950, ask=_answer(answer), user="owner")
    assert code == EXIT_DONE
    assert _peak(held_at_950) == (950.0, "OBSERVED", 950.0)
    assert _repairs(held_at_950) == []
    assert [e["event"] for e in logs] == ["repair_declined"]


@pytest.mark.parametrize(
    ("price", "reason"),
    [("0", "not_positive"), ("-5", "not_positive"), ("950", "not_below_peak"), ("990", "not_below_peak")],
)
def test_a_value_that_would_not_lower_the_peak_is_refused(
    held_at_950: Settings, price: str, reason: str
) -> None:
    def never(_prompt: str) -> str:
        raise AssertionError("refused before the question")

    with capture_logs() as logs:
        code = run(["WEBO", price], settings=held_at_950, ask=never, user="owner")
    assert code == EXIT_REFUSED
    assert _peak(held_at_950)[0] == 950.0
    assert [(e["event"], e["reason"]) for e in logs] == [("repair_refused", reason)]


def test_a_symbol_not_held_is_refused(held_at_950: Settings) -> None:
    with capture_logs() as logs:
        assert run(["RUNE", "10"], settings=held_at_950, ask=_answer("yes"), user="v") == EXIT_REFUSED
    assert [(e["event"], e["reason"]) for e in logs] == [("repair_refused", "not_held")]


def test_a_position_closed_at_the_last_reading_is_not_held(held_at_950: Settings) -> None:
    with StateStore(held_at_950.paths.state_db) as s:
        s.reconcile_holdings(ACCT, set())
    assert run(["WEBO", "100"], settings=held_at_950, ask=_answer("yes"), user="v") == EXIT_REFUSED
    assert _peak(held_at_950)[0] == 950.0


def test_a_peak_that_changed_while_the_operator_was_deciding_is_not_overwritten(
    held_at_950: Settings,
) -> None:
    def ask(_prompt: str) -> str:
        # A cycle runs between the question and the answer and raises the peak.
        with StateStore(held_at_950.paths.state_db) as s:
            s.offer_price(ACCT, "WEBO", 1000.0, previous_price=None)
        return "yes"

    with capture_logs() as logs:
        code = run(["WEBO", "100"], settings=held_at_950, ask=ask, user="owner")
    assert code == EXIT_REFUSED
    assert _peak(held_at_950)[0] == 1000.0
    assert _repairs(held_at_950) == []
    assert [(e["event"], e.get("reason")) for e in logs if e["event"] != "hwm_updated"] == [
        ("repair_refused", "peak_changed")
    ]


@pytest.mark.parametrize(
    "argv", [[], ["WEBO"], ["WEBO", "abc"], ["", "10"], ["WEBO", "nan"], ["WEBO", "inf"], ["W", "1", "2"]]
)
def test_missing_or_unparseable_arguments_exit_2(held_at_950: Settings, argv: list[str]) -> None:
    with capture_logs() as logs:
        assert run(argv, settings=held_at_950, ask=_answer("yes"), user="v") == EXIT_USAGE
    assert [(e["event"], e["reason"]) for e in logs] == [("repair_refused", "usage")]
    assert _peak(held_at_950)[0] == 950.0


def test_a_last_accepted_price_already_below_the_repair_is_kept(held_at_950: Settings) -> None:
    with StateStore(held_at_950.paths.state_db) as s:
        s.offer_price(ACCT, "WEBO", 800.0, previous_price=None)  # within 20% of 950
    run(["WEBO", "900"], settings=held_at_950, ask=_answer("yes"), user="v")
    assert _peak(held_at_950) == (900.0, "REPAIRED", 800.0)


def test_the_store_refuses_on_its_own_inside_the_transaction(held_at_950: Settings) -> None:
    # The command checks first to avoid a pointless question; the store checks again, atomically.
    with StateStore(held_at_950.paths.state_db) as s:
        for kwargs, reason in [
            ({"new_price": 1000.0, "expected_old": 950.0}, "not_below_peak"),
            ({"new_price": float("nan"), "expected_old": 950.0}, "not_positive"),
            ({"new_price": 100.0, "expected_old": 999.0}, "peak_changed"),
        ]:
            with pytest.raises(RepairRefused) as refused:
                s.repair_hwm(ACCT, "WEBO", repaired_by="v", **kwargs)  # type: ignore[arg-type]
            assert refused.value.reason == reason
        with pytest.raises(RepairRefused) as not_held:
            s.repair_hwm(ACCT, "RUNE", 1.0, expected_old=2.0, repaired_by="v")
        assert (not_held.value.reason, not_held.value.current) == ("not_held", None)


def test_main_wires_settings_input_and_the_os_user(
    held_at_950: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repair, "load_settings", lambda: held_at_950)
    monkeypatch.setattr(repair, "setup_logging", lambda *_: None)
    monkeypatch.setattr(repair.sys, "argv", ["repair", "WEBO", "100"])
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")
    monkeypatch.setattr(repair.getpass, "getuser", lambda: "operator")
    assert repair.main() == EXIT_DONE
    assert _repairs(held_at_950) == [("WEBO", 950.0, 100.0, "operator")]


# --- from the review of PR #19 ------------------------------------------------------------------


def test_a_peak_from_before_version_2_can_be_repaired(settings: Settings) -> None:
    # No last accepted price: the update must set it with its time, or the table's CHECK fails.
    apply_migrations(settings.paths.state_db)
    with StateStore(settings.paths.state_db) as s, s.conn:
        s.conn.execute(
            "INSERT INTO hwm (account_id, symbol, hwm_price, hwm_set_at) "
            "VALUES (?, 'WEBO', 950.0, 't')",
            (ACCT,),
        )
    assert run(["WEBO", "100"], settings=settings, ask=_answer("yes"), user="v") == EXIT_DONE
    assert _peak(settings) == (100.0, "REPAIRED", 100.0)


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_no_answer_at_all_is_a_decline(
    held_at_950: Settings, interrupt: type[BaseException]
) -> None:
    def ask(_prompt: str) -> str:
        raise interrupt

    with capture_logs() as logs:
        assert run(["WEBO", "100"], settings=held_at_950, ask=ask, user="v") == EXIT_DONE
    assert _peak(held_at_950)[0] == 950.0
    assert [e["event"] for e in logs] == ["repair_declined"]


def test_a_changed_peak_is_reported_before_any_other_refusal(held_at_950: Settings) -> None:
    # Another repair lowered the peak to 100 while this operator was deciding on 120: the honest
    # answer is "it changed", not "120 is not below a peak you never saw".
    def ask(_prompt: str) -> str:
        with StateStore(held_at_950.paths.state_db) as s:
            s.repair_hwm(ACCT, "WEBO", 100.0, expected_old=950.0, repaired_by="other")
        return "yes"

    with capture_logs() as logs:
        assert run(["WEBO", "120"], settings=held_at_950, ask=ask, user="v") == EXIT_REFUSED
    refused = [e for e in logs if e["event"] == "repair_refused"]
    assert [(e["reason"], e["shown"], e["old"]) for e in refused] == [("peak_changed", 950.0, 100.0)]


def test_main_answers_even_when_the_agent_logs_only_errors(
    held_at_950: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet = held_at_950.model_copy(
        update={"secrets": held_at_950.secrets.model_copy(update={"log_level": "ERROR"})}
    )
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(repair, "load_settings", lambda: quiet)
    monkeypatch.setattr(
        repair, "setup_logging", lambda _dir, level, process: calls.append((level, process))
    )
    monkeypatch.setattr(repair.sys, "argv", ["repair", "WEBO", "2000"])
    assert repair.main() == EXIT_REFUSED
    # At least INFO, and its own file: a rotation by the cycle never touches it (Iter 6 t06).
    assert calls == [("INFO", "repair")]


def test_main_reports_an_unexpected_failure_apart_from_a_refusal(
    held_at_950: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    def locked(*_args: object, **_kwargs: object) -> int:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(repair, "load_settings", lambda: held_at_950)
    monkeypatch.setattr(repair, "setup_logging", lambda *_: None)
    monkeypatch.setattr(repair, "run", locked)
    with capture_logs() as logs:
        assert repair.main() == repair.EXIT_FAILED
    assert [(e["event"], e["log_level"]) for e in logs] == [("fatal", "critical")]
