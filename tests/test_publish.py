"""What the cycle publishes (Iter 6 t09), on the stores alone; the cycle itself is test_main's."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import get_args

import pytest

from trading_agent.config import SourceSwitch
from trading_agent.dashboard.log import Notices
from trading_agent.publish import NO_SELECTION_YET, PRICE_NOTES, read_disclosures, read_notices
from trading_agent.state.disclosure_store import DisclosureStore
from trading_agent.state import migrations
from trading_agent.state.migrations import (
    apply_disclosures_migrations,
    apply_notifications_migrations,
)
from trading_agent.state.notification_store import NotificationStore, Outgoing
from trading_agent.trailing.gate import Refused

OFF = SourceSwitch(enabled=False, reason="no TELEGRAM_BOT_TOKEN in the secrets yet (Iter 7)")


def test_every_refusal_of_the_price_gate_has_its_words():
    assert set(PRICE_NOTES) == set(get_args(Refused))


def _outbox_with_one_waiting(path: Path) -> None:
    apply_notifications_migrations(path)
    with NotificationStore(path) as store:
        store.queue(
            [
                Outgoing(
                    process="cycle",
                    kind="PRICE_REFUSED",
                    happened_at=datetime(2026, 10, 26, 13, 45, tzinfo=timezone.utc),
                    text="waiting",
                )
            ]
        )


def test_the_log_tab_reads_how_many_wait_and_the_head_of_the_line(tmp_path: Path):
    path = tmp_path / "notifications.db"
    _outbox_with_one_waiting(path)
    _outbox_with_one_waiting(path)

    notices = read_notices(path, SourceSwitch())

    assert notices.waiting == 2
    assert notices.head is not None and notices.head.id == 1
    assert notices.off is None and notices.unread is None


def test_with_notifications_off_the_outbox_is_not_opened(tmp_path: Path):
    # Iter 7 AC-19: off says why, and nothing of an outbox left from before is read.
    path = tmp_path / "notifications.db"
    _outbox_with_one_waiting(path)

    assert read_notices(path, OFF) == Notices(off=OFF.reason)


def test_no_outbox_yet_holds_nothing(tmp_path: Path):
    assert read_notices(tmp_path / "notifications.db", SourceSwitch()) == Notices()


def test_an_outbox_that_cannot_be_read_is_said_and_fails_nothing(tmp_path: Path):
    path = tmp_path / "notifications.db"
    path.write_bytes(b"not a database at all, and long enough to be read as a header" * 4)

    notices = read_notices(path, SourceSwitch())

    assert notices.waiting == 0 and notices.head is None
    assert notices.unread is not None
    assert notices.unread.startswith("notifications.db could not be read this cycle: ")


def test_a_file_held_busy_past_the_wait_is_not_read_this_cycle_not_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A real lock, from the version check on: the collection's write transaction, and a wait cut
    # to a tenth of a second for the test.
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)
    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.1)
    writer = sqlite3.connect(db)
    writer.execute("BEGIN EXCLUSIVE")
    try:
        got = read_disclosures(db)
    finally:
        writer.rollback()
        writer.close()

    assert got.unreadable is None
    assert got.not_read == "disclosures.db could not be read this cycle: database is locked"


@pytest.mark.parametrize(
    ("method", "failure"),
    [
        ("recent_collections", sqlite3.DatabaseError("database disk image is malformed")),
        ("earnings_calendar", ValueError("Invalid isoformat string: '2026-13-01'")),
    ],
)
def test_a_damaged_file_or_a_row_that_will_not_parse_is_not_read_this_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, failure: Exception
):
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)

    def fails(self: DisclosureStore, *args: object) -> list[object]:
        raise failure

    monkeypatch.setattr(DisclosureStore, method, fails)

    got = read_disclosures(db)

    assert got.not_read == f"disclosures.db could not be read this cycle: {failure}"


def test_the_log_tab_alone_reads_only_the_collections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db = tmp_path / "disclosures.db"
    apply_disclosures_migrations(db)

    def not_wanted(self: DisclosureStore, *args: object) -> None:
        raise AssertionError("the Log tab needs the collections only")

    monkeypatch.setattr(DisclosureStore, "earnings_calendar", not_wanted)

    got = read_disclosures(db, log_only=True)

    assert got.collections == () and got.not_read is None


def test_a_missing_file_is_unreadable_and_never_created(tmp_path: Path):
    got = read_disclosures(tmp_path / "disclosures.db")

    assert got.unreadable is not None and got.not_read is None
    assert not (tmp_path / "disclosures.db").exists()  # never created by the cycle


# ------------------------------------------------------------------------ candidates.db (t13, t14)
def test_candidates_db_missing_or_not_migrated_is_not_read_and_never_created(tmp_path: Path):
    from trading_agent.publish import read_candidates

    db = tmp_path / "candidates.db"
    # Never made — before the first selection: the two tabs say no selection yet (iter7 t12).
    missing = read_candidates(db)
    assert missing.read == NO_SELECTION_YET and missing.not_read is None
    assert not db.exists()
    sqlite3.connect(db).close()  # an empty file: never migrated
    assert read_candidates(db).not_read == (
        "candidates.db is not migrated yet: the next selection migrates it"
    )


def test_candidates_db_is_read_from_one_state_of_the_file(tmp_path: Path):
    from tests.candidates_data import cik, write_selection
    from trading_agent.publish import read_candidates

    db = tmp_path / "candidates.db"
    write_selection(db, (1, 2), month="2026-10")
    latest = write_selection(db, (2, 3), warn=(3,))

    got = read_candidates(db)

    assert got.not_read is None and got.read is not None
    assert got.read.selection is not None and got.read.selection.id == latest
    assert got.read.previous == {cik(1), cik(2)}
    assert got.read.latest_attempt is not None and got.read.latest_attempt.status == "OK"
    assert {c.cik for c in got.read.companies} == {cik(n) for n in (2, 3, 90, 91)}
    assert [f.cik for f in got.read.selection.findings] == [cik(3)]
    # The selections attempted, for the Log tab (candidates AC-10, t11), the newest first.
    assert [a.month for a in got.attempts] == ["2026-11", "2026-10"]


def test_candidates_db_held_busy_is_not_read_this_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tests.candidates_data import write_selection
    from trading_agent.publish import read_candidates

    db = tmp_path / "candidates.db"
    write_selection(db, (1,))
    monkeypatch.setattr(migrations, "BUSY_TIMEOUT_S", 0.1)
    writer = sqlite3.connect(db)
    writer.execute("BEGIN EXCLUSIVE")  # the selection, mid-transaction
    try:
        got = read_candidates(db)
    finally:
        writer.rollback()
        writer.close()

    assert got.read is None
    assert got.not_read == "candidates.db could not be read this cycle: database is locked"
    # The Log tab is then left as it was, not written without its selections (t11).
    assert got.log_not_read == got.not_read


def test_for_the_log_alone_only_the_selections_attempted_are_read(tmp_path: Path):
    from tests.candidates_data import write_selection
    from trading_agent.publish import read_candidates

    db = tmp_path / "candidates.db"
    assert read_candidates(db, log_only=True).attempts == ()  # no file yet: nothing to word
    write_selection(db, (1,))
    got = read_candidates(db, log_only=True)
    assert got.read is None and got.log_not_read is None
    assert [a.status for a in got.attempts] == ["OK"]


def test_the_tabs_of_iter_5_without_an_id_are_named_by_their_settings():
    from trading_agent.config import SheetsConfig
    from trading_agent.publish import skipped, skipped_detail

    assert skipped(SheetsConfig()) == ("candidates", "findings", "rules", "sold", "progress")
    assert skipped(
        SheetsConfig(
            candidates_tab_id=7,
            findings_tab_id=8,
            rules_tab_id=9,
            sold_tab_id=10,
            progress_tab_id=11,
        )
    ) == ()
    assert skipped(SheetsConfig(rules_tab_id=9)) == ("candidates", "findings", "sold", "progress")
    assert skipped_detail(("rules",)) == "passed over, no tab id in the settings: sheets.rules_tab_id"


def test_the_holdings_at_market_value_are_the_positions_tabs_last_prices():
    from trading_agent.dashboard.positions import PositionView
    from trading_agent.publish import held_at_market

    def view(symbol: str, last: float | None, qty: float) -> PositionView:
        return PositionView(symbol=symbol, flag="OK", dist=None, last=last, last_as_of=None,
                            stop=None, peak=None, pct=8.0, qty=qty)

    held = held_at_market([view("A", 12.5, 4.0), view("B", None, 3.0)])
    assert [(h.symbol, h.value) for h in held] == [("A", 50.0), ("B", None)]


def test_the_last_reading_shows_the_brokers_cost_too(tmp_path: Path) -> None:
    # A cycle that could not read the broker shows the last reading (iter7 AC-09); its Avg Cost
    # is that reading's, the broker's, as a cycle that read it shows (portfolio progress t08).
    from trading_agent.publish import last_known_views
    from trading_agent.state.migrations import apply_migrations
    from trading_agent.state.store import Holding, StateStore

    db = tmp_path / "state.db"
    apply_migrations(db)
    with StateStore(db) as store:
        run = store.start_run()
        store.apply_reading(
            "U1", [Holding(symbol="CEZ", quantity=1.0, average_cost=110.25, price=118.0)], run_id=run
        )
        (view,) = last_known_views(store, "U1", 8.0)
    assert (view.symbol, view.avg_cost) == ("CEZ", 110.25)
