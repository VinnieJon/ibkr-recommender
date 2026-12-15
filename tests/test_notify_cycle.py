"""The cycle's notifications, the parts test_main's end-to-end runs do not reach (Iter 7 t12): the
words a failed run is told in, a run that is not recorded, and what the other runs never load.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import SecretStr

from trading_agent.config import Settings, build_settings
from trading_agent.dashboard.words import CYCLE_STOPPED
from trading_agent.notify.cycle import failed_because, failure_kind, queue_cycle
from trading_agent.notify import kinds
from trading_agent.notify.messages import Written
from trading_agent.state.migrations import apply_migrations, apply_notifications_migrations
from trading_agent.state.notification_store import NotificationStore
from trading_agent.state.store import RunRecord, StateStore

AT = datetime(2026, 10, 26, 13, 45, tzinfo=timezone.utc)


def _run(
    status: str, *, error: str | None = None, not_written: tuple[tuple[str, str], ...] = ()
) -> RunRecord:
    return RunRecord.model_validate(
        {
            "id": 1,
            "started_at": AT,
            "finished_at": AT,
            "status": status,
            "error": error,
            "not_written": not_written,
            "tabs_written": 0,
        }
    )


_STOPPED = f"{CYCLE_STOPPED}RuntimeError: Google is down"


@pytest.mark.parametrize(
    ("run", "words"),
    [
        pytest.param(
            _run(
                "PARTIAL",
                not_written=(("calendar", "HTTP 503"), ("findings", "busy"), ("log", "HTTP 503")),
            ),
            "the reading was stored, but not every tab was written — calendar, log: HTTP 503; "
            "findings: busy",
            id="tabs not written, each reason once",
        ),
        pytest.param(
            _run("FAILED", error="BrokerUnreachable: Connection refused"),
            "BrokerUnreachable: Connection refused",
            id="the broker",
        ),
        pytest.param(
            # As main records a cycle stopped by an error after its reading: the error on the run
            # and on each tab it left.
            _run("PARTIAL", error=_STOPPED, not_written=(("log", _STOPPED), ("scorecard", _STOPPED))),
            "the cycle stopped after storing the reading: RuntimeError: Google is down; not "
            "written: log, scorecard",
            id="stopped by an error, said once",
        ),
        pytest.param(
            _run("PARTIAL", error=_STOPPED),
            "the cycle stopped after storing the reading: RuntimeError: Google is down",
            id="stopped, no tab recorded",
        ),
        pytest.param(_run("FAILED"), "it stopped without a reason recorded", id="no reason"),
    ],
)
def test_a_failed_cycle_is_told_in_the_words_its_record_keeps(run: RunRecord, words: str) -> None:
    # AC-07: "the reason in plain words".
    assert failed_because(run) == words


@pytest.mark.parametrize(
    ("run", "stopped_by", "kind"),
    [
        pytest.param(
            _run("FAILED", error="BrokerUnreachable: Connection refused"),
            "broker",
            "broker",
            id="the broker, as main knew it",
        ),
        # Never by the error's name: a run whose broker failure main did not pass is a crash.
        pytest.param(_run("FAILED", error="BrokerNotReady: x"), None, "crash", id="not by name"),
        pytest.param(_run("FAILED", error="ValueError: bad row"), None, "crash", id="an error"),
        pytest.param(_run("FAILED"), None, "crash", id="no reason"),
        pytest.param(
            _run("PARTIAL", not_written=(("log", "HTTP 503"), ("calendar", "busy"))),
            None,
            "tabs",
            id="tabs",
        ),
        pytest.param(
            _run("PARTIAL", not_written=(("positions", "HTTP 503"),)),
            None,
            "tabs",
            id="other tabs, the same class",
        ),
        pytest.param(
            _run("PARTIAL", error=_STOPPED, not_written=(("log", _STOPPED),)),
            None,
            "tabs",
            id="stopped after the reading",
        ),
    ],
)
def test_a_failed_cycles_class_is_coarse_and_never_its_words(
    run: RunRecord, stopped_by: kinds.CycleFailure | None, kind: str
) -> None:
    # AC-07, the owner, 2026-10-26: a row of failures tells each class once.
    assert failure_kind(run, stopped_by) == kind


@pytest.fixture
def on(valid_yaml: Path, env_file: Path, tmp_path: Path) -> Settings:
    settings = build_settings(valid_yaml, env_file)
    secrets = {"telegram_bot_token": SecretStr("1:x"), "telegram_chat_id": SecretStr("42")}
    return settings.model_copy(
        update={
            "secrets": settings.secrets.model_copy(update=secrets),
            "paths": settings.paths.model_copy(
                update={
                    "state_db": tmp_path / "state.db",
                    "notifications_db": tmp_path / "notifications.db",
                }
            ),
        }
    )


def test_a_run_that_is_not_recorded_is_refused(on: Settings) -> None:
    # The cycle hands in its own run, just recorded: anything else is a fault of the caller's.
    apply_migrations(on.paths.state_db)
    apply_notifications_migrations(on.paths.notifications_db)
    written = Written(now=AT, notify=on.notify)
    with (
        StateStore(on.paths.state_db) as state,
        NotificationStore(on.paths.notifications_db) as outbox,
    ):
        with pytest.raises(ValueError, match="run 99 is not among"):
            queue_cycle(outbox, written, settings=on, state=state, run_id=99, reading=None)
        assert outbox.waiting() == []


@pytest.mark.parametrize(
    "module",
    ["trading_agent.notify.ending", "trading_agent.notify.watcher", "trading_agent.notify.changes"],
)
def test_what_the_other_runs_import_never_loads_the_cycles_part(module: str) -> None:
    # PRD N7: the collection and the selection end in `notify.ending`, send and report through
    # `notify.watcher` and say what they have to through `notify.changes`; none may bring in this
    # module, the cycle's store or `publish` — on a fresh interpreter, so an indirect import counts.
    probe = (
        f"import sys, {module}; "
        "print(sorted(m for m in ('trading_agent.notify.cycle', 'trading_agent.state.store', "
        "'trading_agent.publish') if m in sys.modules))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert loaded == "[]"



# ------------------------------------------------- the day summary's candidates (additions t12)
def _told(on: Settings, *lines: tuple[int, str]) -> None:
    from datetime import date

    from tests.candidates_data import cik, write_selection
    from trading_agent.state.candidate_store import CandidateStore, Finding

    path = on.paths.candidates_db
    selection_id = write_selection(path, (1, 2))
    with CandidateStore(path) as store:
        for n, what in lines:
            store.add_finding(
                selection_id,
                Finding(
                    cik=cik(n),
                    kind="REPORT",
                    what=what,
                    filing_url=f"https://www.sec.gov/Archives/edgar/data/{n}/q.htm",
                    filed=date(2026, 11, 4),
                ),
            )


def _with_candidates(on: Settings) -> Settings:
    paths = on.paths.model_copy(update={"candidates_db": on.paths.state_db.parent / "c.db"})
    return on.model_copy(update={"paths": paths})


def test_the_day_summary_names_the_reports_told_since_the_one_before(on: Settings) -> None:
    from datetime import timedelta

    from trading_agent.notify.cycle import candidates_reported

    on = _with_candidates(on)
    assert candidates_reported(on, None) == ()  # no file yet: no line
    _told(
        on,
        (1, "Q3 FY2026: 2 of 3 improved · not a recommendation"),
        (2, "Q3 FY2026: 0 of 3 improved (estimate came) · not a recommendation"),
    )
    assert candidates_reported(on, None) == (
        "T1 2 of 3 improved",
        "T2 0 of 3 improved (estimate came)",
    )
    # Told before the summary before: named then, not again.
    later = datetime.now(timezone.utc) + timedelta(minutes=1)
    assert candidates_reported(on, later) == ()


def test_a_candidates_file_that_cannot_be_read_costs_the_line_alone(
    on: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from structlog.testing import capture_logs

    from trading_agent.notify.cycle import candidates_reported
    from trading_agent.state.candidate_store import CandidateStore

    on = _with_candidates(on)
    on.paths.candidates_db.write_bytes(b"not a database" * 100)
    assert candidates_reported(on, None) == ()  # unreadable: said by the tabs, not here
    on.paths.candidates_db.unlink()
    _told(on)

    def busy(self: CandidateStore, after: object) -> object:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(CandidateStore, "reports_told_since", busy)
    with capture_logs() as logs:
        # Said on the summary: the lines are on Findings, which the user is sent to.
        assert candidates_reported(on, None) == ("not read this time, see Findings",)
    assert [e["event"] for e in logs] == ["day_summary_reports_unread"]


def test_a_company_told_twice_since_the_summary_before_is_named_once_as_told_last(
    on: Settings,
) -> None:
    from trading_agent.notify.cycle import candidates_reported

    on = _with_candidates(on)
    _told(
        on,
        (1, "Q3 FY2026: 1 of 3 improved · not a recommendation"),
        (2, "Q3 FY2026: 1 of 3 improved · not a recommendation"),
        (1, "Q3 FY2026: 2 of 3 improved (estimate came) · not a recommendation"),
    )
    assert candidates_reported(on, None) == (
        "T1 2 of 3 improved (estimate came)",
        "T2 1 of 3 improved",
    )


@pytest.mark.parametrize("before", ["none", "after the line", "set aside"])
def test_the_days_last_cycle_names_the_reports_told_since_the_summary_before(
    on: Settings, before: str
) -> None:
    # End to end through queue_cycle: the summary before is the outbox's own, by its moment; one
    # set aside by hand never reached the user, so what it named is named again.
    from datetime import date, timedelta

    from trading_agent.config import NotifyConfig
    from trading_agent.notify import changes
    from trading_agent.notify.cycle import CycleReading
    from trading_agent.state.store import AppliedReading
    from trading_agent.trailing import Outcome

    on = _with_candidates(on)
    _told(on, (1, "Q3 FY2026: 2 of 3 improved · not a recommendation"))
    apply_migrations(on.paths.state_db)
    apply_notifications_migrations(on.paths.notifications_db)
    end = datetime(2026, 11, 20, 21, 15, tzinfo=timezone.utc)  # 16:15 ET: the day's last cycle
    with (
        StateStore(on.paths.state_db) as state,
        NotificationStore(on.paths.notifications_db) as outbox,
    ):
        if before != "none":
            moment = datetime.now(timezone.utc) + timedelta(minutes=1)
            earlier = changes.day_summary(
                [], outbox.told("DU1000001"), Written(now=moment, notify=NotifyConfig()),
                day=date(2026, 11, 19), fresh=True, cycles_ok=8, cycles_scheduled=8,
                collection="Collection finished",
            )
            [kept] = outbox.queue([earlier])
            if before == "set aside":
                assert kept is not None
                outbox.set_aside(kept, "refused for good")
        run = state.start_run()
        with state.conn:
            state.conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (end.isoformat(), run))
        state.finish_run(run, status="OK")
        reading = CycleReading(
            views=(), applied=AppliedReading(decisions=[]), outcome=Outcome(held=(), unheld_refusals=())
        )
        queue_cycle(
            outbox, Written(now=end, notify=NotifyConfig()), settings=on, state=state, run_id=run,
            reading=reading,
        )
        text = outbox.conn.execute(
            "SELECT text FROM messages WHERE once_key = 'SUMMARY 2026-11-20'"
        ).fetchone()[0]
    named = "Candidates reported: T1 2 of 3 improved · not a recommendation" in text
    assert named == (before != "after the line")
