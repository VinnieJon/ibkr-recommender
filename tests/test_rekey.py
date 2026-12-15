"""The switch's one-time move of every row from the paper account to the live one (ADR 0026): the
peaks, the percents, the watches and their readings, and what was told, all under the live account —
so no stop falls back to a first price, and a stock sold in the live account before the switch is
watched from its last day held. Synthetic values only; the ids are the tests' fakes."""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import structlog
from structlog.testing import capture_logs

from trading_agent import rekey as command
from trading_agent.config import Settings, build_settings
from trading_agent.reentry import SoldCells
from trading_agent.reentry.plan import Limits, plan
from trading_agent.reentry.state import WatchState
from trading_agent.state.backup import save
from trading_agent.state.migrations import (
    apply_candidates_migrations,
    apply_disclosures_migrations,
    apply_migrations,
    apply_notifications_migrations,
    connect,
)
from trading_agent.state.notification_store import NotificationStore
from trading_agent.state.rekey import RekeyRefused, account_tables, rekey
from trading_agent.state.sold_store import SoldWatches
from trading_agent.state.store import Holding, StateStore

PAPER = "DU1000001"
LIVE = "U7654321"
TAG = "deploy-2026-12-06"
LIMITS = Limits(
    rebound_pct=8.0, profit_floor_pct=4.0, typo_pct=20.0, split_tolerance_pct=10.0, max_watches=20
)
# The New York days of the story: RUNE sold in the live account on Friday 4 December, the switch
# over the weekend, the first live cycle on Monday 7 December at 09:45 New York.
FRIDAY_CLOSE = "2026-12-04T20:59:00+00:00"
MONDAY = datetime(2026, 12, 7, 14, 45, tzinfo=timezone.utc)


def _state(tmp_path: Path) -> Path:
    db = tmp_path / "state.db"
    apply_migrations(db)
    return db


def _reading(store: StateStore, account: str, holdings: list[Holding], at: str | None = None) -> None:
    run = store.start_run()
    store.apply_reading(account, holdings, run_id=run)
    if at is not None:  # the moment as the story's own, so the New York day is the test's
        with store.conn:
            store.conn.execute(
                "UPDATE positions_history SET captured_at = ? WHERE id IN "
                "(SELECT id FROM positions_history WHERE captured_at = "
                "(SELECT MAX(captured_at) FROM positions_history))",
                (at,),
            )


def _accounts(db: Path) -> set[str]:
    conn = connect(db)
    try:
        found: set[str] = set()
        for table in account_tables(conn):
            found |= {r[0] for r in conn.execute(f'SELECT account_id FROM "{table}"')}
        return found
    finally:
        conn.close()


# ------------------------------------------------------------------------------ the tables found


def test_every_table_keyed_by_account_is_found_in_state_and_notifications(tmp_path: Path) -> None:
    state = _state(tmp_path)
    outbox = tmp_path / "notifications.db"
    apply_notifications_migrations(outbox)
    conn = connect(state)
    try:
        # Version 9 (portfolio progress) adds fills, sales, session points and their holdings,
        # keyed the same way.
        assert account_tables(conn) == (
            "fills",
            "hwm",
            "hwm_repairs",
            "mine_refusals",
            "point_holdings",
            "positions_history",
            "sales",
            "session_points",
            "sold_refusals",
            "sold_watches",
            "trail_changes",
            "trail_in_force",
        )
    finally:
        conn.close()
    conn = connect(outbox)
    try:
        assert account_tables(conn) == ("flags_delivered",)
    finally:
        conn.close()


def test_the_selection_and_the_collection_files_hold_no_account(tmp_path: Path) -> None:
    # Only state.db and notifications.db are moved: the other two never name an account.
    candidates, disclosures = tmp_path / "candidates.db", tmp_path / "disclosures.db"
    apply_candidates_migrations(candidates)
    apply_disclosures_migrations(disclosures)
    for db in (candidates, disclosures):
        conn = connect(db)
        try:
            assert account_tables(conn) == ()
        finally:
            conn.close()


# ------------------------------------------------------------------------------ the move


def test_every_row_moves_and_the_peak_carries_on_under_the_live_account(tmp_path: Path) -> None:
    db = _state(tmp_path)
    with StateStore(db) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=156.97)])
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=138.63)])
        assert store.get_hwm(PAPER, "NUKO") == 156.97
        with store.conn:  # the percent in force, as Mine set it: it moves with the peak
            store.conn.execute(
                "INSERT INTO trail_in_force (account_id, symbol, pct, source, since) "
                "VALUES (?, 'NUKO', 2.7, 'MINE', '2026-12-01T20:45:00+00:00')",
                (PAPER,),
            )

    moved = rekey(db, PAPER, LIVE)

    assert moved.moved == {"hwm": 1, "positions_history": 2, "trail_in_force": 1}
    assert moved.already == {}
    assert _accounts(db) == {LIVE}
    with StateStore(db) as store:
        # The first live reading: the peak stays, so the stop does not fall to a first price.
        _reading(store, LIVE, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=139.0)])
        assert store.get_hwm(LIVE, "NUKO") == 156.97
        assert store.get_hwm(PAPER, "NUKO") is None


def _told(outbox: Path, account: str) -> None:
    """The outbox made, with NUKO's STOP TRIGGERED delivered for ``account``."""
    apply_notifications_migrations(outbox)
    conn = connect(outbox)
    with conn:
        conn.execute(
            "INSERT INTO messages (id, process, kind, happened_at, queued_at, text) "
            "VALUES (1, 'cycle', 'FLAG', '2026-12-04T20:59:00+00:00', '2026-12-04T21:00:00+00:00', "
            "'🔴 NUKO')"
        )
        conn.execute(
            "INSERT INTO flags_delivered (account_id, symbol, flag, delivered_at, message_id) "
            "VALUES (?, 'NUKO', 'STOP TRIGGERED', '2026-12-04T21:00:05+00:00', 1)",
            (account,),
        )
    conn.close()


def test_what_was_told_moves_with_the_outbox(tmp_path: Path) -> None:
    outbox = tmp_path / "notifications.db"
    _told(outbox, PAPER)

    assert rekey(outbox, PAPER, LIVE).moved == {"flags_delivered": 1}
    with NotificationStore(outbox) as store:
        assert set(store.flags_delivered(LIVE)) == {"NUKO"}  # not told again as if new
        assert store.flags_delivered(PAPER) == {}


def test_two_histories_are_never_merged(tmp_path: Path) -> None:
    db = _state(tmp_path)
    with StateStore(db) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
        _reading(store, LIVE, [Holding(symbol="WEBO", quantity=1, average_cost=120.61, price=126.0)])

    with pytest.raises(RekeyRefused, match="rows of both accounts"):
        rekey(db, PAPER, LIVE)

    assert _accounts(db) == {PAPER, LIVE}  # nothing moved


def test_a_file_already_moved_says_what_the_target_has(tmp_path: Path) -> None:
    db = _state(tmp_path)
    with StateStore(db) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
    rekey(db, PAPER, LIVE)

    again = rekey(db, PAPER, LIVE)

    assert again.moved == {}
    assert again.already == {"hwm": 1, "positions_history": 1}


@pytest.mark.parametrize(("source", "target"), [(PAPER, PAPER), ("", LIVE), (PAPER, "")])
def test_the_same_account_or_none_is_refused(tmp_path: Path, source: str, target: str) -> None:
    with pytest.raises(RekeyRefused):
        rekey(_state(tmp_path), source, target)


def test_a_failure_inside_the_move_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _state(tmp_path)
    with StateStore(db) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
    from trading_agent.state import rekey as module

    counted: list[str] = []

    def counts(conn: sqlite3.Connection, tables: tuple[str, ...], account: str) -> dict[str, int]:
        # The peaks move, then a table that is not there fails the move: all of it is undone.
        counted.append(account)
        return {"hwm": 1, "no_such_table": 1} if account == PAPER else {}

    monkeypatch.setattr(module, "_counts", counts)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        rekey(db, PAPER, LIVE)
    assert counted == [PAPER, LIVE]
    assert _accounts(db) == {PAPER}


# ------------------------------------------------------------------------------ RUNE, sold live


def test_a_stock_sold_live_before_the_switch_is_watched_from_its_last_day_held(
    tmp_path: Path,
) -> None:
    """RUNE: bought back on 24 November and watched no longer; sold in the live account on Friday
    4 December at 158.74 with a 1 $ fee on half a share, typed as Sold at 156.74 beside the Avg Cost
    180.46; still held on paper at Friday's close. After the move, the first live reading lists
    everything but RUNE — and the typed sale starts a watch dated 4 December."""
    db = _state(tmp_path)
    with StateStore(db) as store:
        sold = SoldWatches(store)
        first = WatchState(
            symbol="RUNE",
            sold_on=date(2026, 11, 16),
            sale_price=176.40,
            avg_cost=169.72,
            started_at=datetime(2026, 11, 17, 14, 45, tzinfo=timezone.utc),
        )
        sold.save(PAPER, ended=[], open_watches=[first], refusals={})
        sold.save(PAPER, ended=[("RUNE", "HELD_AGAIN")], open_watches=[], refusals={})
        _reading(
            store,
            PAPER,
            [
                Holding(symbol="RUNE", quantity=0.5, average_cost=163.72, price=156.78),
                Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=138.63),
            ],
            at=FRIDAY_CLOSE,
        )

    assert rekey(db, PAPER, LIVE).moved["sold_watches"] == 1

    with StateStore(db) as store:
        _reading(store, LIVE, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=139.0)])
        assert store.peaks(LIVE)["RUNE"].closed  # the live account does not hold it
        sold = SoldWatches(store)
        listings = sold.listings(LIVE, {"RUNE"})
        decided = plan(
            cells=(SoldCells(symbol="RUNE", sold_at="156.74"),),
            held={"NUKO"},
            open_watches=sold.open(LIVE),
            listings=listings,
            ended=sold.ended(LIVE, {"RUNE"}),
            pricing={},
            exchanges={},
            limits=LIMITS,
            now=MONDAY,
        )

    assert listings["RUNE"].last_listed_on == date(2026, 12, 4)
    assert listings["RUNE"].last_price == 156.78
    assert [r.symbol for r in decided.refused] == []
    (begun,) = decided.begun
    assert (begun.symbol, begun.sale_price, begun.low) == ("RUNE", 156.74, 156.74)
    assert begun.level == pytest.approx(169.2792)
    (watch,) = decided.open
    assert watch.sold_on == date(2026, 12, 4)
    # The broker's cost at the last reading that listed it (ADR 0027), not one typed on Mine.
    assert watch.avg_cost == 163.72


def test_without_the_move_the_same_sale_is_refused_as_never_held(tmp_path: Path) -> None:
    # Why the readings move too: under a fresh account the agent has never seen RUNE.
    db = _state(tmp_path)
    with StateStore(db) as store:
        _reading(
            store, PAPER, [Holding(symbol="RUNE", quantity=0.5, average_cost=212.0, price=205.06)]
        )
        sold = SoldWatches(store)
        decided = plan(
            cells=(SoldCells(symbol="RUNE", sold_at="156.74"),),
            held=set(),
            open_watches={},
            listings=sold.listings(LIVE, {"RUNE"}),
            ended={},
            pricing={},
            exchanges={},
            limits=LIMITS,
            now=MONDAY,
        )
    assert [(r.symbol, r.refusal.reason) for r in decided.refused] == [("RUNE", "never_held")]


# ------------------------------------------------------------------------------ the command


@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path) -> Settings:
    env = tmp_path / "live.env"
    env.write_text(f"IBKR_ACCOUNT_ID={LIVE}\nIBKR_GATEWAY_PORT=4001\n", encoding="utf-8")
    s = build_settings(valid_yaml, env)
    paths = s.paths.model_copy(
        update={
            "state_db": tmp_path / "state.db",
            "notifications_db": tmp_path / "notifications.db",
            "logs_dir": tmp_path / "logs",
        }
    )
    return s.model_copy(update={"paths": paths})


def _both(settings: Settings) -> None:
    with StateStore(_state(settings.paths.state_db.parent)) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
    _told(settings.paths.notifications_db, PAPER)


def _saved(settings: Settings) -> None:
    save(settings.paths.state_db, TAG)
    save(settings.paths.notifications_db, TAG)


def test_the_command_moves_both_files_and_names_no_account_whole(settings: Settings) -> None:
    _both(settings)
    _saved(settings)

    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_DONE

    assert _accounts(settings.paths.state_db) == {LIVE}
    rows = {(e["db"], e["table"]): e["rows"] for e in logs if e["event"] == "rows_rekeyed"}
    assert rows == {
        ("state", "hwm"): 1,
        ("state", "positions_history"): 1,
        ("notifications", "flags_delivered"): 1,
    }
    done = [e for e in logs if e["event"] == "account_rekeyed"]
    assert [(e["db"], e["rows"], e["source"], e["target"]) for e in done] == [
        ("state", 2, "DU…001", "U…321"),
        ("notifications", 1, "DU…001", "U…321"),
    ]
    assert _accounts(settings.paths.notifications_db) == {LIVE}
    assert not any(PAPER in str(e) or LIVE in str(e) for e in logs)

    with capture_logs() as logs:  # a second run moves nothing, and says what the target has
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_DONE
    assert [(e["db"], e["target_rows"]) for e in logs if e["event"] == "nothing_to_rekey"] == [
        ("state", 2),
        ("notifications", 1),
    ]


def test_the_command_refuses_without_both_copies(settings: Settings) -> None:
    _both(settings)
    save(settings.paths.state_db, TAG)  # the outbox's copy not made

    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_REFUSED

    assert _accounts(settings.paths.state_db) == {PAPER}  # neither file touched
    (refused,) = [e for e in logs if e["event"] == "rekey_refused"]
    assert refused["reason"] == (
        f"no copy notifications.before-{TAG}.db: make backup DB=notifications TAG={TAG} first"
    )


def test_the_command_refuses_a_target_the_settings_do_not_name(settings: Settings) -> None:
    _both(settings)
    _saved(settings)
    with capture_logs() as logs:
        assert command.run([PAPER, "U1111111", TAG], settings=settings) == command.EXIT_REFUSED
    assert _accounts(settings.paths.state_db) == {PAPER}
    assert [e["to"] for e in logs if e["event"] == "rekey_refused"] == ["U…111"]


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        ([PAPER, LIVE], command.EXIT_USAGE),
        ([PAPER, LIVE, " "], command.EXIT_USAGE),
        ([PAPER, LIVE, "../x"], command.EXIT_USAGE),  # not a deploy tag
        ([LIVE, LIVE, TAG], command.EXIT_REFUSED),
    ],
)
def test_the_command_refuses_what_it_cannot_do(settings: Settings, argv: list[str], code: int) -> None:
    _both(settings)
    _saved(settings)
    assert command.run(argv, settings=settings) == code
    assert _accounts(settings.paths.state_db) == {PAPER}


def test_the_command_refuses_rows_of_both_accounts(settings: Settings) -> None:
    _both(settings)
    with StateStore(settings.paths.state_db) as store:
        _reading(store, LIVE, [Holding(symbol="WEBO", quantity=1, average_cost=120.61, price=126.0)])
    _saved(settings)
    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    assert logs[-1]["reason"] == (
        "state.db has rows of both accounts: a cycle ran under TO before the move. Put the copies "
        f"back (make restore DB=state TAG={TAG}), stop the timers, run again"
    )
    assert _accounts(settings.paths.notifications_db) == {PAPER}  # checked first, so untouched


def test_a_missing_outbox_is_passed_over(settings: Settings) -> None:
    with StateStore(_state(settings.paths.state_db.parent)) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
    save(settings.paths.state_db, TAG)
    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_DONE
    assert [e["reason"] for e in logs if e["event"] == "rekey_passed_over"] == [
        "no notifications.db: nothing to move"
    ]
    assert _accounts(settings.paths.state_db) == {LIVE}


def test_a_file_a_run_holds_is_refused_not_waited_for_forever(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both(settings)
    _saved(settings)
    from trading_agent.state import migrations

    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.05)
    holder = sqlite3.connect(settings.paths.state_db)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with capture_logs() as logs:
            assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    finally:
        holder.rollback()
        holder.close()
    assert logs[-1]["reason"] == "state.db is busy: a run holds it"
    assert _accounts(settings.paths.state_db) == {PAPER}


def test_a_failure_the_command_does_not_know_is_raised(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both(settings)
    _saved(settings)

    def broken(db: Path, source: str, target: str) -> None:
        sqlite3.connect(":memory:").execute("SELECT * FROM nowhere")  # not a lock: SQLITE_ERROR

    monkeypatch.setattr(command, "rekey", broken)
    with pytest.raises(sqlite3.OperationalError):
        command.run([PAPER, LIVE, TAG], settings=settings)


@pytest.mark.parametrize(
    ("account", "shown"), [("DU1000001", "DU…001"), ("U7654321", "U…321"), ("U12", "U…")]
)
def test_an_account_is_shown_by_its_letters_and_last_three_digits(account: str, shown: str) -> None:
    assert command.masked(account) == shown


@pytest.mark.parametrize("mistyped", ["DU1000002", "DU100001"])
def test_a_mistyped_from_is_refused_not_reported_done(settings: Settings, mistyped: str) -> None:
    # Nothing of FROM's or TO's anywhere: exiting 0 would leave every peak behind (review of #173).
    _both(settings)
    _saved(settings)
    with capture_logs() as logs:
        assert command.run([mistyped, LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    assert logs[-1]["reason"] == "neither FROM nor TO has a row in any file: check FROM"
    assert _accounts(settings.paths.state_db) == {PAPER}


def test_a_mistyped_from_beside_moved_rows_is_refused(settings: Settings) -> None:
    # The live account already has the outbox's rows, the paper account still has state.db's.
    with StateStore(_state(settings.paths.state_db.parent)) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
    _told(settings.paths.notifications_db, LIVE)
    _saved(settings)
    with capture_logs() as logs:
        assert command.run(["DU1000002", LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    assert logs[-1]["reason"] == "state.db has no row of FROM but rows of DU…001: check FROM"


def test_a_copy_older_than_its_file_is_refused(settings: Settings) -> None:
    # A tag used before: its copy is from an earlier deploy, and a restore would lose days (#173).
    _both(settings)
    _saved(settings)
    copy = settings.paths.state_db.with_name(f"state.before-{TAG}.db")
    os.utime(copy, ns=(copy.stat().st_atime_ns, settings.paths.state_db.stat().st_mtime_ns - 10**9))
    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    assert logs[-1]["reason"] == (
        f"state.before-{TAG}.db is older than state.db's last write: make a fresh copy under a new "
        "tag first"
    )
    assert _accounts(settings.paths.state_db) == {PAPER}


def test_a_file_with_nothing_to_move_needs_no_copy(settings: Settings) -> None:
    with StateStore(_state(settings.paths.state_db.parent)) as store:
        _reading(store, PAPER, [Holding(symbol="NUKO", quantity=4, average_cost=131.56, price=150.0)])
    apply_notifications_migrations(settings.paths.notifications_db)  # nothing told yet
    save(settings.paths.state_db, TAG)
    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_DONE
    assert [(e["db"], e["target_rows"]) for e in logs if e["event"] == "nothing_to_rekey"] == [
        ("notifications", 0)
    ]


def test_a_file_a_run_is_committing_is_refused_at_the_checks(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both(settings)
    _saved(settings)
    from trading_agent.state import migrations

    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.05)
    holder = sqlite3.connect(settings.paths.state_db)
    holder.execute("BEGIN EXCLUSIVE")  # not even a reader gets in
    try:
        with capture_logs() as logs:
            assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    finally:
        holder.rollback()
        holder.close()
    assert logs[-1]["reason"] == "state.db is busy: a run holds it"


def test_a_broken_file_at_the_checks_is_raised(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both(settings)

    def broken(db: Path) -> dict[str, int]:
        sqlite3.connect(":memory:").execute("SELECT * FROM nowhere")  # not a lock: SQLITE_ERROR
        return {}

    monkeypatch.setattr(command, "accounts_held", broken)
    with pytest.raises(sqlite3.OperationalError):
        command.run([PAPER, LIVE, TAG], settings=settings)


def test_a_run_between_the_checks_and_the_move_is_refused(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both(settings)
    _saved(settings)

    def raced(db: Path, source: str, target: str) -> None:
        raise RekeyRefused("state.db has rows of both accounts (hwm of the target's)")

    monkeypatch.setattr(command, "rekey", raced)
    with capture_logs() as logs:
        assert command.run([PAPER, LIVE, TAG], settings=settings) == command.EXIT_REFUSED
    assert logs[-1]["reason"].startswith("state.db has rows of both accounts")


def test_main_runs_the_command_on_its_arguments(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both(settings)
    _saved(settings)
    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command.sys, "argv", ["rekey", PAPER, LIVE, TAG])
    try:
        assert command.main() == command.EXIT_DONE
    finally:
        structlog.reset_defaults()
    assert _accounts(settings.paths.state_db) == {LIVE}
    assert (settings.paths.logs_dir / "rekey.log").exists()


def test_main_logs_a_crash_with_its_own_exit(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(argv: object, *, settings: Settings) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(command, "load_settings", lambda: settings)
    monkeypatch.setattr(command, "run", boom)
    monkeypatch.setattr(command.sys, "argv", ["rekey"])
    try:
        assert command.main() == command.EXIT_FAILED
    finally:
        structlog.reset_defaults()


def test_the_make_target_runs_this_module() -> None:
    makefile = (Path(__file__).resolve().parents[1] / "Makefile").read_text(encoding="utf-8")
    assert (
        'rekey-account:\n\t.venv/bin/python -m trading_agent.rekey "$(FROM)" "$(TO)" "$(TAG)"'
        in makefile
    )
