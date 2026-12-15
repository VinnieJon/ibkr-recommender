"""Tests for the scorecard and set-line commands (t21; ADR 0014; PRD AC-01, AC-02, AC-06, AC-12,
AC-13; AC-09's congressional archive retired by ADR 0019)."""

from __future__ import annotations

import hashlib
import io
import math
import re
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from trading_agent import scorecard, set_line, verdicts
from trading_agent.config import PathsConfig, Settings, build_settings
from trading_agent.scorecard import in_kyiv, percent, render
from trading_agent.state.disclosure_store import (
    Check,
    DisclosureStore,
    Filing,
    Insider,
    InsiderLabel,
    Issuer,
    Purchase,
    PurchaseExclusion,
    PurchaseKey,
    Signal,
    SignalScore,
    VerdictExclusion,
    VerdictStat,
)
from trading_agent.state.migrations import apply_disclosures_migrations

# Dashboard flags of the hourly cycle: none may appear in a block of this iteration (AC-13).
FLAGS = re.compile(r"\b(OK|WATCH|STOP TRIGGERED|NEW)\b")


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
def store(settings: Settings) -> Iterator[DisclosureStore]:
    apply_disclosures_migrations(settings.paths.disclosures_db)
    with DisclosureStore(settings.paths.disclosures_db) as s:
        yield s


def _cik(n: int) -> str:
    return f"{n:010d}"


def _accession(n: int) -> str:
    return f"0000000001-26-{n:06d}"


def _purchase(
    store: DisclosureStore, n: int, *, issuer: int, owner: int, living: bool = True
) -> PurchaseKey:
    store.store_issuers(
        [
            Issuer(
                cik=_cik(issuer),
                name=f"Company {issuer}",
                ticker=f"C{issuer}" if living else None,
                exchange="NYSE" if living else None,
                map_date=date(2026, 10, 1),
            )
        ]
    )
    store.store_insiders([Insider(cik=_cik(owner), name=f"Insider {owner}")])
    store.store_filings(
        [
            Filing(
                accession=_accession(n),
                issuer_cik=_cik(issuer),
                form_type="4",
                filed_date=date(2025, 3, 3),
                accepted_at=datetime(2025, 3, 3, 21, 0, tzinfo=timezone.utc),
            )
        ]
    )
    store.store_purchases(
        [
            Purchase(
                accession=_accession(n),
                line_no=1,
                owner_cik=_cik(owner),
                role="DIRECTOR",
                transaction_date=date(2025, 3, 3),
                shares=100.0,
                price=10.0,
                ticker_as_filed=None,
                footnotes=None,
                held_in_paper=None,
            )
        ]
    )
    return PurchaseKey(accession=_accession(n), line_no=1)


def _scored(
    store: DisclosureStore,
    keys: list[PurchaseKey],
    *,
    issuer: int,
    label: str,
    entry: date,
    outcome: float,
    size: str = "LARGE",
    living: bool = True,
    early_exit: bool = False,
) -> None:
    signal_id = store.store_signal(
        1,
        Signal(
            issuer_cik=_cik(issuer),
            label=label,  # type: ignore[arg-type]
            entry_session=entry,
            living=living,
            purchases=tuple(keys),
        ),
    )
    store.score_signal(
        signal_id,
        SignalScore(
            size_class=size,  # type: ignore[arg-type]
            exit_session=date(entry.year, entry.month, 28),
            early_exit=early_exit,
            entry_adj=10.0,
            exit_adj=10.0 * (1 + outcome),
            index_entry_adj=100.0,
            index_exit_adj=100.0,
            outcome=outcome,
        ),
    )


def _history(store: DisclosureStore) -> None:
    """A small history: opportunistic signals over twelve months, routine ones around zero, two
    purchases left out and one unclassified — every kind of row the scorecard counts."""
    n = 0
    for month in range(1, 13):
        n += 1
        a = _purchase(store, n, issuer=n, owner=1000 + n)
        n += 1
        b = _purchase(store, n, issuer=n - 1, owner=1000 + n)
        _scored(store, [a, b], issuer=n - 1, label="OPPORTUNISTIC",
                entry=date(2025, month, 3), outcome=0.03 + month * 0.001,
                size="LARGE" if month % 2 else "SMALL")
        n += 1
        r = _purchase(store, n, issuer=n, owner=1000 + n)
        _scored(store, [r], issuer=n, label="ROUTINE", entry=date(2025, month, 4),
                outcome=0.001 if month % 2 else -0.001)
    n += 1
    gone = _purchase(store, n, issuer=n, owner=1000 + n, living=False)
    _scored(store, [gone], issuer=n, label="OPPORTUNISTIC", entry=date(2025, 6, 5),
            outcome=-0.9, living=False, early_exit=True)
    n += 1
    offered = _purchase(store, n, issuer=n, owner=1000 + n)
    n += 1
    weekend = _purchase(store, n, issuer=n, owner=1000 + n, living=False)
    store.store_purchase_exclusions(
        1,
        [
            PurchaseExclusion(purchase=offered, reason="OFFERING_WORDS"),
            PurchaseExclusion(purchase=weekend, reason="NOT_A_SESSION"),
        ],
    )
    n += 1
    _purchase(store, n, issuer=n, owner=9999)
    store.store_labels(1, [InsiderLabel(owner_cik=_cik(9999), year=2025, label="UNCLASSIFIED")])


def _check(store: DisclosureStore, *checks: Check) -> None:
    collection = store.start_collection()
    for check in checks:
        store.record_check(collection, check)
    store.finish_collection(collection, "OK")


def _ask(answer: str) -> Callable[[str], str]:
    return lambda _prompt: answer


def _set(settings: Settings, value: str, answer: str = "yes", user: str = "owner") -> int:
    return set_line.run([value], settings=settings, ask=_ask(answer), user=user)


def _show(settings: Settings) -> tuple[int, str]:
    out = io.StringIO()
    code = scorecard.run(settings, out)
    return code, out.getvalue()


# ------------------------------------------------------------------------- formatting
def test_times_are_shown_in_kyiv_and_lines_in_signed_percent() -> None:
    assert in_kyiv(datetime(2026, 10, 12, 11, 2, tzinfo=timezone.utc)) == "2026-10-12 14:02 Kyiv"
    assert in_kyiv(datetime(2026, 12, 1, 11, 2, tzinfo=timezone.utc)) == "2026-12-01 13:02 Kyiv"
    assert percent(0.0025) == "+0.25%"
    assert percent(-0.001) == "-0.1%"
    assert percent(0.00125) == "+0.125%"
    # The digits it has, so the line confirmed is the line stored (review of PR #57).
    assert percent(0.00123456) == "+0.123456%"
    assert percent(1.23456) == "+123.456%"
    assert percent(123.45) == "+12345%"
    assert percent(-0.0) == percent(0.0) == "+0%"


def test_declining_writes_no_file(settings: Settings) -> None:
    assert _set(settings, "0.25", answer="no") == set_line.EXIT_DONE
    assert not settings.paths.disclosures_db.exists()


def test_a_line_recorded_while_the_question_is_open_is_not_replaced_unseen(
    settings: Settings, store: DisclosureStore
) -> None:
    def meanwhile(_prompt: str) -> str:
        with DisclosureStore(settings.paths.disclosures_db) as other:
            other.add_line(0.01, "another shell")
        return "yes"

    with capture_logs() as logs:
        code = set_line.run(["0.25"], settings=settings, ask=meanwhile, user="owner")
    assert code == set_line.EXIT_REFUSED
    assert [line.recorded_by for line in store.lines()] == ["another shell"]
    assert [(e["event"], e["reason"]) for e in logs] == [("line_refused", "line_changed")]


def test_a_newer_file_is_refused_before_asking(settings: Settings, store: DisclosureStore) -> None:
    store.conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (99, 't')")
    store.conn.commit()
    with capture_logs() as logs:
        assert _set(settings, "0.25") == set_line.EXIT_REFUSED
    assert logs[0]["reason"] == "newer_file"
    code, text = _show(settings)
    assert code == scorecard.EXIT_NOT_READY
    assert "made by a newer version of the agent" in text


def test_the_scorecard_reads_from_one_state_of_the_file(store: DisclosureStore) -> None:
    states: list[bool] = []
    real = store.latest_snapshot

    def snapshot() -> list[Any]:
        states.append(store.conn.in_transaction)
        return real()

    store.latest_snapshot = snapshot  # type: ignore[method-assign]
    scorecard.read(store)
    assert states == [True]
    assert not store.conn.in_transaction
    with store.transaction(), store.reading():
        assert store.conn.in_transaction


@pytest.mark.parametrize(
    ("text", "fraction"),
    [("0.25", 0.0025), ("+0.25", 0.0025), ("0.25%", 0.0025), (" -0.1 ", -0.001), ("0", 0.0)],
)
def test_the_line_is_typed_in_percent(text: str, fraction: float) -> None:
    found = set_line.parse_percent(text)
    assert found is not None and math.isclose(found, fraction)


@pytest.mark.parametrize("text", ["", "abc", "nan", "inf", "0.25 %%", "1,5"])
def test_a_line_that_is_no_number_is_refused(text: str) -> None:
    assert set_line.parse_percent(text) is None


# ----------------------------------------------------------------------------- set-line
def test_set_line_refuses_without_exactly_one_value(settings: Settings) -> None:
    with capture_logs() as logs:
        assert set_line.run([], settings=settings, ask=_ask("yes"), user="v") == set_line.EXIT_USAGE
        assert _set(settings, "plenty") == set_line.EXIT_USAGE
    assert [e["event"] for e in logs] == ["line_refused", "line_refused"]
    assert not settings.paths.disclosures_db.exists()


def test_set_line_asks_with_the_lines_alone_and_records_nothing_without_a_yes(
    settings: Settings, store: DisclosureStore
) -> None:
    _history(store)
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return "no"

    with capture_logs() as logs:
        code = set_line.run(["0.25"], settings=settings, ask=ask, user="owner")
    assert code == set_line.EXIT_DONE
    assert "+0.25% over 30 days (stored as 0.0025)" in asked[0]
    assert "no line yet" in asked[0]
    # The question carries no result: no average is seen before a line exists (CONTEXT.md).
    assert not re.search(r"\d+\.\d+%", asked[0].replace("+0.25%", ""))
    assert [e["event"] for e in logs] == ["line_declined"]
    assert store.lines() == [] and store.latest_snapshot() == []


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
def test_no_terminal_or_ctrl_c_is_not_a_yes(settings: Settings, error: type[BaseException]) -> None:
    def ask(_prompt: str) -> str:
        raise error

    assert set_line.run(["0.25"], settings=settings, ask=ask, user="v") == set_line.EXIT_DONE
    assert not settings.paths.disclosures_db.exists()


def test_set_line_records_the_line_with_who_and_a_verdict_against_it(
    settings: Settings, store: DisclosureStore
) -> None:
    _history(store)
    with capture_logs() as logs:
        assert _set(settings, "0.25") == set_line.EXIT_DONE
    [line] = store.lines()
    assert (line.threshold, line.recorded_by) == (0.0025, "owner")
    snapshot = store.latest_snapshot()
    assert {v.scope for v in snapshot} == {"LIVING", "ALL"}
    assert all(v.line_id == line.id and v.verdict is not None for v in snapshot)
    assert [e["event"] for e in logs] == ["verdict_formed", "line_recorded"]


def test_a_new_line_adds_a_verdict_beside_the_old_one(
    settings: Settings, store: DisclosureStore
) -> None:
    _history(store)
    _set(settings, "0.25")
    first = store.latest_snapshot()
    asked: list[str] = []
    set_line.run(["5"], settings=settings, ask=lambda p: asked.append(p) or "yes", user="owner")
    assert "The line now is +0.25%" in asked[0]
    second = store.latest_snapshot()
    old, new = store.lines()
    assert {v.line_id for v in first} == {old.id} and {v.line_id for v in second} == {new.id}
    # The first snapshot is still there, judged against the first line.
    rows = store.conn.execute("SELECT line_id, COUNT(*) FROM verdicts GROUP BY line_id").fetchall()
    assert sorted(rows) == [(old.id, 2), (new.id, 2)]
    # Against +5% the same outcomes do not clear the line.
    assert {v.scope: v.verdict for v in second}["LIVING"] == "DOES_NOT_WORK"
    assert {v.scope: v.verdict for v in first}["LIVING"] == "WORKS"


def test_a_failed_verdict_leaves_no_line_behind(
    settings: Settings, store: DisclosureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_store: DisclosureStore) -> list[Any]:
        raise RuntimeError("disk full")

    monkeypatch.setattr(set_line, "form_and_store", broken)
    with pytest.raises(RuntimeError, match="disk full"):
        _set(settings, "0.25")
    assert store.lines() == []


def test_main_turns_a_failure_into_its_own_exit_code(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    for module in (set_line, scorecard):
        monkeypatch.setattr(module, "load_settings", lambda: settings)
        monkeypatch.setattr(module, "setup_logging", lambda *_: None)
        monkeypatch.setattr(module, "run", _raise)
    with capture_logs() as logs:
        assert set_line.main() == set_line.EXIT_FAILED
        assert scorecard.main() == scorecard.EXIT_FAILED
    assert [(e["event"], e["log_level"]) for e in logs] == [("fatal", "critical")] * 2


def _raise(*_args: object, **_kwargs: object) -> int:
    raise RuntimeError("locked")


def test_main_reads_argv_and_asks_on_the_terminal(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet = settings.model_copy(
        update={"secrets": settings.secrets.model_copy(update={"log_level": "ERROR"})}
    )
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(set_line, "load_settings", lambda: quiet)
    monkeypatch.setattr(
        set_line, "setup_logging", lambda _dir, level, process: calls.append((level, process))
    )
    monkeypatch.setattr(set_line.sys, "argv", ["set_line", "0.25"])
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")
    monkeypatch.setattr(set_line.getpass, "getuser", lambda: "operator")
    assert set_line.main() == set_line.EXIT_DONE
    # At least INFO, as for the repair: the command's answers are log lines; in its own file.
    assert calls == [("INFO", "set-line")]
    with DisclosureStore(settings.paths.disclosures_db) as s:
        assert [line.recorded_by for line in s.lines()] == ["operator"]


def test_scorecard_main_writes_to_standard_output(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    names: list[str] = []
    monkeypatch.setattr(scorecard, "load_settings", lambda: settings)
    monkeypatch.setattr(scorecard, "setup_logging", lambda _d, _l, process: names.append(process))
    assert scorecard.main() == scorecard.EXIT_NOT_READY
    assert names == ["scorecard"]
    assert "nothing has been collected" in capsys.readouterr().out


# --------------------------------------------------------------------- forming a snapshot
def test_a_snapshot_counts_purchases_left_out_and_unclassified_by_living(
    store: DisclosureStore,
) -> None:
    _history(store)
    living, everything = verdicts.form_and_store(store)
    assert (living.scope, everything.scope) == ("LIVING", "ALL")
    assert living.line_id is None and living.verdict is None
    assert living.unclassified == everything.unclassified == 1
    excluded = {e.reason: e.purchases for e in everything.exclusions}
    assert excluded["OFFERING_WORDS"] == 1 and excluded["NOT_A_SESSION"] == 1
    assert {e.reason: e.purchases for e in living.exclusions}["NOT_A_SESSION"] == 0
    opportunistic = {
        s.size_class: s for s in everything.stats if s.label == "OPPORTUNISTIC"
    }["ALL"]
    assert (opportunistic.signals, opportunistic.purchases, opportunistic.early_exits) == (13, 25, 1)
    assert all(s.mean is None for v in (living, everything) for s in v.stats)


def test_an_excluded_purchase_is_never_also_unclassified(store: DisclosureStore) -> None:
    key = _purchase(store, 1, issuer=1, owner=7)
    store.store_labels(1, [InsiderLabel(owner_cik=_cik(7), year=2025, label="UNCLASSIFIED")])
    store.store_purchase_exclusions(1, [PurchaseExclusion(purchase=key, reason="AMENDED")])
    [left] = store.left_out_purchases(1)
    assert (left.reason, left.purchases) == ("AMENDED", 1)


# ---------------------------------------------------------------------------- scorecard
def test_without_a_file_the_scorecard_creates_none(settings: Settings) -> None:
    code, text = _show(settings)
    assert code == scorecard.EXIT_NOT_READY
    assert "nothing has been collected" in text
    assert not settings.paths.disclosures_db.exists()


def test_a_file_at_another_version_is_not_read(settings: Settings) -> None:
    settings.paths.disclosures_db.touch()
    code, text = _show(settings)
    assert code == scorecard.EXIT_NOT_READY
    assert "schema version 0" in text


def test_before_a_line_the_scorecard_shows_counts_only(
    settings: Settings, store: DisclosureStore
) -> None:
    _history(store)
    verdicts.form_and_store(store)
    code, text = _show(settings)
    assert code == scorecard.EXIT_DONE
    assert "None recorded yet. Record it first" in text
    assert "counts only — no average, margin or verdict" in text
    assert "average" not in text.split("Verdict —")[1].replace("no average", "")
    assert "%" not in text.split("Verdict —")[1]
    assert "Verdict:" not in text


def test_the_scorecard_shows_both_verdicts_with_sample_and_margin(
    settings: Settings, store: DisclosureStore
) -> None:
    _history(store)
    _set(settings, "0.25")
    code, text = _show(settings)
    assert code == scorecard.EXIT_DONE
    living, everything = text.split("Living companies only")[1].split("All companies, including")
    # Method version 2 (ADR 0018): the history's routine signals are all large, so the six months
    # of large opportunistic ones are compared; in all companies, a vanished large one too.
    assert (
        "Verdict: works — opportunistic less routine, on 6 opportunistic and 6 routine signals "
        "compared in 6 months" in living
    )
    assert "on 7 opportunistic and 7 routine signals compared in 7 months" in everything
    for block, signals, purchases in ((living, 12, 24), (everything, 13, 25)):
        assert "margin (95%)" in block
        assert re.search(
            rf"all\s+{signals}\s+{purchases}\s+12\s+[+-]\d+\.\d\d%\s+±\d+\.\d\d%", block
        )
    assert "Judged against the line +0.25% over 30 days, recorded" in text
    assert "Of the scored signals, 0 at an early exit" in living
    assert "Of the scored signals, 1 at an early exit" in everything
    assert re.search(r"no price at all\s+0", text)
    assert re.search(r"excluded: likely company offering\s+1", everything)
    assert re.search(r"excluded: dated on a day with no trading session\s+1", everything)
    assert re.search(r"unclassified: the insider missed a year of the three before\s+1", living)


def test_one_month_shows_an_unbounded_margin(settings: Settings, store: DisclosureStore) -> None:
    a = _purchase(store, 1, issuer=1, owner=1)
    _scored(store, [a], issuer=1, label="OPPORTUNISTIC", entry=date(2025, 3, 4), outcome=0.05)
    _set(settings, "0.25")
    _, text = _show(settings)
    assert "±∞ (fewer than two months)" in text
    assert (
        "Verdict: cannot tell yet — no month had opportunistic and routine signals of one size "
        "class to compare" in text
    )


def test_one_month_with_both_labels_shows_an_unbounded_lead(
    settings: Settings, store: DisclosureStore
) -> None:
    a = _purchase(store, 1, issuer=1, owner=1)
    _scored(store, [a], issuer=1, label="OPPORTUNISTIC", entry=date(2025, 3, 4), outcome=0.05)
    b = _purchase(store, 2, issuer=2, owner=2)
    _scored(store, [b], issuer=2, label="OPPORTUNISTIC", entry=date(2025, 4, 4), outcome=0.05)
    r = _purchase(store, 3, issuer=3, owner=3)
    _scored(store, [r], issuer=3, label="ROUTINE", entry=date(2025, 3, 5), outcome=0.01)
    _set(settings, "0.25")
    _, text = _show(settings)
    assert "±∞ (fewer than two months with both labels)" in text
    assert "on 1 opportunistic and 1 routine signals compared in 1 months" in text


def test_the_scorecard_shows_the_lead_the_verdict_is_judged_on(
    settings: Settings, store: DisclosureStore
) -> None:
    # Method version 2 (ADR 0018). The history's routine signals are all in large companies, every
    # month; the opportunistic ones alternate large and small, so six months compare, all in large
    # companies.
    _history(store)
    _set(settings, "0.25")
    _, text = _show(settings)
    assert "Verdict — method version 2" in text
    assert (
        "What must clear it, margin included: how far opportunistic signals led routine ones of "
        "the same month and size class (ADR 0018)." in text
    )
    living = text.split("Living companies only")[1].split("All companies, including")[0]
    assert "on 6 opportunistic and 6 routine signals compared in 6 months" in living
    assert living.index("Routine (the control)") < living.index("Opportunistic less routine")
    lead = living.split("Opportunistic less routine, within each month and size — what is judged")[1]
    assert re.search(r"opport\.\s+routine\s+months\s+lead\s+margin \(95%\)", lead)
    assert re.search(r"all\s+6\s+6\s+6\s+\+3\.\d\d%\s+±\d+\.\d\d%", lead)
    assert re.search(r"large companies\s+6\s+6\s+6\s+\+3\.\d\d%\s+±\d+\.\d\d%", lead)
    assert re.search(r"small companies\s+0\s+0\s+0\s+—\s+—", lead)


def test_a_version_1_snapshot_shows_as_it_was_formed(store: DisclosureStore) -> None:
    # The host's verdicts before version 2, read until the next collection forms one: no lead, no
    # words about one, and the verdict they were given.
    _history(store)
    store.add_line(0.0025, "owner")
    verdicts.form_and_store(store)
    card = scorecard.read(store)
    old = tuple(
        v.model_copy(update={"method_version": 1, "verdict": "MEASUREMENT_SUSPECT", "leads": ()})
        for v in card.snapshot
    )
    text = render(card.model_copy(update={"snapshot": old}))
    assert "Verdict — method version 1" in text
    assert "Verdict: measurement suspect: the control group moved — on 12 opportunistic" in text
    assert "in 12 months\n" in text
    assert "Opportunistic less routine" not in text and "What must clear it" not in text
    assert "with routine signals to compare" not in text


def test_checked_at_lines_come_first_and_say_what_failed(
    settings: Settings, store: DisclosureStore
) -> None:
    _check(store, Check(source="sec", outcome="OK", new_items=3),
           Check(source="broker", outcome="OK", new_items=5),
           Check(source="prices", outcome="OFF", reason="the paid month is over"))
    _check(store, Check(source="sec", outcome="OK", new_items=0),
           Check(source="broker", outcome="FAILED", reason="broker_unreachable"),
           Check(source="prices", outcome="OFF", reason="the paid month is over"))
    _, text = _show(settings)
    sources = text.split("Sources")[1].split("Pass/fail line")[0]
    assert text.index("Sources") < text.index("Pass/fail line") < text.index("Verdict")
    sec, broker, prices, earnings = [line.strip() for line in sources.strip().splitlines()]
    # Iter 6 PRD AC-17's words, which the dashboard's tabs show too (dashboard.lines.check_line).
    assert re.fullmatch(r"SEC: checked at .+ Kyiv, 0 new since .+ Kyiv", sec)
    assert re.fullmatch(r"Broker: last succeeded at .+ Kyiv; latest failed at .+ Kyiv: "
                        r"broker_unreachable", broker)
    assert re.fullmatch(r"Prices: not collected since \d+ \w+ \d{4}: the paid month is over", prices)
    assert earnings == "Earnings: never checked"
    # A failed check is never shown as an empty one (AC-06).
    assert "new since" not in broker


def _congress_from_before(store: DisclosureStore) -> None:
    """What a collection before 24 October 2026 left in the file: a House report and its trade, and
    the two chambers' checks (ADR 0019). Raw rows: no model writes them any more."""
    collection = store.start_collection()
    store.conn.execute(
        "INSERT INTO checks (collection_id, source, checked_at, outcome, reason, new_items) "
        "VALUES (?, 'house', '2026-10-20T03:40:00+00:00', 'OK', NULL, 2), "
        "(?, 'senate', '2026-10-20T03:40:01+00:00', 'OFF', 'refuses automated access', NULL)",
        (collection, collection),
    )
    store.conn.execute(
        "INSERT INTO congressional_reports (doc_id, chamber, member, disclosed_on, first_seen_at, "
        "archive_path, readable) VALUES ('HOUSE:1', 'HOUSE', 'A Member', '2026-10-01', "
        "'2026-10-20T03:40:00+00:00', 'house/2026/1.pdf', 1)"
    )
    store.conn.execute(
        "INSERT INTO congressional_trades (doc_id, line_no, asset, ticker, side, size_bucket, "
        "traded_on) VALUES ('HOUSE:1', 1, 'Acme', 'ACME', 'BUY', '$1,001 - $15,000', '2026-09-15')"
    )
    store.conn.commit()
    store.finish_collection(collection, "OK")


def test_congressional_trades_are_no_longer_shown_though_the_file_keeps_them(
    settings: Settings, store: DisclosureStore
) -> None:
    # Retired 2026-10-24 (ADR 0019): no "context only" block, no House or Senate line — the other
    # sources' lines stay — and the rows collected before are left in the file, unread.
    _congress_from_before(store)
    _check(store, Check(source="sec", outcome="OK", new_items=1))
    code, text = _show(settings)
    assert code == scorecard.EXIT_DONE
    assert not re.search(r"Congress|House|Senate|stale on arrival", text)
    sources = text.split("Sources")[1].split("Pass/fail line")[0]
    assert [line.split(":")[0].strip() for line in sources.strip().splitlines()] == [
        "SEC", "Broker", "Prices", "Earnings"
    ]
    # The block that used to close it is gone, and no blank line is left in its place.
    assert text.endswith("\n") and not text.endswith("\n\n")
    kept = store.conn.execute(
        "SELECT (SELECT COUNT(*) FROM congressional_reports), "
        "(SELECT COUNT(*) FROM congressional_trades)"
    ).fetchone()
    assert tuple(kept) == (1, 1)


def test_the_line_history_lists_replaced_lines(settings: Settings, store: DisclosureStore) -> None:
    _set(settings, "0.25")
    _set(settings, "0.5", user="someone")
    _, text = _show(settings)
    lines = text.split("Pass/fail line")[1].split("Verdict")[0]
    assert lines.index("+0.5% over 30 days") < lines.index("replaced: +0.25% over 30 days")
    assert "by someone" in lines


def test_a_verdict_judged_against_a_replaced_line_says_so(store: DisclosureStore) -> None:
    store.add_line(0.0025, "owner")
    verdicts.form_and_store(store)
    store.add_line(0.005, "owner")  # as if the verdict had not been formed again
    text = render(scorecard.read(store))
    assert "That line has since been replaced by +0.5%" in text


def test_no_snapshot_yet(settings: Settings, store: DisclosureStore) -> None:
    _, text = _show(settings)
    assert "None formed yet" in text


def test_no_dashboard_flag_appears_and_every_reason_has_words(
    settings: Settings, store: DisclosureStore
) -> None:
    _history(store)
    _check(store, Check(source="sec", outcome="OK", new_items=3))
    _set(settings, "0.25")
    _, text = _show(settings)
    assert FLAGS.search(text) is None
    every = {e.reason for v in store.latest_snapshot() for e in v.exclusions}
    words = scorecard._REASONS  # noqa: SLF001
    assert every - {"NO_PRICE"} <= set(words)
    for reason in every - {"NO_PRICE"}:
        assert words[reason] in text


def test_a_reason_without_words_is_still_shown_under_its_name(store: DisclosureStore) -> None:
    verdicts.form_and_store(store)
    card = scorecard.read(store)
    living = card.snapshot[0]
    # A later method version's reason, as an older checkout would read it: model_copy skips the
    # validation that would refuse it here.
    renamed = tuple(
        VerdictExclusion.model_construct(reason="SOMETHING_NEW", purchases=0)  # type: ignore[arg-type]
        if e.reason == "AMENDED"
        else e
        for e in living.exclusions
    )
    shown = living.model_copy(update={"exclusions": renamed})
    text = render(card.model_copy(update={"snapshot": (shown, card.snapshot[1])}))
    assert re.search(r"excluded: SOMETHING_NEW\s+0", text)
    assert "excluded: reported in an amended filing" not in text.split("All companies")[0]


def test_the_scorecard_writes_nothing(settings: Settings, store: DisclosureStore) -> None:
    _history(store)
    _set(settings, "0.25")
    path = settings.paths.disclosures_db
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with capture_logs() as logs:
        _show(settings)
        _show(settings)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert logs == []


def test_an_excluded_signal_counts_its_purchases_and_an_open_one_nothing(
    store: DisclosureStore,
) -> None:
    a, b = _purchase(store, 1, issuer=1, owner=1), _purchase(store, 2, issuer=1, owner=2)
    excluded = store.store_signal(
        1,
        Signal(issuer_cik=_cik(1), label="OPPORTUNISTIC", entry_session=date(2025, 3, 4),
               living=True, purchases=(a, b)),
    )
    store.exclude_signal(excluded, "NO_PRICE")
    c = _purchase(store, 3, issuer=3, owner=3)
    store.store_signal(
        1,
        Signal(issuer_cik=_cik(3), label="ROUTINE", entry_session=date(2025, 3, 5),
               living=True, purchases=(c,)),
    )
    living, _ = verdicts.form_and_store(store)
    assert living.unpriced == 2
    assert all(s.signals == 0 for s in living.stats)


def test_a_stat_cannot_have_fewer_purchases_than_signals_or_more_early_exits() -> None:
    row: dict[str, Any] = {
        "label": "ROUTINE", "size_class": "ALL", "signals": 2, "purchases": 2,
        "early_exits": 0, "months": 1, "mean": None, "margin": None,
    }
    VerdictStat(**row)
    for bad in ({"purchases": 1}, {"early_exits": 3}):
        with pytest.raises(ValueError, match="early exits are signals"):
            VerdictStat(**(row | bad))


def test_a_file_a_deploy_has_not_yet_migrated_still_shows(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # disclosures.db at version 1 after a deploy that brings version 2: what the scorecard shows is
    # all there since version 1, so it shows rather than wait a day for the next collection.
    from trading_agent.state import migrations

    with monkeypatch.context() as m:
        m.setattr(migrations, "DISCLOSURES_SCHEMA_VERSION", 1)
        migrations.apply_disclosures_migrations(settings.paths.disclosures_db)
    code, text = _show(settings)
    assert code == scorecard.EXIT_DONE
    assert "schema version" not in text and "Sources" in text
